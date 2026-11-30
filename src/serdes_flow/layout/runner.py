"""Safe headless EDA batch runners (Magic, Netgen, KLayout) with SHA-256 receipts.

Enforces batch hygiene rules across all layout scripts:
  - Always resolves and validates input scripts before spawning a subprocess.
  - Always binds `stdin=subprocess.DEVNULL` so Magic/Netgen/KLayout never hang on tty reads.
  - Loads PDK & tool binaries strictly from `config/pdk.toml` and `config/tools.toml`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
import xml.etree.ElementTree as ET

from .pdk import load_layout_tools, load_pdk_config


@dataclass
class RunResult:
    tool: str
    log: str
    ok: bool
    returncode: int = 0
    elapsed_s: float = 0.0
    extra: dict = field(default_factory=dict)

    def need(self, what: str) -> None:
        if not self.ok:
            raise RuntimeError(f"{self.tool} failed ({what}, rc={self.returncode}):\n{self.log[-4000:]}")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_receipt(out_path: Path, payload: dict, artifact_paths: dict[str, Path] | None = None) -> Path:
    """Write a JSON signoff receipt augmented with file sizes & SHA-256 digests."""
    doc = dict(payload)
    if artifact_paths:
        digests: dict[str, dict] = {}
        for key, ap in artifact_paths.items():
            p = Path(ap)
            if p.is_file():
                digests[key] = {
                    "path": str(p),
                    "bytes": p.stat().st_size,
                    "sha256": sha256_file(p),
                }
        doc["artifacts_sha256"] = digests
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, indent=2) + "\n")
    return out_path


def run_magic(
    script: Path,
    cwd: Path,
    timeout: int = 3600,
    techfile: Path | None = None,
    env: dict[str, str] | None = None,
) -> RunResult:
    """Run a Tcl script with Magic in strict batch mode (no Tk, `stdin=DEVNULL`)."""
    script_path = Path(script).resolve()
    if not script_path.is_file():
        raise FileNotFoundError(f"Missing Magic Tcl script: {script_path}")
    pdk = load_pdk_config()
    tools = load_layout_tools()
    cmd = [tools.magic_batch, "-dnull", "-noconsole"]
    if techfile is not None:
        cmd.extend(["-T", str(Path(techfile).resolve())])
    else:
        cmd.extend(["-rcfile", str(pdk.magic_rc)])
    cmd.append(str(script_path))

    t0 = time.monotonic()
    proc = subprocess.run(
        cmd,
        cwd=Path(cwd),
        env=pdk.env(env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    elapsed = time.monotonic() - t0
    log = proc.stdout + proc.stderr
    clean = "\n".join(
        line for line in log.splitlines()
        if "tk_version" not in line and "version_check.tcl" not in line
    )
    bad = re.search(r"Error parsing|no such|No such cell", clean)
    return RunResult(
        tool="magic",
        log=log,
        ok=(proc.returncode == 0 and bad is None),
        returncode=proc.returncode,
        elapsed_s=round(elapsed, 3),
    )


def parse_netgen_log(log_text: str) -> dict:
    """Extract canonical LVS verdict fields from a Netgen report."""
    match_unique = "Circuits match uniquely." in log_text
    prop_err = bool(re.search(r"Property errors were found", log_text, re.IGNORECASE))
    disc = re.findall(r"Net\s+(\S+)\s+is disconnected", log_text)
    return {
        "circuits_match_uniquely": match_unique,
        "property_errors": prop_err,
        "disconnected": disc,
        "lvs_ok": bool(match_unique and not prop_err and not disc),
    }


def run_netgen(
    layout: Path,
    top: str,
    ref: Path,
    out_log: Path,
    cwd: Path,
    timeout: int = 1800,
) -> subprocess.CompletedProcess:
    """Run headless Netgen LVS with fixed local `tclnetgen.so` shim and `stdin=DEVNULL`."""
    pdk = load_pdk_config()
    tools = load_layout_tools()
    cwd = Path(cwd)
    shim = cwd / "_netgen_local.tcl"
    text = tools.netgen_tcl.read_text().replace(
        "load /usr/lib/netgen/tcl/tclnetgen.so",
        f"load {tools.netgen_dir}/tcl/tclnetgen.so",
    )
    shim.write_text(text)
    script = cwd / "_netgen_run.tcl"
    script.write_text(
        f"set argv [list lvs {{{layout} {top}}} {{{ref} {top}}} {pdk.netgen_setup} {out_log}]\n"
        f"source {shim}\n"
    )
    return subprocess.run(
        [str(tools.netgen_exec), str(script)],
        cwd=cwd,
        env=pdk.env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def parse_klayout_rdb(rdb_path: Path) -> dict:
    """Parse violation totals and per-category counts from a KLayout `.lyrdb` XML file."""
    p = Path(rdb_path)
    if not p.is_file():
        return {"total": None, "categories": {}}
    root = ET.fromstring(p.read_text(errors="replace"))
    counts: dict[str, int] = {}
    for item in root.findall(".//items/item"):
        cat = item.findtext("category") or "unknown"
        counts[cat] = counts.get(cat, 0) + 1
    return {"total": sum(counts.values()), "categories": counts}


def run_klayout_drc(
    gds_path: Path,
    out_rdb: Path,
    drc_script: Path | None = None,
    top_cell: str | None = None,
    cwd: Path | None = None,
    timeout: int = 1800,
) -> RunResult:
    """Run KLayout batch DRC (`sky130A_mr.drc` by default) with `stdin=DEVNULL`."""
    gds_path = Path(gds_path).resolve()
    if not gds_path.is_file():
        raise FileNotFoundError(f"Missing GDS file: {gds_path}")
    pdk = load_pdk_config()
    tools = load_layout_tools()
    script = Path(drc_script).resolve() if drc_script is not None else pdk.klayout_drc_mr
    if not script.is_file():
        raise FileNotFoundError(f"Missing KLayout DRC deck: {script}")
    out_rdb = Path(out_rdb).resolve()
    out_rdb.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        tools.klayout,
        "-b",
        "-r",
        str(script),
        "-rd",
        f"input={gds_path}",
        "-rd",
        f"report={out_rdb}",
    ]
    if top_cell:
        cmd.extend(["-rd", f"topcell={top_cell}"])

    t0 = time.monotonic()
    proc = subprocess.run(
        cmd,
        cwd=gds_path.parent if cwd is None else Path(cwd),
        env=pdk.env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    elapsed = time.monotonic() - t0
    rdb_summary = parse_klayout_rdb(out_rdb)
    return RunResult(
        tool="klayout",
        log=proc.stdout + proc.stderr,
        ok=(proc.returncode == 0 and rdb_summary["total"] == 0),
        returncode=proc.returncode,
        elapsed_s=round(elapsed, 3),
        extra={"rdb": str(out_rdb), **rdb_summary},
    )

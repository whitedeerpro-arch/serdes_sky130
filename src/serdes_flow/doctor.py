"""Machine-portability & EDA environment preflight checker (`python -m serdes_flow.doctor`).

Verifies in ~2 seconds whether a newly cloned workstation / container has all
required Python packages, SKY130A PDK files, analog/RF/digital/physical EDA
binaries, project skills, and adequate disk headroom.

CLI usage:
  uv run python -m serdes_flow.doctor
  uv run python -m serdes_flow.doctor --json
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import importlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from serdes_flow.layout.pdk import load_layout_tools, load_pdk_config
from serdes_flow.project import ROOT


@dataclass(frozen=True)
class CheckItem:
    category: str
    name: str
    status: str  # PASS | WARN | FAIL
    detail: str
    hint: str = ""


def _probe_version(cmd: list[str], timeout: float = 5.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = (proc.stdout + "\n" + proc.stderr).strip()
        lines = [ln.strip() for ln in out.splitlines() if ln.strip() and not set(ln.strip()) <= {"*", "-", "="}]
        first = lines[0] if lines else ""
        return (proc.returncode == 0 or bool(first)), first[:120]
    except (FileNotFoundError, PermissionError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


def _check_python_pkgs() -> list[CheckItem]:
    items: list[CheckItem] = [
        CheckItem(
            "python",
            "python_version",
            "PASS" if sys.version_info >= (3, 11) else "FAIL",
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "Run `uv sync` with Python >= 3.11" if sys.version_info < (3, 11) else "",
        )
    ]
    for mod in ("numpy", "scipy", "matplotlib", "PIL", "pytest"):
        try:
            m = importlib.import_module(mod)
            ver = getattr(m, "__version__", "ok")
            items.append(CheckItem("python", mod, "PASS", str(ver)))
        except ImportError:
            items.append(CheckItem("python", mod, "FAIL", "missing", "Run `uv sync`"))
    return items


def _check_pdk(repo_root: Path) -> list[CheckItem]:
    pdk = load_pdk_config(repo_root)
    checks = [
        ("pdk_dir", pdk.path, True),
        ("model_library", pdk.model_library, True),
        ("magic_rc", pdk.magic_rc, True),
        ("magic_gds_tech", pdk.magic_gds_tech, True),
        ("netgen_setup", pdk.netgen_setup, True),
        ("klayout_lyp", pdk.klayout_lyp, False),
        ("stdcell_lef", pdk.stdcell_lef, False),
    ]
    items: list[CheckItem] = []
    for label, path, required in checks:
        ok = path.exists()
        status = "PASS" if ok else ("FAIL" if required else "WARN")
        hint = "" if ok else "Set PDK_ROOT or add [pdk] overrides in config/local.toml"
        items.append(CheckItem("pdk", label, status, str(path), hint))
    return items


def _check_tools(repo_root: Path) -> list[CheckItem]:
    tools = load_layout_tools(repo_root)
    items: list[CheckItem] = []

    # ngspice >= 40 required for SKY130 BSIM4/KLU stability
    ng_ok, ng_line = _probe_version([tools.ngspice, "--version"])
    m_ng = re.search(r"ngspice-(\d+)", ng_line, re.IGNORECASE)
    ng_ver = int(m_ng.group(1)) if m_ng else 0
    if ng_ok and ng_ver >= 40:
        items.append(CheckItem("eda", "ngspice", "PASS", f"{tools.ngspice} ({ng_line})"))
    elif ng_ok:
        items.append(
            CheckItem(
                "eda",
                "ngspice",
                "WARN",
                f"{tools.ngspice} ({ng_line})",
                "SKY130A recommends ngspice >= 40 (e.g. ngspice 47); set NGSPICE_BIN or config/local.toml",
            )
        )
    else:
        items.append(CheckItem("eda", "ngspice", "FAIL", f"{tools.ngspice}: {ng_line}", "Install ngspice 47+ or set NGSPICE_BIN"))

    # Magic batch binary
    mg_ok, mg_line = _probe_version([tools.magic_batch, "--version"])
    items.append(
        CheckItem(
            "eda",
            "magic_batch",
            "PASS" if mg_ok else "FAIL",
            f"{tools.magic_batch} ({mg_line})" if mg_ok else f"missing: {tools.magic_batch}",
            "" if mg_ok else "Install Magic 8.3+ or set MAGIC_BATCH_BIN",
        )
    )

    # KLayout
    kl_ok, kl_line = _probe_version([tools.klayout, "-v"])
    items.append(
        CheckItem(
            "eda",
            "klayout",
            "PASS" if kl_ok else "WARN",
            f"{tools.klayout} ({kl_line})" if kl_ok else f"missing: {tools.klayout}",
            "" if kl_ok else "Install KLayout 0.29+ for fast GDS merge & rendering",
        )
    )

    # Netgen
    ng_bin = shutil.which("netgen") or (str(tools.netgen_exec) if tools.netgen_exec.exists() else "")
    items.append(
        CheckItem(
            "eda",
            "netgen",
            "PASS" if ng_bin else "FAIL",
            ng_bin or f"missing ({tools.netgen_exec})",
            "" if ng_bin else "Install Netgen 1.5+ or set NETGEN_DIR",
        )
    )

    # Optional RF EM & Digital PnR binaries
    for name, exe, hint in (
        ("openEMS", shutil.which("openEMS"), "Optional: needed for 3D EM VCO/T-Coil runs"),
        ("verilator", shutil.which("verilator"), "Optional: needed for RTL/mixed-signal sim"),
        ("yosys", shutil.which("yosys"), "Optional: needed for digital synthesis"),
        ("openroad", shutil.which("openroad"), "Optional: needed for digital PnR"),
    ):
        items.append(
            CheckItem(
                "optional_eda",
                name,
                "PASS" if exe else "WARN",
                exe or "not found in PATH",
                "" if exe else hint,
            )
        )
    return items


def _check_workspace(repo_root: Path) -> list[CheckItem]:
    items: list[CheckItem] = []
    usage = shutil.disk_usage(repo_root)
    free_gb = usage.free / (1024**3)
    items.append(
        CheckItem(
            "workspace",
            "disk_free",
            "PASS" if free_gb >= 5.0 else ("WARN" if free_gb >= 2.0 else "FAIL"),
            f"{free_gb:.1f} GB free at {repo_root}",
            "" if free_gb >= 5.0 else "Run waveform_archive.py or clean temp fill tiles",
        )
    )
    skills_dir = repo_root / ".agents" / "skills"
    n_skills = len([p for p in skills_dir.iterdir() if p.is_dir()]) if skills_dir.is_dir() else 0
    items.append(
        CheckItem(
            "workspace",
            "skills",
            "PASS" if n_skills >= 1 else "WARN",
            f"{n_skills} skills in .agents/skills/",
        )
    )
    local_cfg = repo_root / "config" / "local.toml"
    items.append(
        CheckItem(
            "workspace",
            "local_override",
            "PASS",
            f"present ({local_cfg})" if local_cfg.is_file() else "not set (using config/*.toml + env)",
        )
    )
    return items


def run_doctor(repo_root: Path | None = None) -> dict:
    repo = ROOT if repo_root is None else Path(repo_root).resolve()
    checks = _check_python_pkgs() + _check_pdk(repo) + _check_tools(repo) + _check_workspace(repo)
    counts = {
        "PASS": sum(1 for c in checks if c.status == "PASS"),
        "WARN": sum(1 for c in checks if c.status == "WARN"),
        "FAIL": sum(1 for c in checks if c.status == "FAIL"),
    }
    return {
        "repo_root": str(repo),
        "ok": counts["FAIL"] == 0,
        "counts": counts,
        "checks": [asdict(c) for c in checks],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="Print machine-readable JSON report")
    args = ap.parse_args(argv)
    rep = run_doctor()
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        c = rep["counts"]
        print(f"[serdes_flow.doctor] ok={rep['ok']} | PASS={c['PASS']} WARN={c['WARN']} FAIL={c['FAIL']}")
        print(f"{'Category':<13} {'Check':<18} {'Status':<6} Detail")
        print("-" * 92)
        for row in rep["checks"]:
            print(f"{row['category']:<13} {row['name']:<18} {row['status']:<6} {row['detail']}")
            if row["hint"]:
                print(f"{'':<39} -> {row['hint']}")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

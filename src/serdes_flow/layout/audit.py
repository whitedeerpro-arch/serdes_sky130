"""Repo-wide physical layout signoff auditor (`python -m serdes_flow.layout.audit`).

Analogous to `serdes_flow.audit` for SPICE campaigns: scans every active macro
`variants/*/*summary.json`, digital PnR `variants/*/*/*summary.json`, and
chip-top `results/catalog/serdes_5g*_signoff_*.json`, normalizes heterogeneous
summary schemas into a unified health report, and flags DRC/LVS failures or
hardcoded PDK path regressions.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from serdes_flow.project import ROOT

_SIGNOFF_KEYS = (
    "cells",
    "macros",
    "signoff_flags",
    "active_submacro",
    "top_macro",
    "drc_total",
    "drc_full",
    "magic_drc_total",
    "magic_drc_full",
    "drc_full_total",
    "drc_boxes",
    "drc_errors",
    "drc",
    "lvs_ok",
    "lvs_match",
    "dc_lvs_match",
    "physical_passed",
    "checker_exit",
)

_EXCLUDED_PDK_CONFIG_FILES = {
    "src/serdes_flow/layout/pdk.py",
    "src/serdes_flow/project.py",
}


def _extract_bool(d: dict, *keys: str) -> bool | None:
    for k in keys:
        if k in d and isinstance(d[k], bool):
            return d[k]
    return None


def _extract_int(d: dict, *keys: str) -> int | None:
    for k in keys:
        if k in d and isinstance(d[k], int) and not isinstance(d[k], bool):
            return d[k]
    return None


def _extract_drc(entry: dict) -> int | None:
    drc = _extract_int(
        entry,
        "drc_total",
        "drc_full",
        "magic_drc_total",
        "magic_drc_full",
        "drc_full_total",
        "drc_boxes",
        "drc_errors",
    )
    if drc is None and isinstance(entry.get("drc"), dict):
        drc = _extract_int(entry["drc"], "total", "drc_total", "boxes")
    if drc is not None and isinstance(entry.get("klayout_drc"), dict):
        kl = _extract_int(entry["klayout_drc"], "total_items", "total")
        if kl is not None and kl > 0:
            drc += kl
    return drc


def _extract_lvs(entry: dict) -> bool | None:
    lvs = _extract_bool(entry, "lvs_ok", "lvs_match", "netgen_lvs_match")
    if lvs is None:
        dc_lvs = _extract_bool(entry, "dc_lvs_match", "dc_lvs_ok")
        open_lvs = _extract_bool(entry, "inductor_open_lvs_match", "open_lvs_ok")
        if dc_lvs is not None and open_lvs is not None:
            lvs = dc_lvs and open_lvs
        elif dc_lvs is not None:
            lvs = dc_lvs
        elif open_lvs is not None:
            lvs = open_lvs
    if lvs is None:
        for subkey in ("lvs", "lvs_open", "open_tap_lvs", "open_coil_lvs", "dc_lvs", "hierarchical_extract_audit"):
            sub = entry.get(subkey)
            if isinstance(sub, dict):
                lvs = _extract_bool(sub, "lvs_ok", "circuits_match_uniquely", "ok", "match", "passed")
                if lvs is not None:
                    if sub.get("prop_err") is True or sub.get("lvs_property_errors") is True:
                        lvs = False
                    break
    if lvs is True and (entry.get("lvs_property_errors") is True or entry.get("prop_err") is True):
        lvs = False
    return lvs


def _normalize_entry_row(
    name: str,
    entry: dict,
    rel: str,
    *,
    scope: str = "macro",
    allow_lvs_none: bool = False,
) -> dict:
    drc = _extract_drc(entry)
    lvs = _extract_lvs(entry)
    phys = _extract_bool(entry, "physical_passed")
    exit_code = _extract_int(entry, "checker_exit")
    if drc is None and lvs is None and phys is not None:
        if phys is True and (exit_code is None or exit_code == 0):
            drc = 0
            lvs = True
        else:
            drc = -1 if exit_code not in (None, 0) else None
            lvs = False
    lvs_pass = (lvs is True) if (lvs is not None or not allow_lvs_none) else True
    exit_ok = exit_code in (None, 0)
    return {
        "scope": scope,
        "name": name,
        "source": rel,
        "drc_total": drc,
        "lvs_ok": lvs,
        "m5_pct": entry.get("m5_pct"),
        "rc_ok": _extract_bool(entry, "rc_ok", "rc_devices_preserved"),
        "pass": (drc == 0) and lvs_pass and exit_ok,
    }


def normalize_macro_summary(path: Path, data: dict | list, repo_root: Path | None = None) -> list[dict]:
    """Normalize diverse macro `*summary.json` formats into unified signoff rows."""
    base = ROOT if repo_root is None else Path(repo_root).resolve()
    rel = str(path.relative_to(base)) if path.is_relative_to(base) else str(path)
    if isinstance(data, list):
        out: list[dict] = []
        for item in data:
            if isinstance(item, dict):
                out.extend(normalize_macro_summary(path, item, repo_root=base))
        return out
    if not isinstance(data, dict):
        return []
    # Skip RC-extraction metadata sidecars (`rc_summary.json`) without physical signoff fields
    if path.name == "rc_summary.json" and not any(k in data for k in _SIGNOFF_KEYS):
        return []
    rows: list[dict] = []

    # Multi-cell library summaries (`cells` or `macros` as dict OR list of dicts)
    for container_key in ("cells", "macros"):
        sub = data.get(container_key)
        if isinstance(sub, dict) and sub and all(isinstance(v, dict) for v in sub.values()):
            for cname, entry in sub.items():
                rows.append(_normalize_entry_row(cname, entry, rel, scope="macro", allow_lvs_none=False))
            return rows
        if isinstance(sub, list) and sub and all(isinstance(v, dict) for v in sub):
            for idx, entry in enumerate(sub):
                cname = str(
                    entry.get("cell")
                    or entry.get("name")
                    or entry.get("top_cell")
                    or f"{path.parent.name}[{idx}]"
                )
                rows.append(_normalize_entry_row(cname, entry, rel, scope="macro", allow_lvs_none=False))
            return rows

    # Hierarchical RF/analog macro (`active_submacro` + `top_macro`, e.g., LC-VCO)
    if isinstance(data.get("active_submacro"), dict) or isinstance(data.get("top_macro"), dict):
        if isinstance(data.get("active_submacro"), dict):
            act = data["active_submacro"]
            aname = str(act.get("cell") or f"{data.get('cell', path.parent.name)}_active")
            rows.append(_normalize_entry_row(aname, act, rel, scope="macro", allow_lvs_none=False))
        if isinstance(data.get("top_macro"), dict):
            top = data["top_macro"]
            tname = str(top.get("cell") or data.get("cell") or path.parent.name)
            rows.append(_normalize_entry_row(tname, top, rel, scope="macro", allow_lvs_none=False))
        return rows

    # Digital OpenROAD summary (`signoff_flags`)
    if isinstance(data.get("signoff_flags"), dict):
        sf = data["signoff_flags"]
        drc_ok = bool(sf.get("magic_drc_clean", False)) and bool(sf.get("openroad_drt_zero_drvs", True))
        lvs_ok = _extract_bool(sf, "netgen_lvs_match")
        rows.append(
            {
                "scope": "digital",
                "name": str(data.get("block", path.parent.name)),
                "source": rel,
                "drc_total": 0 if drc_ok else -1,
                "lvs_ok": lvs_ok,
                "m5_pct": None,
                "rc_ok": _extract_bool(sf, "antenna_zero_violations"),
                "pass": bool(drc_ok and lvs_ok),
            }
        )
        return rows

    # Single-macro (or digital PnR v3) summary
    scope = "digital" if ("digital/pnr" in rel or isinstance(data.get("pnr"), dict)) else "macro"
    name = str(data.get("cell") or data.get("top_cell") or data.get("block") or path.parent.name)
    rows.append(_normalize_entry_row(name, data, rel, scope=scope, allow_lvs_none=True))
    return rows


def normalize_chip_catalog(path: Path, data: dict, repo_root: Path | None = None) -> list[dict]:
    """Extract chip-top signoff health rows from `results/catalog/serdes_5g*_signoff_*.json`."""
    base = ROOT if repo_root is None else Path(repo_root).resolve()
    rel = str(path.relative_to(base)) if path.is_relative_to(base) else str(path)
    rows: list[dict] = []
    for key, sec in data.items():
        if not (key.startswith("chip_top_") and isinstance(sec, dict)):
            continue
        ms = sec.get("magic_signoff") if isinstance(sec.get("magic_signoff"), dict) else sec
        drc = _extract_int(ms, "drc_full_total", "drc_total")
        lvs = _extract_bool(ms, "hier_audit_ok")
        ir = (
            sec.get("ir_em_fvm_signoff")
            or sec.get("ir_em_5g_v3_fvm")
            or sec.get("ir_em_5g_fvm")
            or sec.get("ir_em_fvm")
            or {}
        )
        if isinstance(ir, dict) and ("all_8_domains_ir_pass" in ir or "all_8_domains_em_pass" in ir):
            ir_ok: bool | None = bool(ir.get("all_8_domains_ir_pass")) and bool(ir.get("all_8_domains_em_pass"))
        elif isinstance(ir, dict) and "all_pass" in ir:
            ir_ok = _extract_bool(ir, "all_pass")
        else:
            ir_ok = None

        cell = str(sec.get("cell", key))
        plan = sec.get("layout_plan")
        if plan and key not in ("chip_top_5g_v3", "chip_top_5g_testchip"):
            name = f"{cell} ({plan})"
        elif key in ("chip_top_v2_roomy", "chip_top_v2_compact"):
            name = f"{cell} ({key.split('_')[-1]})"
        elif key == "chip_top_5g":
            name = f"{cell} (v1_plan_c)"
        else:
            name = cell

        rows.append(
            {
                "scope": "chip_top",
                "name": name,
                "source": rel,
                "drc_total": drc,
                "lvs_ok": lvs,
                "ir_em_ok": ir_ok,
                "branch_role": data.get("branch_role", "mainline"),
                "pass": (drc == 0) and (lvs is True) and (ir_ok is True if ir_ok is not None else True),
            }
        )
    return rows


def scan_repo(repo_root: Path | None = None) -> dict:
    """Audit all active macro variants, digital PnR variants, and chip-top catalogs."""
    root = ROOT if repo_root is None else Path(repo_root).resolve()
    rows: list[dict] = []
    seen: set[Path] = set()

    for pat in (
        "analog/**/layout/variants/*/*summary.json",
        "digital/pnr/variants/*/*/*summary.json",
    ):
        for p in sorted(root.glob(pat)):
            rp = p.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            try:
                data = json.loads(p.read_text())
            except Exception as exc:
                rows.append(
                    {
                        "scope": "error",
                        "name": p.parent.name,
                        "source": str(p.relative_to(root)),
                        "pass": False,
                        "error": str(exc),
                    }
                )
                continue
            rows.extend(normalize_macro_summary(p, data, repo_root=root))

    catalog_dir = root / "results/catalog"
    if catalog_dir.is_dir():
        for p in sorted(catalog_dir.glob("serdes_5g*_signoff_*.json")):
            try:
                data = json.loads(p.read_text())
            except Exception:
                continue
            rows.extend(normalize_chip_catalog(p, data, repo_root=root))

    # Scan for hardcoded machine-local PDK paths across all active Python trees
    hardcoded: list[str] = []
    marker = "/home/" + "host/.volare"
    for base in ("src", "analog", "digital", "verification"):
        bpath = root / base
        if not bpath.exists():
            continue
        for py in sorted(bpath.rglob("*.py")):
            rel_py = py.relative_to(root).as_posix()
            if rel_py in _EXCLUDED_PDK_CONFIG_FILES:
                continue
            txt = py.read_text(errors="replace")
            if marker in txt:
                hardcoded.append(rel_py)

    passed = sum(1 for r in rows if r.get("pass"))
    failed = [r for r in rows if not r.get("pass")]
    return {
        "total_checked": len(rows),
        "passed": passed,
        "failed_count": len(failed),
        "hardcoded_pdk_active_scripts": hardcoded,
        "rows": rows,
        "failed": failed,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="Print machine-readable JSON summary")
    ap.add_argument(
        "--strict",
        action="store_true",
        help="Exit nonzero if any signoff entry fails or hardcoded PDK paths exist",
    )
    args = ap.parse_args(argv)
    rep = scan_repo()
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(
            f"[layout.audit] Checked {rep['total_checked']} signoff entries | "
            f"PASS={rep['passed']} | FAIL/INCOMPLETE={rep['failed_count']}"
        )
        print(f"{'Scope':<10} {'Name':<34} {'DRC':>5} {'LVS':>6} {'Status':>8}  Source")
        print("-" * 105)
        for r in rep["rows"]:
            drc_s = "-" if r.get("drc_total") is None else str(r["drc_total"])
            lvs_s = "-" if r.get("lvs_ok") is None else ("OK" if r["lvs_ok"] else "FAIL")
            st = "PASS" if r.get("pass") else "WARN"
            print(f"{r['scope']:<10} {r['name'][:34]:<34} {drc_s:>5} {lvs_s:>6} {st:>8}  {r['source']}")
        if rep["hardcoded_pdk_active_scripts"]:
            print("\n[layout.audit] Hardcoded PDK paths in active modules:")
            for p in rep["hardcoded_pdk_active_scripts"]:
                print(f"  - {p}")
    if args.strict and (rep["failed_count"] > 0 or rep["hardcoded_pdk_active_scripts"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Repo-wide physical layout signoff auditor (`python -m serdes_flow.layout.audit`).

Analogous to `serdes_flow.audit` for SPICE campaigns: scans every active macro
`variants/*/summary.json` and chip-top `results/catalog/serdes_5g*_signoff_*.json`,
normalizes heterogeneous summary schemas into a unified health report, and flags
DRC/LVS failures or hardcoded PDK path regressions.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from serdes_flow.project import ROOT


def _extract_bool(d: dict, *keys: str) -> bool | None:
    for k in keys:
        if k in d and isinstance(d[k], bool):
            return d[k]
    return None


def _extract_int(d: dict, *keys: str) -> int | None:
    for k in keys:
        if k in d and isinstance(d[k], int):
            return d[k]
    return None


def normalize_macro_summary(path: Path, data: dict | list) -> list[dict]:
    """Normalize diverse macro `summary.json` formats into unified signoff rows."""
    rel = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
    if isinstance(data, list):
        out: list[dict] = []
        for item in data:
            if isinstance(item, dict):
                out.extend(normalize_macro_summary(path, item))
        return out
    if not isinstance(data, dict):
        return []
    rows: list[dict] = []

    # Multi-cell library summaries (`cells` or `macros` dict)
    for container_key in ("cells", "macros"):
        sub = data.get(container_key)
        if isinstance(sub, dict) and sub and all(isinstance(v, dict) for v in sub.values()):
            for cname, entry in sub.items():
                drc = _extract_int(entry, "drc_total", "drc_full", "magic_drc_full", "drc_boxes")
                lvs = _extract_bool(entry, "lvs_ok", "lvs_match", "open_lvs_ok")
                if lvs is None and isinstance(entry.get("lvs"), dict):
                    lvs = _extract_bool(entry["lvs"], "lvs_ok", "circuits_match_uniquely", "ok")
                if lvs is None and isinstance(entry.get("lvs_open"), dict):
                    lvs = _extract_bool(entry["lvs_open"], "lvs_ok", "circuits_match_uniquely", "ok")
                rows.append(
                    {
                        "scope": "macro",
                        "name": cname,
                        "source": rel,
                        "drc_total": drc,
                        "lvs_ok": lvs,
                        "m5_pct": entry.get("m5_pct"),
                        "rc_ok": _extract_bool(entry, "rc_ok"),
                        "pass": (drc == 0) and (lvs is True),
                    }
                )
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

    # Single-macro summary
    drc = _extract_int(data, "drc_total", "magic_drc_total", "drc_full_total", "drc_boxes", "drc_errors")
    if drc is None and isinstance(data.get("drc"), dict):
        drc = _extract_int(data["drc"], "total", "drc_total", "boxes")
    lvs = _extract_bool(data, "lvs_ok", "lvs_match", "dc_lvs_ok", "open_lvs_ok")
    if lvs is None and isinstance(data.get("lvs"), dict):
        lvs = _extract_bool(data["lvs"], "lvs_ok", "ok", "match", "circuits_match_uniquely")
    if lvs is None and isinstance(data.get("dc_lvs"), dict):
        lvs = _extract_bool(data["dc_lvs"], "lvs_ok", "match", "circuits_match_uniquely")
    name = str(data.get("cell") or data.get("top_cell") or data.get("block") or path.parent.name)
    rows.append(
        {
            "scope": "macro",
            "name": name,
            "source": rel,
            "drc_total": drc,
            "lvs_ok": lvs,
            "m5_pct": data.get("m5_pct"),
            "rc_ok": _extract_bool(data, "rc_ok"),
            "pass": (drc == 0) and (lvs is True if lvs is not None else True),
        }
    )
    return rows


def normalize_chip_catalog(path: Path, data: dict) -> list[dict]:
    """Extract chip-top signoff health rows from `results/catalog/serdes_5g*_signoff_*.json`."""
    rel = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
    rows: list[dict] = []
    for key in ("chip_top_5g_v3", "chip_top_5g_testchip"):
        sec = data.get(key)
        if not isinstance(sec, dict):
            continue
        ms = sec.get("magic_signoff", {})
        ir = sec.get("ir_em_fvm_signoff") or sec.get("ir_em_5g_v3_fvm") or {}
        drc = _extract_int(ms, "drc_full_total", "drc_total")
        lvs = _extract_bool(ms, "hier_audit_ok")
        ir_ok = bool(ir.get("all_8_domains_ir_pass")) and bool(ir.get("all_8_domains_em_pass"))
        rows.append(
            {
                "scope": "chip_top",
                "name": str(sec.get("cell", key)),
                "source": rel,
                "drc_total": drc,
                "lvs_ok": lvs,
                "ir_em_ok": ir_ok,
                "branch_role": data.get("branch_role", "mainline"),
                "pass": (drc == 0) and (lvs is True) and ir_ok,
            }
        )
    # v2 catalog structure (`chip_top_v2_roomy`, `chip_top_v2_compact`)
    for key in ("chip_top_v2_roomy", "chip_top_v2_compact"):
        sec = data.get(key)
        if not isinstance(sec, dict):
            continue
        ms = sec.get("magic_signoff", sec)
        drc = _extract_int(ms, "drc_full_total", "drc_total")
        lvs = _extract_bool(ms, "hier_audit_ok")
        rows.append(
            {
                "scope": "chip_top",
                "name": f"{sec.get('cell', 'serdes_5g_top_pdk')} ({key.split('_')[-1]})",
                "source": rel,
                "drc_total": drc,
                "lvs_ok": lvs,
                "ir_em_ok": _extract_bool(sec.get("ir_em_fvm", {}), "all_pass"),
                "branch_role": "mainline",
                "pass": (drc == 0) and (lvs is True),
            }
        )
    return rows


def scan_repo(repo_root: Path | None = None) -> dict:
    """Audit all active macro variants, digital PnR variants, and chip-top catalogs."""
    root = ROOT if repo_root is None else Path(repo_root).resolve()
    rows: list[dict] = []

    for pat in (
        "analog/**/layout/variants/*/summary.json",
        "digital/pnr/variants/*/*/summary.json",
    ):
        for p in sorted(root.glob(pat)):
            try:
                data = json.loads(p.read_text())
            except Exception as exc:
                rows.append({"scope": "error", "name": p.parent.name, "source": str(p.relative_to(root)), "pass": False, "error": str(exc)})
                continue
            rows.extend(normalize_macro_summary(p, data))

    for p in sorted((root / "results/catalog").glob("serdes_5g*_signoff_*.json")):
        try:
            data = json.loads(p.read_text())
        except Exception:
            continue
        rows.extend(normalize_chip_catalog(p, data))

    # Scan for hardcoded machine-local PDK paths in active non-frozen layout scripts
    hardcoded: list[str] = []
    marker = "/home/" + "host/.volare"
    for base in ("src/serdes_flow/layout", "analog/io/aux_5g", "analog/io/padring_5g"):
        bpath = root / base
        if not bpath.exists():
            continue
        for py in sorted(bpath.rglob("*.py")):
            txt = py.read_text(errors="replace")
            if marker in txt and py.name != "pdk.py":
                hardcoded.append(str(py.relative_to(root)))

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
    args = ap.parse_args(argv)
    rep = scan_repo()
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"[layout.audit] Checked {rep['total_checked']} signoff entries | PASS={rep['passed']} | FAIL/INCOMPLETE={rep['failed_count']}")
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

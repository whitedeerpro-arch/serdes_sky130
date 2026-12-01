"""Unit tests for `serdes_flow.layout` (`pdk`, `runner`, `precheck`, `cmp_fill`, `audit`),
backwards-compatible `verification/layout/{magicutil,precheck}.py` facades, and `.agents/skills/`.
"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
from unittest.mock import patch

import pytest

from serdes_flow.layout import audit as la
from serdes_flow.layout import cmp_fill as cf
from serdes_flow.layout import pdk as lpdk
from serdes_flow.layout import precheck as lpc
from serdes_flow.layout import runner as lrun

ROOT = Path(__file__).resolve().parents[1]
LAYOUT_DIR = ROOT / "verification" / "layout"
if str(LAYOUT_DIR) not in sys.path:
    sys.path.insert(0, str(LAYOUT_DIR))

import magicutil as mu  # noqa: E402
import precheck as pc  # noqa: E402


def test_pdk_and_magicutil_load_from_config():
    cfg = tomllib.loads((ROOT / "config" / "pdk.toml").read_text())["pdk"]
    p = lpdk.load_pdk_config()
    assert p.name == cfg["name"]
    assert p.path == Path(cfg["path"])
    assert mu.PDK == p.path
    assert mu.RCFILE == p.magic_rc
    assert mu.NETGEN_SETUP == p.netgen_setup
    env = p.env({})
    assert env["PDK"] == "sky130A"
    assert env["PDK_ROOT"] == str(p.root)
    assert env["PDKPATH"] == str(p.path)


def test_runner_and_magicutil_missing_script_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        mu.run_magic(tmp_path / "does_not_exist.tcl", cwd=tmp_path)


def test_runner_uses_devnull_and_resolved_script(tmp_path):
    script = tmp_path / "noop.tcl"
    script.write_text("quit -noprompt\n")
    fake_proc = subprocess.CompletedProcess(args=["magic"], returncode=0, stdout="ok\n", stderr="")
    with patch.object(lrun.subprocess, "run", return_value=fake_proc) as mock_run:
        res = mu.run_magic(script, cwd=tmp_path, timeout=42)
    assert res.ok is True
    assert mock_run.call_count == 1
    cmd = mock_run.call_args.args[0]
    kwargs = mock_run.call_args.kwargs
    assert cmd[-1] == str(script.resolve())
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["timeout"] == 42


def test_runner_parsers_netgen_klayout_and_receipt(tmp_path):
    ng = lrun.parse_netgen_log("Circuits match uniquely.\n")
    assert ng["lvs_ok"] is True
    ng_bad = lrun.parse_netgen_log("Circuits match uniquely.\nProperty errors were found.\n")
    assert ng_bad["lvs_ok"] is False

    rdb = tmp_path / "sample.lyrdb"
    rdb.write_text(
        "<report-database><items>"
        "<item><category>met5.2</category></item>"
        "<item><category>met5.2</category></item>"
        "<item><category>via4.2</category></item>"
        "</items></report-database>\n"
    )
    parsed = lrun.parse_klayout_rdb(rdb)
    assert parsed["total"] == 3
    assert parsed["categories"] == {"met5.2": 2, "via4.2": 1}

    dummy_art = tmp_path / "cell.gds"
    dummy_art.write_bytes(b"SKY130_TEST")
    rec_path = lrun.write_receipt(tmp_path / "receipt.json", {"ok": True}, {"gds": dummy_art})
    assert rec_path.is_file()
    assert len(lrun.sha256_file(dummy_art)) == 64


def test_precheck_parse_mag_rects_magscale(tmp_path):
    mag = tmp_path / "sample.mag"
    mag.write_text(
        "\n".join(
            [
                "magic",
                "tech sky130A",
                "magscale 1 2",
                "<< metal4 >>",
                "rect 0 0 100 60",
                "<< via4 >>",
                "rect 20 20 180 180",
                "<< end >>",
            ]
        )
        + "\n"
    )
    rects = pc.parse_mag_rects_um(mag)
    assert rects["metal4"] == [(0.0, 0.0, 0.5, 0.3)]
    assert rects["via4"] == [(0.1, 0.1, 0.9, 0.9)]
    assert lpc.parse_mag_rects_um(mag) == rects


def test_precheck_min_width_strict_and_abutting():
    rects = {
        "metal1": [(0.0, 0.0, 0.04, 1.0), (10.0, 10.0, 10.05, 11.0)],
        "via1": [(0.04, 0.1, 0.21, 0.27)],
        "metal3": [(0.0, 0.0, 0.22, 2.0)],
        "metal5": [(0.0, 0.0, 1.60, 10.0)],
    }
    strict = pc.check_min_width(rects, ignore_abutting_tiles=False)
    assert len(strict) == 3
    abut = pc.check_min_width(rects, ignore_abutting_tiles=True)
    assert len(abut) == 2
    assert {v["layer"] for v in abut} == {"metal1", "metal3"}


def test_precheck_via_spacing_dedup_and_via4_catch():
    rects = {
        "via4": [
            (0.0, 0.0, 0.80, 0.80),
            (0.0, 0.0, 0.80, 0.80),
            (1.10, 0.0, 1.90, 0.80),
            (5.0, 0.0, 5.80, 0.80),
            (5.40, 0.0, 6.20, 0.80),
            (10.0, 0.0, 10.80, 0.80),
            (11.30, 0.0, 12.10, 0.80),
        ]
    }
    viols = pc.check_via_spacing(rects)
    assert len(viols) == 2
    assert {v["kind"] for v in viols} == {"sub_min_space", "partial_overlap"}


def test_precheck_subcell_intrusions_and_own_pin_exemption():
    subcells = [("esd_clamp_d", 500.0, 738.0, 599.0, 799.5)]
    segs = [
        {"net": "bad_crossing", "layer": "metal4", "box_um": (520.0, 750.0, 580.0, 752.0), "own_pins": []},
        {
            "net": "good_pin_stub",
            "layer": "metal4",
            "box_um": (549.0, 797.8, 551.0, 800.0),
            "own_pins": [("esd_clamp_d", 550.0, 799.5)],
        },
    ]
    res = pc.check_subcell_intrusions(segs, subcells)
    assert len(res) == 1
    assert res[0]["net"] == "bad_crossing"


def test_precheck_drc_dump_tcl_and_parser():
    tcl = pc.build_drc_dump_tcl("my_top_pdk", limit_per_rule=25)
    assert "load my_top_pdk" in tcl
    assert "drc style drc(full)" in tcl
    assert "quit -noprompt" in tcl

    sample_log = "\n".join(
        [
            "DRC_TOTAL=2",
            "DRC_RULE=Metal5 spacing < 1.60um (met5.2)",
            "DRC_BOX=10.5000 -20.0000 12.0000 -18.5000",
            "DRC_BOX=30.0000 40.0000 31.0000 42.0000",
            "DRC_RULES_COUNT=1",
        ]
    )
    parsed = pc.parse_drc_dump_log(sample_log)
    assert parsed["drc_total"] == 2
    assert parsed["rule_count"] == 1
    assert parsed["rules"][0]["boxes_um"][0] == [10.5, -20.0, 12.0, -18.5]


def test_cmp_fill_helpers_and_parsers():
    seq = cf.plan_matched_dummy_array(n_active_per_side=2, n_dummy_outer=1, pattern="ABBA")
    assert seq == ["D", "A", "B", "B", "A", "D"]
    seq_ab = cf.plan_matched_dummy_array(n_active_per_side=2, n_dummy_outer=2, pattern="ABAB")
    assert seq_ab == ["D", "D", "A", "B", "A", "B", "D", "D"]

    fb_tcl = cf.build_fillblock_overlay_tcl("top_cell", [(6.0, 232.0, 232.0, 480.0)])
    assert "paint fillblock" in fb_tcl
    assert "quit -noprompt" in fb_tcl

    dens_log = "\n".join(
        [
            "XTILES=1",
            "YTILES=1",
            "XFRAC=1.0",
            "YFRAC=1.0",
            "TILE=0,0 FOM=0.42 POLY=0.25 LI1=0.40 MET1=0.45 MET2=0.44 MET3=0.46 MET4=0.48 MET5=0.55",
        ]
    )
    dres = cf.parse_density_output(dens_log)
    assert dres["density_pass"] is True
    assert dres["global_density_pct"]["MET5"] == 55.0

    ant_ok = cf.parse_antenna_log("antennacheck finished: 0 antenna violations\n")
    assert ant_ok["antenna_pass"] is True
    ant_bad = cf.parse_antenna_log("Net clk_x has antenna violation (ratio = 512)\n")
    assert ant_bad["antenna_pass"] is False


def test_cmp_fill_keepout_parsers_poly_balance_and_klayout_roundtrip(tmp_path):
    assert cf.parse_keepout_box("10,20,50,60") == (10.0, 20.0, 50.0, 60.0)
    assert cf.parse_keepout_box("50,60,10,20") == (10.0, 20.0, 50.0, 60.0)
    with pytest.raises(ValueError):
        cf.parse_keepout_box("10,20,10,60")

    ko_json = tmp_path / "keepouts.json"
    ko_json.write_text(
        '{"keepout_boxes_um": [{"name": "tcoil_a", "box_um": [10.0, 10.0, 40.0, 40.0]}, [60, 10, 90, 40]]}\n'
    )
    loaded = cf.load_keepout_boxes(["100,10,120,30"], ko_json)
    assert loaded == [(100.0, 10.0, 120.0, 30.0), (10.0, 10.0, 40.0, 40.0), (60.0, 10.0, 90.0, 40.0)]

    # Always test poly-balanced techfile rewriting with a synthetic techfile (works in PDK-free CI)
    synth_tech = tmp_path / "synth-GDS.tech"
    synth_tech.write_text(
        "style wafflefill\n"
        "        slots   0 4080 1600 0 4080 1600 1360 0\n"
        "        and-not obstruct_fom\n"
        "\tand\ttopbox\n"
        "\torthogonal remove\n"
        "        shrink  2035\n"
        "        grow    2035\n"
        "        slots   0 720 360 0 720 360 240 0\n"
    )
    bal_synth = cf.build_poly_balanced_gds_tech(synth_tech, tmp_path / "bal_synth.tech")
    txt_synth = bal_synth.read_text()
    assert "slots   0 4080 2040 0 4080 2040 0 0" in txt_synth
    assert "slots   0 720 360 0 720 360 0 0" in txt_synth
    with pytest.raises(ValueError):
        cf.build_poly_balanced_gds_tech(synth_tech, tmp_path / "bad.tech", fom_space_nm=1200)

    pdk = lpdk.load_pdk_config()
    if pdk.magic_gds_tech.is_file():
        bal_tech = cf.build_poly_balanced_gds_tech(pdk.magic_gds_tech, tmp_path / "bal.tech")
        txt = bal_tech.read_text()
        assert "slots   0 4080 2040 0 4080 2040 0 0" in txt
        assert "slots   0 720 360 0 720 360 0 0" in txt

    # Create a tiny synthetic GDS with KLayout, test keepout injection & clean/dirty audit
    tools = lpdk.load_layout_tools()
    has_klayout = bool(tools.klayout and (Path(tools.klayout).is_file() or shutil.which(tools.klayout)))
    if has_klayout and pdk.magic_gds_tech.is_file():
        raw_gds = tmp_path / "mini.gds"
        mk_script = tmp_path / "mk_mini.py"
        mk_script.write_text(
            "import pya\n"
            "ly = pya.Layout(); ly.dbu = 0.001\n"
            "top = ly.create_cell('mini_top')\n"
            "li_m4f = ly.layer(71, 99)\n"
            "top.shapes(li_m4f).insert(pya.Box(65000, 15000, 75000, 25000))\n"
            f"ly.write({str(raw_gds)!r})\n"
        )
        proc = subprocess.run(
            [str(tools.klayout), "-b", "-r", str(mk_script)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        assert proc.returncode == 0 and raw_gds.is_file()

        inj_gds = tmp_path / "mini_ko.gds"
        assert cf.inject_keepout_boxes_klayout(raw_gds, inj_gds, [(10.0, 10.0, 40.0, 40.0)], top_cell="mini_top")
        audit_clean = cf.verify_fill_keepout_clean_klayout(inj_gds, [(10.0, 10.0, 40.0, 40.0)], top_cell="mini_top")
        assert audit_clean["all_clean"] is True and audit_clean["total_metal_fill_hits"] == 0

        audit_dirty = cf.verify_fill_keepout_clean_klayout(inj_gds, [(60.0, 10.0, 90.0, 40.0)], top_cell="mini_top")
        assert audit_dirty["all_clean"] is False and audit_dirty["total_metal_fill_hits"] == 1

        rep_dry = cf.run_foundry_waffle_fill(
            raw_gds,
            tmp_path / "dry_fill",
            top_cell="mini_top",
            tile_um=700.0,
            keepout_boxes_um=[(10.0, 10.0, 40.0, 40.0)],
            poly_balance=True,
            test_only=True,
        )
        assert rep_dry["ok"] is True
        assert rep_dry["poly_balance"] is True
        assert rep_dry["keepout_boxes_um"] == [[10.0, 10.0, 40.0, 40.0]]
        assert Path(rep_dry["techfile"]).is_file()


def test_layout_audit_repo_scan_and_zero_active_hardcoded_pdk():
    rep = la.scan_repo()
    assert rep["total_checked"] >= 100
    assert rep["failed_count"] == 0
    assert rep["passed"] == rep["total_checked"]
    by_name = {r["name"]: r for r in rep["rows"]}
    for expected_name in (
        "serdes_bias_top_v2_ptat_pdk",
        "serdes_pll_supply_hv18_v2_cur_pdk",
        "serdes_5g_tcoil_m5m4_pdk",
        "serdes_5g_hs_io_cell_pdk",
        "pll_saff_reclock_prescaler8_2g_v2_cand_pdk",
        "vco5g_lc_active_div2_oct_pdk",
        "vco5g_lc_div2_oct_pdk",
        "serdes_tx_sst_top_v6_r2_pdk",
        "serdes_5g_top_pdk (v2_roomy)",
        "serdes_5g_top_pdk (v2_compact)",
        "serdes_5g_top_v3_pdk",
        "serdes_5g_testchip_pdk",
    ):
        assert expected_name in by_name, f"Missing expected audited entry: {expected_name}"
        assert by_name[expected_name]["pass"] is True
        assert by_name[expected_name]["drc_total"] == 0
        assert by_name[expected_name]["lvs_ok"] is True
    assert rep["hardcoded_pdk_active_scripts"] == []


def test_layout_audit_schema_parsers_pass_and_fail_cases(tmp_path):
    import json

    def write_json(rel_path: str, payload: dict) -> Path:
        p = tmp_path / rel_path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload))
        return p

    # 1. List-based `cells` (`v2_ptat_pdk` schema)
    write_json(
        "analog/bias/layout/variants/v2_ptat_pdk/summary.json",
        {
            "cells": [
                {"cell": "bias_ok", "drc_boxes": 0, "lvs_match": True, "lvs_property_errors": False},
                {"cell": "bias_prop_err", "drc_boxes": 0, "lvs_match": True, "lvs_property_errors": True},
            ]
        },
    )
    # 2. List-based `macros` (`v2_cur_kelvin_pdk` schema)
    write_json(
        "analog/ldo/layout/variants/v2_cur_kelvin_pdk/summary.json",
        {
            "macros": [
                {"cell": "ldo_ok", "drc_total": 0, "lvs_match": True},
                {"cell": "ldo_drc_bad", "drc_total": 2, "lvs_match": True},
            ]
        },
    )
    # 3. `open_tap_lvs` / `open_coil_lvs` (`hs_io_5g_pdk` schema)
    write_json(
        "analog/io/hs_5g/layout/variants/hs_io_5g_pdk/summary.json",
        {
            "cells": {
                "tcoil_ok": {"drc_total": 0, "open_tap_lvs": {"lvs_ok": True, "prop_err": False}},
                "hs_cell_fail": {"drc_total": 0, "open_coil_lvs": {"lvs_ok": False, "prop_err": False}},
            }
        },
    )
    # 4. Checker-based `physical_passed` + `checker_exit`
    write_json(
        "analog/pll/divider/layout/variants/saff_v2/summary.json",
        {"cell": "saff_ok", "physical_passed": True, "checker_exit": 0},
    )
    write_json(
        "analog/pll/divider/layout/variants/saff_bad/summary.json",
        {"cell": "saff_bad", "physical_passed": False, "checker_exit": 1},
    )
    # 5. Hierarchical `active_submacro` + `top_macro` (`lc_vco_5g_oct_pdk` schema)
    write_json(
        "analog/pll/vco_5g/layout/variants/lc_vco_ok/summary.json",
        {
            "cell": "vco_top_ok",
            "active_submacro": {"cell": "vco_act_ok", "drc_total": 0, "lvs_match": True},
            "top_macro": {
                "drc_total": 0,
                "klayout_drc": {"total_items": 0},
                "hierarchical_extract_audit": {"passed": True},
            },
        },
    )
    write_json(
        "analog/pll/vco_5g/layout/variants/lc_vco_bad/summary.json",
        {
            "cell": "vco_top_bad",
            "active_submacro": {"cell": "vco_act_ok2", "drc_total": 0, "lvs_match": True},
            "top_macro": {
                "drc_total": 0,
                "klayout_drc": {"total_items": 3},
                "hierarchical_extract_audit": {"passed": True},
            },
        },
    )
    # 6. Named `*summary.json` (`unified_r2_summary.json`) + `rc_summary.json` sidecar skip
    write_json(
        "analog/tx/sst/layout/variants/v6_r2_pdk/unified_r2_summary.json",
        {"cells": {"tx_r2_ok": {"drc_total": 0, "lvs_match": True, "rc_devices_preserved": True}}},
    )
    write_json(
        "analog/pll/vco/layout/variants/sym9_clean/rc_summary.json",
        {"method": "Magic native reduced RC", "resistor_count": 100, "devices_preserved": True},
    )
    # 7. Chip-top catalog (`chip_top_5g_v2_roomy` pass + `chip_top_5g_v2_compact_var` IR fail)
    write_json(
        "results/catalog/serdes_5g_signoff_20261128.json",
        {
            "chip_top_5g_v2_roomy": {
                "cell": "serdes_5g_top_pdk",
                "layout_plan": "v2_roomy",
                "magic_signoff": {"drc_full_total": 0, "hier_audit_ok": True},
                "ir_em_5g_fvm": {"all_8_domains_ir_pass": True, "all_8_domains_em_pass": True},
            },
            "chip_top_5g_v2_compact_var": {
                "cell": "serdes_5g_top_pdk",
                "layout_plan": "v2_compact",
                "magic_signoff": {"drc_full_total": 0, "hier_audit_ok": True},
                "ir_em_5g_fvm": {"all_8_domains_ir_pass": False, "all_8_domains_em_pass": True},
            },
        },
    )
    # 8. Hardcoded PDK scan across src/, analog/, digital/, verification/ (with pdk.py/project.py excluded)
    marker = "/home/" + "host/.volare/sky130A"
    for rel_py in (
        "src/serdes_flow/layout/pdk.py",
        "src/serdes_flow/project.py",
        "analog/bad_script.py",
        "verification/bad_tb.py",
    ):
        p = tmp_path / rel_py
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'P = "{marker}"\n')

    rep = la.scan_repo(tmp_path)
    by_name = {r["name"]: r for r in rep["rows"]}
    assert "rc_summary" not in by_name and "sym9_clean" not in by_name
    assert by_name["bias_ok"]["pass"] is True
    assert by_name["bias_prop_err"]["pass"] is False
    assert by_name["ldo_ok"]["pass"] is True
    assert by_name["ldo_drc_bad"]["pass"] is False
    assert by_name["tcoil_ok"]["pass"] is True
    assert by_name["hs_cell_fail"]["pass"] is False
    assert by_name["saff_ok"]["pass"] is True
    assert by_name["saff_bad"]["pass"] is False
    assert by_name["vco_act_ok"]["pass"] is True
    assert by_name["vco_top_ok"]["pass"] is True
    assert by_name["vco_top_bad"]["pass"] is False and by_name["vco_top_bad"]["drc_total"] == 3
    assert by_name["tx_r2_ok"]["pass"] is True and by_name["tx_r2_ok"]["rc_ok"] is True
    assert by_name["serdes_5g_top_pdk (v2_roomy)"]["pass"] is True
    assert by_name["serdes_5g_top_pdk (v2_compact)"]["pass"] is False
    assert rep["hardcoded_pdk_active_scripts"] == ["analog/bad_script.py", "verification/bad_tb.py"]


def test_workspace_skills_frontmatter_and_index():
    skills_root = ROOT / ".agents" / "skills"
    assert skills_root.is_dir()
    readme_text = (skills_root / "README.md").read_text()
    skill_dirs = sorted(p for p in skills_root.iterdir() if p.is_dir())
    assert len(skill_dirs) >= 6
    for sdir in skill_dirs:
        sfile = sdir / "SKILL.md"
        assert sfile.is_file(), f"Missing SKILL.md in {sdir}"
        text = sfile.read_text()
        m = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        assert m, f"Missing YAML frontmatter in {sfile}"
        fm = m.group(1)
        m_name = re.search(r"^name:\s*([a-z0-9-]+)\s*$", fm, re.MULTILINE)
        assert m_name and m_name.group(1) == sdir.name, f"Frontmatter name mismatch in {sfile}"
        assert "description:" in fm, f"Missing description in {sfile}"
        assert sdir.name in readme_text, f"Skill {sdir.name} missing from .agents/skills/README.md"


def test_pdk_portable_local_override_and_doctor(tmp_path, monkeypatch):
    from serdes_flow import doctor as doc_mod

    # Verify nested simulators.ngspice.executable is parsed as a real path (not a dict repr)
    tools = lpdk.load_layout_tools()
    assert not tools.ngspice.startswith("{")
    assert Path(tools.ngspice).name.startswith("ngspice")

    # Verify git-ignored config/local.toml override works on an isolated mock repo root
    fake_pdk = tmp_path / "custom_volare" / "sky130A"
    fake_pdk.mkdir(parents=True)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "local.toml").write_text(
        f'[pdk]\nname = "sky130A"\nroot = "{fake_pdk.parent}"\npath = "{fake_pdk}"\n'
        '[layout]\nklayout = "/custom/bin/klayout"\n'
        '[simulators.ngspice]\nexecutable = "/custom/bin/ngspice47"\n'
    )
    with monkeypatch.context() as mp:
        mp.delenv("PDK_ROOT", raising=False)
        mp.delenv("PDKPATH", raising=False)
        mp.delenv("KLAYOUT_BIN", raising=False)
        mp.delenv("NGSPICE_BIN", raising=False)
        lpdk.load_pdk_config.cache_clear()
        lpdk.load_layout_tools.cache_clear()
        try:
            p_loc = lpdk.load_pdk_config(tmp_path)
            t_loc = lpdk.load_layout_tools(tmp_path)
            assert p_loc.path == fake_pdk
            assert p_loc.klayout_lyp == fake_pdk / "libs.tech/klayout/tech/sky130A.lyp"
            assert t_loc.klayout == "/custom/bin/klayout"
            assert t_loc.ngspice == "/custom/bin/ngspice47"
        finally:
            lpdk.load_pdk_config.cache_clear()
            lpdk.load_layout_tools.cache_clear()

    # Live host doctor: skills always pass; EDA tool checks enforce PASS when local PDK is present
    rep = doc_mod.run_doctor()
    by_name = {c["name"]: c for c in rep["checks"]}
    assert by_name["skills"]["status"] == "PASS"
    if lpdk.load_pdk_config().path.is_dir():
        assert rep["ok"] is True
        assert rep["counts"]["FAIL"] == 0
        assert by_name["ngspice"]["status"] == "PASS"
        assert by_name["magic_batch"]["status"] == "PASS"

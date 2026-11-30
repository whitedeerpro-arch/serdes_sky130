"""Unit tests for layout batch hygiene (`magicutil.py`), `precheck.py`, and `.agents/skills/`."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tomllib
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAYOUT_DIR = ROOT / "verification" / "layout"
if str(LAYOUT_DIR) not in sys.path:
    sys.path.insert(0, str(LAYOUT_DIR))

import magicutil as mu  # noqa: E402
import precheck as pc  # noqa: E402


def test_magicutil_loads_pdk_from_config():
    cfg = tomllib.loads((ROOT / "config" / "pdk.toml").read_text())["pdk"]
    assert mu.PDK == Path(cfg["path"])
    assert mu.RCFILE == mu.PDK / cfg["magic_rc"]
    assert mu.NETGEN_SETUP == mu.PDK / cfg["netgen_setup"]


def test_magicutil_run_magic_missing_script_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        mu.run_magic(tmp_path / "does_not_exist.tcl", cwd=tmp_path)


def test_magicutil_run_magic_uses_devnull_and_resolved_script(tmp_path):
    script = tmp_path / "noop.tcl"
    script.write_text("quit -noprompt\n")
    fake_proc = subprocess.CompletedProcess(args=["magic"], returncode=0, stdout="ok\n", stderr="")
    with patch.object(mu.subprocess, "run", return_value=fake_proc) as mock_run:
        res = mu.run_magic(script, cwd=tmp_path, timeout=42)
    assert res.ok is True
    assert mock_run.call_count == 1
    cmd = mock_run.call_args.args[0]
    kwargs = mock_run.call_args.kwargs
    assert cmd[-1] == str(script.resolve())
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["timeout"] == 42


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


def test_precheck_min_width_strict_and_abutting():
    rects = {
        "metal1": [(0.0, 0.0, 0.04, 1.0), (10.0, 10.0, 10.05, 11.0)],
        "via1": [(0.04, 0.1, 0.21, 0.27)],
        "metal3": [(0.0, 0.0, 0.22, 2.0)],
        "metal5": [(0.0, 0.0, 1.60, 10.0)],
    }
    strict = pc.check_min_width(rects, ignore_abutting_tiles=False)
    assert len(strict) == 3  # both metal1 boxes + narrow metal3
    abut = pc.check_min_width(rects, ignore_abutting_tiles=True)
    # metal1 @ (0,0) abuts via1 and is skipped; isolated metal1 @ (10,10) & metal3 still fail!
    assert len(abut) == 2
    assert {v["layer"] for v in abut} == {"metal1", "metal3"}


def test_precheck_via_spacing_dedup_and_via4_catch():
    rects = {
        "via4": [
            (0.0, 0.0, 0.80, 0.80),
            (0.0, 0.0, 0.80, 0.80),  # exact duplicate -> deduped cleanly
            (1.10, 0.0, 1.90, 0.80),  # 0.30 um < 0.42 um -> sub_min_space
            (5.0, 0.0, 5.80, 0.80),
            (5.40, 0.0, 6.20, 0.80),  # partial overlap -> partial_overlap
            (10.0, 0.0, 10.80, 0.80),
            (11.30, 0.0, 12.10, 0.80),  # 0.50 um >= 0.42 um -> PASS
        ]
    }
    viols = pc.check_via_spacing(rects)
    assert len(viols) == 2
    kinds = {v["kind"] for v in viols}
    assert kinds == {"sub_min_space", "partial_overlap"}


def test_precheck_subcell_intrusions_and_own_pin_exemption():
    subcells = [("esd_clamp_d", 500.0, 738.0, 599.0, 799.5)]
    segs = [
        {
            "net": "bad_crossing",
            "layer": "metal4",
            "box_um": (520.0, 750.0, 580.0, 752.0),
            "own_pins": [],
        },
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
    assert res[0]["subcell"] == "esd_clamp_d"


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
    assert len(parsed["rules"][0]["boxes_um"]) == 2
    assert parsed["rules"][0]["boxes_um"][0] == [10.5, -20.0, 12.0, -18.5]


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

import hashlib
import importlib.util
import json

from serdes_flow.project import ROOT


def load_script(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_verify_retired_checks_both_receipt_formats_and_detects_corruption(tmp_path, monkeypatch):
    hygiene = load_script("repository_hygiene", "verification/maintenance/repository_hygiene.py")
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)

    catalog = tmp_path / "results/catalog"
    catalog.mkdir(parents=True)
    archive = tmp_path / "results/archive.mag"
    archive.write_bytes(b"original")
    rows = [
        dict(former_path="analog/one.mag", archive="results/archive.mag"),
        dict(former_path="analog/two.mag", archive_path=str(archive)),
    ]
    for row in rows:
        row.update(bytes=8, sha256=hashlib.sha256(b"original").hexdigest())
    (catalog / "retired_test.json").write_text(json.dumps(dict(files=rows)))
    assert hygiene.verify_retired() == (2, [])

    archive.write_bytes(b"modified")
    count, issues = hygiene.verify_retired()
    assert count == 0
    assert len(issues) == 2
    assert all("SHA-256 mismatch" in issue for issue in issues)

    archive.unlink()
    count, issues = hygiene.verify_retired()
    assert count == 0
    assert len(issues) == 2
    assert all("missing archive" in issue for issue in issues)


def test_runtime_files_detects_root_ext_and_layout_scratch_tcl_only(tmp_path, monkeypatch):
    hygiene = load_script("repository_hygiene", "verification/maintenance/repository_hygiene.py")
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)

    # Scratch / runtime files that MUST be detected
    root_ext = tmp_path / "sst_flat.ext"
    root_vcd = tmp_path / "sim.vcd"
    root_et = tmp_path / "et"
    root_ht = tmp_path / "ht"
    scratch_tcl = tmp_path / "analog/pll/sspd/layout/variants/sspd_5g_pdk/_drc.tcl"
    layout_log = tmp_path / "analog/tx/sst/layout/run.log"
    layout_ext = tmp_path / "analog/tx/sst/layout/cell.ext"
    for p in (root_ext, root_vcd, root_et, root_ht, scratch_tcl, layout_log, layout_ext):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("scratch\n")

    # Legitimate tracked files & fixtures that MUST NOT be flagged
    fixture_ext = tmp_path / "tests/fixtures/layout/switch_mim.ext"
    builder_py = tmp_path / "analog/pll/sspd/layout/build_sspd_5g_pdk.py"
    cpex_spice = tmp_path / "analog/pll/sspd/layout/variants/sspd_5g_pdk/sspd_5g_pdk_cpex.spice"
    normal_tcl = tmp_path / "analog/pll/sspd/layout/variants/sspd_5g_pdk/setup.tcl"
    non_layout_tcl = tmp_path / "analog/pll/sspd/tb/_helper.tcl"
    for p in (fixture_ext, builder_py, cpex_spice, normal_tcl, non_layout_tcl):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("keep\n")

    found = {p.relative_to(tmp_path).as_posix() for p in hygiene.runtime_files()}
    assert found == {
        "et",
        "ht",
        "sim.vcd",
        "sst_flat.ext",
        "analog/pll/sspd/layout/variants/sspd_5g_pdk/_drc.tcl",
        "analog/tx/sst/layout/cell.ext",
        "analog/tx/sst/layout/run.log",
    }

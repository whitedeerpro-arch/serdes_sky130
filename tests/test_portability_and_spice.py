"""Portability tests for `serdes_flow.project`, complex binary raw decoding in
`serdes_flow.spice`, and repo-wide regression guard against hardcoded host paths.
"""
from __future__ import annotations

import gzip
import re
from pathlib import Path

import numpy as np
import pytest

from serdes_flow import project, spice

REPO = project.ROOT


def _write_synthetic_raw(
    path: Path,
    *,
    names: list[str],
    data: np.ndarray,
    flags: str,
    no_points_header: int | None = None,
    trailing: bytes = b"",
    compress: bool = False,
) -> Path:
    npts, nvar = data.shape
    assert len(names) == nvar
    pts_hdr = npts if no_points_header is None else no_points_header
    lines = [
        "Title: synthetic test",
        "Date: Tue Dec 01 00:00:00 2026",
        f"Plotname: {'AC Analysis' if 'complex' in flags else 'Transient Analysis'}",
        f"Flags: {flags}",
        f"No. Variables: {nvar}",
        f"No. Points: {pts_hdr}",
        "Variables:",
    ]
    for i, nm in enumerate(names):
        vtype = "frequency" if (i == 0 and "complex" in flags) else ("time" if i == 0 else "voltage")
        lines.append(f"\t{i}\t{nm}\t{vtype}")
    lines.append("Binary:")
    header_bytes = ("\n".join(lines) + "\n").encode("latin-1")
    dtype = np.dtype("<c16") if "complex" in flags else np.dtype("<f8")
    payload = np.ascontiguousarray(data, dtype=dtype).tobytes() + trailing
    blob = header_bytes + payload
    if compress:
        with gzip.open(path, "wb") as f:
            f.write(blob)
    else:
        path.write_bytes(blob)
    return path


def test_project_env_overrides_ngspice_pdk_root_and_pdkpath(tmp_path, monkeypatch):
    fake_root = tmp_path / "env_volare"
    fake_pdk = fake_root / "sky130A"
    fake_pdk.mkdir(parents=True)
    custom_pdkpath = tmp_path / "direct_pdkpath"
    custom_pdkpath.mkdir()
    custom_ngspice = str(tmp_path / "bin" / "custom-ngspice")

    monkeypatch.setenv("NGSPICE_BIN", custom_ngspice)
    monkeypatch.setenv("PDK_ROOT", str(fake_root))
    monkeypatch.setenv("PDK", "sky130A")
    monkeypatch.delenv("PDKPATH", raising=False)
    project.clear_cache()
    try:
        assert project.ngspice() == custom_ngspice
        assert project.pdk_dir() == fake_pdk
        assert project.model_library() == fake_pdk / "libs.tech/ngspice/sky130.lib.spice"
        assert project.stdcell_spice() == fake_pdk / "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
        assert project.stdcell_lib_dir() == fake_pdk / "libs.ref/sky130_fd_sc_hd/lib"
        assert project.stdcell_lef() == fake_pdk / "libs.ref/sky130_fd_sc_hd/lef/sky130_fd_sc_hd.lef"
        assert project.stdcell_tlef() == fake_pdk / "libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef"
        assert project.pr_mag_dir() == fake_pdk / "libs.ref/sky130_fd_pr/mag"
        assert project.pr_spice_dir() == fake_pdk / "libs.ref/sky130_fd_pr/spice"

        # PDKPATH takes precedence over PDK_ROOT when both are set
        monkeypatch.setenv("PDKPATH", str(custom_pdkpath))
        project.clear_cache()
        assert project.pdk_dir() == custom_pdkpath
        assert project.model_library() == custom_pdkpath / "libs.tech/ngspice/sky130.lib.spice"
        assert project.stdcell_spice() == custom_pdkpath / "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
    finally:
        project.clear_cache()


def test_project_local_toml_overrides_tracked_defaults(tmp_path, monkeypatch):
    # Isolated mock repo with both tracked defaults and git-ignored config/local.toml
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "pdk.toml").write_text(
        '[pdk]\n'
        'name = "sky130A"\n'
        'root = "/tracked/default/volare"\n'
        'path = "/tracked/default/volare/sky130A"\n'
        'installation_id = "tracked_id"\n'
        'model_library = "libs.tech/ngspice/sky130.lib.spice"\n'
    )
    (cfg_dir / "tools.toml").write_text(
        '[simulators.ngspice]\n'
        'executable = "/tracked/default/ngspice"\n'
    )

    local_root = tmp_path / "local_volare"
    local_pdk = local_root / "sky130A"
    local_pdk.mkdir(parents=True)
    (cfg_dir / "local.toml").write_text(
        '[pdk]\n'
        f'root = "{local_root}"\n'
        'installation_id = "local_override_id"\n'
        '[simulators.ngspice]\n'
        'executable = "/local/override/bin/ngspice47"\n'
    )

    for var in ("NGSPICE_BIN", "PDK_ROOT", "PDK", "PDKPATH"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(project, "ROOT", tmp_path)
    project.clear_cache()
    try:
        # Backwards-compatible project.config() still reads config/<name>
        assert project.config("pdk.toml")["pdk"]["installation_id"] == "tracked_id"

        # Portable accessors honor config/local.toml over tracked defaults
        assert project.ngspice() == "/local/override/bin/ngspice47"
        assert project.pdk_dir() == local_pdk
        assert project.model_library() == local_pdk / "libs.tech/ngspice/sky130.lib.spice"
        assert project.stdcell_spice() == local_pdk / "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice"
        assert project.pdk_installation_id() == "local_override_id"

        # Environment variables still beat config/local.toml
        monkeypatch.setenv("NGSPICE_BIN", "/env/wins/ngspice")
        project.clear_cache()
        assert project.ngspice() == "/env/wins/ngspice"
    finally:
        project.clear_cache()


def test_read_raw_decodes_complex_ac_and_real_binary(tmp_path):
    freqs = np.array([1e6, 10e6, 100e6, 1e9, 5e9], dtype=np.float64)
    vout = np.array(
        [1.0 + 0.0j, 0.9 - 0.2j, 0.5 - 0.5j, 0.1 - 0.3j, 0.02 - 0.08j],
        dtype=np.complex128,
    )
    i_in = np.array(
        [1e-4 + 2e-5j, 2e-4 + 1e-4j, 5e-4 + 6e-4j, 1e-3 + 2e-3j, 2e-3 + 5e-3j],
        dtype=np.complex128,
    )
    cplx_expected = np.column_stack([freqs.astype(np.complex128), vout, i_in])

    raw_ac = _write_synthetic_raw(
        tmp_path / "ac.raw",
        names=["frequency", "v(out)", "i(vin)"],
        data=cplx_expected,
        flags="complex",
        trailing=b"Title: second plot header\n",  # ensure multi-plot trailing bytes do not break slicing
    )
    names, arr = spice.read_raw(raw_ac)
    assert names == ["frequency", "v(out)", "i(vin)"]
    assert arr.dtype == np.complex128
    assert arr.shape == (5, 3)
    assert np.allclose(arr, cplx_expected)

    # Gzipped complex raw also decodes identically
    raw_ac_gz = _write_synthetic_raw(
        tmp_path / "ac.raw.gz",
        names=["frequency", "v(out)", "i(vin)"],
        data=cplx_expected,
        flags="complex",
        compress=True,
    )
    names_gz, arr_gz = spice.read_raw(raw_ac_gz)
    assert names_gz == names
    assert arr_gz.dtype == np.complex128
    assert np.allclose(arr_gz, cplx_expected)

    # Opt-out flag still raises when requested
    with pytest.raises(ValueError, match="complex raw data not supported"):
        spice.read_raw(raw_ac, allow_complex=False)

    # Waves can also inspect a complex AC raw file without crashing on monotonic axis check
    w_ac = spice.Waves(raw_ac)
    assert np.allclose(w_ac["v(out)"], vout)
    assert np.allclose(w_ac["i(vin)"], i_in)

    # Real binary raw remains float64 with exact values (including FIFO No. Points: 0 mode)
    real_expected = np.column_stack([
        np.linspace(0.0, 4e-9, 5),
        np.array([0.0, 0.45, 0.9, 1.35, 1.8]),
    ])
    raw_real = _write_synthetic_raw(
        tmp_path / "tran.raw",
        names=["time", "v(out)"],
        data=real_expected,
        flags="real",
        no_points_header=0,
    )
    r_names, r_arr = spice.read_raw(raw_real)
    assert r_names == ["time", "v(out)"]
    assert r_arr.dtype == np.float64
    assert r_arr.shape == (5, 2)
    assert np.allclose(r_arr, real_expected)

    # Truncated binary payload raises ValueError cleanly
    trunc = tmp_path / "trunc.raw"
    trunc.write_bytes(raw_ac.read_bytes()[:-40])
    with pytest.raises(ValueError, match="truncated"):
        spice.read_raw(trunc)


def test_no_hardcoded_host_or_ngspice_paths_in_python_tree():
    host_prefix = "/home/" + "host/"
    ngspice_assign_re = re.compile(r"""['"]/opt/ngspice\d*/bin/ngspice['"]""")

    host_hits: list[str] = []
    ngspice_hits: list[str] = []
    for root_name in ("src", "analog", "digital", "verification"):
        root_dir = REPO / root_name
        if not root_dir.is_dir():
            continue
        for py_file in sorted(root_dir.rglob("*.py")):
            rel = py_file.relative_to(REPO).as_posix()
            text = py_file.read_text(encoding="utf-8", errors="replace")
            for lineno, line in enumerate(text.splitlines(), start=1):
                if host_prefix in line:
                    host_hits.append(f"{rel}:{lineno}: {line.strip()}")
                if ngspice_assign_re.search(line):
                    ngspice_hits.append(f"{rel}:{lineno}: {line.strip()}")

    assert host_hits == [], "Machine-local /home/host/ paths found:\n" + "\n".join(host_hits)
    assert ngspice_hits == [], "Hardcoded /opt/ngspice* executable literals found:\n" + "\n".join(ngspice_hits)

"""Project root plus simulator and PDK locations.

Resolves simulator executables and SKY130A PDK paths through the same 4-level
portability precedence as `serdes_flow.layout.pdk`:
  1. Environment variables (`NGSPICE_BIN`, `PDK_ROOT`, `PDK`, `PDKPATH`, ...)
  2. Optional git-ignored machine-local overrides (`config/local.toml`)
  3. Tracked project defaults (`config/pdk.toml` and `config/tools.toml`)
  4. Portable fallbacks (`PATH` lookup via `shutil.which` / `~/.volare`)
"""
from __future__ import annotations

import subprocess
import tomllib
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@cache
def config(name: str) -> dict:
    return tomllib.loads((ROOT / "config" / name).read_text())


def _pdk():
    from serdes_flow.layout.pdk import load_pdk_config

    return load_pdk_config(ROOT)


def _tools():
    from serdes_flow.layout.pdk import load_layout_tools

    return load_layout_tools(ROOT)


def clear_cache() -> None:
    """Clear cached `config/*.toml`, PDK, and tool resolutions."""
    from serdes_flow.layout.pdk import load_layout_tools, load_pdk_config

    config.cache_clear()
    load_pdk_config.cache_clear()
    load_layout_tools.cache_clear()


def ngspice() -> str:
    """Path or command name of the ngspice executable."""
    return _tools().ngspice


def pdk_dir() -> Path:
    """Active SKY130A PDK directory (e.g. `<PDK_ROOT>/sky130A`)."""
    return _pdk().path


def model_library() -> Path:
    """SKY130 ngspice corner library; select the corner with `.lib "<path>" tt`."""
    return _pdk().model_library


def pdk_installation_id() -> str:
    return _pdk().installation_id


def stdcell_spice() -> Path:
    """SKY130 HD standard-cell SPICE subcircuit library."""
    return _pdk().stdcell_spice


def stdcell_lib_dir() -> Path:
    """SKY130 HD standard-cell Liberty `.lib` directory."""
    return _pdk().stdcell_lib_dir


def stdcell_lef() -> Path:
    """SKY130 HD standard-cell macro LEF."""
    return _pdk().stdcell_lef


def stdcell_tlef() -> Path:
    """SKY130 HD nominal technology LEF."""
    return _pdk().stdcell_tlef


def pr_mag_dir() -> Path:
    """SKY130 primitive (`sky130_fd_pr`) Magic `.mag` directory."""
    return _pdk().pr_mag_dir


def pr_spice_dir() -> Path:
    """SKY130 primitive (`sky130_fd_pr`) SPICE model directory."""
    return _pdk().pr_spice_dir


def git_revision() -> str | None:
    """Commit of the working tree, suffixed with -dirty when there are local edits."""
    try:
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                               capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return rev + ("-dirty" if dirty else "")

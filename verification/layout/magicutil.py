"""Drive Magic headless for the SKY130 layout work.

Backwards-compatible facade forwarding to `serdes_flow.layout.{pdk,runner}`.
New scripts should import directly from `serdes_flow.layout`.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from serdes_flow.layout import pdk as _pdk
from serdes_flow.layout import runner as _runner
from serdes_flow.project import ROOT as REPO

_PDK_CFG = _pdk.load_pdk_config()
_TOOLS = _pdk.load_layout_tools()

PDK = _PDK_CFG.path
RCFILE = _PDK_CFG.magic_rc
MAGIC = _TOOLS.magic_batch
NGC = _TOOLS.netgen_dir
NETGENEXEC = _TOOLS.netgen_exec
NETGEN_TCL = _TOOLS.netgen_tcl
NETGEN_SETUP = _PDK_CFG.netgen_setup

MagicResult = _runner.RunResult

EMPTY_MAG = """magic
tech sky130A
magscale 1 2
timestamp 0
<< checkpaint >>
<< labels >>
<< properties >>
<< end >>
"""


def new_cell(path: Path) -> None:
    """Create an empty .mag so that Magic can ``load`` it by name."""
    path.write_text(EMPTY_MAG)


def run_magic(script: Path, cwd: Path, timeout: int = 3600) -> MagicResult:
    """Run a Tcl script with Magic in batch mode (no Tk, no display, stdin=DEVNULL)."""
    return _runner.run_magic(script=script, cwd=cwd, timeout=timeout)


def um(x: float) -> str:
    return f"{x:.4f}um"


def netgen(layout: Path, top: str, ref: Path, out_log: Path, cwd: Path) -> subprocess.CompletedProcess:
    """Run headless Netgen LVS with fixed local `tclnetgen.so` shim and `stdin=DEVNULL`."""
    return _runner.run_netgen(layout=layout, top=top, ref=ref, out_log=out_log, cwd=cwd)

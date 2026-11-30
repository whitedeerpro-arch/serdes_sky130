"""Single source of truth for SKY130A PDK & layout EDA tool paths.

Reads `config/pdk.toml` and `config/tools.toml` so scripts never hardcode
machine-local `/home/host/.volare/sky130A` paths.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import shutil
import tomllib

from serdes_flow.project import ROOT


@dataclass(frozen=True)
class PdkConfig:
    name: str
    root: Path
    path: Path
    resolved_path: Path
    installation_id: str
    model_library: Path
    magic_rc: Path
    magic_gds_tech: Path
    magic_generate_fill: Path
    magic_check_density: Path
    magic_check_antenna: Path
    netgen_setup: Path
    klayout_drc_mr: Path
    klayout_density_drc: Path
    stdcell_spice: Path
    stdcell_lib_dir: Path
    stdcell_lef: Path
    stdcell_tlef: Path
    pr_mag_dir: Path
    pr_spice_dir: Path

    def env(self, base: dict[str, str] | None = None) -> dict[str, str]:
        """Return a subprocess environment with `PDK`, `PDK_ROOT`, and `PDKPATH` set."""
        out = dict(os.environ if base is None else base)
        out["PDK"] = self.name
        out["PDK_ROOT"] = str(self.root)
        out["PDKPATH"] = str(self.path)
        return out


@dataclass(frozen=True)
class LayoutTools:
    magic: str
    magic_batch: str
    klayout: str
    netgen_dir: Path
    netgen_exec: Path
    netgen_tcl: Path
    ngspice: str


@lru_cache(maxsize=4)
def load_pdk_config(repo_root: Path | None = None) -> PdkConfig:
    repo = ROOT if repo_root is None else Path(repo_root).resolve()
    cfg_path = repo / "config" / "pdk.toml"
    raw = tomllib.loads(cfg_path.read_text())["pdk"] if cfg_path.is_file() else {}
    name = str(raw.get("name", "sky130A"))
    root = Path(os.environ.get("PDK_ROOT", raw.get("root", "/home/host/.volare")))
    path = Path(raw.get("path", str(root / name)))
    resolved = Path(raw.get("resolved_path", str(path.resolve() if path.exists() else path)))
    install_id = str(raw.get("installation_id", ""))
    return PdkConfig(
        name=name,
        root=root,
        path=path,
        resolved_path=resolved,
        installation_id=install_id,
        model_library=path / raw.get("model_library", "libs.tech/ngspice/sky130.lib.spice"),
        magic_rc=path / raw.get("magic_rc", f"libs.tech/magic/{name}.magicrc"),
        magic_gds_tech=path / f"libs.tech/magic/{name}-GDS.tech",
        magic_generate_fill=path / "libs.tech/magic/generate_fill.py",
        magic_check_density=path / "libs.tech/magic/check_density.py",
        magic_check_antenna=path / "libs.tech/magic/check_antenna.py",
        netgen_setup=path / raw.get("netgen_setup", f"libs.tech/netgen/{name}_setup.tcl"),
        klayout_drc_mr=path / f"libs.tech/klayout/drc/{name}_mr.drc",
        klayout_density_drc=path / "libs.tech/klayout/drc/met_min_ca_density.lydrc",
        stdcell_spice=path / "libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice",
        stdcell_lib_dir=path / "libs.ref/sky130_fd_sc_hd/lib",
        stdcell_lef=path / "libs.ref/sky130_fd_sc_hd/lef/sky130_fd_sc_hd.lef",
        stdcell_tlef=path / "libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef",
        pr_mag_dir=path / "libs.ref/sky130_fd_pr/mag",
        pr_spice_dir=path / "libs.ref/sky130_fd_pr/spice",
    )


@lru_cache(maxsize=4)
def load_layout_tools(repo_root: Path | None = None) -> LayoutTools:
    repo = ROOT if repo_root is None else Path(repo_root).resolve()
    tools_path = repo / "config" / "tools.toml"
    raw = tomllib.loads(tools_path.read_text()) if tools_path.is_file() else {}
    lsec = raw.get("layout", {})
    ssec = raw.get("simulators", {})
    magic = str(lsec.get("magic", shutil.which("magic") or "magic"))
    magic_batch = str(lsec.get("magic_batch", magic))
    klayout = str(lsec.get("klayout", shutil.which("klayout") or "/home/host/.local/bin/klayout"))
    ngc = Path(lsec.get("netgen_dir", str(Path.home() / ".local/eda/netgen/usr/lib/netgen")))
    ngspice = str(ssec.get("ngspice", "/opt/ngspice47/bin/ngspice"))
    return LayoutTools(
        magic=magic,
        magic_batch=magic_batch,
        klayout=klayout,
        netgen_dir=ngc,
        netgen_exec=ngc / "tcl/netgenexec",
        netgen_tcl=ngc / "tcl/netgen.tcl",
        ngspice=ngspice,
    )

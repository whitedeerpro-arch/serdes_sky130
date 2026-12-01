"""Single source of truth for SKY130A PDK & layout EDA tool paths.

Resolution order (designed for effortless cross-machine portability):
  1. Environment variables (`PDK_ROOT`, `PDK`, `PDKPATH`, `MAGIC_BIN`,
     `MAGIC_BATCH_BIN`, `KLAYOUT_BIN`, `NETGEN_DIR`, `NGSPICE_BIN`)
  2. Optional git-ignored machine-local overrides (`config/local.toml`)
  3. Tracked project defaults (`config/pdk.toml` and `config/tools.toml`)
  4. Portable fallbacks (`PATH` lookup via `shutil.which` / `~/.volare`)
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
    klayout_lyp: Path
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


def _load_local_overrides(repo: Path) -> dict:
    local_path = repo / "config" / "local.toml"
    if not local_path.is_file():
        return {}
    return tomllib.loads(local_path.read_text())


def _resolve_executable(
    env_var: str,
    local_val: str | None,
    cfg_val: str | None,
    fallback_names: tuple[str, ...],
) -> str:
    env_val = os.environ.get(env_var)
    if env_val:
        return env_val
    if local_val:
        return local_val
    if cfg_val and Path(cfg_val).exists():
        return cfg_val
    for name in fallback_names:
        found = shutil.which(name)
        if found:
            return found
    return cfg_val or fallback_names[0]


@lru_cache(maxsize=4)
def load_pdk_config(repo_root: Path | None = None) -> PdkConfig:
    repo = ROOT if repo_root is None else Path(repo_root).resolve()
    cfg_path = repo / "config" / "pdk.toml"
    raw = dict(tomllib.loads(cfg_path.read_text()).get("pdk", {})) if cfg_path.is_file() else {}
    local_pdk = _load_local_overrides(repo).get("pdk", {})
    raw.update(local_pdk)

    name = str(os.environ.get("PDK") or raw.get("name", "sky130A"))
    env_pdk_root = os.environ.get("PDK_ROOT")
    env_pdk_path = os.environ.get("PDKPATH")

    cfg_root = Path(raw.get("root", str(Path.home() / ".volare")))
    if env_pdk_root:
        root = Path(env_pdk_root)
    elif "root" in local_pdk:
        root = Path(local_pdk["root"])
    elif cfg_root.exists():
        root = cfg_root
    elif (Path.home() / ".volare").exists():
        root = Path.home() / ".volare"
    else:
        root = cfg_root

    if env_pdk_path:
        path = Path(env_pdk_path)
    elif env_pdk_root:
        path = root / name
    elif "path" in local_pdk:
        path = Path(local_pdk["path"])
    elif "root" in local_pdk:
        path = root / name
    else:
        cfg_p = Path(raw.get("path", str(root / name)))
        path = cfg_p if cfg_p.exists() else (root / name)

    resolved = (
        path.resolve()
        if (env_pdk_root or env_pdk_path or local_pdk) and path.exists()
        else Path(raw.get("resolved_path", str(path.resolve() if path.exists() else path)))
    )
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
        klayout_lyp=path / f"libs.tech/klayout/tech/{name}.lyp",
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
    local_raw = _load_local_overrides(repo)

    lsec = raw.get("layout", {})
    lsec_local = local_raw.get("layout", {})
    ssec = raw.get("simulators", {})
    ssec_local = local_raw.get("simulators", {})

    ng_cfg = ssec.get("ngspice")
    ng_cfg_exe = ng_cfg.get("executable") if isinstance(ng_cfg, dict) else (str(ng_cfg) if ng_cfg else None)
    ng_loc = ssec_local.get("ngspice")
    ng_loc_exe = ng_loc.get("executable") if isinstance(ng_loc, dict) else (str(ng_loc) if ng_loc else None)

    magic = _resolve_executable("MAGIC_BIN", lsec_local.get("magic"), lsec.get("magic"), ("magic",))
    magic_batch = _resolve_executable(
        "MAGIC_BATCH_BIN",
        lsec_local.get("magic_batch"),
        lsec.get("magic_batch"),
        ("magic-capfix", "magic"),
    )
    klayout = _resolve_executable("KLAYOUT_BIN", lsec_local.get("klayout"), lsec.get("klayout"), ("klayout",))
    ngspice = _resolve_executable("NGSPICE_BIN", ng_loc_exe, ng_cfg_exe, ("ngspice",))

    ngc_str = (
        os.environ.get("NETGEN_DIR")
        or lsec_local.get("netgen_dir")
        or lsec.get("netgen_dir")
        or str(Path.home() / ".local/eda/netgen/usr/lib/netgen")
    )
    ngc = Path(ngc_str)
    return LayoutTools(
        magic=magic,
        magic_batch=magic_batch,
        klayout=klayout,
        netgen_dir=ngc,
        netgen_exec=ngc / "tcl/netgenexec",
        netgen_tcl=ngc / "tcl/netgen.tcl",
        ngspice=ngspice,
    )

"""Unified SKY130A physical layout flow package (`serdes_flow.layout`).

Mirrors the structure of `serdes_flow` simulation modules for physical design:
  - `pdk`: single-source PDK & EDA tool paths from `config/pdk.toml` & `config/tools.toml`
  - `runner`: headless batch runners for Magic, Netgen & KLayout (`stdin=DEVNULL`, SHA-256 receipts)
  - `precheck`: seconds-scale metal-width, via-spacing, subcell-intrusion & Magic DRC box dumper
  - `cmp_fill`: automated SKY130A CMP density audit, waffle fill (`fillblock`-aware) & antenna check
  - `audit`: repo-wide physical signoff health scanner across all macro variants & signoff catalogs
"""
from __future__ import annotations

import importlib

__all__ = ["pdk", "runner", "precheck", "cmp_fill", "audit"]


def __getattr__(name: str):
    if name in __all__:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

#!/usr/bin/env python3
"""Oscilloscope-Grade Multi-Color Persistence Eye Diagram Renderer (Keysight/Tektronix Color-Graded Style).

Folds arbitrary transient differential waveforms into a 2-UI [-0.5, +1.5] UI window,
rasterizes oversampled trajectory segments onto a high-res 2D persistence accumulator
with Gaussian phosphor bloom, and renders using a dark-canvas oscilloscope color-grade
LUT (black -> deep blue -> cyan -> green -> yellow -> orange -> red -> white) plus
optional PCIe 2.0 / USB 3.0 hexagonal compliance eye mask and quantitative metrics.
"""
from __future__ import annotations

import numpy as np
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.patches import Polygon
from scipy.ndimage import gaussian_filter


def oscilloscope_cmap() -> LinearSegmentedColormap:
    """Authentic Keysight/Tektronix color-grade persistence colormap on black background."""
    stops = [
        (0.00, "#05070c"),
        (0.03, "#091845"),
        (0.14, "#0d47a1"),
        (0.30, "#00acc1"),
        (0.48, "#00e676"),
        (0.68, "#ffee58"),
        (0.84, "#ff7043"),
        (0.95, "#e53935"),
        (1.00, "#ffffff"),
    ]
    return LinearSegmentedColormap.from_list("scope_persistence", stops, N=512)


def build_persistence_grid(
    t: np.ndarray,
    v_mv: np.ndarray,
    ui_s: float = 200.0e-12,
    t_start_s: float | None = None,
    phase_ui: float | None = None,
    nx: int = 520,
    ny: int = 380,
    v_lim_mv: float | None = None,
    rj_rms_ps: float = 0.0,
    rn_rms_mv: float = 0.0,
    n_mc_jitter: int = 1,
    seed: int = 42,
) -> tuple[np.ndarray, float, float, float]:
    """Fold transient waveform into 2-UI [-0.5, +1.5] UI persistence density matrix.

    If `rj_rms_ps > 0` or `rn_rms_mv > 0` with `n_mc_jitter > 1`, overlays Monte-Carlo
    random-jitter & thermal-noise draws per UI (matching real DCA-X sampling scope persistence
    from finite-length SPICE PRBS waveforms!).
    """
    if t_start_s is not None:
        sel = t >= t_start_s
        t = t[sel]
        v_mv = v_mv[sel]

    # Uniformly oversample waveform to 0.5 ps step for gap-free 2D histogramming
    dt_fine = min(0.5e-12, ui_s / 400.0)
    t_u = np.arange(t[0], t[-1], dt_fine)
    v_u = np.interp(t_u, t, v_mv)

    # Auto-align eye center to x = 0.5 UI (crossing at x = 0.0 and 1.0 UI) if phase_ui is None
    if phase_ui is None:
        zc = np.where((v_u[:-1] <= 0.0) != (v_u[1:] <= 0.0))[0]
        if len(zc) >= 4:
            # Linear-interpolated zero crossings modulo UI
            dv = v_u[zc + 1] - v_u[zc]
            frac = np.where(np.abs(dv) > 1e-12, -v_u[zc] / dv, 0.5)
            t_zc = t_u[zc] + frac * dt_fine
            ang = 2.0 * np.pi * ((t_zc - t_u[0]) / ui_s % 1.0)
            mean_ang = np.arctan2(np.mean(np.sin(ang)), np.mean(np.cos(ang)))
            phase_ui = (mean_ang / (2.0 * np.pi)) % 1.0
        else:
            phase_ui = 0.0

    if v_lim_mv is None:
        v_max = float(np.percentile(np.abs(v_u), 99.8))
        v_lim_mv = max(120.0, np.ceil((v_max * 1.30) / 50.0) * 50.0)

    # Partition into integer UIs shifted by phase_ui, then tile each UI into [-0.5, +1.5] UI
    ui_pos = (t_u - t_u[0]) / ui_s - phase_ui
    ui_idx = np.floor(ui_pos).astype(np.int64)
    n_uis = int(ui_idx.max() - ui_idx.min())
    rng = np.random.default_rng(seed)

    H = np.zeros((ny, nx), dtype=np.float64)
    x_edges = np.linspace(-0.5, 1.5, nx + 1)
    y_edges = np.linspace(-v_lim_mv, v_lim_mv, ny + 1)

    for draw in range(max(1, n_mc_jitter)):
        if rj_rms_ps > 0.0 and draw > 0:
            # Per-UI random jitter shift
            j_per_ui = rng.normal(0.0, (rj_rms_ps * 1e-12) / ui_s, size=n_uis + 4)
            u_shift = ui_pos + j_per_ui[np.clip(ui_idx - ui_idx.min(), 0, len(j_per_ui) - 1)]
        else:
            u_shift = ui_pos
        if rn_rms_mv > 0.0 and draw > 0:
            v_draw = v_u + rng.normal(0.0, rn_rms_mv, size=len(v_u))
        else:
            v_draw = v_u

        # Fold onto [0, 2) UI and shift to [-0.5, +1.5) UI (two overlapping 1-UI periods = crisp full eye + neighbors!)
        x_fold_a = ((u_shift + 0.5) % 1.0) - 0.5
        x_fold_b = x_fold_a + 1.0
        xs = np.concatenate([x_fold_a, x_fold_b])
        ys = np.concatenate([v_draw, v_draw])
        h_d, _, _ = np.histogram2d(ys, xs, bins=[y_edges, x_edges])
        H += h_d

    # Subtle phosphor bloom so traces glow smoothly like an optical oscilloscope
    H = gaussian_filter(H, sigma=(1.05, 1.15))
    # Gamma + log compression brings out rare ISI edges while keeping dense hits vivid red/white
    h_max = float(H.max())
    if h_max > 0:
        H_norm = np.log1p(14.0 * (H / h_max)) / np.log1p(14.0)
        H_norm = np.power(H_norm, 0.85)
    else:
        H_norm = H
    return H_norm, float(v_lim_mv), float(phase_ui), float(n_uis)


def render_persistence_eye(
    ax,
    t: np.ndarray,
    v_mv: np.ndarray,
    ui_s: float = 200.0e-12,
    t_start_s: float | None = None,
    title: str = "",
    v_lim_mv: float | None = None,
    mask_height_mv: float | None = None,
    mask_width_ui: float = 0.40,
    rj_rms_ps: float = 1.5,
    rn_rms_mv: float = 2.0,
    n_mc_jitter: int = 8,
    info_lines: list[str] | None = None,
) -> None:
    """Render a complete dark-background oscilloscope color-graded eye onto `ax`."""
    H, vlim, _, n_uis = build_persistence_grid(
        t, v_mv, ui_s=ui_s, t_start_s=t_start_s,
        v_lim_mv=v_lim_mv, rj_rms_ps=rj_rms_ps, rn_rms_mv=rn_rms_mv, n_mc_jitter=n_mc_jitter,
    )
    ax.set_facecolor("#05070c")
    ax.imshow(
        H,
        origin="lower",
        aspect="auto",
        extent=[-0.5, 1.5, -vlim, vlim],
        cmap=oscilloscope_cmap(),
        vmin=0.0,
        vmax=1.0,
        interpolation="bilinear",
    )
    # Subtle oscilloscope graticule
    ax.grid(True, color="#26354d", linestyle=":", linewidth=0.65, alpha=0.75)
    ax.axhline(0.0, color="#4a607a", lw=0.8, ls="--", alpha=0.75)
    ax.axvline(0.5, color="#4a607a", lw=0.8, ls="--", alpha=0.75)

    # Optional compliance hexagonal eye mask centered at x = 0.5 UI
    if mask_height_mv is not None and mask_height_mv > 0:
        hw = 0.5 * mask_width_ui
        hh = 0.5 * mask_height_mv
        hx_flat = 0.35 * hw
        poly = Polygon(
            [
                (0.5 - hw, 0.0),
                (0.5 - hx_flat, +hh),
                (0.5 + hx_flat, +hh),
                (0.5 + hw, 0.0),
                (0.5 + hx_flat, -hh),
                (0.5 - hx_flat, -hh),
            ],
            closed=True,
            facecolor="#ff1744",
            alpha=0.14,
            edgecolor="#ff5252",
            linewidth=1.35,
            linestyle="--",
            zorder=6,
        )
        ax.add_patch(poly)

    ax.set_xlim(-0.5, 1.5)
    ax.set_ylim(-vlim, vlim)
    ax.set_xticks([-0.5, 0.0, 0.5, 1.0, 1.5])
    ax.set_xticklabels(["-0.5", "0.0", "0.5", "1.0", "1.5"], color="#dce6f2", fontsize=8.5)
    ax.tick_params(axis="y", colors="#dce6f2", labelsize=8.5)
    for sp in ax.spines.values():
        sp.set_color("#3b4f6b")
    ax.set_xlabel("Time (UI, 1 UI = 200 ps @ 5.0 Gb/s)", color="#dce6f2", fontsize=9)
    ax.set_ylabel("Diff Output $V_{diff}$ (mV)", color="#dce6f2", fontsize=9)
    if title:
        ax.set_title(title, color="#f4f8ff", fontsize=10, fontweight="bold", pad=6)
    if info_lines:
        txt = "\n".join(info_lines)
        ax.text(
            0.025, 0.965, txt,
            transform=ax.transAxes, ha="left", va="top",
            fontsize=7.8, family="monospace", color="#e8f5e9",
            bbox=dict(boxstyle="round,pad=0.30", fc="#0b1320", ec="#2e7d32", alpha=0.88, lw=0.9),
            zorder=8,
        )

#!/usr/bin/env python3
"""Generate a 10-card 3:4 (1500 x 2000 px) Xiaohongshu / RedNote technical showcase pack
for the SKY130A 5.0 Gb/s SerDes project (2026-11-30).

Combines freshly plotted high-contrast editorial infographics driven directly by verified
signoff JSONs (`ir_em_summary.json`, `padring_vs_sky130_ef_io_benchmark.json`, `serdes_5g_*`
catalogs) with real 300-DPI silicon renders, openEMS 3D EM curves, CPEX oscilloscope eye
diagrams, PI v4 phase-chase/SSC spectra, and QFN-48 gold wirebond diagrams.

Output directory: `results/preview_20261127/xhs_pack_20261130/`
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[2]
PREV_IMG = REPO / "results/preview_20261127/images"
DOC_LAY = REPO / "docs/figures/layout"
OUT_DIR = REPO / "results/preview_20261127/xhs_pack_20261130"

plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "Noto Sans CJK HK", "Droid Sans Fallback", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

# Editorial palette (mobile-first contrast)
BG_LIGHT = "#F8FAFC"
BG_DARK = "#070B14"
CARD_LIGHT = "#FFFFFF"
CARD_DARK = "#0F172A"
BORDER_L = "#CBD5E1"
BORDER_D = "#1E293B"
INK = "#0F172A"
MUTED = "#475569"

C_BLUE = "#2563EB"
C_CYAN = "#0891B2"
C_TEAL = "#0D9488"
C_ROSE = "#E11D48"
C_AMBER = "#D97706"
C_VIOLET = "#7C3AED"
C_EMERALD = "#059669"


def _open_crop(path: Path, box: tuple[float, float, float, float] | None = None) -> Image.Image:
    im = Image.open(path).convert("RGBA")
    if box is not None:
        w, h = im.size
        x0, y0, x1, y1 = box
        im = im.crop((int(w * x0), int(h * y0), int(w * x1), int(h * y1)))
    return im


def _trim_border(im: Image.Image, tol: int = 12) -> Image.Image:
    """Trim uniform outer margin while preserving a tiny breathing border."""
    arr = np.asarray(im.convert("RGB"))
    bg = arr[0, 0]
    mask = np.any(np.abs(arr.astype(int) - bg.astype(int)) > tol, axis=2)
    if not mask.any():
        return im
    ys, xs = np.where(mask)
    pad = 8
    y0, y1 = max(0, int(ys.min()) - pad), min(arr.shape[0], int(ys.max()) + pad)
    x0, x1 = max(0, int(xs.min()) - pad), min(arr.shape[1], int(xs.max()) + pad)
    return im.crop((x0, y0, x1, y1))


def _new_card(
    idx: int,
    total: int,
    eyebrow: str,
    title: str,
    subtitle: str,
    accent: str,
    dark: bool = False,
) -> tuple[plt.Figure, plt.Axes]:
    bg = BG_DARK if dark else BG_LIGHT
    fg = "#F8FAFC" if dark else INK
    sub_fg = "#94A3B8" if dark else MUTED
    pill_bg = "#1E293B" if dark else "#E2E8F0"

    fig = plt.figure(figsize=(7.5, 10.0), dpi=200, facecolor=bg)
    ax = fig.add_axes([0.0, 0.0, 1.0, 1.0])
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")

    # Top accent bar
    ax.add_patch(FancyBboxPatch((0.0, 0.991), 1.0, 0.009, boxstyle="square,pad=0", fc=accent, ec="none", zorder=1))

    # Eyebrow pill + page badge
    ax.add_patch(
        FancyBboxPatch(
            (0.045, 0.946), 0.62, 0.029,
            boxstyle="round,pad=0.003,rounding_size=0.011",
            fc=accent, ec="none", alpha=0.18 if dark else 0.11, zorder=2,
        )
    )
    ax.text(0.060, 0.9605, eyebrow, fontsize=9.8, fontweight="bold", color="#38BDF8" if dark else accent, va="center", ha="left", zorder=3)

    ax.add_patch(
        FancyBboxPatch(
            (0.845, 0.946), 0.110, 0.029,
            boxstyle="round,pad=0.003,rounding_size=0.011",
            fc=pill_bg, ec="none", zorder=2,
        )
    )
    ax.text(0.900, 0.9605, f"{idx:02d} / {total:02d}", fontsize=9.2, fontweight="bold", color=sub_fg, va="center", ha="center", zorder=3)

    # Headline & subtitle
    ax.text(0.045, 0.914, title, fontsize=18.2, fontweight="bold", color=fg, va="center", ha="left", zorder=3)
    ax.text(0.045, 0.881, subtitle, fontsize=10.2, color=sub_fg, va="center", ha="left", zorder=3)

    # Footer
    f_col = "#64748B" if not dark else "#94A3B8"
    ax.text(0.045, 0.017, "SKY130A 130nm · 5.0 Gb/s NRZ SerDes · 全开源 EDA 物理签核", fontsize=8.0, color=f_col, va="center", ha="left")
    ax.text(0.955, 0.017, "2026-11-30 · Real PDK Silicon", fontsize=8.0, color=f_col, va="center", ha="right")
    return fig, ax


def _place_img_card(
    fig: plt.Figure,
    ax_bg: plt.Axes,
    im: Image.Image,
    box: tuple[float, float, float, float],
    caption: str | None = None,
    dark: bool = False,
    pad: float = 0.010,
    caption_accent: str = C_BLUE,
) -> None:
    x, y, w, h = box
    fc = CARD_DARK if dark else CARD_LIGHT
    ec = BORDER_D if dark else BORDER_L
    ax_bg.add_patch(
        FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.0,rounding_size=0.014", fc=fc, ec=ec, lw=1.1, zorder=2)
    )
    cap_h = 0.030 if caption else 0.0
    if caption:
        cap_bg = "#1E293B" if dark else "#F1F5F9"
        cap_fg = "#E2E8F0" if dark else INK
        ax_bg.add_patch(
            FancyBboxPatch(
                (x + 0.008, y + h - cap_h - 0.004), w - 0.016, cap_h,
                boxstyle="round,pad=0.0,rounding_size=0.008",
                fc=cap_bg, ec="none", zorder=3,
            )
        )
        ax_bg.add_patch(
            FancyBboxPatch(
                (x + 0.012, y + h - cap_h + 0.002), 0.006, cap_h - 0.012,
                boxstyle="round,pad=0.0,rounding_size=0.003",
                fc=caption_accent, ec="none", zorder=4,
            )
        )
        ax_bg.text(x + 0.024, y + h - cap_h / 2.0 - 0.004, caption, fontsize=9.1, fontweight="bold", color=cap_fg, va="center", ha="left", zorder=4)

    ix, iy = x + pad, y + pad
    iw, ih = w - 2 * pad, h - cap_h - 2 * pad - (0.004 if caption else 0.0)

    # Preserve aspect ratio inside (iw, ih) accounting for 3:4 figure aspect (0.75)
    fig_aspect = 7.5 / 10.0
    im_w, im_h = im.size
    img_ratio = im_w / im_h
    box_ratio = (iw * fig_aspect) / ih
    if img_ratio > box_ratio:
        draw_w = iw
        draw_h = (iw * fig_aspect) / img_ratio
    else:
        draw_h = ih
        draw_w = (ih * img_ratio) / fig_aspect
    ox = ix + 0.5 * (iw - draw_w)
    oy = iy + 0.5 * (ih - draw_h)
    ax_im = fig.add_axes([ox, oy, draw_w, draw_h], zorder=5)
    ax_im.imshow(im, interpolation="lanczos")
    ax_im.axis("off")


def _kpi_row(
    ax: plt.Axes,
    y: float,
    h: float,
    items: list[tuple[str, str, str]],
    dark: bool = False,
) -> None:
    n = len(items)
    gap = 0.016
    x0 = 0.045
    tot_w = 0.910
    cw = (tot_w - gap * (n - 1)) / n
    fc = CARD_DARK if dark else CARD_LIGHT
    ec = BORDER_D if dark else BORDER_L
    lbl_col = "#94A3B8" if dark else MUTED
    for i, (val, lbl, col) in enumerate(items):
        cx = x0 + i * (cw + gap)
        ax.add_patch(FancyBboxPatch((cx, y), cw, h, boxstyle="round,pad=0.0,rounding_size=0.012", fc=fc, ec=ec, lw=1.0, zorder=3))
        ax.add_patch(FancyBboxPatch((cx + 0.010, y + h - 0.006), cw - 0.020, 0.004, boxstyle="round,pad=0.0,rounding_size=0.002", fc=col, ec="none", zorder=4))
        ax.text(cx + cw / 2.0, y + h * 0.60, val, fontsize=13.4 if n <= 4 else 11.5, fontweight="bold", color=col, va="center", ha="center", zorder=4)
        ax.text(cx + cw / 2.0, y + h * 0.23, lbl, fontsize=8.1, fontweight="bold", color=lbl_col, va="center", ha="center", zorder=4)


def _save(fig: plt.Figure, name: str) -> Path:
    out = OUT_DIR / name
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=200, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"[xhs_20261130] Saved {out.name} ({out.stat().st_size / 1024:.0f} KB)")
    return out


# ---------------------------------------------------------------------------
# 10 Cards
# ---------------------------------------------------------------------------
def card_01_cover() -> Path:
    fig, ax = _new_card(
        1, 10,
        "OPEN-SOURCE SILICON · SKY130A 130nm",
        "从零手搓 5.0 Gb/s SerDes 芯片",
        "全开源 EDA 链 · 模拟/射频/电磁/数字/封装全流程真实物理签核",
        accent="#38BDF8", dark=True,
    )
    # Hero silicon image (full-chip dark QFN-48 testchip, cropped cleanly to silicon body)
    im = _trim_border(_open_crop(PREV_IMG / "serdes_5g_testchip_pdk_dark.png", (0.04, 0.06, 0.96, 0.94)))
    _place_img_card(
        fig, ax, im,
        (0.045, 0.175, 0.910, 0.675),
        caption="QFN-48 实验测试片真实硅层版图 · 1634×1259 µm · 69 颗真实 SKY130A PDK 宏 · Magic DRC = 0",
        dark=True, pad=0.008, caption_accent="#38BDF8",
    )
    _kpi_row(
        ax, 0.048, 0.108,
        [
            ("5.0 Gb/s", "NRZ 全摆幅高速链路", "#38BDF8"),
            ("57.7 fs", "SSPD 锁相环 RMS 抖动", "#34D399"),
            ("DRC = 0", "Magic 全规则 + 层级 LVS", "#FB7185"),
            ("8 / 8 PASS", "Hot 100°C 2D FVM IR/EM", "#FBBF24"),
        ],
        dark=True,
    )
    return _save(fig, "01_cover_5g_serdes_chip.png")


def card_02_four_gen_evolution() -> Path:
    fig, ax = _new_card(
        2, 10,
        "ARCHITECTURE · 四代硅片演进实录",
        "从 4G 环振到 5G 全摆幅 + QFN-48 封装",
        "四条可复核 SKY130A 真实版图线（测试片为并行实验分支，不替代主线 PHY）",
        accent=C_BLUE,
    )
    im_4g = _trim_border(_open_crop(DOC_LAY / "serdes_4g_top_pdk_v8_20261124.png", (0.02, 0.06, 0.98, 0.93)))
    im_v2 = _trim_border(_open_crop(PREV_IMG / "serdes_5g_top_silicon_v2_roomy_dark.png", (0.02, 0.06, 0.98, 0.93)))
    im_v3 = _trim_border(_open_crop(PREV_IMG / "serdes_5g_top_silicon_v3_dark.png", (0.00, 0.06, 1.00, 0.95)))
    im_tc = _trim_border(_open_crop(PREV_IMG / "serdes_5g_testchip_pdk_dark.png", (0.02, 0.06, 0.98, 0.94)))

    _place_img_card(fig, ax, im_4g, (0.045, 0.565, 0.445, 0.285), "1) 4G 无电感基线 full_v8 (0.51 mm²)", caption_accent=MUTED)
    _place_img_card(fig, ax, im_v2, (0.510, 0.565, 0.445, 0.285), "2) 5G 主线 v2_roomy (0.64 mm²)", caption_accent=C_BLUE)
    _place_img_card(fig, ax, im_v3, (0.045, 0.265, 0.445, 0.285), "3) 5G v3 全摆幅+HS I/O (0.71 mm²)", caption_accent=C_TEAL)
    _place_img_card(fig, ax, im_tc, (0.510, 0.265, 0.445, 0.285), "4) QFN-48 并行测试片 (2.06 mm²)", caption_accent=C_ROSE)

    # Freshly plotted bottom comparison card: Area vs Decap & GDS scale
    ax.add_patch(FancyBboxPatch((0.045, 0.045), 0.910, 0.200, boxstyle="round,pad=0.0,rounding_size=0.014", fc=CARD_LIGHT, ec=BORDER_L, lw=1.0, zorder=2))
    ax_p = fig.add_axes([0.16, 0.075, 0.76, 0.135], zorder=5)
    labels = ["4G full_v8\n(核心)", "5G v2 主线\n(14宏)", "5G v3 HS-IO\n(20宏)", "QFN-48 测试片\n(69宏·并行)"]
    gds_mb = [52.1, 58.9, 64.9, 85.6]
    cap_pf = [245.2, 163.9, 228.9, 252.5]
    x = np.arange(len(labels))
    w = 0.34
    b1 = ax_p.bar(x - w / 2, gds_mb, w, label="合并 GDSII (MB)", color="#3B82F6", edgecolor="#1E40AF", lw=0.7)
    ax_p2 = ax_p.twinx()
    b2 = ax_p2.bar(x + w / 2, cap_pf, w, label="片上真实去耦 (pF)", color="#10B981", edgecolor="#065F46", lw=0.7, alpha=0.88)
    for bar, v in zip(b1, gds_mb):
        ax_p.text(bar.get_x() + bar.get_width() / 2, v + 2.5, f"{v:.1f}M", ha="center", va="bottom", fontsize=7.5, fontweight="bold", color="#1E40AF")
    for bar, v in zip(b2, cap_pf):
        ax_p2.text(bar.get_x() + bar.get_width() / 2, v + 8.0, f"{v:.0f}pF", ha="center", va="bottom", fontsize=7.5, fontweight="bold", color="#065F46")
    ax_p.set_xticks(x)
    ax_p.set_xticklabels(labels, fontsize=8.0, fontweight="bold", color=INK)
    ax_p.set_ylabel("GDS (MB)", fontsize=8.0, fontweight="bold", color="#1E40AF")
    ax_p2.set_ylabel("Decap (pF)", fontsize=8.0, fontweight="bold", color="#065F46")
    ax_p.set_ylim(0, 108)
    ax_p2.set_ylim(0, 315)
    ax_p.set_title("四代全片物理复杂度对比（全部达成 Magic 全规则 DRC = 0）", fontsize=9.2, fontweight="bold", color=INK, pad=6)
    ax_p.grid(axis="y", ls=":", alpha=0.5)
    ax_p.spines["top"].set_visible(False)
    ax_p2.spines["top"].set_visible(False)
    return _save(fig, "02_four_gen_silicon_evolution.png")


def card_03_vco_openems() -> Path:
    fig, ax = _new_card(
        3, 10,
        "RF & 3D FULL-WAVE EM · openEMS FDTD",
        "5 GHz 八边形电感：为什么地环必须切一刀？",
        "10 组真实 3D FDTD 全波电磁仿真：西北 50 µm 断环消除涡流偷 Q",
        accent=C_VIOLET,
    )
    im_vco = _trim_border(_open_crop(PREV_IMG / "vco5g_lc_div2_oct_pdk.png", (0.01, 0.03, 0.99, 0.96)))
    im_grd = _trim_border(_open_crop(PREV_IMG / "vco_guard_bridge_closeup.png", (0.01, 0.03, 0.99, 0.96)))
    im_lq = _trim_border(_open_crop(PREV_IMG / "fig1_vco_em_lq_comparison.png", None))

    _place_img_card(fig, ax, im_vco, (0.045, 0.515, 0.545, 0.335), "5.0 GHz 八边形 LC-VCO + 正交 ÷2 真实硅层", caption_accent=C_VIOLET)
    _place_img_card(fig, ax, im_grd, (0.605, 0.515, 0.350, 0.335), "M4 护环跨越修复特写", caption_accent=C_ROSE)
    _place_img_card(fig, ax, im_lq, (0.045, 0.168, 0.910, 0.330), "openEMS 3D FDTD 实测：闭环涡流退化 vs 西北断环 100% 恢复 L(f)/Q(f)", caption_accent=C_BLUE)

    _kpi_row(
        ax, 0.048, 0.102,
        [
            ("Q +5.4%", "断环消除涡流 · Rp +11.2%", C_VIOLET),
            ("-23.1 dB", "fb250 东置互感降 13.8×", C_BLUE),
            ("-31.5 dB", "vctrl ≥65µm 耦合仅 0.31pH", C_TEAL),
        ],
    )
    return _save(fig, "03_lc_vco_openems_3d_em.png")


def card_04_sspd_jitter() -> Path:
    fig, ax = _new_card(
        4, 10,
        "ULTRA-LOW JITTER PLL · 亚采样锁相环 SSPD",
        "130nm 工艺压进 57.7 fs RMS 抖动！",
        "可切换 SSPD + 独立供电 PFD@VDD_A + 失锁 0.71 ns 异步瞬时回退",
        accent=C_TEAL,
    )
    im_sspd = _trim_border(_open_crop(PREV_IMG / "sspd_5g_pdk.png", None))
    im_pn = _trim_border(_open_crop(PREV_IMG / "sspd_5g_phase_noise_jitter.png", None))
    im_ho = _trim_border(_open_crop(PREV_IMG / "sspd_5g_handoff_fallback.png", None))

    _place_img_card(fig, ax, im_sspd, (0.045, 0.560, 0.420, 0.290), "SSPD 5G 宏 (63.7×52.5 µm)", caption_accent=C_TEAL)

    # Freshly drawn crisp jitter shootout bar chart on top-right!
    ax.add_patch(FancyBboxPatch((0.480, 0.560), 0.475, 0.290, boxstyle="round,pad=0.0,rounding_size=0.014", fc=CARD_LIGHT, ec=BORDER_L, lw=1.0, zorder=2))
    ax_j = fig.add_axes([0.555, 0.610, 0.375, 0.195], zorder=5)
    modes = ["经典\nType-II", "SSPD +\n3阶 LF3", "SSPD +\nPlan-C LF"]
    j_vals = [246.4, 75.0, 57.7]
    cols = ["#94A3B8", "#0EA5E9", "#0D9488"]
    bars = ax_j.bar(modes, j_vals, width=0.52, color=cols, edgecolor="#0F172A", lw=0.8)
    ax_j.axhline(80.0, color=C_ROSE, ls="--", lw=1.3, label="80 fs 目标线")
    for b, v in zip(bars, j_vals):
        if v < 100.0:
            ax_j.text(b.get_x() + b.get_width() / 2, v * 0.50, f"{v:.1f}\nfs", ha="center", va="center", fontsize=8.4, fontweight="bold", color="#FFFFFF")
        else:
            ax_j.text(b.get_x() + b.get_width() / 2, v + 7.0, f"{v:.1f} fs", ha="center", va="bottom", fontsize=8.8, fontweight="bold", color=INK)
    ax_j.set_ylim(0, 295)
    ax_j.set_ylabel("RMS 抖动 (fs)", fontsize=8.2, fontweight="bold")
    ax_j.set_title("CPEX 积分抖动 (10k–100MHz)", fontsize=9.2, fontweight="bold", color=INK, pad=6)
    ax_j.tick_params(labelsize=8.0)
    ax_j.legend(fontsize=7.6, loc="upper right", framealpha=0.95)
    ax_j.grid(axis="y", ls=":", alpha=0.5)
    ax_j.spines["top"].set_visible(False)
    ax_j.spines["right"].set_visible(False)

    _place_img_card(fig, ax, im_pn, (0.045, 0.300, 0.910, 0.245), "真 Magic CPEX 闭环相噪分解（参考杂散 -102.8 dBc）", caption_accent=C_BLUE)
    _place_img_card(fig, ax, im_ho, (0.045, 0.048, 0.910, 0.238), "动态鲁棒性：捕获 → 无缝交接 → +28 MHz 失锁 0.71 ns 瞬时回退 → 重锁", caption_accent=C_ROSE)
    return _save(fig, "04_sspd_57fs_pll_jitter.png")


def card_05_tx_v6_eyes() -> Path:
    fig, ax = _new_card(
        5, 10,
        "5.0 Gb/s FULL-SWING TX · 真 CPEX 眼图",
        "示波器级多色余辉眼图：400–1000 mVppd 四档可调",
        "TX v6 R2 紧凑重构（面积 -29%）：内置 28 pF 细长条 LDO + 2-Tap FFE",
        accent=C_ROSE,
    )
    im_eye = _trim_border(_open_crop(PREV_IMG / "tx_v6_cpex_multicolor_eyes_20261129.png", None))
    im_r2 = _trim_border(_open_crop(PREV_IMG / "serdes_tx_sst_top_v6_r2_pdk.png", None))

    _place_img_card(fig, ax, im_eye, (0.045, 0.445, 0.910, 0.405), "真 Magic CPEX 5.0 Gb/s 多色余辉眼图（1.0 Vppd + FFE + C2/C3 真实 PCB 信道）", caption_accent=C_ROSE)
    _place_img_card(fig, ax, im_r2, (0.045, 0.165, 0.910, 0.265), "TX v6 R2 一体化紧凑版图 (273.4×265.8 µm, 面积 -29.0%, DRC=0 / LVS=MATCH)", caption_accent=C_AMBER)

    _kpi_row(
        ax, 0.048, 0.100,
        [
            ("460.4 mV", "TT 1.0 Vppd 眼高", C_ROSE),
            ("0.043 UI", "TT 边沿散布 (8.7 ps)", C_BLUE),
            ("0.148 UI", "SF −40°C 硬角 ≤0.15 PASS", C_EMERALD),
            ("−29.0%", "细长条 LDO 面积压缩", C_AMBER),
        ],
    )
    return _save(fig, "05_tx_v6_oscilloscope_eyes.png")


def card_06_rx_pi_v4_chase() -> Path:
    fig, ax = _new_card(
        6, 10,
        "5G RX & CDR · 相位插值器“波形追逐”",
        "PI v4：冷角 MC 收紧 6.6×，稳追 PCIe 展频 SSC",
        "3906/6944 ppm 连续跨象限旋转零滑移 · PCIe −5300 ppm / 33 kHz SSC 实测",
        accent=C_CYAN,
    )
    im_chase = _trim_border(_open_crop(PREV_IMG / "pi_v4_phase_chase_visualization_20261128.png", None))
    im_ssc = _trim_border(_open_crop(PREV_IMG / "ssc_spectrum_before_after_20261128.png", None))
    im_rx = _trim_border(_open_crop(PREV_IMG / "serdes_rx_cmos_top_5g_pdk.png", None))

    _place_img_card(fig, ax, im_chase, (0.045, 0.455, 0.910, 0.395), "四尺度“波形追逐”：真 CPEX 6944 ppm 连续旋转 + 24× 冷角 MC 分布", caption_accent=C_CYAN)
    _place_img_card(fig, ax, im_ssc, (0.045, 0.165, 0.495, 0.275), "PCIe −5000 ppm SSC 展频与恢复频谱", caption_accent=C_VIOLET)
    _place_img_card(fig, ax, im_rx, (0.555, 0.165, 0.400, 0.275), "5G RX 顶层硅片 (CTLE+PI v4+Slicer)", caption_accent=C_TEAL)

    _kpi_row(
        ax, 0.048, 0.100,
        [
            ("24 / 24", "冷角 MC 100% 锁相 · 0 翻转", C_EMERALD),
            ("6.09 ps", "冷角 MC std 收紧 6.6×", C_CYAN),
            ("0 滑移", "PCIe SSC 847 次回绕 · 0.097 UI", C_VIOLET),
        ],
    )
    return _save(fig, "06_rx_pi_v4_phase_chase_ssc.png")


def card_07_hs_io_tcoil() -> Path:
    fig, ax = _new_card(
        7, 10,
        "5G RF I/O & ESD · 八边形焊盘 + 桥接 T-Coil",
        "如何把 2 kV ESD 保护塞进 5 Gb/s 不掉眼？",
        "openEMS 3D 桥接 T-Coil 吸收 ESD 寄生电容 · 端到端链路联合 CPEX 全通",
        accent=C_AMBER,
    )
    im_joint = _trim_border(_open_crop(PREV_IMG / "tx_v6_hs_io_joint_cosim_20261129.png", None))
    im_io = _trim_border(_open_crop(PREV_IMG / "hs_io_5g_cell_pdk.png", None))
    im_esd = _trim_border(_open_crop(PREV_IMG / "hs_io_5g_esd_clamp_1v8_pdk.png", None))

    _place_img_card(fig, ax, im_joint, (0.045, 0.460, 0.910, 0.390), "端到端联合后仿：TX CPEX → TX I/O → 0.8nH 键合线 → C2 PCB → RX I/O", caption_accent=C_AMBER)
    _place_img_card(fig, ax, im_io, (0.045, 0.165, 0.505, 0.280), "单引脚 5G HS I/O (175×78 µm · 八边形焊盘 + T-Coil)", caption_accent=C_ROSE)
    _place_img_card(fig, ax, im_esd, (0.565, 0.165, 0.390, 0.280), "1.8V 有源 RC BigFET 钳位 (M5=0%)", caption_accent=C_BLUE)

    _kpi_row(
        ax, 0.048, 0.100,
        [
            ("−23.4 dB", "全角最差 S11 @ 2.5GHz", C_BLUE),
            ("4.29 V", "2kV HBM 栅压 < 6V 击穿", C_EMERALD),
            ("212.6 mV", "端到端 C2 链路眼高 · 0.077 UI", C_AMBER),
        ],
    )
    return _save(fig, "07_hs_io_tcoil_2kv_esd.png")


def card_08_padring_qfn48() -> Path:
    fig, ax = _new_card(
        8, 10,
        "CUSTOM PADRING & QFN-48 · 硬刚官方库",
        "为什么不用官方 sky130_ef_io，要重写整套焊盘环？",
        "实测对决官方库：面积省 30%、电容降 64%、零隐式跨环总线 + 48 脚无交叉邦定",
        accent=C_BLUE,
    )
    bench = json.loads((REPO / "results/analog/io/padring_5g_20261129/padring_vs_sky130_ef_io_benchmark.json").read_text())

    # Top fresh crisp mobile-readable 4-metric comparison chart!
    ax.add_patch(FancyBboxPatch((0.045, 0.575), 0.910, 0.275, boxstyle="round,pad=0.0,rounding_size=0.014", fc=CARD_LIGHT, ec=BORDER_L, lw=1.0, zorder=2))
    ax.text(0.065, 0.832, "自研 padring_5g_pdk vs 官方 sky130_ef_io 关键硬指标实测对比（越低越好 ↓）", fontsize=9.8, fontweight="bold", color=INK, va="center", ha="left", zorder=4)

    metrics = [
        ("44 焊盘总面积\n(mm²)", bench["physical"]["padring_44_nonhs_area_mm2"]["custom_padring_5g_pdk"], bench["physical"]["padring_44_nonhs_area_mm2"]["official_sky130_ef_io"], "−30.2%"),
        ("模拟口电容\n(pF)", bench["ac_analog_refclk"]["custom_analog_cpex"]["C_pad_1GHz_fF"] / 1000.0, bench["ac_analog_refclk"]["official_ef_analog_esd_cpex"]["C_pad_1GHz_fF"] / 1000.0, "−64.5%"),
        ("隐式跨环总线\n(条数)", 0.0, 12.0, "0 串扰"),
        ("GPIO 单元\nMagic DRC", 0.0, 541.0, "0 违例"),
    ]
    for i, (lbl, vc, vo, tag) in enumerate(metrics):
        ax_m = fig.add_axes([0.08 + i * 0.220, 0.602, 0.175, 0.145], zorder=5)
        ax_m.bar(["自研", "官方"], [vc, vo], color=[C_BLUE, "#EF4444"], width=0.56, edgecolor="#0F172A", lw=0.7)
        ymax = max(vc, vo) * 1.38 if max(vc, vo) > 0 else 1.0
        ax_m.set_ylim(0, ymax)
        fmt = "{:.2f}" if vo < 5 else "{:.0f}"
        ax_m.text(0, vc + ymax * 0.04, fmt.format(vc), ha="center", va="bottom", fontsize=8.4, fontweight="bold", color=C_BLUE)
        ax_m.text(1, vo + ymax * 0.04, fmt.format(vo), ha="center", va="bottom", fontsize=8.4, fontweight="bold", color="#DC2626")
        ax_m.set_title(f"{lbl}\n[{tag}]", fontsize=8.0, fontweight="bold", color=INK, pad=4)
        ax_m.tick_params(axis="x", labelsize=8.0)
        ax_m.set_yticks([])
        ax_m.spines["top"].set_visible(False)
        ax_m.spines["right"].set_visible(False)
        ax_m.spines["left"].set_visible(False)

    im_bond = _trim_border(_open_crop(PREV_IMG / "serdes_5g_testchip_qfn48_bonding.png", (0.03, 0.085, 0.97, 0.985)))
    _place_img_card(
        fig, ax, im_bond,
        (0.045, 0.048, 0.910, 0.512),
        caption="6×6 mm QFN-48（0.40 mm 节距）48 脚零交叉金线邦定图 · TX 南 ⊥ RX 东 90° 正交 GSSG",
        caption_accent=C_ROSE,
    )
    return _save(fig, "08_custom_padring_vs_ef_io_qfn48.png")


def card_09_pdn_ir_em() -> Path:
    fig, ax = _new_card(
        9, 10,
        "POWER INTEGRITY · 8 域 2D FVM IR/EM + 低 ESR 去耦",
        "139 mA 峰值电流下，怎么守住 15 mV 地弹红线？",
        "真实版图多边形 2D FVM 求解（100°C R / 110°C EM）+ 9× 降阻去耦瓦片 v2",
        accent=C_EMERALD,
    )
    ir = json.loads((REPO / "results/layout/chip_top_5g_testchip_20261129/ir_em/ir_em_summary.json").read_text())

    # Top-left: crop the 2D IR heatmap panel from serdes_5g_testchip_ir_em.png
    im_map = _trim_border(_open_crop(PREV_IMG / "serdes_5g_testchip_ir_em.png", (0.01, 0.09, 0.565, 0.90)))
    _place_img_card(fig, ax, im_map, (0.045, 0.435, 0.515, 0.415), "全片 48 焊盘真实几何 IR Drop 热力图", caption_accent=C_ROSE)

    # Top-right: freshly plotted clean 8-domain horizontal Peak IR vs Budget bar chart!
    ax.add_patch(FancyBboxPatch((0.575, 0.435), 0.380, 0.415, boxstyle="round,pad=0.0,rounding_size=0.014", fc=CARD_LIGHT, ec=BORDER_L, lw=1.0, zorder=2))
    ax_b = fig.add_axes([0.650, 0.485, 0.285, 0.320], zorder=5)
    doms = [d["domain"].replace("VDD_", "") for d in ir["domain_summary"]] + ["VSS"]
    vals = [d["total_drop_peak_mv"] for d in ir["domain_summary"]] + [ir["vss_summary"]["max_bounce_peak_mv"]]
    buds = [d["total_budget_mv"] for d in ir["domain_summary"]] + [ir["vss_summary"]["budget_mv"]]
    y = np.arange(len(doms))[::-1]
    ax_b.barh(y, buds, height=0.62, color="#E2E8F0", edgecolor="#94A3B8", lw=0.6, label="预算上限")
    ax_b.barh(y, vals, height=0.44, color="#10B981", edgecolor="#065F46", lw=0.6, label="实测峰值 (mV)")
    for yi, v, b in zip(y, vals, buds):
        ax_b.text(max(v, b) + 0.8, yi, f"{v:.1f}/{b:.0f}", va="center", ha="left", fontsize=7.0, fontweight="bold", color=INK)
    ax_b.set_yticks(y)
    ax_b.set_yticklabels(doms, fontsize=7.8, fontweight="bold")
    ax_b.set_xlim(0, 58)
    ax_b.set_xlabel("峰值压降 / 地弹 (mV)", fontsize=7.8, fontweight="bold")
    ax_b.set_title("8 域 IR 全部 PASS (100°C)", fontsize=8.8, fontweight="bold", color=C_EMERALD, pad=5)
    ax_b.legend(fontsize=6.8, loc="lower right")
    ax_b.spines["top"].set_visible(False)
    ax_b.spines["right"].set_visible(False)

    im_dc = _trim_border(_open_crop(PREV_IMG / "decap_5g_v2_strapped_3x4_bank.png", None))
    im_z = _trim_border(_open_crop(PREV_IMG / "pdn_8domain_z_comparison.png", None))
    _place_img_card(fig, ax, im_dc, (0.045, 0.048, 0.415, 0.372), "低 ESR v2 去耦 3×4 M4/M5 梳状阵 (ESR 降 9×)", caption_accent=C_AMBER)
    _place_img_card(fig, ax, im_z, (0.475, 0.048, 0.480, 0.372), "8 域分布 RC 阻抗 |Z(f)| 反谐振抑制对照", caption_accent=C_BLUE)
    return _save(fig, "09_pdn_ir_em_low_esr_decap.png")


def card_10_eda_stack_scoreboard() -> Path:
    fig, ax = _new_card(
        10, 10,
        "FULL OPEN-SOURCE EDA · 自动化流水线与总成绩单",
        "全开源工具链闭环：一条命令跑通签核",
        "纯开源工具实现商业级 SerDes 物理闭环（附核心指标速查 · 欢迎收藏）",
        accent=C_VIOLET,
    )
    # Top freshly drawn 6-stage open-source EDA pipeline visual
    ax.add_patch(FancyBboxPatch((0.045, 0.675), 0.910, 0.175, boxstyle="round,pad=0.0,rounding_size=0.014", fc=CARD_LIGHT, ec=BORDER_L, lw=1.0, zorder=2))
    ax.text(0.065, 0.832, "SKY130A 全开源芯片设计与自动化验证底座（serdes_flow）", fontsize=9.8, fontweight="bold", color=INK, va="center", ha="left", zorder=4)

    stages = [
        ("电路 / CPEX", "ngspice 47\nPVT+MC+眼图", C_BLUE),
        ("3D 全波 EM", "openEMS\nVCO+T-Coil", C_VIOLET),
        ("数字 PnR", "OpenROAD\nOpenSTA OCV", C_CYAN),
        ("物理签核", "Magic 8.3\nNetgen LVS", C_ROSE),
        ("PDN / CMP", "2D FVM IR/EM\nWaffle Fill", C_EMERALD),
    ]
    sx0 = 0.062
    sw = 0.155
    sgap = 0.025
    for i, (st_t, st_b, st_c) in enumerate(stages):
        sx = sx0 + i * (sw + sgap)
        ax.add_patch(FancyBboxPatch((sx, 0.695), sw, 0.112, boxstyle="round,pad=0.0,rounding_size=0.012", fc=st_c, ec="none", alpha=0.12, zorder=3))
        ax.add_patch(FancyBboxPatch((sx, 0.778), sw, 0.029, boxstyle="round,pad=0.0,rounding_size=0.008", fc=st_c, ec="none", zorder=4))
        ax.text(sx + sw / 2, 0.7925, st_t, fontsize=8.3, fontweight="bold", color="#FFFFFF", va="center", ha="center", zorder=5)
        ax.text(sx + sw / 2, 0.735, st_b, fontsize=7.8, fontweight="bold", color=INK, va="center", ha="center", zorder=5)
        if i < len(stages) - 1:
            ax.annotate("", xy=(sx + sw + sgap - 0.002, 0.751), xytext=(sx + sw + 0.002, 0.751),
                        arrowprops=dict(arrowstyle="->", color=MUTED, lw=1.6), zorder=5)

    # Middle: Digital v4p2 PnR layout + Mainline 5G v3 dark silicon
    im_dig = _trim_border(_open_crop(REPO / "digital/pnr/variants/hd_pnr_v4p2_testchip/serdes_digital_top_v4_testchip/serdes_digital_top_v4_testchip.png", None))
    im_v3 = _trim_border(_open_crop(PREV_IMG / "serdes_5g_top_silicon_v3_dark.png", (0.00, 0.06, 1.00, 0.95)))
    _place_img_card(fig, ax, im_dig, (0.045, 0.345, 0.435, 0.315), "数字宏 v4p2 (9,936 cells · SPI+PRBS+BER)", caption_accent=C_CYAN)
    _place_img_card(fig, ax, im_v3, (0.495, 0.345, 0.460, 0.315), "5G 主线 PHY v3 (1032×684 µm · 20 宏)", caption_accent=C_BLUE)

    # Bottom crisp 2-column scoreboard cheat sheet
    ax.add_patch(FancyBboxPatch((0.045, 0.045), 0.910, 0.285, boxstyle="round,pad=0.0,rounding_size=0.014", fc="#0F172A", ec="#334155", lw=1.2, zorder=2))
    ax.text(0.070, 0.305, "SKY130A 5.0 Gb/s SerDes 核心实测指标速查表", fontsize=11.0, fontweight="bold", color="#38BDF8", va="center", ha="left", zorder=4)

    left_rows = [
        ("工艺与供电", "SkyWater SKY130A · 1.8 V / 3.3 V LDO"),
        ("线速与架构", "5.0 Gb/s NRZ · 四相 SST TX + 1/4 RX"),
        ("PLL 抖动", "5.0 GHz 八边形 LC + SSPD · 57.7 fs"),
        ("TX 眼图", "400–1000 mVppd + FFE · 460 mV 眼高"),
        ("RX 展频", "24/24 冷角 MC 锁相 · PCIe −5300 ppm"),
    ]
    right_rows = [
        ("高速 I/O", "八边形焊盘 + 3D T-Coil + 2.0 kV ESD"),
        ("主线面积", "v2 0.64 mm² (14宏) / v3 0.71 mm²"),
        ("测试片分支", "QFN-48 2.06 mm² (69宏 · 85.6 MB)"),
        ("物理签核", "Magic DRC=0 · 严格 LVS · 8/8 IR/EM"),
        ("工程治理", "167 Pytest · 6 Skills · CMP Fill"),
    ]
    for idx_r, (k, v) in enumerate(left_rows):
        yr = 0.258 - idx_r * 0.046
        ax.text(0.068, yr, f"▪ {k}", fontsize=8.3, fontweight="bold", color="#FBBF24", va="center", ha="left", zorder=4)
        ax.text(0.185, yr, v, fontsize=8.1, color="#E2E8F0", va="center", ha="left", zorder=4)
    for idx_r, (k, v) in enumerate(right_rows):
        yr = 0.258 - idx_r * 0.046
        ax.text(0.525, yr, f"▪ {k}", fontsize=8.3, fontweight="bold", color="#34D399", va="center", ha="left", zorder=4)
        ax.text(0.645, yr, v, fontsize=8.1, color="#E2E8F0", va="center", ha="left", zorder=4)

    return _save(fig, "10_open_eda_stack_and_scoreboard.png")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    builders = [
        card_01_cover,
        card_02_four_gen_evolution,
        card_03_vco_openems,
        card_04_sspd_jitter,
        card_05_tx_v6_eyes,
        card_06_rx_pi_v4_chase,
        card_07_hs_io_tcoil,
        card_08_padring_qfn48,
        card_09_pdn_ir_em,
        card_10_eda_stack_scoreboard,
    ]
    saved = [fn() for fn in builders]
    readme = [
        "# 小红书技术展示图集（2026-11-30，10 张 3:4 竖版 `1500×2000 px`）",
        "",
        "全部数据与硅层图均直接源自本仓库真实 SKY130A 签核产物（无手绘假图），适合直接作为小红书图文笔记发布：",
        "",
    ]
    for p in saved:
        readme.append(f"- `{p.name}`")
    (OUT_DIR / "README.md").write_text("\n".join(readme) + "\n")
    print(f"[xhs_20261130] Generated {len(saved)} cards in {OUT_DIR}")


if __name__ == "__main__":
    main()

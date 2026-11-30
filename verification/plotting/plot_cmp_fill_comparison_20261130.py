"""Compose before/after SKY130A CMP Waffle Fill engineering comparison boards.

Reads the real Magic 70 um density JSON receipts and KLayout native polygon
renders under `results/layout/cmp_fill_testchip_20261130/` and produces:
  1. `cmp_fill_before_after_dashboard.png`  — Full-die before/after + fill-only + 8-layer density chart
  2. `cmp_fill_micro_inspection.png`        — VCO fillblock boundary & HS I/O T-Coil forensic zoom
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
BASE = REPO / "results/layout/cmp_fill_testchip_20261130"
REND = BASE / "renders"

plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

BG = "#0B1120"
CARD = "#111A2E"
BORDER = "#24324D"
INK = "#F8FAFC"
MUTED = "#94A3B8"


def _place_img(fig: plt.Figure, ax_bg: plt.Axes, img_path: Path, box: tuple[float, float, float, float], title: str, accent: str) -> None:
    x, y, w, h = box
    ax_bg.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.0,rounding_size=0.012", fc=CARD, ec=BORDER, lw=1.1, zorder=2))
    cap_h = 0.036
    ax_bg.add_patch(FancyBboxPatch((x + 0.009, y + h - cap_h + 0.008), 0.005, cap_h - 0.014, boxstyle="round,pad=0.0,rounding_size=0.002", fc=accent, ec="none", zorder=4))
    ax_bg.text(x + 0.020, y + h - cap_h / 2.0 + 0.001, title, fontsize=10.2, fontweight="bold", color=INK, va="center", ha="left", zorder=4)

    im = Image.open(img_path).convert("RGB")
    pad = 0.008
    ix, iy = x + pad, y + pad
    iw, ih = w - 2 * pad, h - cap_h - 2 * pad
    fig_aspect = fig.get_figwidth() / fig.get_figheight()
    img_ratio = im.width / im.height
    box_ratio = (iw * fig_aspect) / ih
    if img_ratio > box_ratio:
        dw = iw
        dh = (iw * fig_aspect) / img_ratio
    else:
        dh = ih
        dw = (ih * img_ratio) / fig_aspect
    ox = ix + 0.5 * (iw - dw)
    oy = iy + 0.5 * (ih - dh)
    ax_im = fig.add_axes([ox, oy, dw, dh], zorder=5)
    ax_im.imshow(im, interpolation="lanczos")
    ax_im.axis("off")


def build_dashboard() -> Path:
    pre = json.loads((BASE / "pre_density/density_summary.json").read_text())
    post = json.loads((BASE / "post_density/density_summary.json").read_text())

    fig = plt.figure(figsize=(16.0, 11.6), dpi=160, facecolor=BG)
    ax = fig.add_axes([0, 0, 1, 1], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    ax.text(0.028, 0.962, "SKY130A 全片真实 CMP Waffle Fill 实测对比（serdes_5g_testchip_pdk · 1634×1259 µm）", fontsize=16.5, fontweight="bold", color=INK, va="center")
    ax.text(0.028, 0.928, "官方 sky130A-GDS.tech wafflefill(tiled) 8 层自动填充（82 MB → 340 MB） · 432 个 70×70 µm 官方滑窗密度复检：0/8 → 7/8 PASS", fontsize=10.6, color=MUTED, va="center")

    _place_img(fig, ax, REND / "before_full.png", (0.025, 0.480, 0.465, 0.425), "1) 填充前原始 GDS（82 MB · 0/8 层通过 · 外围沟道大片裸露）", "#FB7185")
    _place_img(fig, ax, REND / "after_full.png", (0.510, 0.480, 0.465, 0.425), "2) 填充后合片 GDS（340 MB · 7/8 层 PASS · 金属/FOM/LI1 全部达标）", "#34D399")
    _place_img(fig, ax, REND / "fill_only_full.png", (0.025, 0.032, 0.465, 0.425), "3) 独立填充层透视（258 MB · 清晰可见 48 焊盘 + VCO + CTLE 禁填窗）", "#38BDF8")

    # 4) Bottom-right: 8-layer SKY130A CMP density before vs after bar chart
    ax.add_patch(FancyBboxPatch((0.510, 0.032), 0.465, 0.425, boxstyle="round,pad=0.0,rounding_size=0.012", fc=CARD, ec=BORDER, lw=1.1, zorder=2))
    ax.add_patch(FancyBboxPatch((0.519, 0.429), 0.005, 0.022, boxstyle="round,pad=0.0,rounding_size=0.002", fc="#FBBF24", ec="none", zorder=4))
    ax.text(0.530, 0.440, "4) 8 层 70 µm 官方滑窗密度实测对比（绿带 = SkyWater 合格窗）", fontsize=10.2, fontweight="bold", color=INK, va="center", zorder=4)

    ax_p = fig.add_axes([0.558, 0.088, 0.398, 0.312], facecolor="#0F172A", zorder=5)
    layers = ["FOM", "POLY", "LI1", "MET1", "MET2", "MET3", "MET4", "MET5"]
    v_pre = [pre["global_density_pct"][k] for k in layers]
    v_post = [post["global_density_pct"][k] for k in layers]
    bounds = {k: (post["layer_status"][k]["min_pct"], post["layer_status"][k]["max_pct"]) for k in layers}

    x = np.arange(len(layers))
    w = 0.35
    # Shaded SkyWater official acceptance bands per layer
    for i, k in enumerate(layers):
        lo, hi = bounds[k]
        ax_p.fill_between([i - 0.45, i + 0.45], lo, hi, color="#10B981", alpha=0.16, zorder=1)
        ax_p.plot([i - 0.42, i + 0.42], [lo, lo], color="#34D399", ls="--", lw=1.1, zorder=2)
        ax_p.plot([i - 0.42, i + 0.42], [hi, hi], color="#34D399", ls=":", lw=0.9, alpha=0.75, zorder=2)

    b1 = ax_p.bar(x - w / 2, v_pre, w, label="填充前 (0/8 PASS)", color="#F43F5E", edgecolor="#881337", lw=0.8, zorder=3)
    post_cols = ["#10B981" if post["layer_status"][k]["in_range"] else "#F59E0B" for k in layers]
    b2 = ax_p.bar(x + w / 2, v_post, w, label="Waffle Fill 后 (7/8 PASS, POLY 差 0.44%)", color=post_cols, edgecolor="#064E3B", lw=0.8, zorder=3)

    for bar, v in zip(b1, v_pre):
        ax_p.text(bar.get_x() + bar.get_width() / 2, v + 1.3, f"{v:.1f}", ha="center", va="bottom", fontsize=7.6, fontweight="bold", color="#FDA4AF", zorder=5)
    for bar, v, k in zip(b2, v_post, layers):
        col = "#6EE7B7" if post["layer_status"][k]["in_range"] else "#FDE68A"
        ax_p.text(bar.get_x() + bar.get_width() / 2, v + 1.3, f"{v:.1f}%", ha="center", va="bottom", fontsize=7.8, fontweight="bold", color=col, zorder=5)

    ax_p.set_xticks(x)
    ax_p.set_xticklabels(layers, fontsize=9.2, fontweight="bold", color=INK)
    ax_p.set_ylabel("全局金属 / 硅层密度 (%)", fontsize=9.2, fontweight="bold", color=INK)
    ax_p.set_ylim(0, 84)
    ax_p.tick_params(colors=INK, labelsize=8.6)
    ax_p.grid(axis="y", ls=":", color="#334155", alpha=0.6)
    ax_p.spines["top"].set_visible(False)
    ax_p.spines["right"].set_visible(False)
    ax_p.spines["left"].set_color("#475569")
    ax_p.spines["bottom"].set_color("#475569")
    leg = ax_p.legend(loc="upper left", fontsize=8.3, facecolor="#1E293B", edgecolor="#334155", labelcolor=INK)
    for txt in leg.get_texts():
        txt.set_color(INK)

    out = REND / "cmp_fill_before_after_dashboard.png"
    fig.savefig(out, dpi=160, facecolor=BG)
    plt.close(fig)
    print(f"Saved {out} ({out.stat().st_size / 1024:.0f} KB)")
    return out


def build_micro_board() -> Path:
    fig = plt.figure(figsize=(16.0, 11.4), dpi=160, facecolor=BG)
    ax = fig.add_axes([0, 0, 1, 1], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    ax.text(0.028, 0.962, "CMP Waffle Fill 微距物理实拍：fillblock 保护验证与实测暴露的 2 处真实流片细节", fontsize=16.0, fontweight="bold", color=INK, va="center")
    ax.text(0.028, 0.928, "粉=MET5FILL · 黄=MET4FILL · 绿=MET3FILL · 蓝=MET1/2FILL · 青=FOMFILL · 橙小点=POLYFILL（KLayout 原生多边形直出）", fontsize=10.4, color=MUTED, va="center")

    _place_img(fig, ax, REND / "before_vco_closeup.png", (0.025, 0.480, 0.465, 0.425), "A) 5 GHz 八边形 LC-VCO 填充前原貌", "#94A3B8")
    _place_img(fig, ax, REND / "after_vco_closeup.png", (0.510, 0.480, 0.465, 0.425), "B) LC-VCO 填充后：fillblock 100% 拦住全部金属层 (LI1/M1–M5)", "#34D399")
    _place_img(fig, ax, REND / "after_waffle_micro.png", (0.025, 0.032, 0.465, 0.425), "C) VCO 禁填边界微距：金属方格齐边截断（内部仅浮空 FOM/POLY 岛）", "#38BDF8")
    _place_img(fig, ax, REND / "after_hsio_closeup.png", (0.510, 0.032, 0.465, 0.425), "D) 实测抓虫：八边形焊盘已保护，但上方 5G T-Coil 漏加 fillblock 进金属！", "#F59E0B")

    out = REND / "cmp_fill_micro_inspection.png"
    fig.savefig(out, dpi=160, facecolor=BG)
    plt.close(fig)
    print(f"Saved {out} ({out.stat().st_size / 1024:.0f} KB)")
    return out


def main() -> None:
    build_dashboard()
    build_micro_board()


if __name__ == "__main__":
    main()

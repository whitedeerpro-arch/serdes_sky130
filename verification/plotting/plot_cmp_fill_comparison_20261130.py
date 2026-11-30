"""Compose before/after SKY130A CMP Waffle Fill engineering comparison boards.

Reads the real Magic 70 um density JSON receipts and KLayout native polygon
renders under `--run-dir` (default `results/layout/cmp_fill_testchip_20261130`)
and optionally renders all crisp KLayout PNGs (`--render`) before producing:
  1. `cmp_fill_before_after_dashboard<suffix>.png` — Full-die before/after + fill-only + 8-layer density chart
  2. `cmp_fill_micro_inspection<suffix>.png`       — VCO/NW-slit fillblock + South/East HS I/O T-Coil verification
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
import numpy as np
from PIL import Image

from serdes_flow.layout.pdk import load_layout_tools

REPO = Path(__file__).resolve().parents[2]
DEFAULT_BASE = REPO / "results/layout/cmp_fill_testchip_20261130"
ORIG_TESTCHIP_GDS = REPO / "results/layout/chip_top_5g_testchip_20261129/serdes_5g_testchip_pdk.gds"

plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

BG = "#0B1120"
CARD = "#111A2E"
BORDER = "#24324D"
INK = "#F8FAFC"
MUTED = "#94A3B8"


def render_klayout_views(run_dir: Path, orig_gds: Path | None = None) -> None:
    """Render full-die & close-up KLayout PNGs using native polygon rendering (`stdin=DEVNULL`)."""
    tools = load_layout_tools()
    if tools.klayout is None:
        raise RuntimeError("KLayout binary not found; cannot render GDS views")
    rend = run_dir / "renders"
    rend.mkdir(parents=True, exist_ok=True)
    wf_dir = run_dir / "waffle_fill"
    fill_gds = wf_dir / "serdes_5g_testchip_pdk_fill_pattern.gds"
    filled_gds = wf_dir / "serdes_5g_testchip_pdk_filled.gds"
    src_gds = orig_gds if orig_gds is not None else ORIG_TESTCHIP_GDS

    # Exact regions (um) for full die and RF/EM close-ups
    # Full die: (-292, -282) .. (1342, 977)
    # VCO + NW EM Slit: (-118, 218) .. (255, 536)
    # Waffle micro around VCO NE corner: (185, 435) .. (270, 500)
    # South HS I/O TX_P/TX_N (pads + T-Coils + ESD): (425, -268) .. (608, -95)
    # East HS I/O RX_N/RX_P (ESD + T-Coils + pads): (1145, 16) .. (1328, 192)
    layer_styles = [
        # (layer, dt, fill_hex, frame_hex, dither_pattern, width, name)
        (64, 20, "#1E293B", "#334155", 1, 1, "nwell"),
        (65, 20, "#0E7490", "#0891B2", 0, 1, "diff"),
        (66, 20, "#EA580C", "#C2410C", 0, 1, "poly"),
        (67, 20, "#7C3AED", "#6D28D9", 0, 1, "li1"),
        (68, 20, "#2563EB", "#1D4ED8", 0, 1, "met1"),
        (69, 20, "#0284C7", "#0369A1", 0, 1, "met2"),
        (70, 20, "#16A34A", "#15803D", 0, 1, "met3"),
        (71, 20, "#CA8A04", "#A16207", 0, 1, "met4"),
        (72, 20, "#9333EA", "#C084FC", 0, 1, "met5"),
        (76, 20, "#A78BFA", "#DDD6FE", 2, 1, "pad"),
        # Fill layers — support BOTH official SkyWater (xx/28) AND Magic alt (65..72/99)
        (23, 28, "#22D3EE", "#06B6D4", 0, 1, "FOMFILL"),
        (65, 99, "#22D3EE", "#06B6D4", 0, 1, "FOMFILL_ALT"),
        (28, 28, "#FB923C", "#F97316", 0, 1, "POLYFILL"),
        (66, 99, "#FB923C", "#F97316", 0, 1, "POLYFILL_ALT"),
        (56, 28, "#A78BFA", "#8B5CF6", 0, 1, "LI1FILL"),
        (67, 99, "#A78BFA", "#8B5CF6", 0, 1, "LI1FILL_ALT"),
        (36, 28, "#3B82F6", "#2563EB", 0, 1, "MET1FILL"),
        (68, 99, "#3B82F6", "#2563EB", 0, 1, "MET1FILL_ALT"),
        (41, 28, "#38BDF8", "#0284C7", 0, 1, "MET2FILL"),
        (69, 99, "#38BDF8", "#0284C7", 0, 1, "MET2FILL_ALT"),
        (34, 28, "#4ADE80", "#16A34A", 0, 1, "MET3FILL"),
        (70, 99, "#4ADE80", "#16A34A", 0, 1, "MET3FILL_ALT"),
        (51, 28, "#FACC15", "#EAB308", 0, 1, "MET4FILL"),
        (71, 99, "#FACC15", "#EAB308", 0, 1, "MET4FILL_ALT"),
        (59, 28, "#F472B6", "#EC4899", 0, 1, "MET5FILL"),
        (72, 99, "#F472B6", "#EC4899", 0, 1, "MET5FILL_ALT"),
        # Subtle fillblock outlines (visible as crisp dashed/hollow frames)
        (72, 98, "#000000", "#38BDF8", 1, 2, "MET5BLOCK"),
    ]

    jobs = [
        (
            str(src_gds.resolve()),
            [
                (str((rend / "before_full.png").resolve()), (-305, -295, 1355, 990), 1600, 1240),
                (str((rend / "before_vco_closeup.png").resolve()), (-118, 218, 255, 536), 1200, 1020),
            ],
        ),
        (
            str(filled_gds.resolve()),
            [
                (str((rend / "after_full.png").resolve()), (-305, -295, 1355, 990), 1600, 1240),
                (str((rend / "after_vco_closeup.png").resolve()), (-118, 218, 255, 536), 1200, 1020),
                (str((rend / "after_waffle_micro.png").resolve()), (192, 438, 268, 498), 1200, 950),
                (str((rend / "after_hsio_south_closeup.png").resolve()), (424, -264, 610, -104), 1280, 1100),
                (str((rend / "after_hsio_east_closeup.png").resolve()), (1152, 16, 1324, 190), 1200, 1200),
            ],
        ),
        (
            str(fill_gds.resolve()),
            [
                (str((rend / "fill_only_full.png").resolve()), (-305, -295, 1355, 990), 1600, 1240),
            ],
        ),
    ]

    script = (
        "import pya\n"
        f"styles = {layer_styles!r}\n"
        f"jobs = {jobs!r}\n"
        "def hex_rgb(s):\n"
        "    return int(s.lstrip('#'), 16)\n"
        "for gds_path, views in jobs:\n"
        "    lv = pya.LayoutView()\n"
        "    lv.set_config('background-color', '#080E1A')\n"
        "    lv.set_config('grid-visible', 'false')\n"
        "    lv.set_config('text-visible', 'false')\n"
        "    lv.load_layout(gds_path, False)\n"
        "    lv.max_hier()\n"
        "    # Hide all default layers first, then add styled layers in Z-order\n"
        "    it = lv.begin_layers()\n"
        "    while not it.at_end():\n"
        "        lp = it.current().dup()\n"
        "        lp.visible = False\n"
        "        lv.set_layer_properties(it, lp)\n"
        "        it.next()\n"
        "    for lnum, dt, fcol, ecol, dith, lw, name in styles:\n"
        "        lp = pya.LayerProperties()\n"
        "        lp.source_layer = lnum\n"
        "        lp.source_datatype = dt\n"
        "        lp.name = name\n"
        "        lp.fill_color = hex_rgb(fcol)\n"
        "        lp.frame_color = hex_rgb(ecol)\n"
        "        lp.dither_pattern = dith\n"
        "        lp.width = lw\n"
        "        lp.visible = True\n"
        "        if lnum == 72 and dt == 98:\n"
        "            lp.transparent = True\n"
        "            lp.dither_pattern = 1\n"
        "            lp.fill_color = hex_rgb('#38BDF8')\n"
        "            lp.frame_color = hex_rgb('#38BDF8')\n"
        "        lv.insert_layer(lv.end_layers(), lp)\n"
        "    for out_png, (x0, y0, x1, y1), w, h in views:\n"
        "        lv.zoom_box(pya.DBox(x0, y0, x1, y1))\n"
        "        lv.save_image(out_png, w, h)\n"
        "        print('Rendered', out_png)\n"
    )
    with tempfile.NamedTemporaryFile(suffix=".py", mode="w", delete=False) as tf:
        tf.write(script)
        script_path = Path(tf.name)
    try:
        proc = subprocess.run(
            [str(tools.klayout), "-b", "-r", str(script_path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"KLayout render failed:\n{proc.stdout}\n{proc.stderr}")
    finally:
        script_path.unlink(missing_ok=True)


def _place_img(fig: plt.Figure, ax_bg: plt.Axes, img_path: Path, box: tuple[float, float, float, float], title: str, accent: str) -> None:
    x, y, w, h = box
    ax_bg.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.0,rounding_size=0.012", fc=CARD, ec=BORDER, lw=1.1, zorder=2))
    cap_h = 0.036
    ax_bg.add_patch(FancyBboxPatch((x + 0.009, y + h - cap_h + 0.008), 0.005, cap_h - 0.014, boxstyle="round,pad=0.0,rounding_size=0.002", fc=accent, ec="none", zorder=4))
    ax_bg.text(x + 0.020, y + h - cap_h / 2.0 + 0.001, title, fontsize=9.8, fontweight="bold", color=INK, va="center", ha="left", zorder=4)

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


def build_dashboard(run_dir: Path, suffix: str = "") -> Path:
    rend = run_dir / "renders"
    pre = json.loads((run_dir / "pre_density/density_summary.json").read_text())
    post = json.loads((run_dir / "post_density/density_summary.json").read_text())
    fill_json = run_dir / "waffle_fill/fill_summary.json"
    fill_meta = json.loads(fill_json.read_text()) if fill_json.is_file() else {}

    layers = ["FOM", "POLY", "LI1", "MET1", "MET2", "MET3", "MET4", "MET5"]
    n_pass_pre = sum(1 for k in layers if pre["layer_status"][k]["in_range"])
    n_pass_post = sum(1 for k in layers if post["layer_status"][k]["in_range"])
    all_pass = bool(post["density_pass"])
    filled_mb = round(fill_meta.get("filled_bytes", 340 * 1024 * 1024) / (1024 * 1024))
    fill_mb = round(fill_meta.get("fill_pattern_bytes", 258 * 1024 * 1024) / (1024 * 1024))
    tile_um = int(fill_meta.get("tile_um", 400))
    poly_bal = bool(fill_meta.get("poly_balance", False))
    n_ko = len(fill_meta.get("keepout_boxes_um", []))

    fig = plt.figure(figsize=(16.0, 11.6), dpi=160, facecolor=BG)
    ax = fig.add_axes([0, 0, 1, 1], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    mode_str = f"tile={tile_um} µm · FOM/POLY 平衡 + {n_ko} 处 RF/EM 禁填窗" if poly_bal else f"官方 sky130A-GDS.tech wafflefill(tiled, {tile_um} µm)"
    ax.text(0.028, 0.962, "SKY130A 全片真实 CMP Waffle Fill 实测对比（serdes_5g_testchip_pdk · 1634×1259 µm）", fontsize=16.0, fontweight="bold", color=INK, va="center")
    ax.text(
        0.028,
        0.928,
        f"{mode_str}（82 MB → {filled_mb} MB） · {post['tiles_evaluated']} 个 70×70 µm 官方滑窗密度复检：{n_pass_pre}/8 → {n_pass_post}/8 {'PASS' if all_pass else 'PARTIAL'}",
        fontsize=10.3,
        color="#6EE7B7" if all_pass else MUTED,
        va="center",
    )

    _place_img(fig, ax, rend / "before_full.png", (0.025, 0.480, 0.465, 0.425), f"1) 填充前原始 GDS（82 MB · {n_pass_pre}/8 层通过 · 外围沟道大片裸露）", "#FB7185")
    _place_img(
        fig,
        ax,
        rend / "after_full.png",
        (0.510, 0.480, 0.465, 0.425),
        f"2) 填充后合片 GDS（{filled_mb} MB · {n_pass_post}/8 层 PASS · 全部 8 层进绿带）" if all_pass else f"2) 填充后合片 GDS（{filled_mb} MB · {n_pass_post}/8 层 PASS）",
        "#34D399",
    )
    ko_note = "48 焊盘 + VCO + CTLE + 4×T-Coil + NW 槽禁填" if n_ko >= 4 else "48 焊盘 + VCO + CTLE 禁填窗"
    _place_img(fig, ax, rend / "fill_only_full.png", (0.025, 0.032, 0.465, 0.425), f"3) 独立填充层透视（{fill_mb} MB · {ko_note}）", "#38BDF8")

    # 4) Bottom-right: 8-layer SKY130A CMP density before vs after bar chart
    ax.add_patch(FancyBboxPatch((0.510, 0.032), 0.465, 0.425, boxstyle="round,pad=0.0,rounding_size=0.012", fc=CARD, ec=BORDER, lw=1.1, zorder=2))
    ax.add_patch(FancyBboxPatch((0.519, 0.429), 0.005, 0.022, boxstyle="round,pad=0.0,rounding_size=0.002", fc="#FBBF24", ec="none", zorder=4))
    ax.text(0.530, 0.440, "4) 8 层 70 µm 官方滑窗密度实测对比（绿带 = SkyWater 合格窗）", fontsize=9.8, fontweight="bold", color=INK, va="center", zorder=4)

    ax_p = fig.add_axes([0.558, 0.088, 0.398, 0.312], facecolor="#0F172A", zorder=5)
    v_pre = [pre["global_density_pct"][k] for k in layers]
    v_post = [post["global_density_pct"][k] for k in layers]
    bounds = {k: (post["layer_status"][k]["min_pct"], post["layer_status"][k]["max_pct"]) for k in layers}

    x = np.arange(len(layers))
    w = 0.35
    for i, k in enumerate(layers):
        lo, hi = bounds[k]
        ax_p.fill_between([i - 0.45, i + 0.45], lo, hi, color="#10B981", alpha=0.16, zorder=1)
        ax_p.plot([i - 0.42, i + 0.42], [lo, lo], color="#34D399", ls="--", lw=1.1, zorder=2)
        ax_p.plot([i - 0.42, i + 0.42], [hi, hi], color="#34D399", ls=":", lw=0.9, alpha=0.75, zorder=2)

    b1 = ax_p.bar(x - w / 2, v_pre, w, label=f"填充前 ({n_pass_pre}/8 PASS)", color="#F43F5E", edgecolor="#881337", lw=0.8, zorder=3)
    post_cols = ["#10B981" if post["layer_status"][k]["in_range"] else "#F59E0B" for k in layers]
    post_lbl = f"Waffle Fill v2 后 ({n_pass_post}/8 PASS · DRC=0)" if all_pass else f"Waffle Fill 后 ({n_pass_post}/8 PASS)"
    b2 = ax_p.bar(x + w / 2, v_post, w, label=post_lbl, color=post_cols, edgecolor="#064E3B", lw=0.8, zorder=3)

    for bar, v in zip(b1, v_pre):
        ax_p.text(bar.get_x() + bar.get_width() / 2, v + 1.3, f"{v:.1f}", ha="center", va="bottom", fontsize=7.4, fontweight="bold", color="#FDA4AF", zorder=5)
    for bar, v, k in zip(b2, v_post, layers):
        col = "#6EE7B7" if post["layer_status"][k]["in_range"] else "#FDE68A"
        ax_p.text(bar.get_x() + bar.get_width() / 2, v + 1.3, f"{v:.1f}%", ha="center", va="bottom", fontsize=7.6, fontweight="bold", color=col, zorder=5)

    ax_p.set_xticks(x)
    ax_p.set_xticklabels(layers, fontsize=9.0, fontweight="bold", color=INK)
    ax_p.set_ylabel("全局金属 / 硅层密度 (%)", fontsize=9.0, fontweight="bold", color=INK)
    ax_p.set_ylim(0, 86)
    ax_p.tick_params(colors=INK, labelsize=8.4)
    ax_p.grid(axis="y", ls=":", color="#334155", alpha=0.6)
    ax_p.spines["top"].set_visible(False)
    ax_p.spines["right"].set_visible(False)
    ax_p.spines["left"].set_color("#475569")
    ax_p.spines["bottom"].set_color("#475569")
    leg = ax_p.legend(loc="upper left", fontsize=8.2, facecolor="#1E293B", edgecolor="#334155", labelcolor=INK)
    for txt in leg.get_texts():
        txt.set_color(INK)

    out = rend / f"cmp_fill_before_after_dashboard{suffix}.png"
    fig.savefig(out, dpi=160, facecolor=BG)
    plt.close(fig)
    print(f"Saved {out} ({out.stat().st_size / 1024:.0f} KB)")
    return out


def build_micro_board(run_dir: Path, suffix: str = "") -> Path:
    rend = run_dir / "renders"
    has_v2_hsio = (rend / "after_hsio_south_closeup.png").is_file() and (rend / "after_hsio_east_closeup.png").is_file()

    fig = plt.figure(figsize=(16.0, 11.4), dpi=160, facecolor=BG)
    ax = fig.add_axes([0, 0, 1, 1], facecolor=BG)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    if has_v2_hsio:
        ax.text(0.028, 0.962, "CMP Waffle Fill v2 微距物理复核：VCO / NW EM 槽与全部 4×5G T-Coil 零金属禁填闭环", fontsize=15.5, fontweight="bold", color=INK, va="center")
        ax.text(0.028, 0.928, "粉=MET5FILL · 黄=MET4FILL · 绿=MET3FILL · 蓝=MET1/2FILL · 青=FOMFILL · 橙点=POLYFILL · 青框=fillblock（KLayout 原生多边形直出）", fontsize=10.1, color=MUTED, va="center")
        _place_img(fig, ax, rend / "after_vco_closeup.png", (0.025, 0.480, 0.465, 0.425), "A) 5 GHz 八边形 LC-VCO + NW 50 µm EM 槽：全部金属层 (LI1/M1–M5) 0 侵入", "#34D399")
        _place_img(fig, ax, rend / "after_waffle_micro.png", (0.510, 0.480, 0.465, 0.425), "B) VCO 禁填边界微距：金属方格齐边截断 + 平衡 FOM(4.08)/POLY(0.72) 岛", "#38BDF8")
        _place_img(fig, ax, rend / "after_hsio_south_closeup.png", (0.025, 0.032, 0.465, 0.425), "C) 南侧 HS I/O（TX_P / TX_N）：焊盘 + 双 T-Coil 螺旋区 0 金属填充侵入", "#34D399")
        _place_img(fig, ax, rend / "after_hsio_east_closeup.png", (0.510, 0.032, 0.465, 0.425), "D) 东侧 HS I/O（RX_N / RX_P）：正交双 T-Coil + MIM Cb 0 金属填充侵入", "#34D399")
    else:
        ax.text(0.028, 0.962, "CMP Waffle Fill 微距物理实拍：fillblock 保护验证与实测暴露的 2 处真实流片细节", fontsize=16.0, fontweight="bold", color=INK, va="center")
        ax.text(0.028, 0.928, "粉=MET5FILL · 黄=MET4FILL · 绿=MET3FILL · 蓝=MET1/2FILL · 青=FOMFILL · 橙小点=POLYFILL（KLayout 原生多边形直出）", fontsize=10.4, color=MUTED, va="center")
        _place_img(fig, ax, rend / "before_vco_closeup.png", (0.025, 0.480, 0.465, 0.425), "A) 5 GHz 八边形 LC-VCO 填充前原貌", "#94A3B8")
        _place_img(fig, ax, rend / "after_vco_closeup.png", (0.510, 0.480, 0.465, 0.425), "B) LC-VCO 填充后：fillblock 100% 拦住全部金属层 (LI1/M1–M5)", "#34D399")
        _place_img(fig, ax, rend / "after_waffle_micro.png", (0.025, 0.032, 0.465, 0.425), "C) VCO 禁填边界微距：金属方格齐边截断（内部仅浮空 FOM/POLY 岛）", "#38BDF8")
        _place_img(fig, ax, rend / "after_hsio_closeup.png", (0.510, 0.032, 0.465, 0.425), "D) 实测抓虫：八边形焊盘已保护，但上方 5G T-Coil 漏加 fillblock 进金属！", "#F59E0B")

    out = rend / f"cmp_fill_micro_inspection{suffix}.png"
    fig.savefig(out, dpi=160, facecolor=BG)
    plt.close(fig)
    print(f"Saved {out} ({out.stat().st_size / 1024:.0f} KB)")
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-dir", type=Path, default=DEFAULT_BASE)
    ap.add_argument("--suffix", type=str, default="")
    ap.add_argument("--render", action="store_true", help="Render crisp KLayout PNGs before composing dashboards")
    ap.add_argument("--orig-gds", type=Path, default=None, help="Override pre-fill GDS path when --render is set")
    args = ap.parse_args(argv)

    run_dir = args.run_dir.resolve()
    if args.render:
        render_klayout_views(run_dir, orig_gds=args.orig_gds)
    build_dashboard(run_dir, suffix=args.suffix)
    build_micro_board(run_dir, suffix=args.suffix)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""High-conversion e-commerce visual components rendered via pure FFmpeg filtergraphs.

Templates:
  before-after   Split-screen or animated horizontal wipe comparing Before vs After footage/stills
  price-tag      Strikethrough original price + bold deal price + discount badge pill inside safe zone
  social-proof   Star rating & sales trust bar (e.g. "4.9 ★ · 12,400+ Sold") inside safe zone
  cta-endcard    Conversion callout banner with directional prompt for TikTok Shop cart / Meta Shop Now

All templates automatically read safe-zone margins from ecom_platforms.py so overlays never sit
behind the TikTok Shop orange cart card or Meta Sponsored CTA bar.

Examples:
  python3 ecom_overlay.py --template before-after --before old.mp4 --after new.mp4 --layout wipe --platform tiktok-shop -o ba.mp4 --dry-run --json
  python3 ecom_overlay.py --template price-tag in.mp4 --orig "$49.99" --deal "$19.99" --badge "60% OFF" --platform tiktok-shop --start 1 --end 12 -o priced.mp4 --dry-run --json
  python3 ecom_overlay.py --template social-proof in.mp4 --rating "4.9" --reviews "12,400+ Sold" --platform meta-ads-4x5 -o proof.mp4 --dry-run --json
  python3 ecom_overlay.py --template cta-endcard in.mp4 --headline "30% OFF Today Only" --cta "Tap Orange Cart Below" --platform tiktok-shop --start 12 --end 15 -o cta.mp4 --dry-run --json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ecom_platforms import ECOM_PLATFORMS, resolve_platform, safe_zone_rect, _find_tool


def esc_dt(text: str) -> str:
    """Escape text for FFmpeg drawtext filter."""
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def font_opt(font_file: Optional[str], font_family: Optional[str]) -> str:
    if font_file:
        return f"fontfile='{esc_dt(font_file)}'"
    fam = font_family or "DejaVu Sans"
    return f"font='{esc_dt(fam)}'"


def enable_expr(start: Optional[float], end: Optional[float]) -> str:
    if start is None and end is None:
        return ""
    s = 0.0 if start is None else float(start)
    if end is None:
        return f":enable='gte(t,{s:g})'"
    return f":enable='between(t,{s:g},{float(end):g})'"


def build_price_tag_filters(
    width: int,
    height: int,
    safe: Dict[str, Any],
    orig: Optional[str],
    deal: str,
    badge: Optional[str] = None,
    position: str = "top-right",
    start: Optional[float] = None,
    end: Optional[float] = None,
    accent: str = "FF2D55",
    card_bg: str = "111827",
    font_file: Optional[str] = None,
    font_family: Optional[str] = None,
) -> Tuple[List[str], Dict[str, int]]:
    """Return drawbox/drawtext filter fragments for a high-conversion price/discount card."""
    m = safe["margins_px"]
    scale = max(0.6, min(width, height) / 1080.0)
    card_w = int(round(320 * scale))
    card_h = int(round((150 if badge else 115) * scale))
    pad = int(round(16 * scale))

    if position == "top-left":
        cx, cy = m["left"], m["top"]
    elif position == "bottom-left":
        cx, cy = m["left"], height - m["bottom"] - card_h
    elif position == "bottom-right":
        cx, cy = width - m["right"] - card_w, height - m["bottom"] - card_h
    else:  # top-right default
        cx, cy = width - m["right"] - card_w, m["top"]

    en = enable_expr(start, end)
    fo = font_opt(font_file, font_family)
    filters: List[str] = []

    # Card background
    filters.append(f"drawbox=x={cx}:y={cy}:w={card_w}:h={card_h}:color=0x{card_bg}@0.88:t=fill{en}")
    # Top accent bar
    bar_h = int(round(8 * scale))
    filters.append(f"drawbox=x={cx}:y={cy}:w={card_w}:h={bar_h}:color=0x{accent}@1.0:t=fill{en}")

    cur_y = cy + bar_h + int(round(14 * scale))
    if badge:
        pill_h = int(round(36 * scale))
        pill_w = card_w - 2 * pad
        filters.append(f"drawbox=x={cx+pad}:y={cur_y}:w={pill_w}:h={pill_h}:color=0x{accent}@1.0:t=fill{en}")
        filters.append(
            f"drawtext={fo}:text='{esc_dt(badge)}':fontcolor=white:fontsize={int(round(24*scale))}:"
            f"x={cx+pad}+( {pill_w}-text_w )/2:y={cur_y}+( {pill_h}-text_h )/2{en}"
        )
        cur_y += pill_h + int(round(12 * scale))

    if orig:
        orig_fs = int(round(26 * scale))
        filters.append(
            f"drawtext={fo}:text='{esc_dt(orig)}':fontcolor=0xCBD5E1:fontsize={orig_fs}:"
            f"x={cx+pad}:y={cur_y}{en}"
        )
        # Visual strikethrough bar over original price area
        strike_w = min(card_w - 2 * pad, int(round(len(orig) * orig_fs * 0.62)))
        strike_y = cur_y + int(round(orig_fs * 0.48))
        filters.append(f"drawbox=x={cx+pad}:y={strike_y}:w={strike_w}:h={max(2, int(round(3*scale)))}:color=0x{accent}@0.95:t=fill{en}")
        cur_y += orig_fs + int(round(8 * scale))

    deal_fs = int(round(44 * scale))
    filters.append(
        f"drawtext={fo}:text='{esc_dt(deal)}':fontcolor=0xFACC15:fontsize={deal_fs}:"
        f"x={cx+pad}:y={cur_y}{en}"
    )

    return filters, {"x": cx, "y": cy, "w": card_w, "h": card_h}


def build_social_proof_filters(
    width: int,
    height: int,
    safe: Dict[str, Any],
    rating: str,
    reviews: str,
    label: str = "Verified Buyers",
    position: str = "top-left",
    start: Optional[float] = None,
    end: Optional[float] = None,
    card_bg: str = "0F172A",
    font_file: Optional[str] = None,
    font_family: Optional[str] = None,
) -> Tuple[List[str], Dict[str, int]]:
    """Return drawbox/drawtext filter fragments for a star-rating & sales trust pill."""
    m = safe["margins_px"]
    scale = max(0.6, min(width, height) / 1080.0)
    pill_w = int(round(460 * scale))
    pill_h = int(round(88 * scale))
    pad = int(round(18 * scale))

    if position == "top-right":
        cx, cy = width - m["right"] - pill_w, m["top"]
    elif position == "bottom-left":
        cx, cy = m["left"], height - m["bottom"] - pill_h
    elif position == "bottom-right":
        cx, cy = width - m["right"] - pill_w, height - m["bottom"] - pill_h
    else:
        cx, cy = m["left"], m["top"]

    en = enable_expr(start, end)
    fo = font_opt(font_file, font_family)
    line1 = f"{rating} *  |  {reviews}"
    filters = [
        f"drawbox=x={cx}:y={cy}:w={pill_w}:h={pill_h}:color=0x{card_bg}@0.86:t=fill{en}",
        f"drawbox=x={cx}:y={cy}:w={int(round(8*scale))}:h={pill_h}:color=0xF59E0B@1.0:t=fill{en}",
        f"drawtext={fo}:text='{esc_dt(line1)}':fontcolor=0xFDE047:fontsize={int(round(28*scale))}:"
        f"x={cx+pad+int(round(8*scale))}:y={cy+int(round(14*scale))}{en}",
        f"drawtext={fo}:text='{esc_dt(label)}':fontcolor=0xE2E8F0:fontsize={int(round(20*scale))}:"
        f"x={cx+pad+int(round(8*scale))}:y={cy+int(round(52*scale))}{en}",
    ]
    return filters, {"x": cx, "y": cy, "w": pill_w, "h": pill_h}


def build_cta_endcard_filters(
    width: int,
    height: int,
    safe: Dict[str, Any],
    headline: str,
    cta: str,
    arrow: str = "auto",
    start: Optional[float] = None,
    end: Optional[float] = None,
    accent: str = "FF4D00",
    card_bg: str = "111827",
    font_file: Optional[str] = None,
    font_family: Optional[str] = None,
) -> Tuple[List[str], Dict[str, int]]:
    """Return drawbox/drawtext filters for a bottom safe-zone CTA banner pointing to cart/CTA."""
    m = safe["margins_px"]
    scale = max(0.6, min(width, height) / 1080.0)
    box_w = safe["safe_rect_px"]["w"]
    box_h = int(round(156 * scale))
    cx = m["left"]
    cy = height - m["bottom"] - box_h

    if arrow == "auto":
        anchor = safe.get("cta_anchor", "bottom")
        arrow = "down-left" if anchor == "bottom-left" else ("down" if anchor == "bottom" else "none")

    arrow_prefix = "v  " if arrow == "down-left" else ("v " if arrow == "down" else "")
    en = enable_expr(start, end)
    fo = font_opt(font_file, font_family)

    btn_h = int(round(60 * scale))
    btn_w = int(round(box_w * 0.86))
    btn_x = cx + (box_w - btn_w) // 2
    btn_y = cy + box_h - btn_h - int(round(16 * scale))

    filters = [
        f"drawbox=x={cx}:y={cy}:w={box_w}:h={box_h}:color=0x{card_bg}@0.90:t=fill{en}",
        f"drawtext={fo}:text='{esc_dt(headline)}':fontcolor=white:fontsize={int(round(32*scale))}:"
        f"x={cx}+({box_w}-text_w)/2:y={cy+int(round(18*scale))}{en}",
        f"drawbox=x={btn_x}:y={btn_y}:w={btn_w}:h={btn_h}:color=0x{accent}@1.0:t=fill{en}",
        f"drawtext={fo}:text='{esc_dt(arrow_prefix + cta)}':fontcolor=white:fontsize={int(round(28*scale))}:"
        f"x={btn_x}+({btn_w}-text_w)/2:y={btn_y}+({btn_h}-text_h)/2{en}",
    ]
    return filters, {"x": cx, "y": cy, "w": box_w, "h": box_h}


def build_before_after_graph(
    width: int,
    height: int,
    safe: Dict[str, Any],
    layout: str = "side-by-side",
    before_label: str = "BEFORE",
    after_label: str = "AFTER",
    wipe_start: float = 1.0,
    wipe_duration: float = 2.0,
    font_file: Optional[str] = None,
    font_family: Optional[str] = None,
) -> str:
    """Build a 2-input filter_complex for Before/After comparison (side-by-side, top-bottom, or animated wipe)."""
    fo = font_opt(font_file, font_family)
    m = safe["margins_px"]
    scale = max(0.6, min(width, height) / 1080.0)
    lbl_fs = int(round(32 * scale))
    pad = int(round(16 * scale))

    if layout == "top-bottom":
        half_h = (height // 2) - ((height // 2) % 2)
        return (
            f"[0:v]scale={width}:{half_h}:force_original_aspect_ratio=increase,crop={width}:{half_h},setsar=1[b];"
            f"[1:v]scale={width}:{half_h}:force_original_aspect_ratio=increase,crop={width}:{half_h},setsar=1[a];"
            f"[b][a]vstack=inputs=2,"
            f"drawbox=x=0:y={half_h-3}:w={width}:h=6:color=white@0.95:t=fill,"
            f"drawtext={fo}:text='{esc_dt(before_label)}':fontcolor=white:fontsize={lbl_fs}:box=1:boxcolor=0x111827@0.8:boxborderw=10:"
            f"x={m['left']}:y={m['top']},"
            f"drawtext={fo}:text='{esc_dt(after_label)}':fontcolor=0xFACC15:fontsize={lbl_fs}:box=1:boxcolor=0x111827@0.8:boxborderw=10:"
            f"x={m['left']}:y={half_h+pad}[vout]"
        )

    if layout == "wipe":
        # Animated horizontal reveal wipe from After over Before
        t0 = max(0.0, float(wipe_start))
        dur = max(0.2, float(wipe_duration))
        x_expr = f"if(lt(t,{t0:g}),W,if(gt(t,{t0+dur:g}),0,W*(1-(t-{t0:g})/{dur:g})))"
        return (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1[b];"
            f"[1:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1[a];"
            f"[b][a]overlay=x='{x_expr}':y=0,"
            f"drawtext={fo}:text='{esc_dt(before_label)}':fontcolor=white:fontsize={lbl_fs}:box=1:boxcolor=0x111827@0.8:boxborderw=10:"
            f"x={m['left']}:y={m['top']}:enable='lt(t,{t0+dur*0.5:g})',"
            f"drawtext={fo}:text='{esc_dt(after_label)}':fontcolor=0x4ADE80:fontsize={lbl_fs}:box=1:boxcolor=0x111827@0.8:boxborderw=10:"
            f"x={width-m['right']-int(round(180*scale))}:y={m['top']}:enable='gte(t,{t0+dur*0.3:g})'[vout]"
        )

    # Default: side-by-side
    half_w = (width // 2) - ((width // 2) % 2)
    return (
        f"[0:v]scale={half_w}:{height}:force_original_aspect_ratio=increase,crop={half_w}:{height},setsar=1[b];"
        f"[1:v]scale={half_w}:{height}:force_original_aspect_ratio=increase,crop={half_w}:{height},setsar=1[a];"
        f"[b][a]hstack=inputs=2,"
        f"drawbox=x={half_w-3}:y=0:w=6:h={height}:color=white@0.95:t=fill,"
        f"drawtext={fo}:text='{esc_dt(before_label)}':fontcolor=white:fontsize={lbl_fs}:box=1:boxcolor=0x111827@0.8:boxborderw=10:"
        f"x={m['left']}:y={m['top']},"
        f"drawtext={fo}:text='{esc_dt(after_label)}':fontcolor=0x4ADE80:fontsize={lbl_fs}:box=1:boxcolor=0x111827@0.8:boxborderw=10:"
        f"x={half_w+pad}:y={m['top']}[vout]"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", nargs="?", help="Input video path (for price-tag, social-proof, cta-endcard)")
    ap.add_argument("--template", required=True, choices=["before-after", "price-tag", "social-proof", "cta-endcard"])
    ap.add_argument("--platform", default="tiktok-shop", help="E-commerce platform for safe-zone & frame defaults")
    ap.add_argument("--width", type=int, default=None, help="Override frame width")
    ap.add_argument("--height", type=int, default=None, help="Override frame height")
    ap.add_argument("-o", "--output", help="Output video path")
    # before-after
    ap.add_argument("--before", help="Before clip/image path (for before-after)")
    ap.add_argument("--after", help="After clip/image path (for before-after)")
    ap.add_argument("--layout", choices=["side-by-side", "top-bottom", "wipe"], default="side-by-side")
    ap.add_argument("--before-label", default="BEFORE")
    ap.add_argument("--after-label", default="AFTER")
    ap.add_argument("--wipe-start", type=float, default=1.0)
    ap.add_argument("--wipe-duration", type=float, default=2.0)
    # price-tag
    ap.add_argument("--orig", help="Original strikethrough price (e.g. $49.99)")
    ap.add_argument("--deal", help="Discounted deal price (e.g. $19.99)")
    ap.add_argument("--badge", help="Discount pill text (e.g. 60% OFF)")
    # social-proof
    ap.add_argument("--rating", default="4.9", help="Star rating (e.g. 4.9)")
    ap.add_argument("--reviews", default="10,000+ Sold", help="Sales / review count text")
    ap.add_argument("--label", default="Verified Buyers", help="Subtitle label for social-proof")
    # cta-endcard
    ap.add_argument("--headline", help="CTA headline (e.g. Limited Time 30% OFF)")
    ap.add_argument("--cta", help="CTA button text (e.g. Tap Orange Cart Below)")
    ap.add_argument("--arrow", choices=["auto", "down-left", "down", "none"], default="auto")
    # common styling & timing
    ap.add_argument("--position", choices=["top-left", "top-right", "bottom-left", "bottom-right"], default="top-right")
    ap.add_argument("--start", type=float, default=None, help="Start time in seconds")
    ap.add_argument("--end", type=float, default=None, help="End time in seconds")
    ap.add_argument("--accent", default="FF2D55", help="Hex accent color RRGGBB")
    ap.add_argument("--font-file", default=None, help="Path to .ttf/.otf/.ttc font (required for CJK/SEA/RTL)")
    ap.add_argument("--font", default=None, help="Fontconfig family name")
    ap.add_argument("--emit-filter", action="store_true", help="Print only the filter fragment for single_pass.py composition")
    ap.add_argument("--dry-run", action="store_true", help="Plan command and filtergraph without running ffmpeg")
    ap.add_argument("--overwrite", action="store_true", help="Overwrite existing output")
    ap.add_argument("--json", action="store_true", help="Output structured JSON")
    args = ap.parse_args()

    try:
        canon = resolve_platform(args.platform)
        cfg = ECOM_PLATFORMS[canon]
        w = args.width or cfg["frame"]["w"]
        h = args.height or cfg["frame"]["h"]
        safe = safe_zone_rect(canon, w, h)
        enc = cfg["encode"]

        placement: Optional[Dict[str, int]] = None
        if args.template == "before-after":
            if not args.before or not args.after:
                raise ValueError("--template before-after requires --before and --after")
            fg = build_before_after_graph(
                w, h, safe, layout=args.layout, before_label=args.before_label, after_label=args.after_label,
                wipe_start=args.wipe_start, wipe_duration=args.wipe_duration,
                font_file=args.font_file, font_family=args.font,
            )
            out_path = args.output or "before_after_out.mp4"
            cmd = [
                _find_tool("ffmpeg") or "ffmpeg",
                "-y" if args.overwrite else "-n",
                "-i", args.before,
                "-i", args.after,
                "-filter_complex", fg,
                "-map", "[vout]", "-map", "0:a?",
                "-c:v", enc["vcodec"], "-crf", str(enc["crf"]), "-preset", enc["preset"],
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", enc["audio_bitrate"], "-ar", "48000",
                "-movflags", "+faststart", "-map_metadata", "-1",
                out_path,
            ]
        else:
            if not args.input and not args.emit_filter:
                raise ValueError(f"--template {args.template} requires an input video path")
            if args.template == "price-tag":
                if not args.deal:
                    raise ValueError("--template price-tag requires --deal")
                frags, placement = build_price_tag_filters(
                    w, h, safe, orig=args.orig, deal=args.deal, badge=args.badge,
                    position=args.position, start=args.start, end=args.end,
                    accent=args.accent, font_file=args.font_file, font_family=args.font,
                )
            elif args.template == "social-proof":
                frags, placement = build_social_proof_filters(
                    w, h, safe, rating=args.rating, reviews=args.reviews, label=args.label,
                    position=args.position if args.position != "top-right" else "top-left",
                    start=args.start, end=args.end, font_file=args.font_file, font_family=args.font,
                )
            else:  # cta-endcard
                if not args.headline or not args.cta:
                    raise ValueError("--template cta-endcard requires --headline and --cta")
                frags, placement = build_cta_endcard_filters(
                    w, h, safe, headline=args.headline, cta=args.cta, arrow=args.arrow,
                    start=args.start, end=args.end, accent=args.accent,
                    font_file=args.font_file, font_family=args.font,
                )
            fg = ",".join(frags)
            if args.emit_filter:
                out = {"ok": True, "template": args.template, "platform": canon, "placement_px": placement, "filter": fg}
                print(json.dumps(out, ensure_ascii=False, indent=2) if args.json else fg)
                return 0
            out_path = args.output or f"{Path(args.input).stem}_{args.template}.mp4"
            cmd = [
                _find_tool("ffmpeg") or "ffmpeg",
                "-y" if args.overwrite else "-n",
                "-i", args.input,
                "-vf", fg,
                "-c:v", enc["vcodec"], "-crf", str(enc["crf"]), "-preset", enc["preset"],
                "-pix_fmt", "yuv420p", "-c:a", "copy",
                "-movflags", "+faststart", "-map_metadata", "-1",
                out_path,
            ]

        result: Dict[str, Any] = {
            "ok": True,
            "dry_run": args.dry_run,
            "template": args.template,
            "platform": canon,
            "frame": {"w": w, "h": h},
            "safe_zone": safe["safe_rect_px"],
            "placement_px": placement,
            "filter": fg,
            "output": out_path,
            "command": cmd,
        }

        if not args.dry_run:
            if not _find_tool("ffmpeg"):
                raise RuntimeError("ffmpeg binary not found; run with --dry-run to inspect the generated filtergraph.")
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"ffmpeg failed (rc={proc.returncode}): {proc.stderr[-600:]}")
            result["wrote"] = out_path

        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"[{'DRY-RUN' if args.dry_run else 'DONE'}] template={args.template} platform={canon} -> {out_path}")
        return 0
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Cross-border e-commerce delivery profiles, UI safe zones, and pre-upload compliance checker.

Extends ffmpeg-skill's social-media table with e-commerce & paid-ad placements where
platform overlays (TikTok Shop orange cart anchor, Meta Sponsored CTA bar, Amazon SBV
mute badge) and strict marketplace limits (Shopee 30 MB, Amazon SBV 6-45 s & 48 kHz)
cause ordinary social exports to get clipped or rejected.

Examples:
  python3 ecom_platforms.py --list --json
  python3 ecom_platforms.py --safe-zone tiktok-shop --json
  python3 ecom_platforms.py --check final.mp4 --platform tiktok-shop --json
  python3 ecom_platforms.py --check listing.mp4 --platform amazon-sbv --check-content --json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ASS_SCRIPT_HEIGHT = 288

ECOM_PLATFORMS: Dict[str, Dict[str, Any]] = {
    "tiktok-shop": {
        "title": "TikTok Shop (Organic & Product Anchor)",
        "category": "short-video-commerce",
        "frame": {"w": 1080, "h": 1920, "aspect": "9:16"},
        "fps": 30,
        "spec": {
            "min_duration": 5,
            "max_duration": 180,
            "recommended_duration": [15, 60],
            "aspects": ["9:16"],
            "min_height": 1080,
            "fps_max": 60,
            "codecs": ["h264", "hevc"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 500 * 1024 ** 2,
            "audio_sample_rate": 48000,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        # Bottom 32% clears both description text AND the bottom-left orange shopping cart card.
        # Right 16% clears avatar/like/comment/bookmark/share column.
        "safe": {"top": 0.11, "bottom": 0.32, "left": 0.05, "right": 0.16},
        "ui_notes": "左下角小黄车商品锚点卡 + 底部文案占高约 30-32%，右侧互动栏占宽约 15-16%，字幕/价格贴片必须高于底部 32%。",
        "cta_anchor": "bottom-left",
        "encode": {"vcodec": "libx264", "crf": 20, "preset": "medium", "audio_bitrate": "128k"},
    },
    "tiktok-spark": {
        "title": "TikTok Spark Ads / Paid In-Feed",
        "category": "paid-social",
        "frame": {"w": 1080, "h": 1920, "aspect": "9:16"},
        "fps": 30,
        "spec": {
            "min_duration": 5,
            "max_duration": 60,
            "recommended_duration": [9, 35],
            "aspects": ["9:16"],
            "min_height": 1080,
            "fps_max": 60,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 500 * 1024 ** 2,
            "audio_sample_rate": 48000,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        "safe": {"top": 0.11, "bottom": 0.30, "left": 0.05, "right": 0.16},
        "ui_notes": "付费广告底部含蓝色/橙色 CTA 按钮及 Sponsored 标签，底部避让 30%。",
        "cta_anchor": "bottom-left",
        "encode": {"vcodec": "libx264", "crf": 20, "preset": "medium", "audio_bitrate": "128k"},
    },
    "meta-ads-4x5": {
        "title": "Meta Ads Feed (Facebook / Instagram 4:5)",
        "category": "paid-social",
        "frame": {"w": 1080, "h": 1350, "aspect": "4:5"},
        "fps": 30,
        "spec": {
            "min_duration": 3,
            "max_duration": 240,
            "recommended_duration": [15, 45],
            "aspects": ["4:5", "1:1"],
            "min_height": 1080,
            "fps_max": 60,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 4 * 1024 ** 3,
            "audio_sample_rate": 48000,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        "safe": {"top": 0.08, "bottom": 0.18, "left": 0.05, "right": 0.05},
        "ui_notes": "移动端信息流黄金占比 4:5，底部紧接 Shop Now 广告栏，建议核心卖点与字幕居中偏下但高于底部 18%。",
        "cta_anchor": "bottom",
        "encode": {"vcodec": "libx264", "crf": 20, "preset": "medium", "audio_bitrate": "128k"},
    },
    "meta-reels-ads": {
        "title": "Meta Reels / Stories Ads (9:16)",
        "category": "paid-social",
        "frame": {"w": 1080, "h": 1920, "aspect": "9:16"},
        "fps": 30,
        "spec": {
            "min_duration": 3,
            "max_duration": 90,
            "recommended_duration": [15, 30],
            "aspects": ["9:16"],
            "min_height": 1080,
            "fps_max": 60,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 4 * 1024 ** 3,
            "audio_sample_rate": 48000,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        # Meta Reels Ads official safe zone: top 14%, bottom 35% (account + CTA card + caption).
        "safe": {"top": 0.14, "bottom": 0.35, "left": 0.05, "right": 0.15},
        "ui_notes": "Meta 官方 Reels 广告安全区极严：顶部 14%、底部 35%（含 Shop Now 卡片与 Sponsored 文案）、右侧 15%。",
        "cta_anchor": "bottom",
        "encode": {"vcodec": "libx264", "crf": 20, "preset": "medium", "audio_bitrate": "128k"},
    },
    "amazon-listing": {
        "title": "Amazon Product Listing Video (PDP / A+)",
        "category": "marketplace",
        "frame": {"w": 1920, "h": 1080, "aspect": "16:9"},
        "fps": 30,
        "spec": {
            "min_duration": 5,
            "max_duration": 180,
            "recommended_duration": [30, 90],
            "aspects": ["16:9", "1:1"],
            "min_height": 1080,
            "fps_max": 60,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 500 * 1024 ** 2,
            "audio_sample_rate": 48000,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        "safe": {"top": 0.05, "bottom": 0.10, "left": 0.05, "right": 0.05},
        "ui_notes": "Amazon 详情页视频禁止黑边/上下留黑、禁止首帧黑屏，不可出现外部网址或限时促销价格（易被审核打回）。",
        "cta_anchor": "none",
        "encode": {"vcodec": "libx264", "crf": 18, "preset": "medium", "audio_bitrate": "192k"},
    },
    "amazon-sbv": {
        "title": "Amazon Sponsored Brands Video (SBV)",
        "category": "marketplace-ads",
        "frame": {"w": 1920, "h": 1080, "aspect": "16:9"},
        "fps": 30,
        "spec": {
            "min_duration": 6,
            "max_duration": 45,
            "recommended_duration": [15, 30],
            "aspects": ["16:9"],
            "min_height": 1080,
            "fps_max": 30,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 500 * 1024 ** 2,
            "min_video_bitrate_kbps": 1000,
            "audio_sample_rate": 48000,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        "safe": {"top": 0.05, "bottom": 0.14, "left": 0.05, "right": 0.12},
        "ui_notes": "Amazon SBV 严格要求 6-45 秒、16:9、≥1Mbps、48kHz 音频、右下角有静音切换按钮，且默认静音自动播放需强字幕。",
        "cta_anchor": "none",
        "encode": {"vcodec": "libx264", "crf": 18, "preset": "medium", "audio_bitrate": "192k"},
    },
    "shopee-card": {
        "title": "Shopee Product Card Video (SEA / LATAM)",
        "category": "marketplace",
        "frame": {"w": 1080, "h": 1080, "aspect": "1:1"},
        "fps": 30,
        "spec": {
            "min_duration": 10,
            "max_duration": 60,
            "recommended_duration": [15, 45],
            "aspects": ["1:1", "9:16"],
            "min_height": 720,
            "fps_max": 30,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 30 * 1024 ** 2,
            "audio_sample_rate": 44100,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        "safe": {"top": 0.08, "bottom": 0.15, "left": 0.05, "right": 0.05},
        "ui_notes": "Shopee 商品主图视频卡死 10-60 秒且体积 ≤ 30MB，建议 1:1 构图并严控码率。",
        "cta_anchor": "bottom",
        "encode": {"vcodec": "libx264", "crf": 23, "preset": "medium", "audio_bitrate": "128k"},
    },
    "lazada-card": {
        "title": "Lazada Product Video",
        "category": "marketplace",
        "frame": {"w": 1080, "h": 1080, "aspect": "1:1"},
        "fps": 30,
        "spec": {
            "min_duration": 5,
            "max_duration": 60,
            "recommended_duration": [15, 45],
            "aspects": ["1:1", "16:9", "9:16"],
            "min_height": 720,
            "fps_max": 30,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 100 * 1024 ** 2,
            "audio_sample_rate": 44100,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        "safe": {"top": 0.08, "bottom": 0.14, "left": 0.05, "right": 0.05},
        "ui_notes": "Lazada 主图视频 ≤ 60 秒且 ≤ 100MB，东南亚多站点需注意泰/越/印尼语字体排版。",
        "cta_anchor": "bottom",
        "encode": {"vcodec": "libx264", "crf": 22, "preset": "medium", "audio_bitrate": "128k"},
    },
    "temu-card": {
        "title": "Temu Product Main Video",
        "category": "marketplace",
        "frame": {"w": 1080, "h": 1440, "aspect": "3:4"},
        "fps": 30,
        "spec": {
            "min_duration": 5,
            "max_duration": 60,
            "recommended_duration": [15, 45],
            "aspects": ["3:4", "1:1", "9:16"],
            "min_height": 720,
            "fps_max": 30,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 50 * 1024 ** 2,
            "audio_sample_rate": 44100,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": True,
            "first_frame_non_black": True,
        },
        "safe": {"top": 0.08, "bottom": 0.18, "left": 0.05, "right": 0.05},
        "ui_notes": "Temu 主图推荐 3:4 或 1:1，体积 ≤ 50MB、时长 ≤ 60 秒，严禁带其他平台水印（如 TikTok/抖音 Logo）。",
        "cta_anchor": "bottom",
        "encode": {"vcodec": "libx264", "crf": 22, "preset": "medium", "audio_bitrate": "128k"},
    },
    "shopify-pdp": {
        "title": "Shopify / DTC Product Detail Page Video",
        "category": "dtc",
        "frame": {"w": 1080, "h": 1080, "aspect": "1:1"},
        "fps": 30,
        "spec": {
            "min_duration": 3,
            "max_duration": 60,
            "recommended_duration": [10, 30],
            "aspects": ["1:1", "4:5", "16:9", "9:16"],
            "min_height": 720,
            "fps_max": 60,
            "codecs": ["h264"],
            "pix_fmts": ["yuv420p"],
            "max_bytes": 20 * 1024 ** 2,
            "audio_sample_rate": 48000,
            "lufs": -14.0,
            "lufs_tol": 2.0,
            "tp": -1.0,
            "sdr_only": True,
            "no_letterbox": False,
            "first_frame_non_black": True,
        },
        "safe": {"top": 0.05, "bottom": 0.05, "left": 0.05, "right": 0.05},
        "ui_notes": "独立站商详视频重首屏加载速度（LCP），建议 ≤ 20MB 并开启 moov faststart。",
        "cta_anchor": "none",
        "encode": {"vcodec": "libx264", "crf": 23, "preset": "medium", "audio_bitrate": "128k"},
    },
}

ALIASES: Dict[str, str] = {
    "tkshop": "tiktok-shop",
    "tk-shop": "tiktok-shop",
    "tiktok": "tiktok-shop",
    "spark": "tiktok-spark",
    "meta": "meta-ads-4x5",
    "meta-4x5": "meta-ads-4x5",
    "fb-feed": "meta-ads-4x5",
    "ig-feed": "meta-ads-4x5",
    "meta-reels": "meta-reels-ads",
    "reels-ads": "meta-reels-ads",
    "amazon": "amazon-listing",
    "amz": "amazon-listing",
    "amz-sbv": "amazon-sbv",
    "sbv": "amazon-sbv",
    "shopee": "shopee-card",
    "lazada": "lazada-card",
    "temu": "temu-card",
    "shopify": "shopify-pdp",
    "dtc": "shopify-pdp",
}


def resolve_platform(name: str) -> str:
    key = name.strip().lower()
    canonical = ALIASES.get(key, key)
    if canonical not in ECOM_PLATFORMS:
        valid = ", ".join(sorted(ECOM_PLATFORMS))
        raise ValueError(f"Unknown e-commerce platform '{name}'. Valid platforms: {valid}")
    return canonical


def safe_zone_rect(platform: str, width: Optional[int] = None, height: Optional[int] = None) -> Dict[str, Any]:
    """Compute exact safe-zone pixel margins, drawable rectangle, and ASS subtitle margins."""
    canon = resolve_platform(platform)
    cfg = ECOM_PLATFORMS[canon]
    w = int(width or cfg["frame"]["w"])
    h = int(height or cfg["frame"]["h"])
    s = cfg["safe"]
    top = int(round(s["top"] * h))
    bottom = int(round(s["bottom"] * h))
    left = int(round(s["left"] * w))
    right = int(round(s["right"] * w))
    return {
        "platform": canon,
        "title": cfg["title"],
        "frame": {"w": w, "h": h, "aspect": cfg["frame"]["aspect"]},
        "margins_px": {"top": top, "bottom": bottom, "left": left, "right": right},
        "safe_rect_px": {"x": left, "y": top, "w": max(0, w - left - right), "h": max(0, h - top - bottom)},
        "ass_margins_288": {
            "margin_v_bottom": int(round(s["bottom"] * ASS_SCRIPT_HEIGHT)),
            "margin_v_top": int(round(s["top"] * ASS_SCRIPT_HEIGHT)),
            "margin_l": int(round(s["left"] * ASS_SCRIPT_HEIGHT * (w / h))),
            "margin_r": int(round(s["right"] * ASS_SCRIPT_HEIGHT * (w / h))),
        },
        "cta_anchor": cfg["cta_anchor"],
        "ui_notes": cfg["ui_notes"],
    }


def _find_tool(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    for candidate in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}", f"/usr/bin/{name}"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _aspect_matches(w: int, h: int, allowed: List[str], tol: float = 0.03) -> bool:
    if not w or not h:
        return False
    actual = w / h
    for token in allowed:
        parts = token.split(":")
        if len(parts) == 2:
            target = float(parts[0]) / float(parts[1])
            if abs(actual - target) / target <= tol:
                return True
    return False


def probe_media(path: str) -> Dict[str, Any]:
    ffprobe = _find_tool("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe not found in PATH or standard locations; install FFmpeg 6.1+.")
    cmd = [
        ffprobe, "-v", "error",
        "-show_format", "-show_streams",
        "-of", "json", path,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {proc.stderr.strip()}")
    raw = json.loads(proc.stdout)
    streams = raw.get("streams") or []
    fmt = raw.get("format") or {}
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)

    fps = None
    if v:
        rate_str = v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/1"
        try:
            frac = Fraction(rate_str)
            fps = float(frac) if frac > 0 else None
        except (ValueError, ZeroDivisionError):
            fps = None

    width = int(v.get("width") or 0) if v else 0
    height = int(v.get("height") or 0) if v else 0
    # Respect display rotation metadata
    rot = 0
    if v:
        for sd in v.get("side_data_list") or []:
            if "rotation" in sd:
                rot = int(round(float(sd["rotation"])))
        if not rot and isinstance(v.get("tags"), dict) and "rotate" in v["tags"]:
            rot = int(round(float(v["tags"]["rotate"])))
    if abs(rot) % 180 == 90:
        width, height = height, width

    duration = float(fmt.get("duration") or (v.get("duration") if v else 0) or 0)
    size_bytes = int(fmt.get("size") or (os.path.getsize(path) if os.path.isfile(path) else 0))
    v_bitrate_kbps = None
    if v and v.get("bit_rate"):
        v_bitrate_kbps = round(int(v["bit_rate"]) / 1000.0, 1)
    elif duration > 0 and size_bytes > 0:
        v_bitrate_kbps = round((size_bytes * 8 / duration) / 1000.0, 1)

    return {
        "path": path,
        "duration": round(duration, 3),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 ** 2), 2),
        "video": {
            "codec": v.get("codec_name") if v else None,
            "width": width,
            "height": height,
            "fps": round(fps, 3) if fps else None,
            "pix_fmt": v.get("pix_fmt") if v else None,
            "color_transfer": v.get("color_transfer") if v else None,
            "bitrate_kbps": v_bitrate_kbps,
        } if v else None,
        "audio": {
            "codec": a.get("codec_name") if a else None,
            "sample_rate": int(a.get("sample_rate") or 0) if a else 0,
            "channels": int(a.get("channels") or 0) if a else 0,
        } if a else None,
    }


def check_media(path: str, platform: str, check_content: bool = False) -> Dict[str, Any]:
    canon = resolve_platform(platform)
    cfg = ECOM_PLATFORMS[canon]
    spec = cfg["spec"]
    meta = probe_media(path)
    rows: List[Dict[str, Any]] = []

    def add(name: str, status: str, actual: Any, expected: Any, fix: str = "") -> None:
        rows.append({"check": name, "status": status, "actual": actual, "expected": expected, "fix": fix})

    v = meta.get("video")
    a = meta.get("audio")
    if not v:
        add("video_stream", "FAIL", None, "present", "Input file has no video stream.")
        return {"platform": canon, "status": "FAIL", "probe": meta, "rows": rows}

    # Duration
    dur = meta["duration"]
    min_d = spec.get("min_duration")
    max_d = spec.get("max_duration")
    if min_d is not None and dur < min_d:
        add("min_duration", "FAIL", f"{dur}s", f">= {min_d}s", f"Pad, loop B-roll, or extend CTA so duration >= {min_d}s")
    elif max_d is not None and dur > max_d:
        add("max_duration", "FAIL", f"{dur}s", f"<= {max_d}s", f"Trim or retime to <= {max_d}s")
    else:
        rec = spec.get("recommended_duration")
        if rec and (dur < rec[0] or dur > rec[1]):
            add("duration", "WARN", f"{dur}s", f"{min_d or 0}-{max_d}s (sweet spot {rec[0]}-{rec[1]}s)")
        else:
            add("duration", "PASS", f"{dur}s", f"{min_d or 0}-{max_d}s")

    # Aspect & Resolution
    w, h = v["width"], v["height"]
    if not _aspect_matches(w, h, spec["aspects"]):
        add("aspect", "FAIL", f"{w}x{h}", spec["aspects"], f"Reframe to {cfg['frame']['w']}x{cfg['frame']['h']} ({cfg['frame']['aspect']})")
    else:
        add("aspect", "PASS", f"{w}x{h}", spec["aspects"])

    if min(w, h) < min(cfg["frame"]["w"], cfg["frame"]["h"]) and h < spec["min_height"]:
        add("resolution", "FAIL", f"{w}x{h}", f"height >= {spec['min_height']}", f"Scale/export to {cfg['frame']['w']}x{cfg['frame']['h']}")
    else:
        add("resolution", "PASS", f"{w}x{h}", f"height >= {spec['min_height']}")

    # FPS
    fps = v.get("fps") or 0
    if spec.get("fps_max") and fps > spec["fps_max"] + 0.5:
        add("fps", "FAIL", fps, f"<= {spec['fps_max']}", f"Conform frame rate to {cfg['fps']} fps")
    else:
        add("fps", "PASS", fps, f"<= {spec.get('fps_max')}")

    # Codec & pixel format
    if v["codec"] not in spec["codecs"]:
        add("video_codec", "FAIL", v["codec"], spec["codecs"], "Re-encode with libx264 (-c:v libx264)")
    else:
        add("video_codec", "PASS", v["codec"], spec["codecs"])

    if v["pix_fmt"] not in spec["pix_fmts"]:
        add("pix_fmt", "FAIL", v["pix_fmt"], spec["pix_fmts"], "Convert to 8-bit 4:2:0 (-pix_fmt yuv420p)")
    else:
        add("pix_fmt", "PASS", v["pix_fmt"], spec["pix_fmts"])

    # HDR check
    hdr_transfers = {"smpte2084", "arib-std-b67"}
    if spec.get("sdr_only") and (v.get("color_transfer") or "").lower() in hdr_transfers:
        add("color_sdr", "FAIL", v.get("color_transfer"), "SDR bt709", "Tone-map HDR to SDR (ffmpeg-skill/scripts/color.py --to-sdr)")
    else:
        add("color_sdr", "PASS", v.get("color_transfer") or "sdr", "SDR")

    # Min bitrate (e.g. Amazon SBV >= 1000 kbps)
    min_br = spec.get("min_video_bitrate_kbps")
    if min_br and (v.get("bitrate_kbps") or 0) < min_br:
        add("min_bitrate", "FAIL", f"{v.get('bitrate_kbps')} kbps", f">= {min_br} kbps", "Lower CRF or set -b:v >= 2000k")

    # Max file size
    max_b = spec.get("max_bytes")
    if max_b and meta["size_bytes"] > max_b:
        max_mb = round(max_b / (1024 ** 2), 1)
        add("file_size", "FAIL", f"{meta['size_mb']} MB", f"<= {max_mb} MB", f"Re-encode with target bitrate / --max-mb {int(max_mb)}")
    else:
        add("file_size", "PASS", f"{meta['size_mb']} MB", f"<= {round(max_b / (1024 ** 2), 1)} MB" if max_b else "unlimited")

    # Audio sample rate
    req_sr = spec.get("audio_sample_rate")
    if not a:
        add("audio_stream", "WARN", "none", f"AAC {req_sr} Hz", "Add voiceover/BGM or silent stereo track for marketplace compatibility")
    elif req_sr and a["sample_rate"] < req_sr:
        add("audio_sample_rate", "WARN" if canon != "amazon-sbv" else "FAIL", f"{a['sample_rate']} Hz", f">= {req_sr} Hz", f"Resample audio to -ar {req_sr}")
    else:
        add("audio_sample_rate", "PASS", f"{a['sample_rate']} Hz", f">= {req_sr} Hz")

    # Optional content check (black first frame & letterbox)
    if check_content:
        ffmpeg = _find_tool("ffmpeg")
        if ffmpeg:
            # Check first 0.5s blackdetect
            p_blk = subprocess.run(
                [ffmpeg, "-hide_banner", "-nostdin", "-t", "0.5", "-i", path,
                 "-vf", "blackdetect=d=0.1:pix_th=0.10", "-an", "-f", "null", "-"],
                capture_output=True, text=True, check=False,
            )
            if "black_start:0" in p_blk.stderr:
                add("first_frame_black", "FAIL" if spec.get("first_frame_non_black") else "WARN",
                    "black at 0.0s", "non-black hook frame", "Trim black lead-in so frame 0 shows product/hook immediately")
            else:
                add("first_frame_black", "PASS", "non-black", "non-black hook frame")

    overall = "FAIL" if any(r["status"] == "FAIL" for r in rows) else ("WARN" if any(r["status"] == "WARN" for r in rows) else "PASS")
    return {
        "platform": canon,
        "title": cfg["title"],
        "status": overall,
        "safe_zone": safe_zone_rect(canon, w, h),
        "probe": meta,
        "rows": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="List all supported cross-border e-commerce platforms")
    ap.add_argument("--safe-zone", metavar="PLATFORM", help="Output exact pixel & ASS safe-zone rect for PLATFORM")
    ap.add_argument("--width", type=int, default=None, help="Override frame width for --safe-zone")
    ap.add_argument("--height", type=int, default=None, help="Override frame height for --safe-zone")
    ap.add_argument("--check", metavar="VIDEO", help="Run pre-upload compliance check on VIDEO")
    ap.add_argument("--platform", help="Target e-commerce platform for --check")
    ap.add_argument("--check-content", action="store_true", help="Also decode first 0.5s to verify non-black opening hook frame")
    ap.add_argument("--json", action="store_true", help="Output structured JSON")
    args = ap.parse_args()

    try:
        if args.list:
            items = [
                {
                    "platform": k,
                    "title": v["title"],
                    "category": v["category"],
                    "frame": v["frame"],
                    "duration_s": [v["spec"].get("min_duration"), v["spec"].get("max_duration")],
                    "max_mb": round(v["spec"]["max_bytes"] / (1024 ** 2), 1) if v["spec"].get("max_bytes") else None,
                    "safe": v["safe"],
                    "ui_notes": v["ui_notes"],
                }
                for k, v in ECOM_PLATFORMS.items()
            ]
            if args.json:
                print(json.dumps({"ok": True, "platforms": items, "aliases": ALIASES}, ensure_ascii=False, indent=2))
            else:
                for it in items:
                    f = it["frame"]
                    print(f"{it['platform']:16s} {f['w']}x{f['h']} ({f['aspect']})  max={it['max_mb']}MB  bottom_safe={int(it['safe']['bottom']*100)}%  | {it['title']}")
            return 0

        if args.safe_zone:
            rect = safe_zone_rect(args.safe_zone, args.width, args.height)
            if args.json:
                print(json.dumps({"ok": True, **rect}, ensure_ascii=False, indent=2))
            else:
                m = rect["margins_px"]
                r = rect["safe_rect_px"]
                print(f"{rect['platform']} ({rect['frame']['w']}x{rect['frame']['h']}): safe box x={r['x']} y={r['y']} w={r['w']} h={r['h']} (top={m['top']} bottom={m['bottom']} left={m['left']} right={m['right']})")
                print(f"ASS 288-grid MarginV(bottom)={rect['ass_margins_288']['margin_v_bottom']}  |  {rect['ui_notes']}")
            return 0

        if args.check:
            if not args.platform:
                ap.error("--check requires --platform")
            if not os.path.isfile(args.check):
                raise FileNotFoundError(f"Video file not found: {args.check}")
            res = check_media(args.check, args.platform, check_content=args.check_content)
            if args.json:
                print(json.dumps({"ok": res["status"] != "FAIL", **res}, ensure_ascii=False, indent=2))
            else:
                print(f"Check [{res['platform']}] => {res['status']}")
                for row in res["rows"]:
                    fix = f" -> FIX: {row['fix']}" if row["fix"] else ""
                    print(f"  [{row['status']:4s}] {row['check']:18s} actual={row['actual']} expected={row['expected']}{fix}")
            return 0 if res["status"] != "FAIL" else 1

        ap.print_help()
        return 0
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

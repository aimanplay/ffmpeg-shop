#!/usr/bin/env python3
"""Single-pass FFmpeg filtergraph compiler & headless runner for cross-border e-commerce videos.

Compiles trim/concat -> reframe (crop/pad/blur with subject focus) -> color/eq -> audio-driven
retiming -> subtitles (platform safe-zone MarginV) -> e-commerce overlays (price-tag, social-proof,
cta-endcard, logo) -> audio ducking & EBU loudness -> multi-aspect platform fan-out into ONE
ffmpeg -filter_complex pass (1 decode + 1 encode per output, zero intermediate lossy re-encodes).

Headless integration features:
  --progress-jsonl   Emit structured JSONL progress events parsed from ffmpeg `-progress pipe:1`
  --threads N        Cap FFmpeg thread count for multi-worker containers
  --hw MODE          auto | videotoolbox | nvenc | none
  --dry-run --json   Inspect compiled filtergraph, safe zones, and exact command without encoding

Examples:
  python3 single_pass.py templates/ecom-project.json --dry-run --json
  python3 single_pass.py templates/ecom-project.json --progress-jsonl --threads 4
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform as py_platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ecom_platforms import ECOM_PLATFORMS, resolve_platform, safe_zone_rect, _find_tool
from ecom_overlay import (
    build_price_tag_filters,
    build_social_proof_filters,
    build_cta_endcard_filters,
    esc_dt,
)


def parse_time_s(val: Any) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if ":" not in s:
        return float(s)
    parts = [float(p) for p in s.split(":")]
    if len(parts) == 2:
        return parts[0] * 60.0 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600.0 + parts[1] * 60.0 + parts[2]
    raise ValueError(f"Unsupported timestamp format: {val!r}")


def atempo_chain(factor: float) -> str:
    """Build chained atempo filters for any positive tempo factor (each filter supports 0.5..2.0)."""
    f = float(factor)
    parts: List[str] = []
    while f < 0.5:
        parts.append("atempo=0.5")
        f /= 0.5
    while f > 2.0:
        parts.append("atempo=2.0")
        f /= 2.0
    parts.append(f"atempo={f:.6f}")
    return ",".join(parts)


def compute_audio_sync(
    video_duration_s: float,
    target_audio_s: Optional[float],
    min_speed: float = 0.85,
    max_speed: float = 1.20,
) -> Dict[str, Any]:
    """Compute safe retiming & tail padding strategy to align visuals to localized voiceover length."""
    if not target_audio_s or target_audio_s <= 0 or video_duration_s <= 0:
        return {"strategy": "none", "speed_factor": 1.0, "freeze_pad_s": 0.0, "trim_to_s": None, "warning": None}

    ratio = video_duration_s / target_audio_s  # >1 means video is longer (speed up); <1 means audio is longer (slow down)
    if abs(ratio - 1.0) <= 0.02:
        return {"strategy": "exact", "speed_factor": 1.0, "freeze_pad_s": 0.0, "trim_to_s": target_audio_s, "warning": None}

    if min_speed <= ratio <= max_speed:
        return {
            "strategy": "speed_stretch",
            "speed_factor": round(ratio, 4),
            "freeze_pad_s": 0.0,
            "trim_to_s": round(target_audio_s, 3),
            "warning": None,
        }

    if ratio < min_speed:
        # Audio is significantly longer than video -> slow down safely to min_speed, then freeze-pad last frame
        stretched_v = video_duration_s / min_speed
        pad_s = max(0.0, round(target_audio_s - stretched_v, 3))
        return {
            "strategy": "slow_plus_freeze_tail",
            "speed_factor": min_speed,
            "freeze_pad_s": pad_s,
            "trim_to_s": round(target_audio_s, 3),
            "warning": f"Localized audio ({target_audio_s:.2f}s) is much longer than video ({video_duration_s:.2f}s); clamped speed to {min_speed}x and added {pad_s:.2f}s end-card freeze pad (consider inserting B-roll).",
        }

    # ratio > max_speed -> Video is much longer than audio -> speed up safely to max_speed and trim tail
    return {
        "strategy": "fast_plus_trim_tail",
        "speed_factor": max_speed,
        "freeze_pad_s": 0.0,
        "trim_to_s": round(target_audio_s, 3),
        "warning": f"Video ({video_duration_s:.2f}s) is much longer than localized audio ({target_audio_s:.2f}s); clamped speed to {max_speed}x and trimmed to {target_audio_s:.2f}s.",
    }


def _reframe_chain(w: int, h: int, fit: str = "crop", focus_x: float = 0.5, focus_y: float = 0.5, zoom: float = 1.0) -> str:
    """Build aspect-aware scaling/cropping filter with product focal point preservation."""
    fx = max(0.0, min(1.0, float(focus_x)))
    fy = max(0.0, min(1.0, float(focus_y)))
    zw = int(round(w * max(1.0, zoom)))
    zh = int(round(h * max(1.0, zoom)))
    zw += zw % 2
    zh += zh % 2

    if fit == "pad":
        return (
            f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
        )
    # Default: crop with focal point (focus_x=0 left, 0.5 center, 1 right)
    return (
        f"scale={zw}:{zh}:force_original_aspect_ratio=increase,"
        f"crop={w}:{h}:(iw-{w})*{fx:.3f}:(ih-{h})*{fy:.3f},setsar=1"
    )


def _select_vcodec(hw: str, default_codec: str) -> Tuple[str, List[str]]:
    if hw == "none":
        return default_codec, []
    if hw == "videotoolbox" or (hw == "auto" and py_platform.system() == "Darwin"):
        return "h264_videotoolbox", ["-q:v", "65"]
    if hw == "nvenc":
        return "h264_nvenc", ["-preset", "p4", "-cq", "21"]
    return default_codec, []


def compile_project(
    project: Dict[str, Any],
    base_dir: Path,
    hw: str = "none",
    threads: Optional[int] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Compile an e-commerce project JSON into a single-pass FFmpeg command + metadata."""
    clips = project.get("clips") or []
    if not clips:
        raise ValueError("Project must contain at least one clip in 'clips'.")

    def resolve_path(p: str) -> str:
        path = Path(p)
        return str(path if path.is_absolute() else (base_dir / path))

    # Determine output targets (single platform or multi-aspect fan-out)
    outputs_cfg = project.get("outputs")
    if not outputs_cfg:
        plat = resolve_platform(project.get("platform", "tiktok-shop"))
        outputs_cfg = [{
            "platform": plat,
            "output": project.get("output", f"out_{plat}.mp4"),
            "fit": project.get("fit", "crop"),
            "focus_x": project.get("focus_x", 0.5),
            "focus_y": project.get("focus_y", 0.5),
        }]

    # Collect ffmpeg inputs: clips + optional voiceover + optional music + optional logo
    inputs: List[str] = []
    clip_indices: List[int] = []
    est_video_dur = 0.0
    for c in clips:
        clip_indices.append(len(inputs))
        inputs.append(resolve_path(c["src"]))
        if c.get("out") is not None:
            seg_d = max(0.0, parse_time_s(c["out"]) - parse_time_s(c.get("in", 0)))
            spd = float(c.get("speed", 1.0))
            est_video_dur += seg_d / max(0.1, spd)
        elif c.get("duration_s"):
            est_video_dur += float(c["duration_s"]) / max(0.1, float(c.get("speed", 1.0)))

    audio_cfg = project.get("audio") or {}
    vo_idx: Optional[int] = None
    music_idx: Optional[int] = None
    logo_idx: Optional[int] = None

    if audio_cfg.get("voiceover"):
        vo_idx = len(inputs)
        inputs.append(resolve_path(audio_cfg["voiceover"]))
    if audio_cfg.get("music"):
        music_idx = len(inputs)
        inputs.append(resolve_path(audio_cfg["music"]))
    if (project.get("overlays") or {}).get("logo", {}).get("image"):
        logo_idx = len(inputs)
        inputs.append(resolve_path(project["overlays"]["logo"]["image"]))

    # Optional audio-driven retiming for localization
    sync_cfg = project.get("audio_sync") or {}
    sync_plan = compute_audio_sync(
        video_duration_s=est_video_dur,
        target_audio_s=sync_cfg.get("target_audio_duration_s"),
        min_speed=float(sync_cfg.get("min_speed", 0.85)),
        max_speed=float(sync_cfg.get("max_speed", 1.20)),
    )

    # Optional controlled dedup micro-differentiation
    dedup = project.get("dedup") or {}
    dedup_speed = float(dedup.get("speed_factor", 1.0))
    dedup_zoom = float(dedup.get("zoom_factor", 1.0))
    dedup_brightness = float(dedup.get("brightness", 0.0))
    dedup_contrast = float(dedup.get("contrast", 1.0))
    crf_delta = int(dedup.get("crf_delta", 0))

    # Build unified filtergraph
    fc_parts: List[str] = []
    # Normalize each clip to a common working resolution (first target's size or 1080x1920) before concat,
    # OR if multiple outputs exist with different aspects, concat at max working size then branch cleanly.
    primary_plat = resolve_platform(outputs_cfg[0]["platform"])
    primary_fps = int(project.get("fps") or ECOM_PLATFORMS[primary_plat]["fps"] or 30)
    work_w = max(ECOM_PLATFORMS[resolve_platform(o["platform"])]["frame"]["w"] for o in outputs_cfg)
    work_h = max(ECOM_PLATFORMS[resolve_platform(o["platform"])]["frame"]["h"] for o in outputs_cfg)

    concat_v_labels: List[str] = []
    concat_a_labels: List[str] = []
    use_clip_audio = vo_idx is None and not audio_cfg.get("mute_clips", False)

    for i, c in enumerate(clips):
        idx = clip_indices[i]
        v_chain: List[str] = []
        a_chain: List[str] = []
        t_in = c.get("in")
        t_out = c.get("out")
        spd = float(c.get("speed", 1.0))

        if t_in is not None or t_out is not None:
            trim_opts = []
            if t_in is not None:
                trim_opts.append(f"start={parse_time_s(t_in):g}")
            if t_out is not None:
                trim_opts.append(f"end={parse_time_s(t_out):g}")
            v_chain.append("trim=" + ":".join(trim_opts))
            a_chain.append("atrim=" + ":".join(trim_opts))
        v_chain.append("setpts=PTS-STARTPTS")
        a_chain.append("asetpts=PTS-STARTPTS")

        if abs(spd - 1.0) > 1e-4:
            v_chain.append(f"setpts=PTS/{spd:.6f}")
            a_chain.append(atempo_chain(spd))

        # Normalize to common canvas only when concatenating >1 clips of potentially mixed resolutions
        if len(clips) > 1:
            v_chain.append(_reframe_chain(work_w, work_h, fit=c.get("fit", "crop"), focus_x=c.get("focus_x", 0.5), focus_y=c.get("focus_y", 0.5)))
        v_chain.append(f"fps={primary_fps}")

        vl = f"[vclip{i}]"
        fc_parts.append(f"[{idx}:v]" + ",".join(v_chain) + vl)
        concat_v_labels.append(vl)

        if use_clip_audio:
            a_chain.append("aresample=48000,aformat=channel_layouts=stereo")
            al = f"[aclip{i}]"
            fc_parts.append(f"[{idx}:a]" + ",".join(a_chain) + al)
            concat_a_labels.append(al)

    if len(clips) > 1:
        if use_clip_audio:
            interleaved = "".join(f"{vl}{al}" for vl, al in zip(concat_v_labels, concat_a_labels))
            fc_parts.append(f"{interleaved}concat=n={len(clips)}:v=1:a=1[vbase][abase]")
        else:
            fc_parts.append(f"{''.join(concat_v_labels)}concat=n={len(clips)}:v=1:a=0[vbase]")
    else:
        fc_parts.append(f"{concat_v_labels[0]}null[vbase]")
        if use_clip_audio:
            fc_parts.append(f"{concat_a_labels[0]}anull[abase]")

    # Apply global audio_sync retiming + dedup eq/speed onto [vbase] -> [vtimed]
    v_post: List[str] = []
    combined_speed = sync_plan["speed_factor"] * dedup_speed
    if abs(combined_speed - 1.0) > 1e-4:
        v_post.append(f"setpts=PTS/{combined_speed:.6f}")
    if sync_plan["freeze_pad_s"] > 0:
        v_post.append(f"tpad=stop_mode=clone:stop_duration={sync_plan['freeze_pad_s']:.3f}")
    if sync_plan["trim_to_s"]:
        v_post.append(f"trim=duration={sync_plan['trim_to_s']:.3f},setpts=PTS-STARTPTS")
    if abs(dedup_brightness) > 1e-4 or abs(dedup_contrast - 1.0) > 1e-4:
        v_post.append(f"eq=brightness={dedup_brightness:.4f}:contrast={dedup_contrast:.4f}")

    if v_post:
        fc_parts.append("[vbase]" + ",".join(v_post) + "[vtimed]")
    else:
        fc_parts.append("[vbase]null[vtimed]")

    # Audio pipeline -> [aout]
    has_audio = False
    if vo_idx is not None:
        has_audio = True
        fc_parts.append(f"[{vo_idx}:a]aresample=48000,aformat=channel_layouts=stereo[avo]")
        base_a = "[avo]"
    elif use_clip_audio:
        has_audio = True
        if abs(combined_speed - 1.0) > 1e-4:
            fc_parts.append(f"[abase]{atempo_chain(combined_speed)}[abase_t]")
            base_a = "[abase_t]"
        else:
            base_a = "[abase]"
    else:
        base_a = ""

    if music_idx is not None:
        has_audio = True
        music_vol_db = float(audio_cfg.get("music_volume_db", -18.0))
        fc_parts.append(f"[{music_idx}:a]aresample=48000,aformat=channel_layouts=stereo,volume={music_vol_db:g}dB[amusic]")
        if base_a:
            if audio_cfg.get("duck", True):
                fc_parts.append(f"{base_a}asplit=2[av_mix][av_sc]")
                fc_parts.append("[amusic][av_sc]sidechaincompress=threshold=0.03:ratio=4:attack=20:release=250[amusic_d]")
                fc_parts.append("[av_mix][amusic_d]amix=inputs=2:duration=first:dropout_transition=2[amixed]")
            else:
                fc_parts.append(f"{base_a}[amusic]amix=inputs=2:duration=first:dropout_transition=2[amixed]")
            a_pre_norm = "[amixed]"
        else:
            a_pre_norm = "[amusic]"
    else:
        a_pre_norm = base_a

    if has_audio:
        lufs = float(audio_cfg.get("lufs", -14.0))
        tp = float(audio_cfg.get("tp", -1.0))
        fc_parts.append(f"{a_pre_norm}loudnorm=I={lufs:g}:TP={tp:g}:LRA=11[aout]")

    # Fan-out split if multiple platform outputs
    n_out = len(outputs_cfg)
    if n_out > 1:
        branch_in = [f"[vbr{k}]" for k in range(n_out)]
        fc_parts.append(f"[vtimed]split={n_out}" + "".join(branch_in))
    else:
        branch_in = ["[vtimed]"]

    # Build per-output branch (reframe + subtitles + e-commerce overlays + logo)
    overlays_cfg = project.get("overlays") or {}
    captions_cfg = project.get("captions") or {}
    font_file = project.get("font_file")
    font_family = project.get("font")

    out_specs: List[Dict[str, Any]] = []
    cmd: List[str] = [_find_tool("ffmpeg") or "ffmpeg", "-hide_banner", "-y" if overwrite else "-n"]
    if threads:
        cmd += ["-threads", str(threads)]
    for inp in inputs:
        cmd += ["-i", inp]

    for k, ocfg in enumerate(outputs_cfg):
        plat = resolve_platform(ocfg["platform"])
        pcfg = ECOM_PLATFORMS[plat]
        w = int(ocfg.get("width") or pcfg["frame"]["w"])
        h = int(ocfg.get("height") or pcfg["frame"]["h"])
        fps = int(ocfg.get("fps") or pcfg["fps"] or primary_fps)
        safe = safe_zone_rect(plat, w, h)
        enc = pcfg["encode"]

        chain: List[str] = [
            _reframe_chain(
                w, h,
                fit=ocfg.get("fit", "crop"),
                focus_x=ocfg.get("focus_x", 0.5),
                focus_y=ocfg.get("focus_y", 0.5),
                zoom=dedup_zoom,
            ),
            f"fps={fps}",
        ]

        # Captions with automatic platform safe-zone MarginV
        if captions_cfg.get("srt"):
            srt_path = resolve_path(captions_cfg["srt"])
            mv = safe["ass_margins_288"]["margin_v_bottom"]
            fs = int(captions_cfg.get("size", 22))
            style_parts = [
                f"FontSize={fs}",
                f"MarginV={mv}",
                "Alignment=2",
                "Outline=2",
                "Shadow=1",
                "PrimaryColour=&H00FFFFFF",
                "OutlineColour=&H00000000",
            ]
            if font_family:
                style_parts.append(f"FontName={font_family}")
            force_style = ",".join(style_parts)
            chain.append(f"subtitles='{esc_dt(srt_path)}':force_style='{force_style}'")

        # High-conversion overlays (auto safe-zone per platform!)
        if overlays_cfg.get("price_tag"):
            pt = overlays_cfg["price_tag"]
            frags, _ = build_price_tag_filters(
                w, h, safe, orig=pt.get("orig"), deal=pt["deal"], badge=pt.get("badge"),
                position=pt.get("position", "top-right"), start=pt.get("start"), end=pt.get("end"),
                accent=pt.get("accent", "FF2D55"), font_file=font_file, font_family=font_family,
            )
            chain.extend(frags)

        if overlays_cfg.get("social_proof"):
            sp = overlays_cfg["social_proof"]
            frags, _ = build_social_proof_filters(
                w, h, safe, rating=str(sp.get("rating", "4.9")), reviews=str(sp.get("reviews", "10k+ Sold")),
                label=str(sp.get("label", "Verified Buyers")), position=sp.get("position", "top-left"),
                start=sp.get("start"), end=sp.get("end"), font_file=font_file, font_family=font_family,
            )
            chain.extend(frags)

        if overlays_cfg.get("cta_endcard"):
            cta = overlays_cfg["cta_endcard"]
            frags, _ = build_cta_endcard_filters(
                w, h, safe, headline=cta["headline"], cta=cta["cta"], arrow=cta.get("arrow", "auto"),
                start=cta.get("start"), end=cta.get("end"), accent=cta.get("accent", "FF4D00"),
                font_file=font_file, font_family=font_family,
            )
            chain.extend(frags)

        v_pre_logo = f"[vout_pre{k}]"
        v_final = f"[vout{k}]"
        if logo_idx is not None:
            fc_parts.append(f"{branch_in[k]}" + ",".join(chain) + v_pre_logo)
            logo_w = int(overlays_cfg["logo"].get("scale", max(96, int(round(w * 0.14)))))
            m = safe["margins_px"]
            lpos = overlays_cfg["logo"].get("position", "top-left")
            lx = f"W-w-{m['right']}" if "right" in lpos else str(m["left"])
            ly = f"H-h-{m['bottom']}" if "bottom" in lpos else str(m["top"])
            fc_parts.append(f"[{logo_idx}:v]scale={logo_w}:-1[logo{k}]")
            fc_parts.append(f"{v_pre_logo}[logo{k}]overlay=x={lx}:y={ly}{v_final}")
        else:
            fc_parts.append(f"{branch_in[k]}" + ",".join(chain) + v_final)

        out_specs.append({
            "platform": plat,
            "output": resolve_path(ocfg["output"]),
            "frame": {"w": w, "h": h, "fps": fps},
            "safe_zone": safe["safe_rect_px"],
            "v_label": v_final,
            "encode": enc,
        })

    filter_complex = ";".join(fc_parts)
    cmd += ["-filter_complex", filter_complex]

    for ospec in out_specs:
        enc = ospec["encode"]
        vcodec, hw_extra = _select_vcodec(hw, enc["vcodec"])
        cmd += ["-map", ospec["v_label"]]
        if has_audio:
            cmd += ["-map", "[aout]"]
        cmd += ["-c:v", vcodec]
        if hw_extra:
            cmd += hw_extra
        else:
            crf_val = max(14, min(30, int(enc["crf"]) + crf_delta))
            cmd += ["-crf", str(crf_val), "-preset", enc["preset"]]
        cmd += ["-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
        if has_audio:
            cmd += ["-c:a", "aac", "-b:a", enc["audio_bitrate"], "-ar", "48000", "-ac", "2"]
        cmd += ["-movflags", "+faststart", "-map_metadata", "-1", ospec["output"]]

    return {
        "ok": True,
        "single_pass": True,
        "encode_passes": 1,
        "estimated_duration_s": round(sync_plan["trim_to_s"] or est_video_dur, 3),
        "audio_sync": sync_plan,
        "outputs": [{k: v for k, v in o.items() if k not in ("v_label", "encode")} for o in out_specs],
        "filter_complex": filter_complex,
        "command": cmd,
    }


def run_with_progress(cmd: List[str], total_duration_s: float, progress_jsonl: bool) -> int:
    """Execute FFmpeg while streaming structured JSONL progress events to stderr/stdout."""
    exec_cmd = [cmd[0], "-progress", "pipe:1", "-nostats"] + cmd[1:]
    proc = subprocess.Popen(exec_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    state: Dict[str, str] = {}
    t0 = time.time()
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        state[k] = v
        if k == "progress":
            out_us = int(state.get("out_time_us") or 0) if (state.get("out_time_us") or "").isdigit() else 0
            out_s = round(out_us / 1_000_000.0, 3)
            pct = min(100.0, round((out_s / total_duration_s) * 100.0, 1)) if total_duration_s > 0 else None
            if v == "end":
                pct = 100.0
            if progress_jsonl:
                ev = {
                    "event": "progress",
                    "status": v,
                    "percent": pct,
                    "out_time_s": out_s,
                    "fps": state.get("fps"),
                    "speed": state.get("speed"),
                    "elapsed_s": round(time.time() - t0, 2),
                }
                print(json.dumps(ev, ensure_ascii=False), flush=True)
            state = {}
    stderr_out = proc.stderr.read() if proc.stderr else ""
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg exited with code {rc}: {stderr_out[-800:]}")
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="Path to e-commerce project JSON")
    ap.add_argument("--hw", choices=["auto", "videotoolbox", "nvenc", "none"], default="none")
    ap.add_argument("--threads", type=int, default=None, help="Limit FFmpeg worker threads")
    ap.add_argument("--progress-jsonl", action="store_true", help="Stream JSONL progress lines during render")
    ap.add_argument("--dry-run", action="store_true", help="Compile filtergraph & print plan without encoding")
    ap.add_argument("--overwrite", action="store_true", help="Overwrite existing output files")
    ap.add_argument("--json", action="store_true", help="Output structured JSON")
    args = ap.parse_args()

    try:
        proj_path = Path(args.project).resolve()
        if not proj_path.is_file():
            raise FileNotFoundError(f"Project file not found: {proj_path}")
        project = json.loads(proj_path.read_text(encoding="utf-8"))
        plan = compile_project(project, base_dir=proj_path.parent, hw=args.hw, threads=args.threads, overwrite=args.overwrite)
        plan["dry_run"] = args.dry_run

        if not args.dry_run:
            if not _find_tool("ffmpeg"):
                raise RuntimeError("ffmpeg binary not found; run with --dry-run to inspect the compiled single-pass command.")
            for o in plan["outputs"]:
                Path(o["output"]).parent.mkdir(parents=True, exist_ok=True)
            run_with_progress(plan["command"], plan["estimated_duration_s"], progress_jsonl=args.progress_jsonl)
            plan["event"] = "completed"

        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        elif not args.progress_jsonl:
            outs = ", ".join(f"{o['platform']}:{o['output']}" for o in plan["outputs"])
            print(f"[{'DRY-RUN' if args.dry_run else 'DONE'}] single-pass ({len(plan['outputs'])} outputs) -> {outs}")
        return 0
    except Exception as exc:
        if args.json or args.progress_jsonl:
            print(json.dumps({"ok": False, "event": "error", "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

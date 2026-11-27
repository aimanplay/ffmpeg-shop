#!/usr/bin/env python3
"""Data-driven SKU matrix variant generator, localization aligner & policy pre-flight gate.

Turns a structured SKU matrix manifest (JSON) or ERP/PIM CSV feed into a deterministic set of
Hook x Body x CTA x Locale x Platform video variants with:
  1. Standardized ad-ops naming: {sku_id}_{locale}_{platform}_{hook_id}_{body_id}_{cta_id}_{hash6}.mp4
  2. Body segment cache keys so shared Body assets are reused across variants
  3. Audio-driven localization retiming plans (clamped to safe 0.85x-1.20x speed + freeze tail)
  4. Ad policy & currency/unit localization pre-flight gate before burning compute
  5. Controlled anti-dedup differentiation presets (metadata strip + subtle deterministic micro-jitter)
  6. Direct compilation to single_pass.py projects + parallel headless execution (--execute --jobs N)

Examples:
  python3 ecom_matrix.py --manifest templates/sku-matrix.json --dry-run --json
  python3 ecom_matrix.py --csv templates/sku-feed.csv --output-dir out/csv_batch --dry-run --json
  python3 ecom_matrix.py --manifest templates/sku-matrix.json --dedup light --execute --jobs 4 --json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import itertools
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ecom_platforms import ECOM_PLATFORMS, resolve_platform, _find_tool
from single_pass import compile_project, compute_audio_sync, run_with_progress

# High-risk ad policy phrases that trigger TikTok Shop / Meta Ads / Amazon rejection
BANNED_AD_PATTERNS: List[Tuple[str, str]] = [
    (r"\b100%\s*(cure|effective|guaranteed|safe|works)\b", "Absolute claim / exaggerated efficacy (TikTok/Meta/Amazon red line)"),
    (r"\b(miracle|instant\s+cure|doctors?\s+hate|before\s+and\s+after\s+weight\s+loss)\b", "Medical/misleading claim"),
    (r"\b(best\s+in\s+the\s+world|#1\s+guaranteed)\b", "Unsubstantiated superlative claim"),
    (r"\b(free\s+money|get\s+rich\s+quick)\b", "Deceptive financial claim"),
]

AMAZON_FORBIDDEN_PATTERNS: List[Tuple[str, str]] = [
    (r"(https?://|www\.|\.com\b)", "Amazon forbids external URLs in listing/SBV videos"),
    (r"\b(\d+%\s*off|limited\s+time|flash\s+sale|buy\s+now\s+today|only\s+\$\d+)\b", "Amazon listing/SBV prohibits time-sensitive pricing/promo claims"),
]

LOCALE_CURRENCY: Dict[str, str] = {
    "en-US": "$",
    "en-GB": "£",
    "de-DE": "€",
    "fr-FR": "€",
    "es-ES": "€",
    "es-MX": "$",
    "pt-BR": "R$",
    "ja-JP": "¥",
    "th-TH": "฿",
    "vi-VN": "₫",
    "id-ID": "Rp",
    "ar-SA": "SAR",
}


def deterministic_dedup(variant_id: str, level: str) -> Dict[str, Any]:
    """Generate deterministic, product-safe micro-differentiation parameters for ad-matrix dedup."""
    if level == "none":
        return {"level": "none", "strip_metadata": True, "speed_factor": 1.0, "zoom_factor": 1.0, "brightness": 0.0, "contrast": 1.0, "crf_delta": 0}
    digest = hashlib.sha256(variant_id.encode("utf-8")).digest()
    u0 = (digest[0] / 255.0) * 2.0 - 1.0  # -1..+1
    u1 = (digest[1] / 255.0)              # 0..+1
    u2 = (digest[2] / 255.0) * 2.0 - 1.0  # -1..+1
    u3 = digest[3] % 3 - 1                # -1, 0, +1

    if level == "light":
        return {
            "level": "light",
            "strip_metadata": True,
            "speed_factor": round(1.0 + u0 * 0.015, 4),   # ±1.5%
            "zoom_factor": round(1.0 + u1 * 0.015, 4),    # 1.000..1.015x (safe for product framing)
            "brightness": round(u2 * 0.012, 4),           # ±1.2%
            "contrast": round(1.0 + u2 * 0.015, 4),
            "crf_delta": int(u3),
        }
    # standard
    return {
        "level": "standard",
        "strip_metadata": True,
        "speed_factor": round(1.0 + u0 * 0.03, 4),        # ±3%
        "zoom_factor": round(1.0 + u1 * 0.025, 4),        # 1.000..1.025x
        "brightness": round(u2 * 0.02, 4),
        "contrast": round(1.0 + u2 * 0.025, 4),
        "crf_delta": int(u3),
    }


def preflight_variant(variant_id: str, platform: str, locale: str, texts: List[str], deal_price: Optional[str]) -> Dict[str, Any]:
    """Run ad compliance & locale currency consistency checks before spending compute."""
    issues: List[Dict[str, str]] = []
    blob = " | ".join(t for t in texts if t)
    for pat, reason in BANNED_AD_PATTERNS:
        if re.search(pat, blob, flags=re.IGNORECASE):
            issues.append({"severity": "FAIL", "code": "banned_claim", "detail": reason})
    if platform in ("amazon-listing", "amazon-sbv"):
        for pat, reason in AMAZON_FORBIDDEN_PATTERNS:
            if re.search(pat, blob, flags=re.IGNORECASE):
                issues.append({"severity": "FAIL", "code": "amazon_policy", "detail": reason})

    expected_curr = LOCALE_CURRENCY.get(locale)
    if expected_curr and deal_price:
        if expected_curr not in deal_price:
            issues.append({
                "severity": "WARN",
                "code": "currency_mismatch",
                "detail": f"Locale {locale} expects currency '{expected_curr}', but deal price is '{deal_price}'.",
            })

    status = "FAIL" if any(i["severity"] == "FAIL" for i in issues) else ("WARN" if issues else "PASS")
    return {"variant_id": variant_id, "status": status, "issues": issues}


def body_cache_key(body: Dict[str, Any], platform: str) -> str:
    payload = json.dumps({"src": body.get("src"), "in": body.get("in"), "out": body.get("out"), "platform": platform}, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:10]


def expand_manifest(manifest: Dict[str, Any], dedup_level: str, output_dir: Path) -> List[Dict[str, Any]]:
    """Expand Hook x Body x CTA x Locale x Platform into concrete single-pass variant specs."""
    sku_id = str(manifest.get("sku_id", "SKU001"))
    hooks = manifest.get("hooks") or [{"id": "H0"}]
    bodies = manifest.get("bodies") or []
    ctas = manifest.get("ctas") or [{"id": "C0"}]
    locales = manifest.get("locales") or [{"locale": "en-US"}]
    platforms = [resolve_platform(p) for p in (manifest.get("platforms") or ["tiktok-shop"])]

    if not bodies:
        raise ValueError("Manifest must contain at least one entry in 'bodies'.")

    variants: List[Dict[str, Any]] = []
    for hook, body, cta, loc, plat in itertools.product(hooks, bodies, ctas, locales, platforms):
        h_id = hook.get("id", "H1")
        b_id = body.get("id", "B1")
        c_id = cta.get("id", "C1")
        locale_code = loc.get("locale", "en-US")

        sig_raw = f"{sku_id}|{locale_code}|{plat}|{h_id}|{b_id}|{c_id}"
        short_hash = hashlib.sha1(sig_raw.encode("utf-8")).hexdigest()[:6]
        variant_id = f"{sku_id}_{locale_code}_{plat}_{h_id}_{b_id}_{c_id}_{short_hash}"
        out_path = str(output_dir / f"{variant_id}.mp4")

        clips: List[Dict[str, Any]] = []
        if hook.get("src"):
            clips.append({k: hook[k] for k in ("src", "in", "out", "speed", "duration_s", "focus_x", "focus_y") if k in hook})
        clips.append({k: body[k] for k in ("src", "in", "out", "speed", "duration_s", "focus_x", "focus_y") if k in body})
        if cta.get("src"):
            clips.append({k: cta[k] for k in ("src", "in", "out", "speed", "duration_s", "focus_x", "focus_y") if k in cta})

        # Estimate raw video duration for localization alignment
        raw_dur = 0.0
        for c in clips:
            if c.get("duration_s"):
                raw_dur += float(c["duration_s"]) / max(0.1, float(c.get("speed", 1.0)))
            elif c.get("out") is not None:
                raw_dur += max(0.0, float(c["out"]) - float(c.get("in", 0))) / max(0.1, float(c.get("speed", 1.0)))

        # Build localized overlays
        overlays: Dict[str, Any] = {}
        if loc.get("deal_price"):
            overlays["price_tag"] = {
                "orig": loc.get("orig_price"),
                "deal": loc["deal_price"],
                "badge": loc.get("badge"),
                "position": "top-right",
                "start": 1.0,
            }
        if loc.get("social_proof"):
            overlays["social_proof"] = loc["social_proof"]
        if loc.get("cta_text") or cta.get("cta_text"):
            cta_start = max(0.0, round((loc.get("voiceover_duration_s") or raw_dur or 15.0) - 3.5, 2))
            overlays["cta_endcard"] = {
                "headline": loc.get("cta_headline") or cta.get("headline") or loc.get("badge") or "Limited Offer",
                "cta": loc.get("cta_text") or cta.get("cta_text"),
                "start": cta_start,
            }
        if manifest.get("logo"):
            overlays["logo"] = manifest["logo"]

        # Pre-flight ad policy & localization gate
        texts_to_check = [
            str(hook.get("title") or ""),
            str(loc.get("badge") or ""),
            str(loc.get("cta_headline") or ""),
            str(loc.get("cta_text") or cta.get("cta_text") or ""),
            str(loc.get("script_text") or ""),
        ]
        gate = preflight_variant(variant_id, plat, locale_code, texts_to_check, loc.get("deal_price"))

        dedup_cfg = deterministic_dedup(variant_id, dedup_level)
        audio_sync = {
            "target_audio_duration_s": loc.get("voiceover_duration_s"),
            "min_speed": float(manifest.get("min_sync_speed", 0.85)),
            "max_speed": float(manifest.get("max_sync_speed", 1.20)),
        }

        proj: Dict[str, Any] = {
            "platform": plat,
            "output": out_path,
            "clips": clips,
            "font_file": loc.get("font_file") or manifest.get("font_file"),
            "font": loc.get("font") or manifest.get("font"),
            "audio": {
                "voiceover": loc.get("voiceover"),
                "music": loc.get("music") or manifest.get("music"),
                "music_volume_db": manifest.get("music_volume_db", -18.0),
                "duck": True,
                "lufs": -14.0,
                "tp": -1.0,
            },
            "audio_sync": audio_sync,
            "captions": {"srt": loc["srt"], "size": 22} if loc.get("srt") else {},
            "overlays": overlays,
            "dedup": dedup_cfg,
        }

        variants.append({
            "variant_id": variant_id,
            "sku_id": sku_id,
            "locale": locale_code,
            "platform": plat,
            "components": {"hook": h_id, "body": b_id, "cta": c_id},
            "body_cache_key": body_cache_key(body, plat),
            "preflight": gate,
            "dedup": dedup_cfg,
            "output": out_path,
            "project": proj,
        })

    return variants


def expand_csv(csv_path: Path, dedup_level: str, output_dir: Path) -> List[Dict[str, Any]]:
    """Expand an ERP/PIM CSV feed (one row per SKU/locale/platform) into variants."""
    variants: List[Dict[str, Any]] = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for idx, row in enumerate(reader, start=1):
            sku_id = (row.get("sku_id") or f"SKU{idx:03d}").strip()
            locale_code = (row.get("locale") or "en-US").strip()
            plat = resolve_platform(row.get("platform") or "tiktok-shop")
            hook_src = (row.get("hook_src") or "").strip()
            body_src = (row.get("body_src") or "").strip()
            if not body_src:
                raise ValueError(f"CSV row {idx} ({sku_id}): missing required column 'body_src'")

            manifest = {
                "sku_id": sku_id,
                "platforms": [plat],
                "hooks": [{"id": (row.get("hook_id") or "H1").strip(), "src": hook_src, "duration_s": float(row["hook_dur_s"]) if row.get("hook_dur_s") else None}] if hook_src else [{"id": "H0"}],
                "bodies": [{"id": (row.get("body_id") or "B1").strip(), "src": body_src, "duration_s": float(row["body_dur_s"]) if row.get("body_dur_s") else None}],
                "ctas": [{"id": (row.get("cta_id") or "C1").strip(), "cta_text": (row.get("cta_text") or "").strip() or None}],
                "locales": [{
                    "locale": locale_code,
                    "orig_price": (row.get("orig_price") or "").strip() or None,
                    "deal_price": (row.get("deal_price") or "").strip() or None,
                    "badge": (row.get("badge") or "").strip() or None,
                    "cta_headline": (row.get("cta_headline") or "").strip() or None,
                    "cta_text": (row.get("cta_text") or "").strip() or None,
                    "voiceover": (row.get("voiceover") or "").strip() or None,
                    "voiceover_duration_s": float(row["voiceover_dur_s"]) if row.get("voiceover_dur_s") else None,
                    "srt": (row.get("srt") or "").strip() or None,
                    "font_file": (row.get("font_file") or "").strip() or None,
                }],
                "music": (row.get("music") or "").strip() or None,
            }
            variants.extend(expand_manifest(manifest, dedup_level=dedup_level, output_dir=output_dir))
    return variants


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src_grp = ap.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--manifest", help="Path to SKU matrix JSON manifest")
    src_grp.add_argument("--csv", help="Path to ERP/PIM CSV feed")
    ap.add_argument("--output-dir", default="out/matrix", help="Directory for generated variant MP4s")
    ap.add_argument("--dedup", choices=["none", "light", "standard"], default="light", help="Controlled anti-dedup differentiation level")
    ap.add_argument("--hw", choices=["auto", "videotoolbox", "nvenc", "none"], default="none")
    ap.add_argument("--threads", type=int, default=None, help="FFmpeg threads per worker")
    ap.add_argument("--jobs", type=int, default=2, help="Parallel worker count when --execute is set")
    ap.add_argument("--skip-failed-gate", action="store_true", help="Skip variants that FAIL ad-policy gate instead of aborting")
    ap.add_argument("--write-plan", metavar="PATH", help="Write compiled matrix plan JSON to PATH")
    ap.add_argument("--dry-run", action="store_true", help="Plan and pre-flight check without executing ffmpeg")
    ap.add_argument("--execute", action="store_true", help="Execute compiled single-pass jobs in parallel")
    ap.add_argument("--overwrite", action="store_true", help="Overwrite existing output files")
    ap.add_argument("--json", action="store_true", help="Output structured JSON")
    args = ap.parse_args()

    try:
        if args.manifest:
            src_path = Path(args.manifest).resolve()
            base_dir = src_path.parent
            manifest = json.loads(src_path.read_text(encoding="utf-8"))
            out_dir = Path(args.output_dir)
            if not out_dir.is_absolute():
                out_dir = (base_dir / out_dir).resolve()
            variants = expand_manifest(manifest, dedup_level=args.dedup, output_dir=out_dir)
        else:
            src_path = Path(args.csv).resolve()
            base_dir = src_path.parent
            out_dir = Path(args.output_dir)
            if not out_dir.is_absolute():
                out_dir = (base_dir / out_dir).resolve()
            variants = expand_csv(src_path, dedup_level=args.dedup, output_dir=out_dir)

        # Compile every variant via single_pass.compile_project
        compiled_items: List[Dict[str, Any]] = []
        unique_body_keys = set()
        gate_fail_count = 0
        gate_warn_count = 0

        for v in variants:
            unique_body_keys.add(v["body_cache_key"])
            if v["preflight"]["status"] == "FAIL":
                gate_fail_count += 1
            elif v["preflight"]["status"] == "WARN":
                gate_warn_count += 1
            compiled = compile_project(v["project"], base_dir=base_dir, hw=args.hw, threads=args.threads, overwrite=args.overwrite)
            compiled_items.append({
                "variant_id": v["variant_id"],
                "sku_id": v["sku_id"],
                "locale": v["locale"],
                "platform": v["platform"],
                "components": v["components"],
                "body_cache_key": v["body_cache_key"],
                "preflight": v["preflight"],
                "audio_sync": compiled["audio_sync"],
                "dedup": v["dedup"],
                "output": v["output"],
                "command": compiled["command"],
                "estimated_duration_s": compiled["estimated_duration_s"],
            })

        total = len(compiled_items)
        reuse_ratio = round(1.0 - (len(unique_body_keys) / total), 3) if total > 0 else 0.0
        summary = {
            "ok": gate_fail_count == 0 or args.skip_failed_gate,
            "mode": "execute" if (args.execute and not args.dry_run) else "dry_run",
            "total_variants": total,
            "unique_body_keys": len(unique_body_keys),
            "body_cache_reuse_ratio": reuse_ratio,
            "preflight_summary": {"pass": total - gate_fail_count - gate_warn_count, "warn": gate_warn_count, "fail": gate_fail_count},
            "dedup_level": args.dedup,
            "output_dir": str(out_dir),
            "variants": compiled_items,
        }

        if args.write_plan:
            plan_p = Path(args.write_plan)
            plan_p.parent.mkdir(parents=True, exist_ok=True)
            plan_p.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

        if args.execute and not args.dry_run:
            if gate_fail_count > 0 and not args.skip_failed_gate:
                raise RuntimeError(f"Pre-flight ad compliance gate failed on {gate_fail_count}/{total} variant(s); fix copy or pass --skip-failed-gate.")
            if not _find_tool("ffmpeg"):
                raise RuntimeError("ffmpeg binary not found; run with --dry-run to inspect the matrix plan.")
            out_dir.mkdir(parents=True, exist_ok=True)
            runnable = [it for it in compiled_items if it["preflight"]["status"] != "FAIL"]

            def _run_one(item: Dict[str, Any]) -> Dict[str, Any]:
                run_with_progress(item["command"], item["estimated_duration_s"], progress_jsonl=False)
                return {"variant_id": item["variant_id"], "status": "rendered", "output": item["output"]}

            results = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as ex:
                futs = [ex.submit(_run_one, it) for it in runnable]
                for fut in concurrent.futures.as_completed(futs):
                    results.append(fut.result())
            summary["executed"] = results

        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            ps = summary["preflight_summary"]
            print(f"[{summary['mode'].upper()}] {total} variants | body_reuse={int(reuse_ratio*100)}% | gate: PASS={ps['pass']} WARN={ps['warn']} FAIL={ps['fail']}")
            for it in compiled_items:
                st = it["preflight"]["status"]
                sync_s = it["audio_sync"]["strategy"]
                print(f"  [{st:4s}] {it['variant_id']}  (sync={sync_s}, speed={it['dedup']['speed_factor']}x)")
        return 0 if summary["ok"] else 1
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

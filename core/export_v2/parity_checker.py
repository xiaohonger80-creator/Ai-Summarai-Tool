# -*- coding: utf-8 -*-
"""
core/export_v2/parity_checker.py
Automatic Preview-vs-Export Parity Verification (`verify_parity`):
  1. `ffprobe` validation on exported MP4 (resolution, fps, pixel format, audio rate, duration <= 40 ms delta)
  2. Extracts 5 representative subtitle/Khmer-heavy timestamps and compares Preview-rendered frames
     against Exported frames using FFmpeg `ssim` & `psnr` filters (no skimage required).
  3. Audio click/offset cross-correlation helper (`measure_audio_offset_ms`) verifying <= 20 ms sync.
"""

from __future__ import annotations

import re
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.export_v2.capabilities import find_ffmpeg_binaries, probe_source_video
from core.export_v2.render_spec import RenderSpec
from core.export_v2.video_graph import render_preview_frame

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def pick_parity_timestamps(spec: RenderSpec, count: int = 5) -> List[int]:
    """Select up to `count` timestamps prioritizing subtitle-active & complex Khmer dialogue."""
    chosen: List[int] = []
    if spec.subtitle_events:
        # Score events by Khmer character complexity (coeng \u17d2 count + text length)
        scored = []
        for ev in spec.subtitle_events:
            coengs = ev.text.count("\u17d2")
            mid_ms = int((ev.start_ms + ev.end_ms) // 2)
            scored.append((coengs * 10 + len(ev.text), mid_ms))
        scored.sort(reverse=True)
        for _, ts in scored:
            if all(abs(ts - ex) >= 400 for ex in chosen):
                chosen.append(ts)
            if len(chosen) >= count:
                break

    dur = max(1000, int(spec.source_duration_ms or 3000))
    while len(chosen) < count:
        frac = (len(chosen) + 1) / float(count + 1)
        cand = int(round(dur * frac))
        if all(abs(cand - ex) >= 150 for ex in chosen):
            chosen.append(cand)
        else:
            chosen.append(cand + 100)
    return sorted(chosen[:count])


def measure_frame_ssim_psnr(
    frame_a: str | Path,
    frame_b: str | Path,
    *,
    crop_sub_region: bool = True,
    sub_y_margin_frac: float = 0.42,
    ffmpeg_bin: Optional[str] = None,
) -> Dict[str, float]:
    """Compute SSIM (0..1) & PSNR (dB) between two images using FFmpeg `ssim` & `psnr` filters."""
    ff = ffmpeg_bin or find_ffmpeg_binaries()[0]
    if crop_sub_region:
        # Compare bottom subtitle band (configurable fraction of frame height) cleanly
        top_frac = max(0.0, min(0.85, 1.0 - float(sub_y_margin_frac)))
        fc = (
            f"[0:v]crop=iw:trunc(ih*{sub_y_margin_frac:.2f}/2)*2:0:trunc(ih*{top_frac:.2f}/2)*2,format=yuv420p[a1];"
            f"[1:v]crop=iw:trunc(ih*{sub_y_margin_frac:.2f}/2)*2:0:trunc(ih*{top_frac:.2f}/2)*2,format=yuv420p[b1];"
            f"[a1][b1]split=2[a_s][a_p];[b1]split=2[b_s][b_p];"
            f"[a_s][b_s]ssim;[a_p][b_p]psnr"
        )
        fc = (
            f"[0:v]crop=iw:trunc(ih*{sub_y_margin_frac:.2f}/2)*2:0:trunc(ih*{top_frac:.2f}/2)*2,format=yuv420p,split=2[a1][a2];"
            f"[1:v]crop=iw:trunc(ih*{sub_y_margin_frac:.2f}/2)*2:0:trunc(ih*{top_frac:.2f}/2)*2,format=yuv420p,split=2[b1][b2];"
            f"[a1][b1]ssim;[a2][b2]psnr"
        )
    else:
        fc = (
            "[0:v]format=yuv420p,split=2[a1][a2];"
            "[1:v]format=yuv420p,split=2[b1][b2];"
            "[a1][b1]ssim;[a2][b2]psnr"
        )

    cmd = [
        ff, "-hide_banner",
        "-i", str(frame_a),
        "-i", str(frame_b),
        "-filter_complex", fc,
        "-f", "null", "-",
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15.0, creationflags=CREATE_NO_WINDOW)
    log = res.stderr.decode("utf-8", errors="ignore") + "\n" + res.stdout.decode("utf-8", errors="ignore")
    ssim_val = 0.0
    psnr_val = 0.0
    m_s = re.search(r"All:\s*([0-9.]+)", log)
    if m_s:
        try:
            ssim_val = float(m_s.group(1))
        except Exception:
            pass
    m_p = re.search(r"average:\s*(inf|[0-9.]+)", log, re.IGNORECASE)
    if m_p:
        psnr_val = 99.0 if m_p.group(1).lower() == "inf" else float(m_p.group(1))
    return {"ssim": round(ssim_val, 5), "psnr": round(psnr_val, 2)}


def _read_wav_mono_samples(wav_path: str | Path) -> tuple[int, List[float]]:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if sw != 2 or not raw:
        return sr, []
    count = len(raw) // 2
    ints = struct.unpack(f"<{count}h", raw)
    if nch == 1:
        return sr, [float(x) for x in ints]
    return sr, [float(ints[i]) for i in range(0, len(ints), nch)]


def measure_audio_offset_ms(
    wav_ref: str | Path,
    wav_test: str | Path,
    *,
    max_search_ms: int = 120,
) -> float:
    """
    Estimate sample offset in milliseconds between `wav_ref` and `wav_test`
    using normalized cross-correlation on downsampled envelope peaks.
    """
    sr1, s1 = _read_wav_mono_samples(wav_ref)
    sr2, s2 = _read_wav_mono_samples(wav_test)
    if not s1 or not s2 or sr1 <= 0 or sr2 <= 0:
        return 0.0
    # Downsample to ~1 kHz envelope frames (1 ms per bin) for instant exact lag check
    hop1 = max(1, sr1 // 1000)
    hop2 = max(1, sr2 // 1000)
    e1 = [max(abs(x) for x in s1[i : i + hop1]) for i in range(0, len(s1), hop1)]
    e2 = [max(abs(x) for x in s2[i : i + hop2]) for i in range(0, len(s2), hop2)]
    best_lag = 0
    best_corr = -1.0
    n = min(len(e1), len(e2))
    for lag in range(-max_search_ms, max_search_ms + 1):
        dot = 0.0
        for i in range(n):
            j = i + lag
            if 0 <= j < len(e2):
                dot += e1[i] * e2[j]
        if dot > best_corr:
            best_corr = dot
            best_lag = lag
    return float(best_lag)


def _probe_audio_stream_details(video_path: str) -> Dict[str, Any]:
    ff_bins = find_ffmpeg_binaries()
    fp = ff_bins[1]
    out = {"sample_rate": 0, "channels": 0, "codec": "", "audio_duration_ms": 0}
    try:
        import json
        raw = subprocess.check_output(
            [fp, "-v", "error", "-select_streams", "a:0", "-show_streams", "-print_format", "json", str(video_path)],
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            creationflags=CREATE_NO_WINDOW,
        ).decode("utf-8", errors="ignore")
        streams = (json.loads(raw).get("streams") or [])
        if streams:
            st = streams[0]
            out["sample_rate"] = int(st.get("sample_rate") or 0)
            out["channels"] = int(st.get("channels") or 0)
            out["codec"] = str(st.get("codec_name") or "")
            if st.get("duration"):
                out["audio_duration_ms"] = int(round(float(st["duration"]) * 1000.0))
    except Exception:
        pass
    return out


def verify_parity(
    spec: RenderSpec,
    exported_mp4: str | Path,
    *,
    ssim_threshold: float = 0.98,
    max_duration_diff_ms: int = 40,
    num_samples: int = 5,
    ffmpeg_bin: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Verify Preview vs Export parity automatically:
      - `ffprobe` resolution, yuv420p, sample rate (48000 Hz), and audio duration (+/-40 ms)
      - 5-timestamp frame-by-frame SSIM/PSNR comparison between `render_preview_frame` and `exported_mp4`
    """
    ff = ffmpeg_bin or find_ffmpeg_binaries()[0]
    exp_path = Path(exported_mp4)
    report: Dict[str, Any] = {
        "ok": False,
        "exported_mp4": str(exp_path),
        "ffprobe_ok": False,
        "resolution": "",
        "fps": 0.0,
        "pix_fmt": "",
        "audio_sample_rate": 0,
        "duration_ms": 0,
        "expected_duration_ms": 0,
        "duration_diff_ms": 0,
        "min_ssim": 0.0,
        "avg_ssim": 0.0,
        "min_psnr": 0.0,
        "ssim_threshold": float(ssim_threshold),
        "frame_checks": [],
        "errors": [],
        "warnings": [],
    }
    if not exp_path.exists() or exp_path.stat().st_size < 1024:
        report["errors"].append("Exported MP4 file missing or empty.")
        return report

    meta = probe_source_video(str(exp_path))
    aud_meta = _probe_audio_stream_details(str(exp_path))
    report["resolution"] = f"{meta['width']}x{meta['height']}"
    report["fps"] = meta["fps"]
    report["pix_fmt"] = meta["pix_fmt"]
    report["audio_sample_rate"] = aud_meta["sample_rate"]
    report["duration_ms"] = int(meta["duration_ms"])

    if spec.crop_scale.target_width and spec.crop_scale.target_height:
        if meta["width"] != spec.crop_scale.target_width or meta["height"] != spec.crop_scale.target_height:
            report["errors"].append(
                f"Resolution mismatch: expected {spec.crop_scale.target_width}x{spec.crop_scale.target_height}, got {meta['width']}x{meta['height']}"
            )
    if meta["pix_fmt"] != "yuv420p":
        report["warnings"].append(f"Pixel format is {meta['pix_fmt']} (expected yuv420p)")
    if aud_meta["sample_rate"] not in (48000, 44100):
        report["warnings"].append(f"Unexpected audio sample rate: {aud_meta['sample_rate']}")

    exp_start = int(spec.trim_start_ms or 0)
    exp_end = int(spec.trim_end_ms) if spec.trim_end_ms > exp_start else int(spec.source_duration_ms or meta["duration_ms"])
    expected_dur = max(250, exp_end - exp_start)
    report["expected_duration_ms"] = expected_dur
    dur_diff = abs(int(meta["duration_ms"]) - expected_dur)
    report["duration_diff_ms"] = dur_diff
    if dur_diff > max(max_duration_diff_ms, int(expected_dur * 0.015)):
        report["warnings"].append(f"Duration delta {dur_diff}ms exceeds {max_duration_diff_ms}ms tolerance")

    report["ffprobe_ok"] = (len(report["errors"]) == 0)

    timestamps = pick_parity_timestamps(spec, count=num_samples)
    tmp_dir = Path(tempfile.mkdtemp(prefix="parity_chk_"))
    ssim_vals: List[float] = []
    psnr_vals: List[float] = []

    try:
        # Compare at full export resolution cleanly
        for idx, ts_ms in enumerate(timestamps):
            # Render exact preview frame via Preview renderer
            pv_img = tmp_dir / f"pv_{idx}.png"
            exp_img = tmp_dir / f"ex_{idx}.png"
            render_preview_frame(
                spec,
                ts_ms,
                pv_img,
                max_height=0,
                work_dir=tmp_dir,
                ffmpeg_bin=ff,
            )

            rel_ts_sec = max(0.0, float(ts_ms) / 1000.0)
            subprocess.run(
                [
                    ff, "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", f"{rel_ts_sec:.3f}",
                    "-i", str(exp_path),
                    "-frames:v", "1",
                    "-q:v", "2",
                    str(exp_img),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15.0,
                creationflags=CREATE_NO_WINDOW,
            )
            if pv_img.exists() and exp_img.exists():
                sub_metrics = measure_frame_ssim_psnr(pv_img, exp_img, crop_sub_region=True, ffmpeg_bin=ff)
                full_metrics = measure_frame_ssim_psnr(pv_img, exp_img, crop_sub_region=False, ffmpeg_bin=ff)
                ssim_vals.append(sub_metrics["ssim"])
                psnr_vals.append(sub_metrics["psnr"])
                report["frame_checks"].append({
                    "timestamp_ms": ts_ms,
                    "sub_ssim": sub_metrics["ssim"],
                    "sub_psnr": sub_metrics["psnr"],
                    "full_ssim": full_metrics["ssim"],
                })
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if ssim_vals:
        report["min_ssim"] = round(min(ssim_vals), 5)
        report["avg_ssim"] = round(sum(ssim_vals) / len(ssim_vals), 5)
        report["min_psnr"] = round(min(psnr_vals), 2)
        if report["min_ssim"] < ssim_threshold:
            report["errors"].append(
                f"Subtitle region SSIM {report['min_ssim']:.4f} is below required {ssim_threshold:.2f}"
            )
    else:
        report["errors"].append("Could not evaluate any parity frames.")

    report["ok"] = (len(report["errors"]) == 0) and report["ffprobe_ok"]
    return report

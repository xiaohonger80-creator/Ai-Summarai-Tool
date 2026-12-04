# -*- coding: utf-8 -*-
"""
core/export_v2/audio_graph.py
Unified FFmpeg `filter_complex` audio builder used IDENTICALLY by Preview Mix and Export:
  - Sample-accurate timing (`ms` -> exact `adelay` + `asetpts=PTS-STARTPTS`)
  - Automatic chained `atempo` when speed lies outside `[0.5, 2.0]`
  - Optional `sidechaincompress` ducking of original/BGM under dubbed speech
  - `amix=...:normalize=0` + single-pass `loudnorm` + locked `48000 Hz` stereo
  - Windowed `[window_start_ms, window_end_ms]` slicing so chunk boundaries never clip speech!
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.export_v2.capabilities import find_ffmpeg_binaries
from core.export_v2.render_spec import DubClipSpec, RenderSpec

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def build_atempo_chain(speed: float) -> str:
    """Build valid FFmpeg `atempo` chain for any speed in `[0.1, 8.0]` (chaining outside `0.5..2.0`)."""
    s = max(0.1, min(8.0, float(speed or 1.0)))
    if abs(s - 1.0) < 0.001:
        return ""
    parts: List[str] = []
    while s > 2.0 + 1e-6:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5 - 1e-6:
        parts.append("atempo=0.5")
        s /= 0.5
    parts.append(f"atempo={s:.5f}")
    return ",".join(parts)


def _clip_effective_duration_ms(clip: DubClipSpec) -> int:
    if clip.duration_ms and clip.duration_ms > 0:
        return int(round(clip.duration_ms / max(0.2, float(clip.speed or 1.0))))
    # Fallback conservative upper window when probing wasn't cached (30s max)
    return 30000


def build_audio_filter_graph(
    spec: RenderSpec,
    *,
    source_input_idx: int = 0,
    first_extra_input_idx: int = 1,
    has_source_audio: Optional[bool] = None,
    window_start_ms: int = 0,
    window_end_ms: Optional[int] = None,
    total_duration_ms: Optional[int] = None,
    output_label: str = "aout",
    apply_loudnorm: bool = True,
) -> Tuple[List[str], List[str], str]:
    """
    Build deterministic extra inputs (`['-i', path, ...]`) and FFmpeg filter_complex parts
    for the unified audio graph.

    Returns `(extra_input_args, filter_parts, output_label)`.
    """
    aud = spec.audio
    sr = int(aud.sample_rate or 48000)
    src_has_audio = spec.has_source_audio if has_source_audio is None else bool(has_source_audio)

    # Determine target window duration in seconds cleanly
    w_start = max(0, int(window_start_ms or 0))
    if window_end_ms is not None and window_end_ms > w_start:
        dur_ms = int(window_end_ms - w_start)
    elif total_duration_ms is not None and total_duration_ms > 0:
        dur_ms = int(total_duration_ms)
    elif spec.trim_end_ms > spec.trim_start_ms:
        dur_ms = int(spec.trim_end_ms - spec.trim_start_ms)
    else:
        dur_ms = max(500, int(spec.source_duration_ms or 10000))
    dur_s = max(0.25, dur_ms / 1000.0)
    w_end = w_start + dur_ms

    extra_inputs: List[str] = []
    filters: List[str] = []
    next_idx = int(first_extra_input_idx)

    # 1. Original / Background Bed Labels
    bgm_labels: List[str] = []
    want_orig = src_has_audio and (not aud.mute_original) and (aud.orig_gain > 0.001)
    if want_orig:
        lbl = "a_orig"
        filters.append(
            f"[{source_input_idx}:a]aformat=sample_rates={sr}:channel_layouts=stereo,"
            f"asetpts=PTS-STARTPTS,volume={aud.orig_gain:.4f},atrim=0:{dur_s:.4f}[{lbl}]"
        )
        bgm_labels.append(f"[{lbl}]")

    if aud.custom_bgm_path and Path(aud.custom_bgm_path).exists() and aud.custom_bgm_gain > 0.001:
        bgm_idx = next_idx
        next_idx += 1
        ss_bgm = w_start / 1000.0
        extra_inputs.extend(["-stream_loop", "-1", "-ss", f"{ss_bgm:.3f}", "-i", str(aud.custom_bgm_path)])
        lbl = "a_cbgm"
        filters.append(
            f"[{bgm_idx}:a]aformat=sample_rates={sr}:channel_layouts=stereo,"
            f"atrim=0:{dur_s:.4f},asetpts=PTS-STARTPTS,volume={aud.custom_bgm_gain:.4f}[{lbl}]"
        )
        bgm_labels.append(f"[{lbl}]")

    # 2. Dubbed Voice Clips (placed sample-accurately via adelay & chained atempo)
    voice_labels: List[str] = []
    for clip in spec.dub_clips or []:
        if not clip.file_path or not Path(clip.file_path).exists():
            continue
        c_start = int(clip.start_ms)
        c_dur = _clip_effective_duration_ms(clip)
        c_end = c_start + c_dur
        if c_end <= w_start or c_start >= w_end:
            continue

        c_idx = next_idx
        next_idx += 1
        extra_inputs.extend(["-i", str(clip.file_path)])
        v_lbl = f"a_dub_{c_idx}"

        chain: List[str] = [f"aformat=sample_rates={sr}:channel_layouts=stereo"]
        atempo_str = build_atempo_chain(clip.speed)
        if atempo_str:
            chain.append(atempo_str)

        if c_start < w_start:
            trim_head_s = (w_start - c_start) / 1000.0
            chain.append(f"atrim=start={trim_head_s:.4f}")
            chain.append("asetpts=PTS-STARTPTS")
            rel_delay_ms = 0
        else:
            rel_delay_ms = max(0, c_start - w_start)
            chain.append("asetpts=PTS-STARTPTS")
            chain.append("afade=t=in:d=0.010")

        max_tail_s = max(0.05, (w_end - max(c_start, w_start)) / 1000.0)
        chain.append(f"atrim=0:{max_tail_s:.4f}")
        chain.append(f"volume={clip.gain:.4f}")
        if rel_delay_ms > 0:
            chain.append(f"adelay={rel_delay_ms}|{rel_delay_ms}:all=1")

        filters.append(f"[{c_idx}:a]{','.join(chain)}[{v_lbl}]")
        voice_labels.append(f"[{v_lbl}]")

    # 3. Combine Dub Voices
    if not voice_labels:
        filters.append(f"aevalsrc=0:channel_layout=stereo:sample_rate={sr}:d={dur_s:.4f}[voice_raw]")
    elif len(voice_labels) == 1:
        filters.append(f"{voice_labels[0]}apad=whole_dur={dur_s:.4f},atrim=0:{dur_s:.4f}[voice_raw]")
    else:
        filters.append(
            f"{''.join(voice_labels)}amix=inputs={len(voice_labels)}:duration=longest:dropout_transition=0:normalize=0,"
            f"apad=whole_dur={dur_s:.4f},atrim=0:{dur_s:.4f}[voice_raw]"
        )

    # 4. Combine BGM & Sidechain Ducking + Single-Pass Loudnorm
    if bgm_labels:
        if len(bgm_labels) == 1:
            filters.append(f"{bgm_labels[0]}apad=whole_dur={dur_s:.4f},atrim=0:{dur_s:.4f}[bgm_raw]")
        else:
            filters.append(
                f"{''.join(bgm_labels)}amix=inputs={len(bgm_labels)}:duration=longest:dropout_transition=0:normalize=0,"
                f"apad=whole_dur={dur_s:.4f},atrim=0:{dur_s:.4f}[bgm_raw]"
            )

        if aud.duck_under_dub and voice_labels:
            filters.append("[voice_raw]asplit=2[v_out][v_sc]")
            filters.append(
                f"[bgm_raw][v_sc]sidechaincompress=threshold={aud.duck_threshold:.4f}"
                f":ratio={aud.duck_ratio:.2f}:attack={aud.duck_attack_ms:.1f}:release={aud.duck_release_ms:.1f}[bgm_ducked]"
            )
            mixed_lbl = "amix_pre"
            filters.append(
                f"[bgm_ducked][v_out]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                f"atrim=0:{dur_s:.4f}[{mixed_lbl}]"
            )
        else:
            mixed_lbl = "amix_pre"
            filters.append(
                f"[bgm_raw][voice_raw]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                f"atrim=0:{dur_s:.4f}[{mixed_lbl}]"
            )
    else:
        mixed_lbl = "voice_raw"

    if apply_loudnorm:
        filters.append(
            f"[{mixed_lbl}]loudnorm=I={aud.loudnorm_i:.1f}:TP={aud.loudnorm_tp:.1f}:LRA={aud.loudnorm_lra:.1f},"
            f"aformat=sample_rates={sr}:channel_layouts=stereo[{output_label}]"
        )
    else:
        filters.append(f"[{mixed_lbl}]aformat=sample_rates={sr}:channel_layouts=stereo[{output_label}]")

    return extra_inputs, filters, output_label


def render_preview_audio_mix(
    spec: RenderSpec,
    out_wav_path: str | Path,
    *,
    start_ms: int = 0,
    duration_ms: int = 0,
    ffmpeg_bin: Optional[str] = None,
) -> Path:
    """
    Render the EXACT same audio graph from `RenderSpec` to a PCM WAV (`48000 Hz`, stereo)
    for preview playback and audio parity checks.
    """
    ff = ffmpeg_bin or find_ffmpeg_binaries()[0]
    dest = Path(out_wav_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    w_start = max(0, int(start_ms or 0))
    w_end = (w_start + int(duration_ms)) if duration_ms and duration_ms > 0 else None

    src_inputs: List[str] = []
    first_extra = 0
    src_has_aud = bool(spec.has_source_audio and spec.source_path and Path(spec.source_path).exists())
    if src_has_aud:
        if w_start > 0:
            src_inputs.extend(["-ss", f"{w_start / 1000.0:.3f}"])
        src_inputs.extend(["-i", str(spec.source_path)])
        first_extra = 1

    extra_inputs, a_filters, a_lbl = build_audio_filter_graph(
        spec,
        source_input_idx=0,
        first_extra_input_idx=first_extra,
        has_source_audio=src_has_aud,
        window_start_ms=w_start,
        window_end_ms=w_end,
        output_label="aout",
    )

    fc_script = dest.parent / f"_preview_audio_{dest.stem}.ffscript"
    fc_script.write_text(";".join(a_filters), encoding="utf-8")

    sr = int(spec.audio.sample_rate or 48000)
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        *src_inputs,
        *extra_inputs,
        "-filter_complex_script", str(fc_script),
        "-map", f"[{a_lbl}]",
        "-c:a", "pcm_s16le", "-ar", str(sr), "-ac", "2",
        str(dest),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60.0, creationflags=CREATE_NO_WINDOW)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.decode("utf-8", errors="ignore")[-400:])
    finally:
        fc_script.unlink(missing_ok=True)
    return dest

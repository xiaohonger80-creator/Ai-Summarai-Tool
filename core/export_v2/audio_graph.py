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

import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.export_v2.capabilities import find_ffmpeg_binaries
from core.export_v2.render_spec import DubClipSpec, RenderSpec

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
_MAX_CLIPS_SINGLE_PASS = 35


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


def _build_single_clip_chain(
    clip: DubClipSpec,
    sr: int,
    w_start: int,
    w_end: int,
) -> str:
    chain: List[str] = [f"aformat=sample_rates={sr}:channel_layouts=stereo"]
    atempo_str = build_atempo_chain(clip.speed)
    if atempo_str:
        chain.append(atempo_str)

    c_start = int(clip.start_ms)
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
    return ",".join(chain)


def _run_premix_ffscript(
    ff: str,
    input_files: List[str],
    filter_text: str,
    out_label: str,
    out_wav: Path,
    sr: int,
    work_dir: Path,
) -> None:
    fc_script = work_dir / f"_pmx_{uuid.uuid4().hex[:8]}.ffscript"
    fc_script.write_text(filter_text, encoding="utf-8")
    in_args: List[str] = []
    for fpath in input_files:
        in_args.extend(["-i", str(fpath)])
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-threads", "2", "-filter_complex_threads", "1",
        *in_args,
        "-filter_complex_script", str(fc_script),
        "-map", f"[{out_label}]",
        "-c:a", "pcm_s16le", "-ar", str(sr), "-ac", "2",
        str(out_wav),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180.0, creationflags=CREATE_NO_WINDOW)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.decode("utf-8", errors="ignore")[-400:])
    finally:
        fc_script.unlink(missing_ok=True)


def _premix_dub_clips_chunked(
    active_clips: List[DubClipSpec],
    *,
    sr: int,
    w_start: int,
    w_end: int,
    dur_s: float,
    work_dir: Path,
    ffmpeg_bin: Optional[str] = None,
) -> Tuple[Path, List[Path]]:
    """
    Hierarchically mixes >35 dubbed WAV clips in batches of 35 using `-filter_complex_script`
    so Windows 32KB command-line limit (`WinError 206`) & FFmpeg amix RAM spikes can NEVER occur.
    """
    ff = ffmpeg_bin or find_ffmpeg_binaries()[0]
    work_dir.mkdir(parents=True, exist_ok=True)
    created: List[Path] = []
    batch_wavs: List[Path] = []

    for b_idx in range(0, len(active_clips), _MAX_CLIPS_SINGLE_PASS):
        batch = active_clips[b_idx : b_idx + _MAX_CLIPS_SINGLE_PASS]
        in_paths: List[str] = []
        f_parts: List[str] = []
        v_lbls: List[str] = []
        for idx, clip in enumerate(batch):
            in_paths.append(str(clip.file_path))
            lbl = f"pmx_{idx}"
            f_parts.append(f"[{idx}:a]{_build_single_clip_chain(clip, sr, w_start, w_end)}[{lbl}]")
            v_lbls.append(f"[{lbl}]")
        if len(v_lbls) == 1:
            f_parts.append(f"{v_lbls[0]}aformat=sample_rates={sr}:channel_layouts=stereo[bout]")
        else:
            f_parts.append(
                f"{''.join(v_lbls)}amix=inputs={len(v_lbls)}:duration=longest:dropout_transition=0:normalize=0,"
                f"aformat=sample_rates={sr}:channel_layouts=stereo[bout]"
            )
        b_wav = work_dir / f"_voice_batch_{uuid.uuid4().hex[:8]}.wav"
        _run_premix_ffscript(ff, in_paths, ";".join(f_parts), "bout", b_wav, sr, work_dir)
        created.append(b_wav)
        batch_wavs.append(b_wav)

    # Hierarchical tree merge if total batch stems still exceed _MAX_CLIPS_SINGLE_PASS
    level = 0
    while len(batch_wavs) > _MAX_CLIPS_SINGLE_PASS:
        next_level: List[Path] = []
        for m_idx in range(0, len(batch_wavs), _MAX_CLIPS_SINGLE_PASS):
            sub = batch_wavs[m_idx : m_idx + _MAX_CLIPS_SINGLE_PASS]
            lbls = [f"[{i}:a]" for i in range(len(sub))]
            f_str = (
                f"{''.join(lbls)}amix=inputs={len(sub)}:duration=longest:dropout_transition=0:normalize=0,"
                f"aformat=sample_rates={sr}:channel_layouts=stereo[mout]"
            )
            m_wav = work_dir / f"_voice_merge_{level}_{uuid.uuid4().hex[:8]}.wav"
            _run_premix_ffscript(ff, [str(p) for p in sub], f_str, "mout", m_wav, sr, work_dir)
            created.append(m_wav)
            next_level.append(m_wav)
        batch_wavs = next_level
        level += 1

    final_stem = work_dir / f"_voice_stem_{uuid.uuid4().hex[:8]}.wav"
    if len(batch_wavs) == 1:
        f_final = f"[0:a]aformat=sample_rates={sr}:channel_layouts=stereo,apad=whole_dur={dur_s:.4f},atrim=0:{dur_s:.4f}[vstem]"
    else:
        lbls = [f"[{i}:a]" for i in range(len(batch_wavs))]
        f_final = (
            f"{''.join(lbls)}amix=inputs={len(batch_wavs)}:duration=longest:dropout_transition=0:normalize=0,"
            f"apad=whole_dur={dur_s:.4f},atrim=0:{dur_s:.4f}[vstem]"
        )
    _run_premix_ffscript(ff, [str(p) for p in batch_wavs], f_final, "vstem", final_stem, sr, work_dir)
    created.append(final_stem)
    return final_stem, created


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
    premix_work_dir: Optional[Path] = None,
    temp_files_out: Optional[List[Path]] = None,
    ffmpeg_bin: Optional[str] = None,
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

    # 2. Dubbed Voice Clips (hierarchically pre-mixed when >35 active clips to beat Windows 32KB cmd limit!)
    active_clips: List[DubClipSpec] = []
    for clip in spec.dub_clips or []:
        if not clip.file_path or not Path(clip.file_path).exists():
            continue
        c_start = int(clip.start_ms)
        c_dur = _clip_effective_duration_ms(clip)
        c_end = c_start + c_dur
        if c_end <= w_start or c_start >= w_end:
            continue
        active_clips.append(clip)

    voice_labels: List[str] = []
    if len(active_clips) > _MAX_CLIPS_SINGLE_PASS and premix_work_dir is not None:
        stem_wav, created_tmp = _premix_dub_clips_chunked(
            active_clips,
            sr=sr,
            w_start=w_start,
            w_end=w_end,
            dur_s=dur_s,
            work_dir=Path(premix_work_dir),
            ffmpeg_bin=ffmpeg_bin,
        )
        if temp_files_out is not None:
            temp_files_out.extend(created_tmp)
        s_idx = next_idx
        next_idx += 1
        extra_inputs.extend(["-i", str(stem_wav)])
        filters.append(f"[{s_idx}:a]aformat=sample_rates={sr}:channel_layouts=stereo,apad=whole_dur={dur_s:.4f},atrim=0:{dur_s:.4f}[voice_raw]")
        voice_labels = ["[voice_raw]"]
    else:
        for clip in active_clips:
            c_idx = next_idx
            next_idx += 1
            extra_inputs.extend(["-i", str(clip.file_path)])
            v_lbl = f"a_dub_{c_idx}"
            chain_str = _build_single_clip_chain(clip, sr, w_start, w_end)
            filters.append(f"[{c_idx}:a]{chain_str}[{v_lbl}]")
            voice_labels.append(f"[{v_lbl}]")

    # 3. Combine Dub Voices
    if not voice_labels:
        filters.append(f"aevalsrc=0:channel_layout=stereo:sample_rate={sr}:d={dur_s:.4f}[voice_raw]")
    elif voice_labels == ["[voice_raw]"]:
        pass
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

    premix_dir = dest.parent / f"_premix_{dest.stem}_{uuid.uuid4().hex[:6]}"
    premix_temps: List[Path] = []
    extra_inputs, a_filters, a_lbl = build_audio_filter_graph(
        spec,
        source_input_idx=0,
        first_extra_input_idx=first_extra,
        has_source_audio=src_has_aud,
        window_start_ms=w_start,
        window_end_ms=w_end,
        output_label="aout",
        premix_work_dir=premix_dir,
        temp_files_out=premix_temps,
        ffmpeg_bin=ff,
    )

    fc_script = dest.parent / f"_preview_audio_{dest.stem}.ffscript"
    fc_script.write_text(";".join(a_filters), encoding="utf-8")

    eff_span_s = ((w_end - w_start) / 1000.0) if w_end else (float(spec.source_duration_ms or 60000) / 1000.0)
    mix_timeout = max(120.0, eff_span_s * 1.5 + 60.0)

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
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=mix_timeout, creationflags=CREATE_NO_WINDOW)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.decode("utf-8", errors="ignore")[-400:])
    finally:
        fc_script.unlink(missing_ok=True)
        for tp in premix_temps:
            tp.unlink(missing_ok=True)
        shutil.rmtree(premix_dir, ignore_errors=True)
    return dest

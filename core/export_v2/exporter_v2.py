# -*- coding: utf-8 -*-
"""
core/export_v2/exporter_v2.py
Single-pass & Chunked Resumable FFmpeg Exporter driven strictly by `RenderSpec`:
  - Pre-checks FFmpeg libass/HarfBuzz capabilities, disk space, and concurrent job lock (max 1 job)
  - Fast path (`-c:v copy`) when no burned subtitles / masks / scale / crop are required
  - Real 1-second hardware encoder probe + automatic fallback to `libx264`
  - Enforces CFR (`-fps_mode cfr`), `yuv420p`, `bt709` color metadata, `setsar=1`, and `-filter_threads 1`
  - Reports structured progress (`pct`, `fps`, `speed`, `eta_sec`, sanitized `command`, `encoder`)
  - Cleans temporary artifacts on success and explicit user cancel; keeps finished chunks for crash resume
"""

from __future__ import annotations

import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.export_v2.ass_builder import write_ass_from_spec
from core.export_v2.audio_graph import build_audio_filter_graph
from core.export_v2.capabilities import (
    check_ffmpeg_capabilities,
    detect_best_encoder,
    find_ffmpeg_binaries,
    load_export_config,
    probe_source_video,
    resolve_export_profile,
)
from core.export_v2.chunked_exporter import (
    concat_chunk_files,
    load_chunk_state,
    plan_keyframe_chunks,
    probe_keyframes_ms,
    save_chunk_state,
    spec_fingerprint,
)
from core.export_v2.ffmpeg_runner import run_ffmpeg_with_progress, sanitize_log_text
from core.export_v2.render_spec import RenderSpec
from core.export_v2.video_graph import build_color_and_fps_flags, build_video_filter_graph

_EXPORT_JOB_LOCK = threading.Lock()


def check_free_disk_space(target_path: str | Path, min_free_mb: int = 256) -> None:
    """Ensure target filesystem has enough headroom for video export + chunk temp files."""
    p = Path(target_path).resolve()
    probe_dir = p.parent
    while not probe_dir.exists() and probe_dir.parent != probe_dir:
        probe_dir = probe_dir.parent
    usage = shutil.disk_usage(str(probe_dir))
    free_mb = usage.free / (1024.0 * 1024.0)
    if free_mb < float(min_free_mb):
        raise RuntimeError(
            f"Low disk space ({free_mb:.0f} MB free, need >= {min_free_mb} MB) / "
            f"ទំហំផ្ទុកទំនេរតិចពេក ({free_mb:.0f} MB)!"
        )


def build_encoder_flags(codec: str, profile_cfg: Dict[str, Any]) -> List[str]:
    """Construct concrete H.264 encoder flags matching chosen HW/CPU codec & profile."""
    preset = str(profile_cfg.get("preset") or "veryfast")
    crf = int(profile_cfg.get("crf") or 23)
    threads = str(max(1, int(profile_cfg.get("threads") or 2)))

    if codec == "h264_nvenc":
        nv_p = "p1" if preset in ("ultrafast", "veryfast") else ("p4" if preset == "medium" else "p2")
        return ["-c:v", "h264_nvenc", "-preset", nv_p, "-cq", str(crf)]
    if codec == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", preset, "-global_quality", str(crf)]
    if codec == "h264_amf":
        qual = "speed" if preset in ("ultrafast", "veryfast") else ("quality" if preset == "medium" else "balanced")
        return ["-c:v", "h264_amf", "-quality", qual, "-rc", "cqp", "-qp_i", str(crf), "-qp_p", str(crf)]
    if codec == "h264_videotoolbox":
        return ["-c:v", "h264_videotoolbox", "-q:v", str(max(40, 85 - crf))]

    return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-threads", threads]


def can_use_video_copy_fast_path(spec: RenderSpec, src_meta: Optional[Dict[str, Any]] = None) -> bool:
    """
    Return `True` when video needs ZERO burning/scaling/cropping/trimming so `-c:v copy`
    can mux new dub audio in seconds instead of minutes.
    """
    has_ass_content = bool(spec.burn_subtitles and spec.subtitle_events) or bool(
        spec.text_watermark and spec.text_watermark.text.strip()
    )
    if has_ass_content or spec.masks:
        return False
    if spec.crop_scale.aspect_ratio != "original":
        return False
    if spec.trim_start_ms > 0 or spec.trim_end_ms > 0:
        return False
    meta = src_meta or probe_source_video(spec.source_path)
    if spec.crop_scale.target_height and spec.crop_scale.target_height < int(meta.get("height", 720)):
        return False
    if spec.crop_scale.target_width and spec.crop_scale.target_width < int(meta.get("width", 1280)):
        return False
    return True


def build_export_command(
    spec: RenderSpec,
    *,
    output_mp4: Path,
    work_dir: Path,
    profile_cfg: Dict[str, Any],
    codec: str,
    window_start_ms: int = 0,
    window_end_ms: Optional[int] = None,
    use_video_copy: bool = False,
    ffmpeg_bin: Optional[str] = None,
) -> Tuple[List[str], Dict[str, Path]]:
    """
    Build a complete single-pass FFmpeg command for either the whole video or one keyframe chunk.
    Returns `(cmd_list, {"ass": Path, "fc_script": Path})` for lifecycle cleanup.
    """
    ff = ffmpeg_bin or find_ffmpeg_binaries()[0]
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    sr = int(spec.audio.sample_rate or 48000)
    abr = str(profile_cfg.get("audio_bitrate") or "160k")
    f_threads = str(max(1, int(profile_cfg.get("filter_threads") or 1)))
    fc_threads = str(max(1, int(profile_cfg.get("filter_complex_threads") or 1)))

    # 1. Source input with optional precise windowing
    in_args: List[str] = []
    if window_start_ms > 0:
        in_args.extend(["-ss", f"{window_start_ms / 1000.0:.3f}"])
    in_args.extend(["-i", str(spec.source_path)])

    # 2. Generate ASS (offset & clipped to chunk window when chunked)
    artifacts: Dict[str, Path] = {}
    ass_path: Optional[Path] = None
    if not use_video_copy:
        ass_candidate = work_dir / f"subs_{uuid.uuid4().hex[:8]}.ass"
        ass_path = write_ass_from_spec(
            spec,
            ass_candidate,
            time_offset_ms=window_start_ms,
            window_end_ms=window_end_ms,
        )
        if ass_path is not None:
            artifacts["ass"] = ass_path

    # 3. Audio graph (offset & clipped to chunk window, hierarchically pre-mixed if >35 clips)
    premix_temps: List[Path] = []
    extra_audio_inputs, audio_filters, a_lbl = build_audio_filter_graph(
        spec,
        source_input_idx=0,
        first_extra_input_idx=1,
        window_start_ms=window_start_ms,
        window_end_ms=window_end_ms,
        output_label="aout",
        premix_work_dir=work_dir / "_premix",
        temp_files_out=premix_temps,
        ffmpeg_bin=ff,
    )
    for t_idx, t_path in enumerate(premix_temps):
        artifacts[f"premix_{t_idx}"] = t_path

    if use_video_copy:
        fc_script = work_dir / f"fc_{uuid.uuid4().hex[:8]}.ffscript"
        fc_script.write_text(";".join(audio_filters), encoding="utf-8")
        artifacts["fc_script"] = fc_script
        v_map = ["-map", "0:v", "-c:v", "copy"]
    else:
        vf_str, v_lbl = build_video_filter_graph(
            spec,
            ass_path=ass_path,
            input_label="0:v",
            output_label="vout",
        )
        combined_fc = vf_str + ";" + ";".join(audio_filters)
        fc_script = work_dir / f"fc_{uuid.uuid4().hex[:8]}.ffscript"
        fc_script.write_text(combined_fc, encoding="utf-8")
        artifacts["fc_script"] = fc_script

        enc_flags = build_encoder_flags(codec, profile_cfg)
        vid_flags = build_color_and_fps_flags(spec.crop_scale)
        v_map = ["-map", f"[{v_lbl}]", *enc_flags, *vid_flags]

    dur_args: List[str] = []
    if window_end_ms is not None and window_end_ms > window_start_ms:
        dur_args.extend(["-t", f"{(window_end_ms - window_start_ms) / 1000.0:.3f}"])
    elif spec.trim_end_ms > spec.trim_start_ms and window_start_ms == spec.trim_start_ms:
        dur_args.extend(["-t", f"{(spec.trim_end_ms - spec.trim_start_ms) / 1000.0:.3f}"])

    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1",
        "-filter_threads", f_threads,
        "-filter_complex_threads", fc_threads,
        *in_args,
        *extra_audio_inputs,
        "-filter_complex_script", str(fc_script),
        *dur_args,
        *v_map,
        "-map", f"[{a_lbl}]",
        "-c:a", "aac", "-b:a", abr, "-ar", str(sr), "-ac", "2",
        "-max_muxing_queue_size", "1024",
        "-movflags", "+faststart",
        "-shortest",
        str(output_mp4),
    ]
    return cmd, artifacts


def export_video_v2(
    spec: RenderSpec,
    *,
    config_path: str = "config.yaml",
    cancel_event: Any = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    telemetry_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    resume_checkpoint_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Execute the full single-pass (or chunked resumable) v2 export for `spec`.
    Returns rich execution metadata (`output_path`, `encoder`, `profile`, `elapsed_sec`, `chunks`, `command`).
    """
    if not spec.output_path:
        raise ValueError("RenderSpec.output_path is required for export.")
    if not spec.source_path or not Path(spec.source_path).exists():
        from core.source_locator import locate_moved_video
        relocated = locate_moved_video(spec.source_path) if spec.source_path else ""
        if relocated and Path(relocated).exists():
            spec.source_path = relocated
        else:
            raise FileNotFoundError(f"Source video missing: {spec.source_path}")

    acquired = _EXPORT_JOB_LOCK.acquire(blocking=False)
    if not acquired:
        raise RuntimeError(
            "Another video export is already running. Wait for it to finish before starting a new one. / "
            "មានការ Export ផ្សេងកំពុងដំណើរការរួចហើយ!"
        )

    temp_root = Path(resume_checkpoint_dir) if resume_checkpoint_dir else None
    run_id = uuid.uuid4().hex[:10]
    clean_on_exit = True

    try:
        t_start_wall = time.monotonic()
        cfg = load_export_config(config_path)
        caps = check_ffmpeg_capabilities()
        if not caps["ok"]:
            raise RuntimeError(f"{caps['error_km']}\n{caps['error_en']}")

        out_mp4 = Path(spec.output_path).resolve()
        check_free_disk_space(out_mp4, min_free_mb=200)

        profile_cfg = resolve_export_profile(spec.profile or cfg.get("profile", "auto"), cfg)
        enc_info = detect_best_encoder(spec.encoder or cfg.get("encoder", "auto"))
        active_codec = enc_info["codec"]

        src_meta = probe_source_video(spec.source_path)
        fast_copy = can_use_video_copy_fast_path(spec, src_meta)

        if temp_root is None:
            fp_tag = spec_fingerprint(spec, profile_cfg, "copy" if fast_copy else active_codec)
            temp_root = Path(str(cfg.get("temp_dir") or "data/cache/export_v2")) / f"job_{fp_tag}"
        temp_root.mkdir(parents=True, exist_ok=True)

        spec.save_json(temp_root / "render_spec.json")

        w_start = max(0, int(spec.trim_start_ms or 0))
        w_end = int(spec.trim_end_ms) if (spec.trim_end_ms and spec.trim_end_ms > w_start) else int(spec.source_duration_ms or src_meta["duration_ms"] or 1000)
        total_dur_ms = max(500, w_end - w_start)

        chunk_secs = 0 if fast_copy else int(profile_cfg.get("chunk_seconds") or 0)
        kfs = probe_keyframes_ms(spec.source_path) if chunk_secs > 0 and total_dur_ms > chunk_secs * 1000 else []
        chunks = plan_keyframe_chunks(
            total_start_ms=w_start,
            total_end_ms=w_end,
            chunk_seconds=chunk_secs,
            keyframes_ms=kfs,
        )

        job_fp = spec_fingerprint(spec, profile_cfg, "copy" if fast_copy else active_codec)
        state_file = temp_root / "chunk_state.json"
        state = load_chunk_state(state_file, job_fp)
        completed_paths: List[Path] = []
        last_cmd_str = ""

        # If something unexpected crashes during a multi-chunk render, keep `temp_root` so next run resumes!
        clean_on_exit = False

        for c_idx, (cs_ms, ce_ms) in enumerate(chunks):
            if cancel_event is not None and cancel_event.is_set():
                clean_on_exit = True
                raise InterruptedError("⏹ Export cancelled by user / ការ Export ត្រូវបានបញ្ឈប់។")

            c_key = str(c_idx)
            c_dur_ms = max(250, ce_ms - cs_ms)
            single_chunk_mode = (len(chunks) == 1)
            chunk_out = out_mp4 if single_chunk_mode else (temp_root / f"chunk_{c_idx:04d}.mp4")

            if (not single_chunk_mode) and c_key in state["completed"] and Path(state["completed"][c_key]).exists():
                completed_paths.append(Path(state["completed"][c_key]))
                if progress_cb:
                    pct = int(((c_idx + 1) / len(chunks)) * 92)
                    progress_cb(pct, f"♻️ Resumed chunk {c_idx + 1}/{len(chunks)}")
                continue

            cmd, artifacts = build_export_command(
                spec,
                output_mp4=chunk_out,
                work_dir=temp_root / f"tmp_{run_id}_{c_idx}",
                profile_cfg=profile_cfg,
                codec=active_codec,
                window_start_ms=cs_ms,
                window_end_ms=ce_ms,
                use_video_copy=fast_copy,
            )
            last_cmd_str = sanitize_log_text(" ".join(cmd))

            def _on_prog(snap: Dict[str, Any], idx=c_idx, cnt=len(chunks)):
                base_r = idx / float(cnt)
                span_r = (1.0 / float(cnt)) * snap["ratio"]
                g_pct = min(95 if cnt > 1 else 98, int(round((base_r + span_r) * (95 if cnt > 1 else 98))))
                spd = snap.get("speed") or 0.0
                fps_v = snap.get("fps") or 0.0
                eta = snap.get("eta_sec")
                eta_s = f" | ETA {eta:.0f}s" if eta is not None else ""
                mode_lbl = "COPY" if fast_copy else active_codec
                msg = f"⚡ Export v2 [{mode_lbl}] ({idx + 1}/{cnt}) {snap['percent']}% | {fps_v:.0f}fps ({spd:.2f}x){eta_s}"
                if progress_cb:
                    progress_cb(g_pct, msg)
                if telemetry_cb:
                    telemetry_cb({**snap, "global_percent": g_pct, "encoder": mode_lbl, "profile": profile_cfg["profile"]})

            try:
                rc, err_tail, _ = run_ffmpeg_with_progress(
                    cmd,
                    total_duration_ms=c_dur_ms,
                    low_priority=bool(profile_cfg.get("low_priority", True)),
                    cancel_event=cancel_event,
                    progress_cb=_on_prog,
                )
                # Hardware -> libx264 automatic fallback if HW encode fails mid-run
                if rc != 0 and (not fast_copy) and active_codec != "libx264":
                    active_codec = "libx264"
                    for p_art in artifacts.values():
                        p_art.unlink(missing_ok=True)
                    cmd, artifacts = build_export_command(
                        spec,
                        output_mp4=chunk_out,
                        work_dir=temp_root / f"tmp_{run_id}_{c_idx}_cpu",
                        profile_cfg=profile_cfg,
                        codec="libx264",
                        window_start_ms=cs_ms,
                        window_end_ms=ce_ms,
                        use_video_copy=False,
                    )
                    last_cmd_str = sanitize_log_text(" ".join(cmd))
                    rc, err_tail, _ = run_ffmpeg_with_progress(
                        cmd,
                        total_duration_ms=c_dur_ms,
                        low_priority=bool(profile_cfg.get("low_priority", True)),
                        cancel_event=cancel_event,
                        progress_cb=_on_prog,
                    )

                if rc != 0:
                    raise RuntimeError(
                        f"FFmpeg Export Error (code {rc}):\nCommand: {last_cmd_str}\nStderr:\n{err_tail[-700:]}"
                    )
            finally:
                for p_art in artifacts.values():
                    p_art.unlink(missing_ok=True)
                shutil.rmtree(temp_root / f"tmp_{run_id}_{c_idx}", ignore_errors=True)
                shutil.rmtree(temp_root / f"tmp_{run_id}_{c_idx}_cpu", ignore_errors=True)

            if not single_chunk_mode:
                state["completed"][c_key] = str(chunk_out)
                save_chunk_state(state_file, state)
                completed_paths.append(chunk_out)
                if profile_cfg.get("cool_mode") and c_idx + 1 < len(chunks):
                    time.sleep(max(0.05, float(profile_cfg.get("cool_pause_ms", 350)) / 1000.0))

        if len(chunks) > 1:
            if progress_cb:
                progress_cb(96, f"🔗 Joining {len(chunks)} chunks losslessly (-c copy)...")
            concat_chunk_files(
                completed_paths,
                out_mp4,
                low_priority=bool(profile_cfg.get("low_priority", True)),
                cancel_event=cancel_event,
            )

        clean_on_exit = True
        elapsed = round(time.monotonic() - t_start_wall, 3)
        if progress_cb:
            progress_cb(100, f"✅ Export v2 Complete in {elapsed:.1f}s ({'copy' if fast_copy else active_codec})")
        return {
            "ok": True,
            "output_path": str(out_mp4),
            "encoder": "copy" if fast_copy else active_codec,
            "profile": profile_cfg["profile"],
            "chunks": len(chunks),
            "elapsed_sec": elapsed,
            "command": last_cmd_str,
        }
    except InterruptedError:
        clean_on_exit = True
        raise
    finally:
        if clean_on_exit and temp_root is not None and temp_root.exists():
            shutil.rmtree(temp_root, ignore_errors=True)
        _EXPORT_JOB_LOCK.release()

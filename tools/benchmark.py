# -*- coding: utf-8 -*-
"""
tools/benchmark.py
Full-pipeline performance & resource benchmark for Ai Summarai on a fixed 5-minute (300s) video.

Measures per step and total:
  - Wall-clock duration (seconds) & % share of total
  - Real-time speed factor (video_duration_sec / time_sec)
  - Peak & average RSS RAM (MB, including FFmpeg child processes)
  - Average & peak system CPU %
  - Average & peak NVIDIA GPU % and peak VRAM (MB) when `nvidia-smi` is present
  - Line/segment count integrity (`items_in -> items_out`)

NEVER writes or prints API keys.

Usage:
  python tools/benchmark.py --out benchmark/before.json
  python tools/benchmark.py --out benchmark/stage1.json --compare benchmark/before.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import psutil

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


# Realistic Chinese drama dialogue lines (varied speakers & lengths, short->medium)
_FIXTURE_ZH_LINES: List[Tuple[str, str]] = [
    ("zh-CN-XiaoxiaoNeural", "这么晚了，你怎么才回来？"),
    ("zh-CN-YunxiNeural", "公司临时加班，我刚处理完合同。"),
    ("zh-CN-XiaoxiaoNeural", "可是刚才我看到你和她在一起。"),
    ("zh-CN-YunxiNeural", "你别误会，她只是新来的客户代表。"),
    ("zh-CN-XiaoxiaoNeural", "真的吗？那你为什么不接我的电话？"),
    ("zh-CN-YunxiNeural", "手机没电关机了，我真不是故意的。"),
    ("zh-CN-XiaoxiaoNeural", "算了，以后有什么事提前告诉我一声。"),
    ("zh-CN-YunxiNeural", "好，我答应你，绝对不会再让你担心。"),
    ("zh-CN-XiaoxiaoNeural", "明天早上记得去医院看望妈妈。"),
    ("zh-CN-YunxiNeural", "放心吧，我已经买好水果和补品了。"),
    ("zh-CN-XiaoxiaoNeural", "对了，这份文件到底是谁泄露出去的？"),
    ("zh-CN-YunxiNeural", "我已经让技术部门去查后台记录了。"),
]


class ResourceSampler:
    """Polls process-tree RSS RAM, system CPU %, and NVIDIA GPU utilization at 0.25s intervals."""

    def __init__(self, interval_sec: float = 0.25):
        self.interval_sec = interval_sec
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._proc = psutil.Process(os.getpid())
        self._has_nvidia = shutil.which("nvidia-smi") is not None
        self.samples: List[Dict[str, float]] = []

    def _poll_nvidia(self) -> Tuple[float, float]:
        if not self._has_nvidia:
            return 0.0, 0.0
        try:
            proc = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=utilization.gpu,memory.used",
                    "--format=csv,noheader,nounits",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=0.8,
                creationflags=CREATE_NO_WINDOW,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
                return float(parts[0]), float(parts[1])
        except Exception:
            pass
        return 0.0, 0.0

    def _measure_rss_mb(self) -> float:
        total = 0
        try:
            total += self._proc.memory_info().rss
            for ch in self._proc.children(recursive=True):
                try:
                    total += ch.memory_info().rss
                except Exception:
                    pass
        except Exception:
            pass
        return total / (1024.0 * 1024.0)

    def _run(self) -> None:
        psutil.cpu_percent(interval=None)
        while not self._stop.is_set():
            cpu = float(psutil.cpu_percent(interval=None))
            rss_mb = self._measure_rss_mb()
            gpu_pct, vram_mb = self._poll_nvidia()
            with self._lock:
                self.samples.append({
                    "cpu": cpu,
                    "ram_mb": rss_mb,
                    "gpu": gpu_pct,
                    "vram_mb": vram_mb,
                })
            self._stop.wait(self.interval_sec)

    def start(self) -> None:
        self.samples.clear()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> Dict[str, float]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        with self._lock:
            pts = list(self.samples)
        if not pts:
            rss = self._measure_rss_mb()
            gpu, vram = self._poll_nvidia()
            return {
                "avg_cpu_pct": 0.0,
                "peak_cpu_pct": 0.0,
                "avg_ram_mb": round(rss, 1),
                "peak_ram_mb": round(rss, 1),
                "avg_gpu_pct": round(gpu, 1),
                "peak_gpu_pct": round(gpu, 1),
                "peak_vram_mb": round(vram, 1),
            }
        n = float(len(pts))
        return {
            "avg_cpu_pct": round(sum(p["cpu"] for p in pts) / n, 1),
            "peak_cpu_pct": round(max(p["cpu"] for p in pts), 1),
            "avg_ram_mb": round(sum(p["ram_mb"] for p in pts) / n, 1),
            "peak_ram_mb": round(max(p["ram_mb"] for p in pts), 1),
            "avg_gpu_pct": round(sum(p["gpu"] for p in pts) / n, 1),
            "peak_gpu_pct": round(max(p["gpu"] for p in pts), 1),
            "peak_vram_mb": round(max(p["vram_mb"] for p in pts), 1),
        }


def _run_step(
    name: str,
    fn: Callable[[], Tuple[int, int, str]],
) -> Dict[str, Any]:
    print(f"[Benchmark] >>> Running {name}...", flush=True)
    sampler = ResourceSampler(interval_sec=0.25)
    sampler.start()
    t0 = time.perf_counter()
    status = "OK"
    err_msg = ""
    items_in = 0
    items_out = 0
    detail = ""
    try:
        items_in, items_out, detail = fn()
    except Exception as exc:
        status = "ERROR"
        err_msg = str(exc)[:300]
        raise
    finally:
        dt = time.perf_counter() - t0
        res = sampler.stop()
    print(
        f"[Benchmark] <<< {name}: {dt:.2f}s | {items_in}->{items_out} | "
        f"RAM {res['peak_ram_mb']:.0f}MB | CPU {res['avg_cpu_pct']:.1f}% | GPU {res['avg_gpu_pct']:.1f}%",
        flush=True,
    )
    return {
        "step": name,
        "duration_sec": round(dt, 3),
        "status": status,
        "error": err_msg,
        "items_in": items_in,
        "items_out": items_out,
        "detail": detail,
        **res,
    }


def _synthesize_chinese_fixture_clips(cache_dir: Path, offline_fallback: bool = False) -> List[Path]:
    """Creates (and caches) 12 realistic Mandarin dialogue WAVs for the deterministic 5-minute video."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    clips: List[Path] = []
    if not offline_fallback:
        try:
            import edge_tts

            async def _build_all():
                for i, (voice, text) in enumerate(_FIXTURE_ZH_LINES):
                    out_wav = cache_dir / f"zh_{i:02d}.wav"
                    if out_wav.exists() and out_wav.stat().st_size > 4000:
                        clips.append(out_wav)
                        continue
                    tmp_mp3 = cache_dir / f"zh_{i:02d}.mp3"
                    comm = edge_tts.Communicate(text, voice)
                    await asyncio.wait_for(comm.save(str(tmp_mp3)), timeout=15.0)
                    subprocess.run(
                        [
                            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                            "-i", str(tmp_mp3), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(out_wav),
                        ],
                        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                    )
                    tmp_mp3.unlink(missing_ok=True)
                    clips.append(out_wav)

            asyncio.run(_build_all())
            if len(clips) == len(_FIXTURE_ZH_LINES):
                return clips
        except Exception as exc:
            print(f"[Fixture Warning] Edge-TTS Chinese voice generation unavailable ({exc}); using synthetic tone fallback.")

    # Deterministic offline speech-envelope tone fallback
    clips = []
    sr = 16000
    dur_s = 2.4
    t = np.linspace(0.0, dur_s, int(sr * dur_s), endpoint=False, dtype=np.float32)
    for i in range(len(_FIXTURE_ZH_LINES)):
        out_wav = cache_dir / f"zh_syn_{i:02d}.wav"
        if not out_wav.exists():
            f0 = 145.0 if i % 2 else 220.0
            env = np.where((t > 0.1) & (t < 2.2), 0.35 * (0.6 + 0.4 * np.sin(2 * math.pi * 3.5 * t)), 0.0)
            sig = env * (0.6 * np.sin(2 * math.pi * f0 * t) + 0.3 * np.sin(2 * math.pi * f0 * 2 * t))
            pcm = np.clip(sig * 32767.0, -32768, 32767).astype(np.int16)
            with wave.open(str(out_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm.tobytes())
        clips.append(out_wav)
    return clips


def ensure_test_5min_video(target_mp4: Path, duration_sec: int = 300, offline_fixture: bool = False) -> Path:
    """
    Generates a deterministic 5-minute (300s) 1280x720 H.264 MP4 with 48 Chinese spoken dialogue lines
    spaced across the timeline plus soft ambient background audio, caching it for all before/after runs.
    """
    if target_mp4.exists() and target_mp4.stat().st_size > 500_000:
        return target_mp4

    target_mp4.parent.mkdir(parents=True, exist_ok=True)
    clips = _synthesize_chinese_fixture_clips(target_mp4.parent / "_fixture_voices", offline_fallback=offline_fixture)

    sr = 16000
    total_samples = duration_sec * sr
    mix = np.zeros(total_samples, dtype=np.float32)

    # Subtle ambient background hum (simulates gentle film BGM bed without drowning speech)
    t_bg = np.arange(total_samples, dtype=np.float32) / float(sr)
    mix += 0.018 * np.sin(2.0 * math.pi * 110.0 * t_bg) + 0.012 * np.sin(2.0 * math.pi * 165.0 * t_bg)

    # Place dialogue slots every ~6.0s from t=2.0s to duration-4.0s (~48 spoken lines in 300s)
    cursor_s = 2.0
    idx = 0
    while cursor_s < duration_sec - 4.0:
        wav_p = clips[idx % len(clips)]
        with wave.open(str(wav_p), "rb") as wf:
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        s_i = int(cursor_s * sr)
        e_i = min(total_samples, s_i + len(pcm))
        if e_i > s_i:
            mix[s_i:e_i] += pcm[: e_i - s_i] * 0.90
        cursor_s += max(4.2, (len(pcm) / float(sr)) + 3.2)
        idx += 1

    mix = np.clip(mix, -0.98, 0.98)
    full_wav = target_mp4.parent / "_fixture_5min_audio.wav"
    with wave.open(str(full_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((mix * 32767.0).astype(np.int16).tobytes())

    # Encode clean 1280x720 30fps video quickly (fast synthetic SMPTE-like test pattern) + audio
    print(f"[Fixture] Building {duration_sec}s 1280x720 benchmark video -> {target_mp4} ({idx} speech turns)...")
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=30:duration={duration_sec}",
        "-i", str(full_wav),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
        "-movflags", "+faststart", "-shortest",
        str(target_mp4),
    ]
    subprocess.run(cmd, check=True, creationflags=CREATE_NO_WINDOW)
    full_wav.unlink(missing_ok=True)
    return target_mp4


def run_benchmark(args: argparse.Namespace) -> Dict[str, Any]:
    from core.database import Database
    from core.hardware_profiler import HardwareProfiler
    from core.long_video_engine import LongVideoStreamEngine
    from core.transcriber import SpeechTranscriber
    from core.translator import ZHtoKHTranslator, strip_chinese_from_khmer
    from core.tts_engine import KhmerTTSEngine
    from core.dubbing_fitter import DubbingFitter, STTVerifier
    from core.translators.multi_pass_translator import MultiPassKhmerTranslator
    from core.khmer_text_prep import KhmerTextPreparator
    from core.media_engine import MediaEngine

    vid_path = Path(args.video) if args.video else (ROOT / "benchmark" / f"test_{args.duration}s.mp4")
    if not args.video:
        ensure_test_5min_video(vid_path, duration_sec=args.duration, offline_fixture=args.offline)
    if not vid_path.exists():
        raise FileNotFoundError(f"Benchmark video not found: {vid_path}")

    vid_dur_sec = LongVideoStreamEngine.get_duration_sec(str(vid_path))
    hw_prof = HardwareProfiler.detect_hardware(force_refresh=True)

    # Read non-secret settings from local DB if present, NEVER log or export api_key!
    live_db = Database(ROOT / "data" / "dub_studio.db")
    api_url = str(live_db.get_setting("api_url", "https://text.pollinations.ai/openai") or "").strip()
    api_key = str(live_db.get_setting("api_key", "") or "").strip()
    model = str(live_db.get_setting("model", "openai") or "").strip()
    has_key = bool(api_key)
    live_db.close()

    if args.offline:
        api_key = ""
        api_url = "google-free"
        model = "google-free"
    elif not api_key and ("googleapis.com" in api_url.lower() or "openai.com" in api_url.lower()):
        api_url = "https://text.pollinations.ai/openai"
        model = "openai"

    tmp_root = Path(tempfile.mkdtemp(prefix="aisum_bench_"))
    bench_db = Database(tmp_root / "bench.db")
    work_dir = tmp_root / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    proj_id = bench_db.create_project("Benchmark_5Min", str(vid_path), "voice")

    steps_out: List[Dict[str, Any]] = []
    state: Dict[str, Any] = {"segments": []}

    # 1. Step 1: Extract Audio + VAD + Speech ASR
    def _step1():
        asr = SpeechTranscriber()
        items = LongVideoStreamEngine.stream_voice_long_video(
            video_path=str(vid_path),
            work_dir=str(work_dir),
            transcriber=asr,
            mode="local",
            api_cfg={"whisper_model": args.whisper_model},
        )
        bench_db.insert_segments(proj_id, items)
        state["segments"] = bench_db.get_segments(proj_id)
        return 1, len(state["segments"]), f"faster-whisper ({args.whisper_model})"

    steps_out.append(_run_step("1. Audio + VAD + ASR", _step1))

    # 2. Step 2: Clean Noise & Overlap Fix
    def _step2():
        before_n = len(bench_db.get_segments(proj_id))
        bench_db.clean_noise_segments(proj_id)
        bench_db.fix_all_overlaps(proj_id)
        segs_now = bench_db.get_segments(proj_id)
        state["segments"] = segs_now
        return before_n, len(segs_now), "SQLite cleaner + monotonic slots"

    steps_out.append(_run_step("2. Clean & Overlaps", _step2))

    # 3. Step 3: Translation ZH -> KH
    def _step3():
        segs = bench_db.get_segments(proj_id)
        pending = [s for s in segs if (s.get("zh_text") or "").strip()]
        if not pending:
            return 0, 0, "No segments extracted"
        translator = ZHtoKHTranslator(
            api_key=api_key,
            base_url=api_url,
            model=model,
            glossary=bench_db.get_glossary(),
            dub_style="literal",
        )
        if args.trans_mode == "v2":
            _last_pct = [-10]

            def _tr_prog(p: int, msg: str = ""):
                if int(p) - _last_pct[0] >= 10 or int(p) >= 100:
                    _last_pct[0] = int(p)
                    print(f"    [Step 3] {int(p):3d}% {msg}", flush=True)

            enriched = translator.translate_segments_multipass(
                pending,
                progress_cb=_tr_prog,
                checkpoint_dir=str(work_dir / "checkpoints"),
                engine_mode="v2",
                export_dir=str(work_dir / "reports"),
            )
            ok_cnt = 0
            for row in enriched:
                sid = int(row.get("id") or 0)
                ck = strip_chinese_from_khmer(row.get("kh_text") or "")
                if sid and ck and re.search(r"[\u1780-\u17ff]", ck):
                    bench_db.update_segment(sid, kh_text=ck, status="Ready", tts_audio_path="")
                    ok_cnt += 1
            mode_desc = f"v2 multi-pass ({model})"
        else:
            res_map = translator.translate_segments(pending)
            ok_cnt = 0
            for sid, kht in res_map.items():
                ck = strip_chinese_from_khmer(kht) if kht else ""
                if ck and re.search(r"[\u1780-\u17ff]", ck):
                    bench_db.update_segment(sid, kh_text=ck, status="Ready", tts_audio_path="")
                    ok_cnt += 1
            mode_desc = f"batch ({model})"
        state["segments"] = bench_db.get_segments(proj_id)
        return len(pending), ok_cnt, mode_desc

    steps_out.append(_run_step("3. Translate ZH->KH", _step3))

    # 4. Step 4: Khmer TTS + Verification + Timing Fit
    def _step4():
        segs = bench_db.get_segments(proj_id)
        tts = KhmerTTSEngine()
        verifier_backend = "auto" if (api_key and not args.disable_stt_verify) else "acoustic"
        fitter = DubbingFitter(
            tts_engine=tts,
            verifier=STTVerifier(backend=verifier_backend, api_key=api_key),
            translator_helper=MultiPassKhmerTranslator(
                legacy_translator=ZHtoKHTranslator(api_key=api_key, base_url=api_url, model=model),
                glossary=bench_db.get_glossary(),
            ),
            pipeline_cfg={"enable_stt_verify": not args.disable_stt_verify},
        )
        clip_dir = work_dir / "tts"
        clip_dir.mkdir(parents=True, exist_ok=True)
        tasks = []
        for seg in segs:
            kh_t = KhmerTextPreparator.clean_unicode(seg.get("kh_text") or "")
            clip_p = str(clip_dir / f"seg_{seg['id']}.wav")
            if not kh_t:
                tts.generate_fallback_clip(max(250, int(seg["end_ms"]) - int(seg["start_ms"])), clip_p)
                bench_db.update_segment(seg["id"], tts_audio_path=clip_p, status="Voiced")
            else:
                tasks.append({
                    "seg": seg,
                    "voice_key": seg.get("voice_override") or "female",
                    "out_wav": clip_p,
                    "db": bench_db,
                    "speed_mult": 1.0,
                })

        done_cnt = 0
        if tasks:
            def _on_dub_item(_t, _r, comp: int, tot: int):
                if comp % 10 == 0 or comp == tot:
                    print(f"    [Step 4] {comp}/{tot} voiced & fitted", flush=True)

            res_list = fitter.synthesize_and_fit_batch(tasks, on_item_done=_on_dub_item)
            for t_info, f_res in res_list:
                seg = t_info["seg"]
                bench_db.update_segment(
                    seg["id"],
                    tts_audio_path=t_info["out_wav"],
                    status="Voiced",
                    final_start_ms=int(f_res.get("final_start_ms", seg["start_ms"])),
                    final_end_ms=int(f_res.get("final_end_ms", seg["end_ms"])),
                )
                done_cnt += 1
        state["segments"] = bench_db.get_segments(proj_id)
        return len(segs), done_cnt, f"Edge-TTS + DubbingFitter (verify={verifier_backend})"

    steps_out.append(_run_step("4. Khmer TTS + Fit", _step4))

    # 5. Step 5: Preview Mix (-c:v copy)
    def _step5():
        segs = bench_db.get_segments(proj_id)
        edits = bench_db.get_project_edits(proj_id)
        edits["mute_original_audio"] = 1
        prev_mp4 = str(work_dir / "_tmp_preview.mp4")
        MediaEngine.build_fast_preview_video(
            str(vid_path),
            segs,
            prev_mp4,
            bgm_volume=0.0,
            edits=edits,
        )
        ok = 1 if Path(prev_mp4).exists() and Path(prev_mp4).stat().st_size > 1024 else 0
        return len(segs), ok, "build_fast_preview_video (-c:v copy)"

    steps_out.append(_run_step("5. Preview Audio Mix", _step5))

    # 6. Step 6: Final Render & Export MP4 (with burned KH subtitles)
    def _step6():
        segs = bench_db.get_segments(proj_id)
        edits = bench_db.get_project_edits(proj_id)
        edits["mute_original_audio"] = 1
        edits["burn_subs"] = 0 if args.no_burn_subs else 1
        out_mp4 = str(work_dir / "final_export.mp4")
        MediaEngine.render_final_video(
            video_path=str(vid_path),
            segments=segs,
            output_mp4=out_mp4,
            bgm_volume=0.0,
            edits=edits,
        )
        v2_res = getattr(MediaEngine, "last_export_v2_result", {}) or {}
        enc_used = (v2_res.get("export_info") or {}).get("encoder", hw_prof.get("best_encoder", "libx264"))
        ok = 1 if Path(out_mp4).exists() and Path(out_mp4).stat().st_size > 1024 else 0
        return len(segs), ok, f"render_final_video (burn_subs={edits['burn_subs']}, enc={enc_used})"

    steps_out.append(_run_step("6. Final Render/Export", _step6))

    bench_db.close()
    shutil.rmtree(tmp_root, ignore_errors=True)

    total_sec = round(sum(s["duration_sec"] for s in steps_out), 3)
    for s in steps_out:
        s["pct_of_total"] = round((s["duration_sec"] / max(0.001, total_sec)) * 100.0, 1)

    report = {
        "schema_version": "1.0",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "video_path": str(vid_path.resolve()),
        "video_duration_sec": round(vid_dur_sec, 2),
        "mode": "offline" if args.offline else "live",
        "trans_mode": args.trans_mode,
        "has_api_key": has_key,
        "model_configured": model if not args.offline else "google-free",
        "hardware": {
            "cpu_cores": os.cpu_count(),
            "ram_gb": hw_prof.get("ram_gb"),
            "gpu_name": hw_prof.get("gpu_name"),
            "vram_gb": hw_prof.get("vram_gb"),
            "cuda_available": hw_prof.get("cuda_available"),
            "ffmpeg_best_encoder": hw_prof.get("best_encoder"),
        },
        "total_time_sec": total_sec,
        "realtime_factor": round(vid_dur_sec / max(0.001, total_sec), 3),
        "peak_ram_mb": max((s["peak_ram_mb"] for s in steps_out), default=0.0),
        "avg_cpu_pct": round(
            sum(s["avg_cpu_pct"] * s["duration_sec"] for s in steps_out) / max(0.001, total_sec), 1
        ),
        "avg_gpu_pct": round(
            sum(s["avg_gpu_pct"] * s["duration_sec"] for s in steps_out) / max(0.001, total_sec), 1
        ),
        "peak_vram_mb": max((s["peak_vram_mb"] for s in steps_out), default=0.0),
        "steps": steps_out,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def print_report(report: Dict[str, Any], compare_report: Optional[Dict[str, Any]] = None) -> None:
    print("\n" + "=" * 96)
    print(
        f"  BENCHMARK REPORT | Video: {Path(report['video_path']).name} "
        f"({report['video_duration_sec']}s) | Mode: {report['mode']} ({report['trans_mode']})"
    )
    hw = report["hardware"]
    print(
        f"  Hardware: {hw.get('cpu_cores')} CPU cores | {hw.get('ram_gb')} GB RAM | "
        f"GPU: {hw.get('gpu_name')} ({hw.get('vram_gb')} GB)"
    )
    print("=" * 96)

    if compare_report:
        prev_by_step = {s["step"]: s for s in compare_report.get("steps", [])}
        hdr = f"{'Step':<24} {'Before(s)':>9} {'After(s)':>9} {'Speedup':>8} {'PeakRAM':>9} {'AvgCPU%':>8} {'AvgGPU%':>8}"
        print(hdr)
        print("-" * len(hdr))
        for s in report["steps"]:
            b = prev_by_step.get(s["step"])
            b_sec = b["duration_sec"] if b else 0.0
            spd = f"{(b_sec / max(0.001, s['duration_sec'])):.2f}x" if b else "-"
            print(
                f"{s['step']:<24} {b_sec:>9.2f} {s['duration_sec']:>9.2f} {spd:>8} "
                f"{s['peak_ram_mb']:>7.0f}MB {s['avg_cpu_pct']:>7.1f}% {s['avg_gpu_pct']:>7.1f}%"
            )
        print("-" * len(hdr))
        tot_b = compare_report["total_time_sec"]
        tot_a = report["total_time_sec"]
        tot_spd = f"{(tot_b / max(0.001, tot_a)):.2f}x"
        print(
            f"{'TOTAL':<24} {tot_b:>9.2f} {tot_a:>9.2f} {tot_spd:>8} "
            f"{report['peak_ram_mb']:>7.0f}MB {report['avg_cpu_pct']:>7.1f}% {report['avg_gpu_pct']:>7.1f}%"
        )
    else:
        hdr = f"{'Step':<24} {'Time(s)':>8} {'Share%':>7} {'Lines(in->out)':>15} {'PeakRAM':>9} {'AvgCPU%':>8} {'AvgGPU%':>8}  Engine/Notes"
        print(hdr)
        print("-" * 110)
        for s in report["steps"]:
            lines_s = f"{s['items_in']}->{s['items_out']}"
            print(
                f"{s['step']:<24} {s['duration_sec']:>8.2f} {s['pct_of_total']:>6.1f}% {lines_s:>15} "
                f"{s['peak_ram_mb']:>7.0f}MB {s['avg_cpu_pct']:>7.1f}% {s['avg_gpu_pct']:>7.1f}%  {s['detail']}"
            )
        print("-" * 110)
        print(
            f"{'TOTAL':<24} {report['total_time_sec']:>8.2f} {'100.0%':>7} {'':>15} "
            f"{report['peak_ram_mb']:>7.0f}MB {report['avg_cpu_pct']:>7.1f}% {report['avg_gpu_pct']:>7.1f}%  "
            f"Real-time: {report['realtime_factor']:.2f}x"
        )
    print("=" * 96 + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Ai Summarai 5-minute full pipeline benchmark")
    parser.add_argument("--video", type=str, default="", help="Path to 5-minute test video (.mp4)")
    parser.add_argument("--duration", type=int, default=300, help="Generated fixture duration in seconds (default: 300)")
    parser.add_argument("--out", type=str, default="benchmark/before.json", help="Output JSON path")
    parser.add_argument("--compare", type=str, default="", help="Previous benchmark JSON to compare against")
    parser.add_argument("--whisper-model", type=str, default="base", help="Faster-Whisper model size")
    parser.add_argument("--trans-mode", choices=("v2", "fast"), default="v2", help="Translation mode")
    parser.add_argument("--offline", action="store_true", help="Force offline fixture & offline/free fallbacks")
    parser.add_argument("--disable-stt-verify", action="store_true", help="Disable cloud/STT verification in DubbingFitter")
    parser.add_argument("--no-burn-subs", action="store_true", help="Benchmark -c:v copy export without burned subs")
    args = parser.parse_args()

    rep = run_benchmark(args)
    cmp_rep = None
    if args.compare and Path(args.compare).exists():
        cmp_rep = json.loads(Path(args.compare).read_text(encoding="utf-8"))
    print_report(rep, cmp_rep)


if __name__ == "__main__":
    main()

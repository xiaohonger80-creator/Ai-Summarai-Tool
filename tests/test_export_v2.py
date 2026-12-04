# -*- coding: utf-8 -*-
"""
tests/test_export_v2.py
Unit + Real-FFmpeg Integration Tests & Legacy-vs-v2 Before/After Benchmark:
  1. RenderSpec -> ASS relative sizing, escaping, tricky Khmer clusters & chunk window offsets
  2. Unified audio graph (adelay, chained atempo, sidechaincompress, amix normalize=0, loudnorm, 48kHz, chunking)
  3. Profile/Encoder command builder + -c:v copy fast path + -progress pipe:1 parser
  4. Keyframe chunk planner + crash-resume chunk_state.json + fingerprint invalidation
  5. REAL 3-second 1080p clip integration:
       - Khmer coeng/vowels shaping render + Export v2
       - Automatic verify_parity(spec, out_mp4) across 5 timestamps (SSIM >= 0.98, ffprobe checks, <= 40ms dur)
       - Preview WAV vs Exported Audio cross-correlation click offset <= 20 ms
       - Before/After Legacy vs v2 time/RAM/CPU comparison (--ab-bench)
  6. Headless PySide6 ExportReportDialog & ExportVideoDialog smoke verification
"""

from __future__ import annotations

import math
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.export_v2.ass_builder import escape_ass_text, escape_ff_filter_path, wrap_khmer_for_ass, write_ass_from_spec
from core.export_v2.audio_graph import build_atempo_chain, build_audio_filter_graph, render_preview_audio_mix
from core.export_v2.capabilities import (
    check_ffmpeg_capabilities,
    find_ffmpeg_binaries,
    resolve_export_profile,
    resolve_fonts_dir,
)
from core.export_v2.chunked_exporter import (
    load_chunk_state,
    plan_keyframe_chunks,
    save_chunk_state,
    spec_fingerprint,
)
from core.export_v2.exporter_v2 import (
    build_encoder_flags,
    build_export_command,
    can_use_video_copy_fast_path,
    export_video_v2,
)
from core.export_v2.ffmpeg_runner import parse_ffmpeg_progress_line
from core.export_v2.parity_checker import measure_audio_offset_ms, verify_parity
from core.export_v2.render_spec import (
    AudioMixSpec,
    CropScaleSpec,
    DubClipSpec,
    MaskRegionSpec,
    RenderSpec,
    SubtitleEventSpec,
    SubtitleStyleSpec,
    build_render_spec_from_project,
)
from core.export_v2.video_graph import build_color_and_fps_flags, render_preview_frame

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def _write_click_wav(path: Path, dur_ms: int = 350, freq_hz: float = 1000.0, sr: int = 48000) -> Path:
    n_samples = int(sr * (dur_ms / 1000.0))
    burst_samples = int(sr * 0.04)  # sharp 40ms transient burst at t=0 for tight correlation
    frames = bytearray()
    for i in range(n_samples):
        if i < burst_samples:
            env = 1.0 - (i / float(burst_samples))
            val = int(28000 * env * math.sin(2.0 * math.pi * freq_hz * i / sr))
        else:
            val = 0
        val_clamped = max(-32767, min(32767, val))
        frames.extend(struct.pack("<hh", val_clamped, val_clamped))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))
    return path


class TestExportParityV2(unittest.TestCase):

    def test_01_ass_generation_relative_scaling_escaping_and_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            spec = RenderSpec(
                source_path="C:/dummy/movie.mp4",
                crop_scale=CropScaleSpec(target_width=1920, target_height=1080),
                subtitle_styles={
                    "default": SubtitleStyleSpec(
                        font_family="Noto Sans Khmer",
                        font_size_pct=5.0,
                        margin_h_pct=6.0,
                        margin_v_pct=8.0,
                        border_style=3,
                    )
                },
                subtitle_events=[
                    SubtitleEventSpec(id=1, start_ms=500, end_ms=2500, text="ខ្ញុំសុំទោស {test} ប្រពន្ធសម្លាញ់!"),
                    SubtitleEventSpec(id=2, start_ms=2700, end_ms=4200, text="ស្អែកព្រឹកម៉ោងប្រាំបី ជួបគ្នានៅហាងកាហ្វេ!"),
                ],
                fonts_dir="assets/fonts",
            )
            ass_1080 = tpath / "sub_1080.ass"
            ass_480 = tpath / "sub_480.ass"
            write_ass_from_spec(spec, ass_1080, render_width=1920, render_height=1080)
            write_ass_from_spec(spec, ass_480, render_width=854, render_height=480)

            txt_1080 = ass_1080.read_text(encoding="utf-8-sig")
            txt_480 = ass_480.read_text(encoding="utf-8-sig")
            self.assertIn("PlayResX: 1920", txt_1080)
            self.assertIn("PlayResY: 1080", txt_1080)
            self.assertIn("ScaledBorderAndShadow: yes", txt_1080)
            self.assertIn(r"\{test\}", txt_1080)
            self.assertIn("Style: default,Noto Sans Khmer,54,", txt_1080)
            self.assertIn("Style: default,Noto Sans Khmer,24,", txt_480)
            self.assertEqual(54 / 1080.0, 24 / 480.0)

            # Chunk offset shifting [2000..4500] -> id 1 clipped to 0:00:00.00..0:00:00.50, id 2 at 0.70..2.20
            ass_chunk = tpath / "chunk.ass"
            write_ass_from_spec(spec, ass_chunk, render_width=1920, render_height=1080, time_offset_ms=2000, window_end_ms=4500)
            txt_ch = ass_chunk.read_text(encoding="utf-8-sig")
            self.assertIn("0:00:00.00,0:00:00.50", txt_ch)
            self.assertIn("0:00:00.70,0:00:02.20", txt_ch)

            # Escaping Windows drive & spaces cleanly
            esc = escape_ff_filter_path(tpath / "sub file.ass")
            self.assertIn(r"\:", esc)
            self.assertNotIn("\\ ", esc)

    def test_02_audio_graph_delays_atempo_chain_duck_and_chunking(self):
        self.assertEqual(build_atempo_chain(4.0), "atempo=2.0,atempo=2.00000")
        self.assertEqual(build_atempo_chain(0.25), "atempo=0.5,atempo=0.50000")
        self.assertEqual(build_atempo_chain(1.0), "")

        with tempfile.TemporaryDirectory() as tmp:
            w1 = _write_click_wav(Path(tmp) / "c1.wav", dur_ms=800)
            w2 = _write_click_wav(Path(tmp) / "c2.wav", dur_ms=600)
            spec = RenderSpec(
                source_path="C:/dummy/src.mp4",
                has_source_audio=True,
                source_duration_ms=5000,
                dub_clips=[
                    DubClipSpec(id=1, file_path=str(w1), start_ms=500, duration_ms=800, gain=1.8, speed=1.25),
                    DubClipSpec(id=2, file_path=str(w2), start_ms=2400, duration_ms=600, gain=2.0, speed=2.4),
                ],
                audio=AudioMixSpec(orig_gain=0.25, duck_under_dub=True, loudnorm_i=-16.0, sample_rate=48000),
            )
            inputs, filters, out_lbl = build_audio_filter_graph(spec)
            joined = ";".join(filters)
            self.assertEqual(out_lbl, "aout")
            self.assertEqual(len(inputs), 4)  # -i w1 -i w2
            self.assertIn("sample_rates=48000", joined)
            self.assertIn("adelay=500|500:all=1", joined)
            self.assertIn("atempo=2.0,atempo=1.20000", joined)
            self.assertIn("sidechaincompress", joined)
            self.assertIn("normalize=0", joined)
            self.assertIn("loudnorm=I=-16.0", joined)

            # Chunk window starting mid-clip 1 at 900ms trims head cleanly (`atrim=start=0.4000`)
            _, chunk_filters, _ = build_audio_filter_graph(spec, window_start_ms=900, window_end_ms=3000)
            c_joined = ";".join(chunk_filters)
            self.assertIn("atrim=start=0.4000", c_joined)
            self.assertIn("adelay=1500|1500:all=1", c_joined)

    def test_03_commands_profiles_fast_copy_and_progress_parser(self):
        prof_low = resolve_export_profile("fast_lowend")
        self.assertEqual(prof_low["max_height"], 720)
        self.assertEqual(prof_low["preset"], "veryfast")
        self.assertEqual(prof_low["threads"], max(1, (os.cpu_count() or 4) // 2))
        self.assertEqual(prof_low["filter_threads"], 1)
        self.assertEqual(prof_low["audio_bitrate"], "128k")

        with tempfile.TemporaryDirectory() as tmp:
            spec_burn = RenderSpec(
                source_path="src.mp4",
                output_path=str(Path(tmp) / "out.mp4"),
                burn_subtitles=True,
                crop_scale=CropScaleSpec(target_width=1280, target_height=720),
                subtitle_events=[SubtitleEventSpec(id=1, start_ms=0, end_ms=1000, text="សួស្តី")],
            )
            self.assertFalse(can_use_video_copy_fast_path(spec_burn, {"width": 1280, "height": 720}))
            cmd, arts = build_export_command(
                spec_burn,
                output_mp4=Path(tmp) / "out.mp4",
                work_dir=Path(tmp),
                profile_cfg=prof_low,
                codec="libx264",
            )
            cmd_str = " ".join(cmd)
            self.assertIn("-filter_threads 1", cmd_str)
            self.assertIn("-filter_complex_threads 1", cmd_str)
            self.assertIn("-fps_mode cfr", cmd_str)
            self.assertIn("-colorspace bt709", cmd_str)
            self.assertIn("-pix_fmt yuv420p", cmd_str)
            self.assertIn("-progress pipe:1", cmd_str)
            self.assertIn("ass", arts)

            spec_nocap = RenderSpec(
                source_path="src.mp4",
                burn_subtitles=False,
                crop_scale=CropScaleSpec(target_width=1280, target_height=720),
            )
            self.assertTrue(can_use_video_copy_fast_path(spec_nocap, {"width": 1280, "height": 720}))
            cmd_cp, _ = build_export_command(
                spec_nocap,
                output_mp4=Path(tmp) / "out_cp.mp4",
                work_dir=Path(tmp),
                profile_cfg=prof_low,
                codec="libx264",
                use_video_copy=True,
            )
            self.assertIn("-c:v copy", " ".join(cmd_cp))

        # Progress pipe parser
        st = {}
        parse_ffmpeg_progress_line("out_time_us=1500000", st, 3000)
        parse_ffmpeg_progress_line("fps=45.0", st, 3000)
        parse_ffmpeg_progress_line("speed=2.0x", st, 3000)
        snap = parse_ffmpeg_progress_line("progress=continue", st, 3000)
        self.assertEqual(snap["percent"], 50)
        self.assertAlmostEqual(snap["eta_sec"], 0.8, delta=0.2)

    def test_04_chunk_planner_and_resumable_state(self):
        chunks = plan_keyframe_chunks(
            total_start_ms=0,
            total_end_ms=420000,
            chunk_seconds=180,
            keyframes_ms=[0, 90000, 178500, 270000, 362100, 420000],
        )
        self.assertEqual(chunks, [(0, 178500), (178500, 362100), (362100, 420000)])

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            dummy_chunk = t / "chunk_0000.mp4"
            dummy_chunk.write_bytes(b"0" * 2048)
            sp = RenderSpec(source_path="v.mp4")
            fp = spec_fingerprint(sp, {"profile": "fast_lowend", "max_height": 720, "crf": 24, "preset": "veryfast"}, "libx264")
            st_p = t / "chunk_state.json"
            save_chunk_state(st_p, {"fingerprint": fp, "completed": {"0": str(dummy_chunk)}})
            loaded = load_chunk_state(st_p, fp)
            self.assertEqual(loaded["completed"], {"0": str(dummy_chunk)})
            invalidated = load_chunk_state(st_p, "different_hash")
            self.assertEqual(invalidated["completed"], {})

    def test_05_real_3s_integration_khmer_shaping_parity_ssim_and_audio_offset(self):
        caps = check_ffmpeg_capabilities()
        self.assertTrue(caps["ok"], f"FFmpeg capability missing: {caps}")
        ff, _ = find_ffmpeg_binaries()

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src_mp4 = t / "src_3s.mp4"
            # Generate 3.0s 720p test video with low sine tone
            subprocess.run(
                [
                    ff, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=3.0",
                    "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=3.0",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-ar", "48000", "-ac", "2",
                    str(src_mp4),
                ],
                check=True,
                timeout=20.0,
                creationflags=CREATE_NO_WINDOW,
            )
            clk1 = _write_click_wav(t / "clk1.wav", dur_ms=250, freq_hz=1400.0)
            clk2 = _write_click_wav(t / "clk2.wav", dur_ms=250, freq_hz=1400.0)

            segs = [
                {"id": 1, "start_ms": 200, "end_ms": 1400, "kh_text": "ខ្ញុំសុំទោស ប្រពន្ធសម្លាញ់!", "tts_audio_path": str(clk1)},
                {"id": 2, "start_ms": 1600, "end_ms": 2800, "kh_text": "ស្អែកព្រឹកម៉ោងប្រាំបី ជួបគ្នានៅទីនេះណា!", "tts_audio_path": str(clk2)},
            ]
            edits = {
                "burn_subs": 1,
                "sub_style": "classic_box",
                "sub_font_family": "Noto Sans Khmer",
                "sub_font_size": 26,
                "sub_y": 0.85,
                "auto_ducking": 1,
                "aspect_ratio": "original",
            }
            out_v2 = t / "out_v2.mp4"
            spec = build_render_spec_from_project(
                video_path=str(src_mp4),
                segments=segs,
                edits=edits,
                output_path=str(out_v2),
                resolution="original",
                bgm_volume=0.15,
                voice_gain=1.9,
                profile="fast_lowend",
                encoder="x264",
            )
            exp_res = export_video_v2(spec)
            self.assertTrue(exp_res["ok"])
            self.assertTrue(out_v2.exists() and out_v2.stat().st_size > 10000)

            # Verify automatic 5-timestamp SSIM >= 0.98 + ffprobe + duration <= 40 ms
            parity = verify_parity(spec, out_v2, ssim_threshold=0.98, max_duration_diff_ms=40)
            self.assertTrue(parity["ok"], f"Parity failed: {parity}")
            self.assertGreaterEqual(parity["min_ssim"], 0.98)
            self.assertEqual(parity["resolution"], "1280x720")
            self.assertEqual(parity["pix_fmt"], "yuv420p")
            self.assertEqual(parity["audio_sample_rate"], 48000)
            self.assertLessEqual(parity["duration_diff_ms"], 40)

            # Verify Preview WAV vs Exported Audio timing offset <= 20 ms
            pv_wav = t / "pv_mix.wav"
            exp_wav = t / "ex_mix.wav"
            render_preview_audio_mix(spec, pv_wav)
            subprocess.run(
                [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", str(out_v2), "-vn", "-acodec", "pcm_s16le", "-ar", "48000", "-ac", "2", str(exp_wav)],
                check=True,
                timeout=15.0,
                creationflags=CREATE_NO_WINDOW,
            )
            lag_ms = abs(measure_audio_offset_ms(pv_wav, exp_wav, max_search_ms=60))
            self.assertLessEqual(lag_ms, 20.0, f"Preview vs Export audio lag {lag_ms}ms > 20ms!")

    def test_06_headless_ui_export_report_and_dialog_smoke(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.dialogs.export_report_dialog import ExportReportDialog

        app = QApplication.instance() or QApplication([])
        dlg = ExportReportDialog(
            export_info={"encoder": "libx264", "profile": "fast_lowend", "chunks": 1, "elapsed_sec": 1.4, "command": "ffmpeg -y ..."},
            parity_report={"ok": True, "min_ssim": 0.996, "ssim_threshold": 0.98, "resolution": "1280x720", "fps": 30.0, "audio_sample_rate": 48000, "duration_diff_ms": 10, "frame_checks": [{"timestamp_ms": 500, "sub_ssim": 0.996, "sub_psnr": 44.1, "full_ssim": 0.998}]},
        )
        self.assertIn("Parity", dlg.windowTitle())
        dlg.close()


def run_ab_benchmark() -> None:
    """Compare Legacy Multi-Pass/PNG Export vs v2 Single-Pass Export on a real 6s 1080p synthetic clip."""
    from core.media_engine import MediaEngine

    ff, _ = find_ffmpeg_binaries()
    bench_dir = Path("data/cache/export_v2_ab")
    bench_dir.mkdir(parents=True, exist_ok=True)
    src_mp4 = bench_dir / "ab_src_6s.mp4"
    subprocess.run(
        [
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=6.0",
            "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=6.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2",
            str(src_mp4),
        ],
        check=True,
        timeout=30.0,
        creationflags=CREATE_NO_WINDOW,
    )
    c1 = _write_click_wav(bench_dir / "ab_d1.wav", dur_ms=1100, freq_hz=880.0)
    c2 = _write_click_wav(bench_dir / "ab_d2.wav", dur_ms=1200, freq_hz=880.0)
    segs = [
        {"id": 1, "start_ms": 500, "end_ms": 2300, "kh_text": "សួស្តីអ្នកទាំងអស់គ្នា ខ្ញុំសុំទោសផងណា!", "tts_audio_path": str(c1)},
        {"id": 2, "start_ms": 3000, "end_ms": 5200, "kh_text": "ស្អែកជួបគ្នានៅភ្នំពេញ កុំភ្លេចឲ្យសោះ!", "tts_audio_path": str(c2)},
    ]
    edits = {"burn_subs": 1, "sub_style": "classic_box", "sub_font_family": "Noto Sans Khmer", "sub_font_size": 24, "sub_y": 0.85, "anti_copyright_enabled": 0, "auto_blur_chinese": 0}

    # Measure Legacy (with psutil CPU% & Peak RAM sampling across subprocess tree)
    out_leg = bench_dir / "ab_legacy.mp4"
    proc = psutil.Process()
    cpu_samples_leg: list[float] = []
    peak_mem_leg = [proc.memory_info().rss]
    stop_mon = threading.Event()

    def _mon_fn(cpu_list, peak_holder):
        psutil.cpu_percent(interval=None)
        while not stop_mon.is_set():
            try:
                cpu_list.append(psutil.cpu_percent(interval=0.15))
                rss_sum = proc.memory_info().rss
                for ch in proc.children(recursive=True):
                    try:
                        rss_sum += ch.memory_info().rss
                    except Exception:
                        pass
                peak_holder[0] = max(peak_holder[0], rss_sum)
            except Exception:
                break

    mon_t = threading.Thread(target=_mon_fn, args=(cpu_samples_leg, peak_mem_leg), daemon=True)
    mon_t.start()
    t0 = time.monotonic()
    MediaEngine.render_final_video(
        video_path=str(src_mp4),
        segments=segs,
        output_mp4=str(out_leg),
        bgm_volume=0.25,
        edits=edits,
        resolution="720p",
        quality_preset="balanced",
        encoder_choice="cpu",
        engine_mode="legacy",
    )
    leg_time = time.monotonic() - t0
    stop_mon.set()
    mon_t.join(timeout=1.0)

    # Measure v2
    out_v2 = bench_dir / "ab_v2.mp4"
    spec = build_render_spec_from_project(
        video_path=str(src_mp4),
        segments=segs,
        edits=edits,
        output_path=str(out_v2),
        resolution="720p",
        bgm_volume=0.25,
        profile="fast_lowend",
        encoder="x264",
    )
    cpu_samples_v2: list[float] = []
    peak_mem_v2 = [proc.memory_info().rss]
    stop_mon = threading.Event()
    mon_t2 = threading.Thread(target=_mon_fn, args=(cpu_samples_v2, peak_mem_v2), daemon=True)
    mon_t2.start()
    v2_res = export_video_v2(spec)
    stop_mon.set()
    mon_t2.join(timeout=1.0)

    parity = verify_parity(spec, out_v2, ssim_threshold=0.98)

    # Save 5 preview vs v2 screenshots
    for idx, fc in enumerate(parity["frame_checks"]):
        ts = fc["timestamp_ms"]
        render_preview_frame(spec, ts, bench_dir / f"cmp_{idx}_preview.png", max_height=0)
        subprocess.run(
            [ff, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{ts/1000:.3f}", "-i", str(out_v2), "-frames:v", "1", str(bench_dir / f"cmp_{idx}_v2.png")],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15.0, creationflags=CREATE_NO_WINDOW
        )

    leg_cpu = sum(cpu_samples_leg) / max(1, len(cpu_samples_leg))
    v2_cpu = sum(cpu_samples_v2) / max(1, len(cpu_samples_v2))
    print("=== Legacy vs v2 Benchmark (6s 1080p -> 720p) ===")
    print(f"Legacy : time={leg_time:.2f}s | peak_RAM={peak_mem_leg[0]/(1024*1024):.1f}MB | avg_CPU={leg_cpu:.1f}% -> {out_leg.name}")
    print(f"v2     : time={v2_res['elapsed_sec']:.2f}s | peak_RAM={peak_mem_v2[0]/(1024*1024):.1f}MB | avg_CPU={v2_cpu:.1f}% (enc={v2_res['encoder']}, prof={v2_res['profile']}) -> {out_v2.name}")
    print(f"Parity : ok={parity['ok']} | min_ssim={parity['min_ssim']} | avg_ssim={parity['avg_ssim']} | dur_diff={parity['duration_diff_ms']}ms")
    print(f"Frames : 5 Preview-vs-v2 screenshot pairs saved in {bench_dir}")


if __name__ == "__main__":
    if "--ab-bench" in sys.argv:
        run_ab_benchmark()
    else:
        unittest.main(verbosity=2)

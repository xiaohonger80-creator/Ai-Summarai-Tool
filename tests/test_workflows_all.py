# -*- coding: utf-8 -*-
"""
tests/test_workflows_all.py
Regression & integration tests covering every end-to-end workflow fix:
  1. MainWindow Step Bar (`btn_step_roles` vs `btn_workflow_views`) + EN/KH language toggle
  2. WorkflowViewDialog state sync, Close Project reset, Project switch export clear, & Dub->Export bypass
  3. MainWindow._sync_workflow_snapshot + _on_workflow_stage_clicked prerequisite guards
  4. Integrated AI Studio / VideoFX Render Preview edit keys + .vfxproj edits save/load roundtrip
  5. Free AI Providers GitHub URLs + _run_dub_voice integer count format
"""

import ast
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class WorkflowAllTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _new_main_window(self, tmp_dir: Path):
        from core.database import Database
        from ui.main_window import MainWindow

        win = MainWindow()
        # Isolate DB in temp directory so developer workspace DB stays untouched
        win.db.close()
        win.db = Database(tmp_dir / "wf_test.db")
        win.project_id = None
        win.video_path = ""
        return win

    def _cleanup_window(self, win):
        if getattr(win, "_workflow_dialog", None) is not None:
            win._workflow_dialog.close()
            win._workflow_dialog.deleteLater()
            win._workflow_dialog = None
        win.close()
        win.deleteLater()
        self.app.processEvents()
        win.db.close()

    def test_01_step_roles_button_not_hijacked_on_language_toggle(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            win = self._new_main_window(Path(td))
            try:
                wf = win._ensure_workflow_dialog()
                win.lang = "kh"
                win._apply_language()
                self.assertIn("តួអង្គ", win.btn_step_roles.text())
                self.assertNotIn("មើលដំណើរការ", win.btn_step_roles.text())
                self.assertIn("មើលដំណើរការ", win.btn_workflow_views.text())
                self.assertEqual(wf.lang, "kh")

                # Toggle KH -> EN via real slot
                win._toggle_language()
                self.assertEqual(win.lang, "en")
                self.assertIn("Roles", win.btn_step_roles.text())
                self.assertNotIn("Workflow", win.btn_step_roles.text())
                self.assertIn("Workflow", win.btn_workflow_views.text())
                self.assertEqual(wf.lang, "en")

                # Toggle EN -> KH via real slot
                win._toggle_language()
                self.assertEqual(win.lang, "kh")
                self.assertIn("តួអង្គ", win.btn_step_roles.text())
                self.assertNotIn("មើលដំណើរការ", win.btn_step_roles.text())
                self.assertIn("មើលដំណើរការ", win.btn_workflow_views.text())
                self.assertEqual(wf.lang, "kh")
            finally:
                self._cleanup_window(win)

    def test_02_workflow_dialog_state_reset_switch_and_pipeline_bypass(self):
        from ui.workflow_view import WorkflowViewDialog, PIPELINE_STAGES

        wf = WorkflowViewDialog(lang="kh")
        try:
            # 1. Completed Project 1 with export
            wf.sync_project_snapshot(
                "Ep01.mp4", "Project #1", 10, 10, 10, "Trans:v2 • Exp:v2", exported_name="Ep01_kh.mp4"
            )
            self.assertEqual(wf._stage_states["export"]["status"], "done")
            self.assertEqual(wf._stage_states["fx"]["status"], "done")

            # 2. Switching to Project 2 clears stale DONE export badge
            wf.sync_project_snapshot("Ep02.mp4", "Project #2", 5, 2, 0, "Trans:v2 • Exp:v2")
            self.assertEqual(wf._stage_states["export"]["status"], "pending")
            self.assertEqual(wf._stage_states["translate"]["status"], "stopped")

            # 3. Closing project resets ALL 6 stages to pending & overall progress to 0
            wf.sync_project_snapshot("")
            for st in PIPELINE_STAGES:
                key = st["key"]
                self.assertEqual(
                    wf._stage_states[key]["status"],
                    "pending",
                    f"Stage '{key}' was not reset to pending on empty project!",
                )
            self.assertEqual(wf.overall_bar.value(), 0)

            # 4. 1-Click Pipeline transition: dub -> export marks intermediate fx done (100%)
            wf.on_stage_started("dub", "Step 3/5: Generating voiceover...")
            wf.on_stage_progress(82, "Step 5/5: Exporting MP4...", "export")
            self.assertEqual(wf._stage_states["dub"]["status"], "done")
            self.assertEqual(wf._stage_states["fx"]["status"], "done")
            self.assertEqual(wf._stage_states["export"]["status"], "running")
            wf.on_stage_finished("Exported!", "export")
            self.assertEqual(wf._stage_states["export"]["status"], "done")
        finally:
            wf.close()
            wf.deleteLater()
            self.app.processEvents()

    def test_03_main_window_workflow_sync_and_stage_guards(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            win = self._new_main_window(Path(td))
            try:
                wf = win._ensure_workflow_dialog()
                win.project_id = None
                win.video_path = ""
                win._sync_workflow_snapshot()
                self.assertEqual(wf._stage_states["fx"]["status"], "pending")
                self.assertEqual(wf._stage_states["input"]["status"], "pending")

                # Stage click with no video/segments should prompt gracefully & never crash
                browse_calls = []
                info_calls = []
                with patch("PySide6.QtWidgets.QMessageBox.information", side_effect=lambda *a, **k: info_calls.append(a)), \
                     patch.object(win, "_browse_video", side_effect=lambda: browse_calls.append("browse")):
                    win._on_workflow_stage_clicked("scan")
                    win._on_workflow_stage_clicked("translate")
                    win._on_workflow_stage_clicked("dub")
                    win._on_workflow_stage_clicked("fx")
                    win._on_workflow_stage_clicked("export")

                self.assertEqual(len(info_calls), 5)
                self.assertGreaterEqual(len(browse_calls), 4)
            finally:
                self._cleanup_window(win)

    def test_04_integrated_fx_keys_and_vfxproj_edits_roundtrip(self):
        from core.project_manager import ProjectManager

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            win = self._new_main_window(td_p)
            try:
                pid = win.db.create_project("FX_Test", "", "voice")
                win.project_id = pid
                win.db.insert_segments(pid, [
                    {"start_ms": 0, "end_ms": 2000, "zh_text": "你好", "kh_text": "សួស្តី", "status": "Ready"}
                ])

                with patch.object(win, "_rebuild_smooth_preview", return_value=None):
                    win._on_integrated_render_preview({
                        "bottom_cover_box": True,
                        "mask_enabled": True,
                        "anti_cr_mirror": True,
                        "anti_cr_zoom": True,
                        "font_size": 34,
                        "lut_enabled": True,
                        "lut_preset": "Cinematic_Teal_Orange.cube",
                    })

                edits = win.db.get_project_edits(pid)
                self.assertEqual(edits["mask_enabled"], 1)
                self.assertEqual(edits["mask_mode"], "blur")
                self.assertEqual(edits["auto_blur_chinese"], 1)
                self.assertEqual(edits["anti_copyright_enabled"], 1)
                self.assertEqual(edits["anti_copyright_flip"], 1)
                self.assertEqual(edits["anti_copyright_level"], "medium")
                self.assertEqual(edits["lut_preset"], "teal_orange")
                self.assertEqual(int(edits["sub_font_size"]), 34)

                proj_file = td_p / "roundtrip.vfxproj"
                with patch("config.settings.SubtitleSettings.add_recent_project", return_value=None):
                    ProjectManager.save_project(
                        project_file_path=str(proj_file),
                        video_path="",
                        segments=win.db.get_segments(pid),
                        settings={"lut_enabled": True},
                        edits=edits,
                    )
                    loaded = ProjectManager.load_project(str(proj_file))
                self.assertIsInstance(loaded.get("edits"), dict)
                self.assertEqual(loaded["edits"]["lut_preset"], "teal_orange")
                self.assertEqual(loaded["edits"]["anti_copyright_flip"], 1)
            finally:
                self._cleanup_window(win)

    def test_05_provider_urls_and_dub_count_formatting(self):
        from core.free_ai_providers import TOOL_LINKS
        from ui.i18n import tr

        urls = [item.get("url", "") for item in TOOL_LINKS]
        self.assertFalse(any("KOLDER-KH" in u for u in urls), f"Stale repo URL in TOOL_LINKS: {urls}")
        self.assertTrue(
            any("xiaohonger80-creator/Ai-Summarai-Tool" in u for u in urls),
            f"Expected canonical release URL missing from TOOL_LINKS: {urls}",
        )

        # Ensure _run_dub_voice passes generated_count[0] (int) to tr(..., count=...)
        src = (ROOT / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertNotIn('tr(self.lang, "status_dub_done", count=generated_count)', src)
        self.assertIn('tr(self.lang, "status_dub_done", count=generated_count[0])', src)
        msg = tr("kh", "status_dub_done", count=5)
        self.assertIn("5", msg)
        self.assertNotIn("[5]", msg)

        # Parse core modules cleanly with AST to guarantee zero syntax errors
        for rel in (
            "core/free_ai_providers.py",
            "core/project_manager.py",
            "core/translator.py",
            "core/translators/v2_schemas.py",
            "core/translators/clean_merge.py",
            "core/translators/gemini_structured.py",
            "core/translators/understand.py",
            "core/translators/rewrite.py",
            "core/translators/critic.py",
            "core/translators/dub_fit.py",
            "core/translators/v2_pipeline.py",
            "core/translators/translation_v2_adapter.py",
            "core/export_v2/audio_graph.py",
            "core/export_v2/render_spec.py",
            "core/export_v2/exporter_v2.py",
            "core/media_engine.py",
            "ui/video_editor.py",
            "ui/workflow_view.py",
            "ui/main_window.py",
        ):
            ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)

    def test_06_v2_translation_writeback_failfast_and_batch_fallback(self):
        from core.translators.translation_v2_adapter import V2TranslationStrategy
        from core.translators.v2_pipeline import KhmerDubbingPipelineV2
        from core.translators.gemini_structured import StructuredLLMRunner, load_v2_config

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            cfg = load_v2_config()
            cfg["translation"]["cache_dir"] = str(td_p / "cache")

            # 1. Incremental batch_done_cb during Stage 3 & progress < 100 before completion
            segs = [
                {"id": 101, "start_ms": 0, "end_ms": 1200, "zh_text": "别在这儿"},
                {"id": 102, "start_ms": 1300, "end_ms": 2600, "zh_text": "装蒜了"},
                {"id": 103, "start_ms": 2800, "end_ms": 4200, "zh_text": "你到底什么意思？"},
            ]
            prog_events = []
            chunk_saves = []

            def _ok_mock(stage, prompt, model, schema_cls):
                import re as _re
                ids = [int(x) for x in _re.findall(r'"id":\s*(\d+)', prompt)]
                if stage == "story_bible":
                    return {"genre": "drama", "characters": [], "relationships": [], "glossary": []}
                if stage == "understand":
                    return {"items": [{"id": i, "intent_en": f"line {i}"} for i in ids]}
                if stage in ("rewrite", "rewrite_retry"):
                    return {"items": [{"id": i, "kh_spoken": f"សាកល្បង {i}!"} for i in ids]}
                if stage == "critic":
                    return {"reviews": [{"id": i, "score": 9} for i in ids]}
                return {"items": []}

            runner = StructuredLLMRunner(config=cfg, mock_caller=_ok_mock)
            pipe = KhmerDubbingPipelineV2(runner=runner, config=cfg, checkpoint_dir=td_p)
            res = pipe.run(
                segs,
                progress_cb=lambda p, m: prog_events.append((p, m)),
                batch_done_cb=lambda cmap: chunk_saves.append(dict(cmap)),
                preserve_row_ids=True,
            )
            self.assertEqual(len(res), 3, "preserve_row_ids keeps all 3 DB rows mapped 1:1")
            self.assertEqual([r.id for r in res], [101, 102, 103])
            self.assertTrue(len(chunk_saves) >= 1 and 101 in chunk_saves[0])
            self.assertTrue(all(p < 100 for p, _ in prog_events), f"Pipeline emitted premature 100%: {prog_events}")

            # 2. Simulate fatal auth/quota failure -> fast fail without single-line sequential hang, uses batch translate_segments
            fail_calls = {"n": 0}

            def _auth_fail_mock(stage, prompt, model, schema_cls):
                fail_calls["n"] += 1
                raise RuntimeError("401 API_KEY_INVALID: API key not valid")

            class _FakeLegacy:
                is_gemini = True

                def __init__(self):
                    self.batch_calls = 0
                    self.single_calls = 0
                    self._gemini_disabled = False

                def _translate_single_fallback(self, text):
                    self.single_calls += 1
                    return "គួរតែមិនត្រូវហៅទេ"

                def translate_segments(self, rows, progress_cb=None, batch_done_cb=None, stop_event=None):
                    self.batch_calls += 1
                    out = {int(r["id"]): f"ខ្មែរ {r['id']}" for r in rows}
                    if batch_done_cb:
                        batch_done_cb(out)
                    if progress_cb:
                        progress_cb(100)
                    return out

            legacy = _FakeLegacy()
            strat = V2TranslationStrategy(
                legacy_translator=legacy,
                checkpoint_dir=str(td_p / "ckpt2"),
                mock_caller=_auth_fail_mock,
            )
            adapter_prog = []
            adapter_saved = {}
            out_segs = strat.translate(
                segs,
                progress_cb=lambda p, m="": adapter_prog.append((p, m)),
                batch_done_cb=lambda m: adapter_saved.update(m),
            )
            self.assertEqual(legacy.single_calls, 0, "Must NOT run slow 1-by-1 _translate_single_fallback loop!")
            self.assertEqual(legacy.batch_calls, 1, "Must run fast batch translate_segments once!")
            self.assertEqual([s["kh_text"] for s in out_segs], ["ខ្មែរ 101", "ខ្មែរ 102", "ខ្មែរ 103"])
            self.assertEqual(len(adapter_saved), 3)
            self.assertTrue(strat.last_error and "API_KEY_INVALID" in strat.last_error)

    def test_07_dub_voice_to_preview_and_export_600_clips(self):
        import subprocess
        import wave
        import numpy as np
        from core.media_engine import MediaEngine
        from core.export_v2.render_spec import build_render_spec_from_project

        c_flags = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

        def _measure_mp4_peak(mp4_path: Path, wav_out: Path) -> float:
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(mp4_path), "-vn", "-c:a", "pcm_s16le", "-ar", "16000", "-ac", "1", str(wav_out)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=c_flags,
            )
            with wave.open(str(wav_out), "rb") as wf:
                raw = wf.readframes(wf.getnframes())
            pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            return float(np.max(np.abs(pcm))) if len(pcm) else 0.0

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            src_vid = td_p / "silent_src.mp4"
            dub_wav = td_p / "seg_dub_sample_0001.wav"
            # Silent source video (3s) + loud 660Hz dubbed WAV (0.5s)
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=3", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "3", "-c:v", "libx264", "-c:a", "aac", str(src_vid)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=c_flags,
            )
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=f=660:d=0.5", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "1", str(dub_wav)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=c_flags,
            )

            # 1. Verify RenderSpec prioritizes final_start_ms & auto-probes WAV duration
            spec = build_render_spec_from_project(
                video_path=str(src_vid),
                segments=[{
                    "id": 1,
                    "start_ms": 100,
                    "target_start_ms": 200,
                    "final_start_ms": 450,
                    "end_ms": 1400,
                    "kh_text": "សួស្តី!",
                    "tts_audio_path": str(dub_wav),
                }],
                edits={"dub_volume": "", "mute_original_audio": 1, "burn_subs": 0},
                bgm_volume=0.0,
            )
            self.assertEqual(len(spec.dub_clips), 1)
            self.assertEqual(spec.dub_clips[0].start_ms, 450)
            self.assertGreater(spec.dub_clips[0].duration_ms, 300)

            # 2. Verify 450 clips (exceeds 32KB Windows cmd limit without chunked pre-mix) succeed in Preview AND Export v2!
            segs_many = [
                {
                    "id": i + 1,
                    "start_ms": (i % 10) * 200,
                    "final_start_ms": (i % 10) * 200,
                    "end_ms": (i % 10) * 200 + 450,
                    "kh_text": "សួស្តី",
                    "tts_audio_path": str(dub_wav),
                }
                for i in range(450)
            ]
            prev_mp4 = td_p / "_tmp_preview.mp4"
            built_prev = MediaEngine.build_fast_preview_video(
                str(src_vid), segs_many, str(prev_mp4), bgm_volume=0.0, edits={"mute_original_audio": 1},
            )
            self.assertTrue(built_prev and Path(built_prev).exists() and Path(built_prev).stat().st_size > 1024)
            prev_peak = _measure_mp4_peak(Path(built_prev), td_p / "prev_check.wav")
            self.assertGreater(prev_peak, 0.05, f"Preview MP4 has silent audio! peak={prev_peak}")

            exp_mp4 = td_p / "exported_dub.mp4"
            MediaEngine.render_final_video(
                video_path=str(src_vid),
                segments=segs_many,
                output_mp4=str(exp_mp4),
                bgm_volume=0.0,
                edits={"mute_original_audio": 1, "burn_subs": 0},
                engine_mode="v2",
                profile="fast_lowend",
            )
            self.assertTrue(exp_mp4.exists() and exp_mp4.stat().st_size > 1024)
            exp_peak = _measure_mp4_peak(exp_mp4, td_p / "exp_check.wav")
            self.assertGreater(exp_peak, 0.05, f"Exported MP4 has silent audio! peak={exp_peak}")

            # 3. Verify MainWindow._apply_tmp_preview_to_player attaches dubbed preview onto VideoPreviewEditor
            win = self._new_main_window(td_p)
            try:
                pid = win.db.create_project("DubPrevTest", str(src_vid), "voice")
                win.project_id = pid
                win.video_path = str(src_vid)
                win.video_editor.load_video(str(src_vid), win.db.get_project_edits(pid), segs_many[:2], pre_wh=(320, 240), pre_dur_ms=3000)
                wdir = Path(f"data/workspace/proj_{pid}")
                wdir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(built_prev, wdir / "_tmp_preview.mp4")
                win._apply_tmp_preview_to_player()
                self.assertTrue(win.video_editor.has_dub_track)
                self.assertTrue(win.video_editor.dubbed_preview_path)
            finally:
                try:
                    win.video_editor.unload_video()
                except Exception:
                    pass
                self._cleanup_window(win)
                shutil.rmtree(f"data/workspace/proj_{pid}", ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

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

    def test_08_only_male_and_female_dubbing_voices(self):
        from core.tts_engine import KhmerTTSEngine
        from ui.main_window import DEFAULT_VOICES
        from ui.dub_voice_dialog import DubVoiceSelectionDialog
        from ui.dialogs.speaker_mapper_dialog import SpeakerMapperDialog

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            win = self._new_main_window(td_p)
            try:
                # Seed a cloned voice in SQLite to ensure dubbing selectors ignore cloned/human extras
                win.db.add_cloned_voice(name="CustomClone", gender="male", base_voice="km-KH-PisethNeural")

                # 1. Core TTS profiles & registry
                self.assertEqual(set(KhmerTTSEngine.VOICE_PROFILES.keys()), {"female", "male"})
                self.assertEqual(set(KhmerTTSEngine.VOICES.values()), {"female", "male"})
                all_prof = KhmerTTSEngine.get_all_voice_profiles(win.db)
                self.assertEqual(set(all_prof.keys()), {"female", "male"})

                # Legacy & alias key normalization
                self.assertEqual(KhmerTTSEngine.normalize_profile_key("somleng_male"), "male")
                self.assertEqual(KhmerTTSEngine.normalize_profile_key("phone_call"), "male")
                self.assertEqual(KhmerTTSEngine.normalize_profile_key("km-KH-PisethNeural"), "male")
                self.assertEqual(KhmerTTSEngine.normalize_profile_key("human_male_deep"), "male")
                self.assertEqual(KhmerTTSEngine.normalize_profile_key("somleng_female"), "female")
                self.assertEqual(KhmerTTSEngine.normalize_profile_key("inner_thought"), "female")
                self.assertEqual(KhmerTTSEngine.normalize_profile_key("km-KH-SreymomNeural"), "female")
                self.assertEqual(KhmerTTSEngine.normalize_profile_key(""), "female")

                # 2. DEFAULT_VOICES & Settings
                self.assertEqual(set(DEFAULT_VOICES.values()), {"female", "male"})
                self.assertEqual(len(DEFAULT_VOICES), 2)

                # 3. DubVoiceSelectionDialog
                dlg = DubVoiceSelectionDialog(win.db, unvoiced_count=2, total_count=5, lang="kh")
                try:
                    ai_keys = [dlg.combo_ai.itemData(i) for i in range(dlg.combo_ai.count())]
                    self.assertEqual(ai_keys, ["female", "male"])
                    self.assertTrue(dlg.grp_clone.isHidden())
                    dlg.combo_ai.setCurrentIndex(1)
                    v_type, p_key, _lbl, _force = dlg.get_selection()
                    self.assertEqual((v_type, p_key), ("ai", "male"))
                finally:
                    dlg.close()
                    dlg.deleteLater()

                # 4. SpeakerMapperDialog
                spk_choices = [vid for _lbl, vid in SpeakerMapperDialog.VOICE_CHOICES]
                self.assertEqual(spk_choices, ["km-KH-SreymomNeural", "km-KH-PisethNeural"])

                # 5. MainWindow selectors & hidden Voice Clone buttons
                self.assertFalse(win.btn_step_voice_clone.isVisibleTo(win))
                self.assertFalse(win.act_tool_voice_clone.isVisible())

                bulk_keys = [win.combo_bulk_voice.itemData(i) for i in range(win.combo_bulk_voice.count())]
                self.assertEqual(bulk_keys, ["", "female", "male", "all_female", "all_male"])

                filter_keys = [win.combo_table_filter.itemData(i) for i in range(win.combo_table_filter.count())]
                self.assertNotIn("inner_thought", filter_keys)
                self.assertNotIn("phone_call", filter_keys)

                # 6. Per-row table combo exposes ONLY Default ('') / female / male and maps legacy values accurately
                pid = win.db.create_project("VoiceRestrictTest", "dummy.mp4", "voice")
                win.project_id = pid
                win.db.insert_segments(pid, [
                    {"start_ms": 0, "end_ms": 1000, "zh_text": "女", "kh_text": "ស្រី", "voice_override": "inner_thought"},
                    {"start_ms": 1100, "end_ms": 2000, "zh_text": "男", "kh_text": "ប្រុស", "voice_override": "somleng_male"},
                    {"start_ms": 2100, "end_ms": 3000, "zh_text": "默认", "kh_text": "លំនាំដើម", "voice_override": ""},
                ])
                win._refresh_table()
                c0 = win.table.cellWidget(0, 4)
                c1 = win.table.cellWidget(1, 4)
                c2 = win.table.cellWidget(2, 4)
                self.assertIsNotNone(c0)
                self.assertIsNotNone(c1)
                self.assertIsNotNone(c2)
                self.assertEqual([c0.itemData(i) for i in range(c0.count())], ["", "female", "male"])
                self.assertEqual(c0.currentData(), "female")
                self.assertEqual(c1.currentData(), "male")
                self.assertEqual(c2.currentData(), "")
            finally:
                self._cleanup_window(win)

    def test_09_make_dubbing_single_button_runs_all_steps_and_stops_for_review(self):
        import subprocess
        from PySide6.QtWidgets import QMessageBox
        from core.media_engine import MediaEngine
        from core.tts_engine import KhmerTTSEngine
        from core.translator import ZHtoKHTranslator

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            src_vid = td_p / "src_demo.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=320x240:d=2.5:r=25",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=2.5",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(src_vid),
                ],
                check=True,
            )

            win = self._new_main_window(td_p)
            try:
                # 1. Step Bar consolidates separate buttons into 1 Make Dubbing button
                self.assertTrue(win.btn_make_dubbing.isHidden() is False)
                self.assertTrue(win.btn_extract.isHidden())
                self.assertTrue(win.btn_clean_noise.isHidden())
                self.assertTrue(win.btn_translate.isHidden())
                self.assertTrue(win.btn_dub.isHidden())

                win.extract_mode.setCurrentIndex(0)
                combo_idx = win.combo_trans_style.findData("literal")
                win.combo_trans_style.setCurrentIndex(combo_idx if combo_idx >= 0 else 2)
                win._load_video(str(src_vid))
                pid = win.project_id
                wf = win._ensure_workflow_dialog()

                def _fake_stream_voice(*_a, **_kw):
                    return [
                        {"start_ms": 100, "end_ms": 1000, "zh_text": "你好", "voice_override": "female"},
                        {"start_ms": 1200, "end_ms": 2200, "zh_text": "谢谢你", "voice_override": "male"},
                    ]

                def _fake_translate_segs(self_tr, segs, progress_cb=None, batch_done_cb=None, stop_event=None):
                    out = {
                        int(segs[0]["id"]): "សួស្តី",
                        int(segs[1]["id"]): "អរគុណច្រើន",
                    }
                    if batch_done_cb:
                        batch_done_cb(out)
                    return out

                def _fake_synth_uncut(self_tts, chunks, profile_key, out_wav, **_kw):
                    Path(out_wav).parent.mkdir(parents=True, exist_ok=True)
                    subprocess.run(
                        [
                            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", "aevalsrc='between(t,0.03,0.58)*0.35*sin(2*PI*330*t)':d=0.65:s=44100",
                            "-ar", "44100", "-ac", "2", "-acodec", "pcm_s16le", out_wav,
                        ],
                        check=True,
                    )
                    return {"ok": True, "chunks_ok": len(chunks), "chunks_total": len(chunks)}

                with patch("core.long_video_engine.LongVideoStreamEngine.stream_voice_long_video", side_effect=_fake_stream_voice), \
                     patch.object(ZHtoKHTranslator, "translate_segments", new=_fake_translate_segs), \
                     patch.object(KhmerTTSEngine, "generate_complete_uncut_clip", new=_fake_synth_uncut), \
                     patch.object(MediaEngine, "render_final_video", side_effect=AssertionError("Export MUST NOT auto-run during Make Dubbing!")), \
                     patch.object(QMessageBox, "information", return_value=QMessageBox.Ok):
                    win._run_make_dubbing_pipeline(force_rescan=False)
                    self.assertIsNotNone(win.worker)
                    for _ in range(200):
                        self.app.processEvents()
                        if not win.worker.isRunning():
                            break
                        import time
                        time.sleep(0.05)
                    self.app.processEvents()

                # 2. Verify all stages completed: segments scanned, cleaned, translated, voiced, & dubbed preview built
                segs_done = win.db.get_segments(pid)
                self.assertEqual(len(segs_done), 2)
                self.assertEqual(segs_done[0]["kh_text"], "សួស្តី")
                self.assertEqual(segs_done[1]["kh_text"], "អរគុណច្រើន")
                self.assertTrue(all(s["status"] == "Voiced" and Path(s["tts_audio_path"]).exists() for s in segs_done))
                self.assertTrue(win.video_editor.has_dub_track)
                self.assertIn("✓", win.btn_make_dubbing.text())
                self.assertTrue(win.btn_export.isEnabled())

                # 3. Verify Workflow stages show scan/translate/dub/fx DONE while export stays PENDING for user review
                self.assertEqual(wf._stage_states["scan"]["status"], "done")
                self.assertEqual(wf._stage_states["translate"]["status"], "done")
                self.assertEqual(wf._stage_states["dub"]["status"], "done")
                self.assertEqual(wf._stage_states["export"]["status"], "pending")
            finally:
                try:
                    win.video_editor.unload_video()
                except Exception:
                    pass
                self._cleanup_window(win)
                shutil.rmtree(f"data/workspace/proj_{pid}", ignore_errors=True)

    def test_10_full_tool_intercomponent_sync(self):
        from config.settings import SubtitleSettings
        from core.database import Database
        from core.translators.story_bible import load_story_bible, save_story_bible
        from core.translators.v2_schemas import (
            BibleCharacter,
            GlossaryEntry,
            SegmentSpeakerAssignment,
            StoryBible,
        )

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            created_pids = []
            series_id = 0
            settings_patcher = patch.object(
                SubtitleSettings, "_get_settings_path", return_value=td_p / "subtitle_settings.json"
            )
            settings_patcher.start()
            try:
                # 1. Seed DB before MainWindow launches -> verifies Built-In Free AI DB -> Step Bar -> InspectorTabs sync
                seed_db = Database(str(td_p / "test.db"))
                seed_db.set_setting("api_url", "https://text.pollinations.ai/openai")
                seed_db.set_setting("model", "openai")
                seed_db.set_setting("kh_voice_label", "Male (Piseth)")
                seed_db.set_setting("extract_mode_idx", "2")
                seed_db.set_setting("dub_style", "recap")
                seed_db.close()

                from ui.main_window import MainWindow
                win = MainWindow(db=Database(str(td_p / "test.db")))
                try:
                    tabs = win.integrated_inspector.inspector_tabs
                    self.assertEqual(win.extract_mode.currentIndex(), 2)
                    self.assertEqual(win.combo_trans_style.currentData(), "recap")
                    self.assertEqual(tabs.combo_model.currentText(), "openai")
                    self.assertIn("hybrid", tabs.combo_extractor.currentText().lower())
                    self.assertIn("recap", tabs.combo_strategy.currentText().lower())
                    self.assertIn("pollinations", tabs.combo_provider.currentText().lower())
                    self.assertFalse(win.btn_api_pool.isVisible())

                    # 2. Step Bar -> DB + InspectorTabs bidirectional sync
                    win.extract_mode.setCurrentIndex(1)
                    lit_idx = win.combo_trans_style.findData("literal")
                    win.combo_trans_style.setCurrentIndex(lit_idx)
                    self.app.processEvents()
                    self.assertEqual(win.db.get_setting("extract_mode_idx"), "1")
                    self.assertEqual(win.db.get_setting("dub_style"), "literal")
                    self.assertIn("ocr", tabs.combo_extractor.currentText().lower())
                    self.assertIn("fast batch", tabs.combo_strategy.currentText().lower())

                    # 3. InspectorTabs -> Step Bar + MainWindow + DB sync (without overwriting unrelated keys)
                    tabs.combo_extractor.setCurrentText("Audio ASR (FunASR SenseVoice)")
                    tabs.combo_strategy.setCurrentText("Multi-Pass Spoken Khmer (Story Bible + Pass1 + Pass2 + Critic>=8)")
                    tabs.combo_vocal.setCurrentText("Demucs (htdemucs - True Vocal & BGM/SFX Stem Separation)")
                    tabs.combo_provider.setCurrentText("100% Local Offline (Ollama)")
                    tabs.combo_model.setCurrentText("qwen2.5:14b")
                    self.app.processEvents()

                    self.assertEqual(win.extract_mode.currentIndex(), 0)
                    self.assertEqual(win.combo_trans_style.currentData(), "multi_pass")
                    self.assertTrue(win.btn_keep_bgm_only.isChecked())
                    self.assertEqual(win.db.get_setting("model"), "qwen2.5:14b")
                    self.assertIn("localhost:11434", win.db.get_setting("api_url"))

                    cfg_auto = win._collect_auto_pipeline_cfg()
                    self.assertEqual(cfg_auto["dub_style"], "multi_pass")
                    self.assertIn("demucs", cfg_auto["vocal_removal_engine"].lower())
                    self.assertEqual(cfg_auto["default_voice"], "male")

                    # 4. Story Bible -> Glossary, SpeakerMap, Segments & SeriesProfile continuity
                    pid1 = win.db.create_project("ep1_sync_test", "", "voice")
                    created_pids.append(pid1)
                    win.project_id = pid1
                    win.db.insert_segments(
                        pid1,
                        [
                            {"start_ms": 0, "end_ms": 1200, "zh_text": "林雪：你好吗？", "kh_text": "លីនស៊ូ៖ សុខសប្បាយទេ?", "status": "Ready"},
                            {"start_ms": 1300, "end_ms": 2600, "zh_text": "顾寒：我很好。", "kh_text": "គូហាន៖ ខ្ញុំសុខទុក្ខធម្មតា។", "status": "Ready"},
                        ],
                    )
                    segs_ep1 = win.db.get_segments(pid1)
                    bible_p1 = Path(f"data/workspace/proj_{pid1}/checkpoints/story_bible_v2.json")
                    bible_obj = StoryBible(
                        genre="romance",
                        era="modern",
                        setting="office",
                        characters=[
                            BibleCharacter(name="林雪", gender="female", default_register="casual"),
                            BibleCharacter(name="顾寒", gender="male", default_register="warm"),
                        ],
                        glossary=[GlossaryEntry(source="林总", target="អ្នកនាង លីន")],
                        line_speakers=[
                            SegmentSpeakerAssignment(id=int(segs_ep1[0]["id"]), speaker="林雪", addressee="顾寒"),
                            SegmentSpeakerAssignment(id=int(segs_ep1[1]["id"]), speaker="顾寒", addressee="林雪"),
                        ],
                    )
                    save_story_bible(bible_obj, bible_p1)

                    series_id = win.db.save_series_profile(series_name="Test Sync Series Ep1-50")
                    win.active_series_profile_id = series_id
                    win._sync_story_bible_to_project_and_speakers(pid1, overwrite_segments=True)

                    segs_after_bible = win.db.get_segments(pid1)
                    self.assertEqual(segs_after_bible[0]["voice_override"], "female")
                    self.assertEqual(segs_after_bible[1]["voice_override"], "male")
                    self.assertTrue(
                        any(g["src_term"] == "林总" and g["kh_term"] == "អ្នកនាង លីន" for g in win.db.get_glossary())
                    )
                    sp_saved = SubtitleSettings.load().get("speaker_map", {})
                    self.assertEqual(sp_saved.get("林雪", {}).get("voice"), "km-KH-SreymomNeural")
                    self.assertEqual(sp_saved.get("顾寒", {}).get("voice"), "km-KH-PisethNeural")

                    # Flip speaker voices via _on_speaker_map_saved -> verify SQLite, StoryBible & SeriesProfile all update
                    win._on_speaker_map_saved({
                        "林雪": {"voice": "km-KH-PisethNeural", "rate": "+0%", "pitch": "+0Hz"},
                        "顾寒": {"voice": "km-KH-SreymomNeural", "rate": "+0%", "pitch": "+0Hz"},
                    })
                    segs_flipped = win.db.get_segments(pid1)
                    self.assertEqual(segs_flipped[0]["voice_override"], "male")
                    self.assertEqual(segs_flipped[1]["voice_override"], "female")
                    reloaded_b1 = load_story_bible(bible_p1)
                    genders_b1 = {c.name: c.gender for c in reloaded_b1.characters}
                    self.assertEqual(genders_b1.get("林雪"), "male")
                    self.assertEqual(genders_b1.get("顾寒"), "female")

                    # Switch to Episode 2 under the same SeriesProfile -> inherits shared Story Bible & voices
                    pid2 = win.db.create_project("ep2_sync_test", "", "voice")
                    created_pids.append(pid2)
                    win.project_id = pid2
                    win.db.insert_segments(
                        pid2,
                        [
                            {"start_ms": 0, "end_ms": 1100, "zh_text": "林雪：走吧！", "kh_text": "លីនស៊ូ៖ តោះទៅ!", "status": "Ready"},
                        ],
                    )
                    win._apply_series_profile_to_current_project(series_id, quiet=True)
                    bible_p2 = Path(f"data/workspace/proj_{pid2}/checkpoints/story_bible_v2.json")
                    self.assertTrue(bible_p2.exists(), "Episode 2 must inherit Story Bible from Series Profile!")
                    segs_ep2 = win.db.get_segments(pid2)
                    self.assertEqual(segs_ep2[0]["voice_override"], "male")

                    # 5. Unified multi-view refresh (_sync_all_views + _toggle_bottom_blur)
                    win.db.replace_text_in_segments(pid2, "តោះទៅ", "ទៅឥឡូវ", target="kh")
                    win._sync_all_views()
                    self.assertEqual(win.table.item(0, 3).text(), "លីនស៊ូ៖ ទៅឥឡូវ!")
                    self.assertEqual(win.video_editor.segments[0]["kh_text"], "លីនស៊ូ៖ ទៅឥឡូវ!")
                    self.assertEqual(win.timeline_tracks.canvas.segments[0]["kh_text"], "លីនស៊ូ៖ ទៅឥឡូវ!")

                    before_blur = win.btn_bottom_blur.isChecked()
                    win._toggle_bottom_blur()
                    self.assertEqual(win.btn_bottom_blur.isChecked(), not before_blur)
                    self.assertEqual(tabs.chk_bottom_box.isChecked(), not before_blur)
                finally:
                    self._cleanup_window(win)
            finally:
                settings_patcher.stop()
                for cpid in created_pids:
                    shutil.rmtree(f"data/workspace/proj_{cpid}", ignore_errors=True)
                if series_id:
                    Path(f"data/series_bibles/series_{series_id}_bible.json").unlink(missing_ok=True)

    def test_11_scan_gap_recovery_story_analyst_and_five_experts(self):
        """Verify complete speech scan gap recovery, Story Analyst pre-translation, 5-Expert council & Built-In-only UI."""
        import numpy as np
        import wave
        from core.transcriber import SpeechTranscriber
        from core.long_video_engine import LongVideoStreamEngine
        from core.translator import ZHtoKHTranslator
        from core.free_ai_providers import FREE_AI_PROVIDERS
        from core.translators.five_experts import (
            StoryAnalystEngine,
            FiveExpertCouncil,
            FIVE_ZH_KH_EXPERTS,
            BUILT_IN_STORY_ANALYST,
        )
        from core.vad_timing import RealSpeechTimingAligner
        from core.database import Database
        from ui.main_window import SettingsDialog
        from ui.voice_clone_dialog import VoiceCloneDialog
        from ui.widgets.inspector_tabs import InspectorTabs

        self.assertGreaterEqual(len(FIVE_ZH_KH_EXPERTS), 5)
        self.assertEqual(BUILT_IN_STORY_ANALYST["id"], "story_analyst")
        self.assertEqual(FREE_AI_PROVIDERS[0]["id"], "built-in-smart")

        # 1. Complete Speech Scan Gap Recovery (00:00 -> End) & overlap merge guard
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            wav_p = td_p / "sample_speech.wav"
            sr = 16000
            audio_f32 = (np.sin(2 * np.pi * 440 * np.linspace(0, 7.0, sr * 7)) * 0.25).astype(np.float32)
            pcm = (audio_f32 * 16000).astype(np.int16)
            with wave.open(str(wav_p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm.tobytes())

            tr = SpeechTranscriber()
            initial = [{"start_ms": 500, "end_ms": 2100, "zh_text": "第一句台词", "voice_override": "female"}]

            class FakeSeg:
                def __init__(self, text, start, end):
                    self.text = text
                    self.start = start
                    self.end = end
                    self.avg_logprob = -0.3
                    self.no_speech_prob = 0.05

            class FakeModel:
                def transcribe(self, path, **kwargs):
                    return [FakeSeg("第二句台词，别走！", 0.2, 1.8)], None

            with patch.object(
                RealSpeechTimingAligner,
                "detect_speech_regions",
                return_value=[{"start_ms": 500, "end_ms": 2100}, {"start_ms": 4500, "end_ms": 6400}],
            ):
                merged = tr._recover_missed_speech_gaps(
                    audio_f32,
                    str(wav_p),
                    initial,
                    FakeModel(),
                )
            self.assertEqual(len(merged), 2)
            self.assertGreaterEqual(merged[1]["start_ms"], 4300)
            self.assertIn("第二句台词", merged[1]["zh_text"])

            # Verify LongVideoStreamEngine doesn't drop distinct adjacent dialogue
            acc = [{"start_ms": 1000, "end_ms": 2400, "zh_text": "你好吗", "voice": "female"}]
            LongVideoStreamEngine._merge_or_append_segment(
                acc, {"start_ms": 2300, "end_ms": 3600, "zh_text": "我很好谢谢", "voice": "male"}
            )
            self.assertEqual(len(acc), 2)

            # 2. Story Analyst & Glossary Lock BEFORE Translation
            segs_story = [
                {"id": 1, "start_ms": 0, "end_ms": 2000, "zh_text": "林总：顾氏集团的合同在哪？", "voice_override": "female"},
                {"id": 2, "start_ms": 2100, "end_ms": 4200, "zh_text": "顾寒：别说了，我会负责。", "voice_override": "male"},
                {"id": 3, "start_ms": 95000, "end_ms": 97500, "zh_text": "林总：今晚见面谈。", "voice_override": "female"},
            ]
            db_gl = [
                {"src_term": "林总", "kh_term": "អ្នកនាង លីន"},
                {"src_term": "顾氏集团", "kh_term": "ក្រុមហ៊ុន ហ្គូ"},
            ]
            bible_p = td_p / "story_bible_v2.json"
            ana_p = td_p / "story_analysis_v2.json"
            analysis = StoryAnalystEngine.analyze_full_story(
                segs_story,
                db_glossary=db_gl,
                bible_path=bible_p,
                analysis_path=ana_p,
                api_url="google-free",
            )
            self.assertTrue(bible_p.exists())
            self.assertTrue(ana_p.exists())
            self.assertGreaterEqual(len(analysis.get("scene_arcs") or []), 2)
            self.assertEqual(analysis.get("glossary", {}).get("林总"), "អ្នកនាង លីន")
            brief = StoryAnalystEngine.build_scene_context_brief(analysis, seg_ids=[1])
            self.assertIn("អ្នកនាង លីន", brief)

            # 3. 5-Expert Token-Shielded Glossary Translation (offline deterministic mirror mock)
            shielded, tok_map = FiveExpertCouncil.expert2_protect_glossary_tokens(
                "林总离开顾氏集团了", analysis["glossary"]
            )
            self.assertTrue(bool(tok_map))
            restored = FiveExpertCouncil.expert2_restore_and_enforce_glossary(
                shielded + " បានចាកចេញ", tok_map, analysis["glossary"]
            )
            self.assertIn("អ្នកនាង លីន", restored)
            self.assertIn("ក្រុមហ៊ុន ហ្គូ", restored)

            tr_free = ZHtoKHTranslator(
                api_key="",
                base_url="google-free",
                model="google-free",
                glossary=db_gl,
                dub_style="literal",
                story_analysis=analysis,
            )
            seg_gloss = {
                "id": 1,
                "start_ms": 0,
                "end_ms": 3000,
                "zh_text": "请问林总，顾氏集团的合同在哪？",
                "voice_override": "female",
            }
            with patch.object(
                ZHtoKHTranslator,
                "_query_free_mirrors",
                side_effect=lambda q, retries=3: f"{q} តើនៅឯណា",
            ):
                kh_out = tr_free.translate_batch([seg_gloss])
            self.assertIn(1, kh_out)
            self.assertIn("អ្នកនាង លីន", kh_out[1])
            self.assertIn("ក្រុមហ៊ុន ហ្គូ", kh_out[1])

            # 4. Built-In Only Studio UI Check (no external paid key forms or ElevenLabs key)
            db = Database(str(td_p / "ui_test.db"))
            try:
                dlg = SettingsDialog(db, lang="en")
                self.assertFalse(dlg.api_key.isVisible())
                self.assertFalse(dlg.btn_pool.isVisible())
                preset_items = [dlg.preset_combo.itemText(i).lower() for i in range(dlg.preset_combo.count())]
                self.assertFalse(any("openai api" in p or "groq" in p or "openrouter" in p for p in preset_items))
                asr_items = [dlg.asr_combo.itemText(i).lower() for i in range(dlg.asr_combo.count())]
                self.assertFalse(any("cloud whisper" in a for a in asr_items))
                dlg.close()

                tabs = InspectorTabs()
                prov_items = [tabs.combo_provider.itemText(i).lower() for i in range(tabs.combo_provider.count())]
                self.assertTrue(all("built-in" in p or "local" in p for p in prov_items))
                tabs.close()

                vc = VoiceCloneDialog(db, lang="en")
                self.assertFalse(vc.txt_api_id.isVisible())
                vc.close()
            finally:
                db.close()

    def test_12_moved_source_video_auto_relink_before_export(self):
        """A source video moved into a sub-folder (with long Chinese/# name) is relinked before FFmpeg export."""
        import subprocess
        from core.source_locator import locate_moved_video
        from core.media_engine import MediaEngine
        from ui.export_dialog import ExportVideoDialog

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            name = "《全集-下》我的家底不填坑  #马来西亚热点 #大马红人 #KL美食 #CutiCutiMalaysia#吉隆坡探店.mp4"
            old_path = td_p / "3-TikTok" / name
            new_dir = td_p / "3-TikTok" / "2"
            new_dir.mkdir(parents=True)
            moved = new_dir / name
            subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=160x120:d=0.6",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=0.6",
                    "-c:v", "libx264", "-c:a", "aac", "-shortest", str(moved),
                ],
                capture_output=True,
                check=True,
            )

            self.assertFalse(old_path.exists())
            self.assertEqual(Path(locate_moved_video(str(old_path))), moved)
            self.assertEqual(locate_moved_video(str(td_p / "3-TikTok" / "missing_clip.mp4")), "")

            # Real FFmpeg render using the STALE old_path + text loop watermark succeeds automatically via auto-relink
            out_mp4 = td_p / "out_relinked.mp4"
            MediaEngine.render_final_video(
                video_path=str(old_path),
                segments=[],
                output_mp4=str(out_mp4),
                bgm_volume=1.0,
                edits={
                    "text_wm_enabled": 1,
                    "text_wm_text": "@ChannelKH",
                    "anti_copyright_enabled": 0,
                    "burn_subs": 0,
                },
                encoder_choice="cpu",
                quality_preset="ultrafast",
                engine_mode="legacy",
            )
            self.assertTrue(out_mp4.exists() and out_mp4.stat().st_size > 1000)

            win = self._new_main_window(td_p)
            try:
                pid = win.db.create_project("moved_src", str(old_path), "voice")
                win.project_id = pid
                win.video_path = str(old_path)
                with patch("ui.main_window.QMessageBox.warning") as mock_warn, \
                        patch("ui.main_window.QFileDialog.getOpenFileName") as mock_pick:
                    self.assertTrue(win._ensure_source_video_available())
                    mock_warn.assert_not_called()
                    mock_pick.assert_not_called()
                self.assertEqual(Path(win.video_path), moved)
                saved = [p for p in win.db.list_projects(50) if int(p["id"]) == int(pid)]
                self.assertEqual(Path(saved[0]["video_path"]), moved)

                # ExportVideoDialog also relinks moved files & caps ultra-long filenames safely under Windows MAX_PATH
                dlg = ExportVideoDialog(
                    parent=win, project_id=pid, video_path=str(old_path), db=win.db, lang="en"
                )
                try:
                    self.assertTrue(dlg._ensure_source_video_for_export())
                    self.assertEqual(Path(dlg.video_path), moved)
                    dlg.video_path = str(td_p / ("全集" * 120 + ".mp4"))
                    suggested = dlg._generate_default_output_path("1080p")
                    self.assertLess(len(Path(suggested).name), 110)
                finally:
                    dlg.close()
                    dlg.deleteLater()

                # Truly missing file -> asks user once; cancelling blocks export cleanly
                moved.unlink()
                win.video_path = str(old_path)
                with patch("ui.main_window.QMessageBox.warning") as mock_warn, \
                        patch("ui.main_window.QFileDialog.getOpenFileName", return_value=("", "")):
                    self.assertFalse(win._ensure_source_video_available())
                    mock_warn.assert_called_once()
            finally:
                self._cleanup_window(win)

    def test_13_fifteen_builtin_ai_relay_cpu_rest_and_turbo_cache(self):
        """Verify 5 Audio Listeners + 5 Movie Descriptors + 5 Translators, sequential AI Relay CPU rest/unload, and 10x caches."""
        import wave
        import numpy as np
        from core.ai_relay_orchestrator import (
            ALL_BUILTIN_AI_SPECIALISTS,
            AudioScanListeningCouncil,
            BuiltInAIRelay,
            FIVE_AUDIO_SCAN_LISTENERS,
            FIVE_MOVIE_STORY_DESCRIPTORS,
            MovieStoryDescriptorCouncil,
        )
        from core.dubbing_fitter import DubbingFitter, STTVerifier
        from core.long_video_engine import LongVideoStreamEngine
        from core.system_monitor import get_hardware_profile
        from core.transcriber import SpeechTranscriber
        from core.translator import ZHtoKHTranslator
        from core.cache_manager import SmartTTSCache

        # 1. Verify all 25 Built-In AI Specialists + new workspace skills exist
        self.assertEqual(len(FIVE_AUDIO_SCAN_LISTENERS), 5)
        self.assertEqual(len(FIVE_MOVIE_STORY_DESCRIPTORS), 5)
        self.assertEqual(len(ALL_BUILTIN_AI_SPECIALISTS), 25)
        self.assertTrue((ROOT / ".agents" / "skills" / "audio-scan-listeners" / "SKILL.md").exists())
        self.assertTrue((ROOT / ".agents" / "skills" / "movie-story-descriptors" / "SKILL.md").exists())
        self.assertTrue((ROOT / ".agents" / "skills" / "khmer-voice-dub-team" / "SKILL.md").exists())
        self.assertTrue((ROOT / ".agents" / "skills" / "qa-sync-inspectors" / "SKILL.md").exists())

        hw = get_hardware_profile()
        for key in ("whisper_threads", "translate_concurrency", "tts_concurrency", "mix_concurrency"):
            self.assertIn(key, hw)
            self.assertGreaterEqual(int(hw[key]), 1)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            relay = BuiltInAIRelay(cooldown_ms=30, max_wait_ms=120)
            emitted_msgs = []

            # 2. Team 1 (5 Audio Listeners) -> runs scan, unloads Whisper cache, rests CPU, hands off to Team 2
            SpeechTranscriber._model_cache["base"] = object()
            fake_scanned = [
                {"id": 1, "start_ms": 0, "end_ms": 1800, "zh_text": "林总：快把合同给我，别废话！", "voice_override": "female"},
                {"id": 2, "start_ms": 2000, "end_ms": 3800, "zh_text": "顾寒：我爱你，怎么可能害你？", "voice_override": "male"},
                {"id": 3, "start_ms": 65000, "end_ms": 67500, "zh_text": "林总：滚！我再也不信你了。", "voice_override": "female"},
            ]
            with patch.object(LongVideoStreamEngine, "stream_voice_long_video", return_value=fake_scanned):
                items, scan_ho = AudioScanListeningCouncil.run_complete_scan(
                    video_path=str(td_p / "dummy.mp4"),
                    work_dir=str(td_p / "work"),
                    extract_mode="voice",
                    whisper_model="base",
                    progress_cb=lambda p, m: emitted_msgs.append(m),
                    relay=relay,
                )
            self.assertEqual(len(items), 3)
            self.assertEqual(len(SpeechTranscriber._model_cache), 0, "Whisper model MUST unload during Scan AI rest!")
            self.assertEqual(relay.stage_states["scan_team"], "resting")
            self.assertEqual(scan_ho.from_stage, "scan_team")
            self.assertEqual(scan_ho.to_stage, "story_team")
            self.assertTrue(any("សម្រាកបន្ធូរ CPU" in m for m in emitted_msgs))

            # 3. Team 2 (5 Movie Story Descriptors) -> describes movie, emotions, glossary -> rests -> hands off to Team 3
            db_gl = [{"src_term": "林总", "kh_term": "អ្នកនាង លីន"}]
            analysis, story_ho = MovieStoryDescriptorCouncil.describe_movie_from_scan(
                items,
                db_glossary=db_gl,
                bible_path=td_p / "story_bible_v2.json",
                analysis_path=td_p / "story_analysis_v2.json",
                api_url="google-free",
                model="google-free",
                progress_cb=lambda p, m: emitted_msgs.append(m),
                relay=relay,
            )
            self.assertEqual(relay.stage_states["story_team"], "resting")
            self.assertEqual(story_ho.from_stage, "story_team")
            self.assertEqual(story_ho.to_stage, "translate_team")
            self.assertTrue(bool(analysis.get("movie_description_kh")))
            self.assertEqual(len(analysis.get("descriptor_team") or []), 5)
            self.assertTrue(all(sc.get("emotion") for sc in (analysis.get("scene_arcs") or [])))
            self.assertEqual(analysis.get("glossary", {}).get("林总"), "អ្នកនាង លីន")

            # 4. Team 3 Turbo 10x Parallel Translation + SHA-256 Cache (0 mirror calls on 2nd pass)
            old_cache_path = ZHtoKHTranslator._TRANSLATE_CACHE_PATH
            try:
                ZHtoKHTranslator._TRANSLATE_CACHE_PATH = td_p / "tr_cache.json"
                ZHtoKHTranslator.clear_translation_cache()
                call_counter = [0]

                def _mock_mirror(q, retries=3):
                    call_counter[0] += 1
                    lines = [ln for ln in str(q).split("\n") if ln.strip()]
                    return "\n".join(f"{ln} សួស្តី" for ln in lines)

                segs_30 = [
                    {"id": i + 1, "start_ms": i * 1500, "end_ms": i * 1500 + 1200, "zh_text": f"测试第{i + 1}句"}
                    for i in range(30)
                ]
                tr = ZHtoKHTranslator(api_key="", base_url="google-free", model="google-free", glossary=db_gl, story_analysis=analysis)
                with patch.object(ZHtoKHTranslator, "_query_free_mirrors", side_effect=_mock_mirror):
                    out1 = tr.translate_batch(segs_30)
                    first_calls = call_counter[0]
                    out2 = tr.translate_batch(segs_30)
                    second_calls = call_counter[0] - first_calls
                self.assertEqual(len(out1), 30)
                self.assertEqual(len(out2), 30)
                self.assertGreater(first_calls, 0)
                self.assertEqual(second_calls, 0, "Second pass must hit SHA-256 translation cache with 0 network calls!")
            finally:
                ZHtoKHTranslator._TRANSLATE_CACHE_PATH = old_cache_path
                ZHtoKHTranslator._TRANSLATE_CACHE_LOADED = False
                ZHtoKHTranslator._TRANSLATE_CACHE.clear()

            # 5. Team 4 SmartTTSCache inside DubbingFitter (0 synth calls on repeated Khmer line)
            synth_calls = [0]

            class DummyTTS:
                def _is_generate_clip_overridden(self):
                    return False

                def generate_complete_uncut_clip(self, chunks, profile_key, out_wav, **kwargs):
                    synth_calls[0] += 1
                    sr = 16000
                    pcm = (np.sin(2 * np.pi * 300 * np.linspace(0, 0.8, int(sr * 0.8))) * 8000).astype(np.int16)
                    Path(out_wav).parent.mkdir(parents=True, exist_ok=True)
                    with wave.open(str(out_wav), "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(sr)
                        wf.writeframes(pcm.tobytes())
                    return {"ok": True, "chunks_ok": len(chunks)}

            fitter = DubbingFitter(
                tts_engine=DummyTTS(),
                verifier=STTVerifier(backend="none"),
                pipeline_cfg={"enable_stt_verify": False},
            )
            fitter._tts_cache = SmartTTSCache(str(td_p / "tts_cache"))
            seg_a = {"id": 1, "start_ms": 0, "end_ms": 1000, "kh_text": "សួស្តីបងប្រុស"}
            fitter.synthesize_and_fit_segment(seg_a, "female", str(td_p / "v1.wav"))
            fitter.synthesize_and_fit_segment(seg_a, "female", str(td_p / "v2.wav"))
            self.assertEqual(synth_calls[0], 1, "Repeated Khmer line MUST reuse SmartTTSCache without re-synthesizing!")
            self.assertTrue((td_p / "v2.wav").exists())

    def test_14_five_voice_ai_strict_two_voices_zero_skip_and_numpy_mixer(self):
        """Verify 5 Khmer Voice AI Specialists, strict Male/Female 2-voice lock, zero-skip dedup/rescue, & fast NumPy mixer."""
        import time
        import wave
        import numpy as np
        from core.ai_relay_orchestrator import (
            BuiltInAIRelay,
            FIVE_KHMER_VOICE_SPECIALISTS,
            KhmerVoiceDubbingCouncil,
            STRICT_TWO_VOICES,
            get_video_speed_profile,
        )
        from core.cache_manager import SmartTTSCache
        from core.dubbing_fitter import DubbingFitter, STTVerifier
        from core.media_engine import MediaEngine
        from core.tts_engine import KhmerTTSEngine

        self.assertEqual(len(FIVE_KHMER_VOICE_SPECIALISTS), 5)
        self.assertEqual(set(STRICT_TWO_VOICES.keys()), {"female", "male"})

        # Strict 2-Voice normalization check (ONLY Male & Female allowed)
        self.assertEqual(KhmerVoiceDubbingCouncil.strict_gender_voice("inner_thought"), "female")
        self.assertEqual(KhmerVoiceDubbingCouncil.strict_gender_voice("phone_call"), "male")
        self.assertEqual(KhmerVoiceDubbingCouncil.strict_gender_voice("km-KH-PisethNeural"), "male")
        self.assertEqual(KhmerVoiceDubbingCouncil.strict_gender_voice("km-KH-SreymomNeural"), "female")
        self.assertEqual(KhmerVoiceDubbingCouncil.strict_gender_voice("unknown_alien_voice"), "female")

        # Short vs Long movie adaptive speed profiles
        sp_short = get_video_speed_profile(duration_sec=120.0, line_count=30)
        sp_long = get_video_speed_profile(duration_sec=5400.0, line_count=1200)
        self.assertEqual(sp_short["mode"], "short")
        self.assertEqual(sp_long["mode"], "long")
        self.assertTrue(sp_long["prefetch_chunks"])
        self.assertLess(sp_short["cooldown_ms"], sp_long["cooldown_ms"])

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)

            # 1. Verify KhmerTTSEngine NEVER cross-switches Male -> Female on TTS failure
            attempted_voices = []

            def _fail_edge(self_tts, text, voice, pitch, rate, out_mp3):
                attempted_voices.append(voice)
                raise RuntimeError("Simulated Edge-TTS drop")

            tts_strict = KhmerTTSEngine()
            with patch.object(KhmerTTSEngine, "_synth_edge_tts", _fail_edge), \
                    patch.object(KhmerTTSEngine, "_synth_google_khmer", side_effect=RuntimeError("Offline")):
                res_fail = tts_strict.generate_complete_uncut_clip(
                    ["សួស្តីបងប្រុស"], "male", str(td_p / "male_strict.wav")
                )
            self.assertFalse(res_fail["ok"])
            self.assertTrue(all(v == "km-KH-PisethNeural" for v in attempted_voices))

            # 2. Verify 5 Voice AI Specialists: deduplication + strict 2 voices + Voice AI 4 rescue + CPU rest
            synth_log = []

            def _make_clean_wav(path_out: str, dur_s: float = 0.85):
                sr = 44100
                n = int(sr * dur_s)
                t = np.linspace(0, dur_s, n, dtype=np.float32)
                env = np.ones(n, dtype=np.float32)
                fade = min(n // 4, int(sr * 0.08))
                env[-fade:] = np.linspace(1.0, 0.0, fade, dtype=np.float32)
                pcm = (np.sin(2 * np.pi * 320 * t) * 0.35 * env * 32767).astype(np.int16)
                stereo = np.column_stack((pcm, pcm))
                Path(path_out).parent.mkdir(parents=True, exist_ok=True)
                with wave.open(path_out, "wb") as wf:
                    wf.setnchannels(2)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(stereo.tobytes())

            class MockVoiceTTS:
                def _is_generate_clip_overridden(self):
                    return False

                def generate_complete_uncut_clip(self, chunks, profile_key, out_wav, **kwargs):
                    synth_log.append((profile_key, list(chunks)))
                    _make_clean_wav(out_wav, dur_s=max(0.75, sum(len(c) for c in chunks) * 0.06))
                    return {"ok": True, "chunks_ok": len(chunks), "chunks_total": len(chunks), "voice_gender": profile_key}

            fitter = DubbingFitter(
                tts_engine=MockVoiceTTS(),
                verifier=STTVerifier(backend="none"),
                pipeline_cfg={"enable_stt_verify": True},
            )
            fitter._tts_cache = SmartTTSCache(str(td_p / "tts_cache_5ai"))
            relay = BuiltInAIRelay(cooldown_ms=20, max_wait_ms=80)

            tasks = [
                {"seg": {"id": 1, "start_ms": 0, "end_ms": 1400, "kh_text": "ចាស ខ្ញុំដឹងហើយ"}, "voice_key": "inner_thought", "out_wav": str(td_p / "s1.wav"), "speed_mult": 1.0},
                {"seg": {"id": 2, "start_ms": 1500, "end_ms": 2900, "kh_text": "ចាស ខ្ញុំដឹងហើយ"}, "voice_key": "female", "out_wav": str(td_p / "s2.wav"), "speed_mult": 1.0},
                {"seg": {"id": 3, "start_ms": 3000, "end_ms": 4400, "kh_text": "ចាស ខ្ញុំដឹងហើយ"}, "voice_key": "km-KH-SreymomNeural", "out_wav": str(td_p / "s3.wav"), "speed_mult": 1.0},
                {"seg": {"id": 4, "start_ms": 4500, "end_ms": 6200, "kh_text": "បាទ មិនអីទេបង"}, "voice_key": "phone_call", "out_wav": str(td_p / "s4.wav"), "speed_mult": 1.0},
            ]
            res_list, stats, ho = KhmerVoiceDubbingCouncil.dub_tasks_with_5_ai(
                tasks, fitter=fitter, duration_sec=90.0, relay=relay
            )
            self.assertEqual(len(res_list), 4)
            self.assertEqual(stats["dedup_saved"], 2)
            self.assertEqual(stats["voices_used"], ["female", "male"])
            self.assertEqual(len(synth_log), 2, "3 identical female lines + 1 male line must invoke TTS only 2 times!")
            self.assertEqual(relay.stage_states["voice_team"], "resting")
            self.assertEqual(ho.from_stage, "voice_team")
            self.assertEqual(ho.to_stage, "render_team")
            for i in range(1, 5):
                self.assertTrue((td_p / f"s{i}.wav").exists())

            # 3. Verify Ultra-Fast Streaming NumPy PCM Audio Mixer on 200 clips (long-movie speed check)
            sample_clip = str(td_p / "clip_unit.wav")
            _make_clean_wav(sample_clip, dur_s=0.6)
            segs_200 = [
                {"id": i + 1, "start_ms": i * 800, "end_ms": i * 800 + 600, "tts_audio_path": sample_clip}
                for i in range(200)
            ]
            mixed_out = str(td_p / "mixed_200_numpy.wav")
            t0 = time.monotonic()
            ok_mix = MediaEngine._mix_voice_segments_numpy(segs_200, mixed_out, voice_gain=1.5)
            elapsed_mix = time.monotonic() - t0
            self.assertTrue(ok_mix)
            self.assertTrue(Path(mixed_out).exists() and Path(mixed_out).stat().st_size > 100000)
            self.assertLess(elapsed_mix, 4.0, f"Streaming NumPy mixer took too long: {elapsed_mix:.2f}s")

    def test_15_unified_ai_relay_hub_shared_blackboard_collaboration(self):
        """Verify ALL 5 Built-In AI Teams (20 Specialists) collaborate seamlessly via persistent RelaySharedContext Blackboard."""
        import wave
        import numpy as np
        from core.ai_relay_orchestrator import (
            RelaySharedContext,
            TranslationExpertsCouncil,
            UnifiedAIRelayHub,
        )
        from core.cache_manager import SmartTTSCache
        from core.dubbing_fitter import DubbingFitter, STTVerifier
        from core.translators.multi_pass_translator import MultiPassKhmerTranslator
        from core.long_video_engine import LongVideoStreamEngine
        from core.media_engine import MediaEngine
        from core.transcriber import SpeechTranscriber
        from core.translator import ZHtoKHTranslator

        # 0. External paid URLs auto-sanitize back to Built-In Free AI
        u_clean, m_clean = TranslationExpertsCouncil.sanitize_builtin_ai_route(
            "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.1-flash-lite"
        )
        self.assertEqual((u_clean, m_clean), ("built-in-smart", "built-in-smart"))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            work_dir = td_p / "proj_collab"
            work_dir.mkdir(parents=True, exist_ok=True)
            dummy_video = td_p / "drama_ep1.mp4"
            dummy_video.write_bytes(b"00")

            # --- Phase A: Team 1 (Scan 5 Listeners) -> Unload Whisper + Rest -> Blackboard ---
            hub1 = UnifiedAIRelayHub.for_project(
                work_dir, video_path=str(dummy_video), duration_sec=120.0, cooldown_ms=15
            )
            SpeechTranscriber._model_cache["base"] = object()
            scanned_lines = [
                {"id": 1, "start_ms": 0, "end_ms": 2000, "zh_text": "林总：快把合同给我，我绝不原谅你！", "voice_override": ""},
                {"id": 2, "start_ms": 2200, "end_ms": 4200, "zh_text": "顾寒：我哭了一整夜，真的对不起。", "voice_override": ""},
                {"id": 3, "start_ms": 62000, "end_ms": 64200, "zh_text": "顾寒：别离开我。", "voice_override": ""},
            ]
            with patch.object(LongVideoStreamEngine, "stream_voice_long_video", return_value=scanned_lines):
                items, scan_ho = hub1.run_scan_stage(
                    video_path=str(dummy_video), extract_mode="voice", whisper_model="base"
                )
            self.assertEqual(len(items), 3)
            self.assertEqual(len(SpeechTranscriber._model_cache), 0)
            self.assertEqual(scan_ho.to_stage, "story_team")
            self.assertTrue((work_dir / "checkpoints" / "ai_relay_context.json").exists())

            # --- Phase B: Team 2 (5 Movie Story Descriptors) -> Persists Story, Characters, Emotions, Glossary ---
            db_gl = [{"src_term": "林总", "kh_term": "អ្នកនាង លីន"}]
            analysis, story_ho = hub1.run_story_stage(
                items, db_glossary=db_gl, api_url="google-free", model="google-free"
            )
            self.assertEqual(story_ho.to_stage, "translate_team")
            self.assertTrue(bool(analysis.get("movie_description_kh")))
            # Seed deterministic character genders + emotions on Blackboard (simulating full LLM story bible)
            hub1.ctx.absorb_story_analysis(
                {
                    **analysis,
                    "characters": [
                        {"name": "林总", "gender": "female"},
                        {"name": "顾寒", "gender": "male"},
                    ],
                    "scene_arcs": [
                        {"scene_index": 1, "emotion": "angry_conflict", "seg_ids": [1]},
                        {"scene_index": 2, "emotion": "sad_emotional", "seg_ids": [2, 3]},
                    ],
                },
                db_glossary=db_gl,
            )
            hub1.ctx.save()

            # --- Phase C: Simulate clicking a SEPARATE button (fresh UnifiedAIRelayHub reloads Blackboard!) ---
            hub2 = UnifiedAIRelayHub.for_project(work_dir, cooldown_ms=15)
            self.assertEqual(hub2.ctx.character_gender_map.get("林总"), "female")
            self.assertEqual(hub2.ctx.character_gender_map.get("顾寒"), "male")
            self.assertEqual(hub2.ctx.segment_emotions.get("1"), "angry_conflict")
            self.assertEqual(hub2.ctx.segment_emotions.get("2"), "sad_emotional")
            self.assertEqual(hub2.ctx.locked_glossary.get("林总"), "អ្នកនាង លីន")

            # Team 3 (5 ZH->KH Translators) automatically consumes Team 2's Blackboard Story + Glossary
            with patch.object(
                ZHtoKHTranslator,
                "_query_free_mirrors",
                side_effect=lambda q, retries=3: "\n".join(f"{ln} ខ្ញុំសុំទោស" for ln in str(q).split("\n") if ln.strip()),
            ):
                tr_map, tr_stats, tr_ho = hub2.run_translate_stage(
                    items,
                    db_glossary=db_gl,
                    dub_style="literal",
                    api_url="google-free",
                    model="google-free",
                )
            self.assertEqual(tr_ho.to_stage, "voice_team")
            self.assertTrue(tr_stats["used_story_context"])
            self.assertEqual(len(tr_map), 3)

            # --- Phase D: Team 4 (5 Voice AI) collaborates with Team 2 (Genders + Emotion Pacing) & Team 3 (Story Helper) ---
            seen_voice_calls = []

            class CollabTTS:
                def _is_generate_clip_overridden(self):
                    return False

                def generate_complete_uncut_clip(self, chunks, profile_key, out_wav, **kwargs):
                    seen_voice_calls.append(profile_key)
                    sr = 16000
                    pcm = (np.sin(2 * np.pi * 300 * np.linspace(0, 0.7, int(sr * 0.7))) * 8000).astype(np.int16)
                    Path(out_wav).parent.mkdir(parents=True, exist_ok=True)
                    with wave.open(str(out_wav), "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(sr)
                        wf.writeframes(pcm.tobytes())
                    return {"ok": True, "chunks_ok": len(chunks), "chunks_total": len(chunks)}

            # Start helper_tr WITHOUT story_analysis -> Team 4 hub MUST auto-inject Team 2's story_analysis into it!
            helper_tr = ZHtoKHTranslator(api_key="", base_url="google-free", model="google-free")
            self.assertEqual(helper_tr.story_analysis, {})
            fitter = DubbingFitter(
                tts_engine=CollabTTS(),
                verifier=STTVerifier(backend="none"),
                translator_helper=MultiPassKhmerTranslator(legacy_translator=helper_tr),
                pipeline_cfg={"enable_stt_verify": False},
            )
            fitter._tts_cache = SmartTTSCache(str(td_p / "collab_tts_cache"))

            voice_tasks = [
                {
                    "seg": {**items[0], "kh_text": "អ្នកនាង លីន ឲ្យកិច្ចសន្យាមកខ្ញុំភ្លាម"},
                    "voice_key": "",  # Unset -> Team 4 asks Team 2 Blackboard -> 林总 = female!
                    "out_wav": str(td_p / "c1.wav"),
                    "speed_mult": 1.0,
                },
                {
                    "seg": {**items[1], "kh_text": "ខ្ញុំយំពេញមួយយប់ហើយ ពិតជាសុំទោស"},
                    "voice_key": "",  # Unset -> Team 4 asks Team 2 Blackboard -> 顾寒 = male!
                    "out_wav": str(td_p / "c2.wav"),
                    "speed_mult": 1.0,
                },
            ]
            v_res, v_stats, v_ho = hub2.run_voice_stage(
                voice_tasks, fitter=fitter, default_voice="female"
            )
            self.assertEqual(v_ho.to_stage, "render_team")
            self.assertEqual(v_stats["voices_used"], ["female", "male"])
            self.assertEqual(v_stats["emotion_paced"], 2)
            # Verify Team 2 -> Team 3 helper injection happened automatically!
            self.assertTrue(bool(helper_tr.story_analysis.get("movie_description_kh")))
            # Verify emotion-driven pacing: seg 1 (angry_conflict) = 1.04x, seg 2 (sad_emotional) = 0.96x
            task_by_id = {int(t["seg"]["id"]): t for t, _r in v_res}
            self.assertEqual(task_by_id[1]["voice_key"], "female")
            self.assertEqual(task_by_id[2]["voice_key"], "male")
            self.assertAlmostEqual(task_by_id[1]["speed_mult"], 1.04, places=2)
            self.assertAlmostEqual(task_by_id[2]["speed_mult"], 0.96, places=2)

            # --- Phase E: Team 5 (Preview + Story-Aware Social Pack) reads Team 2 Description from Blackboard ---
            preview_out = str(td_p / "_tmp_preview.mp4")
            with patch.object(MediaEngine, "build_fast_preview_video", return_value=preview_out):
                built_p, prev_ho = hub2.run_preview_stage(
                    video_path=str(dummy_video),
                    segments=[t["seg"] for t, _ in v_res],
                    out_preview_mp4=preview_out,
                )
            self.assertEqual(built_p, preview_out)
            self.assertEqual(prev_ho.to_stage, "done")

            with patch.object(
                ZHtoKHTranslator,
                "generate_social_pack",
                return_value={"titles": ["រឿងក្តៅគគុក"], "recap": "", "hashtags": ["#khmerdub"]},
            ):
                pack = hub2.run_social_pack([t["seg"] for t, _ in v_res], video_name="drama_ep1")
            self.assertTrue(bool(pack.get("movie_story_description")))
            self.assertTrue(bool(pack.get("recap")))

            # --- Phase F: Reload Blackboard cleanly & verify complete 5-team handoff audit trail ---
            reloaded_ctx = RelaySharedContext(work_dir=work_dir)
            stages_logged = [(h["from_stage"], h["to_stage"]) for h in reloaded_ctx.handoff_log]
            self.assertIn(("scan_team", "story_team"), stages_logged)
            self.assertIn(("story_team", "translate_team"), stages_logged)
            self.assertIn(("translate_team", "voice_team"), stages_logged)
            self.assertIn(("voice_team", "render_team"), stages_logged)
            self.assertIn(("render_team", "done"), stages_logged)

    def test_16_corrupt_mp3_chunk_recovery_never_crashes_ffmpeg_3199971767(self):
        """Regression test for FFmpeg exit 3199971767 (AVERROR_INVALIDDATA) when an Edge/Google TTS chunk returns corrupt/HTML bytes."""
        import subprocess
        from core.tts_engine import KhmerTTSEngine
        from core.dubbing_fitter import DubbingFitter, STTVerifier

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            # 1. Generate a real 24kHz mono MP3 (same format as Edge-TTS Khmer output) & corrupt HTML/truncated MP3s
            valid_mp3 = td_p / "valid_24k_mono.mp3"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=340:sample_rate=24000:duration=0.45",
                    "-ar", "24000", "-ac", "1", "-b:a", "48k", str(valid_mp3),
                ],
                check=True,
            )
            valid_bytes = valid_mp3.read_bytes()
            html_mp3 = td_p / "html_429.mp3"
            html_mp3.write_bytes(b"<html><body>429 Too Many Requests</body></html>" * 12)
            garbage_mp3 = td_p / "garbage.mp3"
            garbage_mp3.write_bytes(b"\x00\x01\x02\x03" * 200)

            self.assertTrue(KhmerTTSEngine._is_valid_mp3_file(str(valid_mp3)))
            self.assertFalse(KhmerTTSEngine._is_valid_mp3_file(str(html_mp3)))
            self.assertFalse(KhmerTTSEngine._is_valid_mp3_file(str(garbage_mp3)))

            # 2. Simulate 5-chunk Khmer sentence where chunk #2 initially writes corrupt HTML bytes, then succeeds on retry!
            tts = KhmerTTSEngine()
            retry_calls = []

            def _mock_many(self_tts, specs, strict_voice, pitch, rate_str):
                flags = []
                for idx, (_txt, out_p) in enumerate(specs):
                    if idx == 2:
                        Path(out_p).write_bytes(b"<html>Rate Limit</html>" * 15)
                        flags.append(True)  # Even if caller thought it wrote >120 bytes, validator MUST reject it!
                    else:
                        Path(out_p).write_bytes(valid_bytes)
                        flags.append(True)
                return flags

            def _mock_retry(self_tts, ch_txt, strict_voice, pitch, rate_str, ch_mp3):
                retry_calls.append(ch_txt)
                Path(ch_mp3).write_bytes(valid_bytes)
                return True

            out_wav = str(td_p / "seg_61725.uncut.wav")
            chunks_5 = ["ឃ្លាទី១", "ឃ្លាទី២", "ឃ្លាទី៣", "ឃ្លាទី៤", "ឃ្លាទី៥"]
            with patch.object(KhmerTTSEngine, "_synth_many_chunks", _mock_many), \
                    patch.object(KhmerTTSEngine, "_synth_chunk_with_retries", _mock_retry):
                res = tts.generate_complete_uncut_clip(chunks_5, "female", out_wav)
            self.assertTrue(res["ok"])
            self.assertEqual(res["chunks_ok"], 5)
            self.assertEqual(retry_calls, ["ឃ្លាទីបី"])
            self.assertTrue(Path(out_wav).exists() and Path(out_wav).stat().st_size > 20000)

            # 3. Even if a truly invalid MP3 slips past pre-check into multi-chunk FFmpeg concat (forcing exit 3199971767),
            #    automatic Per-Chunk Rescue re-synthesizes ONLY the bad chunk & assembles a valid WAV without crashing!
            rescue_calls = []
            sneaky_bad = b"<html>429 Rate Limit</html>" * 25  # Guaranteed FFmpeg AVERROR_INVALIDDATA (3199971767)

            def _mock_many_sneaky(self_tts, specs, strict_voice, pitch, rate_str):
                for idx, (_txt, out_p) in enumerate(specs):
                    Path(out_p).write_bytes(sneaky_bad if idx == 1 else valid_bytes)
                return [True] * len(specs)

            def _mock_rescue(self_tts, ch_txt, strict_voice, pitch, rate_str, ch_mp3):
                rescue_calls.append(ch_txt)
                Path(ch_mp3).write_bytes(valid_bytes)
                return True

            out_wav2 = str(td_p / "seg_61726.uncut.wav")
            with patch.object(KhmerTTSEngine, "_synth_many_chunks", _mock_many_sneaky), \
                    patch.object(KhmerTTSEngine, "_synth_chunk_with_retries", _mock_rescue), \
                    patch.object(KhmerTTSEngine, "_is_valid_mp3_file", return_value=True):
                res2 = tts.generate_complete_uncut_clip(chunks_5, "male", out_wav2)
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["chunks_ok"], 5)
            self.assertEqual(rescue_calls, ["ឃ្លាទីពីរ"], "Per-chunk rescue must re-synthesize ONLY the broken chunk!")
            self.assertTrue(Path(out_wav2).exists() and Path(out_wav2).stat().st_size > 20000)

            # 4. DubbingFitter.synthesize_and_fit_batch isolates any per-line error instead of crashing the whole batch
            class ExplodingTTS(KhmerTTSEngine):
                def generate_complete_uncut_clip(self, chunks, profile_key, out_wav, **kwargs):
                    raise subprocess.CalledProcessError(3199971767, ["ffmpeg"])

            fitter = DubbingFitter(
                tts_engine=ExplodingTTS(),
                verifier=STTVerifier(backend="none"),
                pipeline_cfg={"enable_stt_verify": False},
            )
            batch_out = fitter.synthesize_and_fit_batch(
                [{"seg": {"id": 99, "start_ms": 0, "end_ms": 1200, "kh_text": "សាកល្បង"}, "voice_key": "female", "out_wav": str(td_p / "b99.wav")}]
            )
            self.assertEqual(len(batch_out), 1)
            self.assertEqual(batch_out[0][1]["status"], "NEEDS REVIEW")

    def test_17_table_state_strictly_only_ready_and_voiced(self):
        """Verify subtitle State column & DB segment statuses strictly allow ONLY 'Ready' and 'Voiced' (never NEEDS REVIEW)."""
        import sqlite3
        from PySide6.QtWidgets import QTableWidgetItem
        from core.database import Database
        from ui.main_window import MainWindow

        # 1. _style_state_item strictly renders ONLY '● Voiced' or '● Ready'
        it = QTableWidgetItem()
        for raw_st in ("NEEDS REVIEW", "TIMING REVIEW", "REWRITTEN", "Pending", "Edited", "Updating...", "Ready", ""):
            MainWindow._style_state_item(it, raw_st)
            self.assertEqual(it.text(), "● Ready", f"Status '{raw_st}' must render as '● Ready'!")
        MainWindow._style_state_item(it, "Voiced")
        self.assertEqual(it.text(), "● Voiced")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            db_file = td_p / "states.db"
            db = Database(str(db_file))
            pid = db.create_project("state_test", "", "voice")
            clip_ok = td_p / "seg1.wav"
            clip_ok.write_bytes(b"\x00" * 1024)

            # 2. Insert & update strictly normalize status to Ready / Voiced
            db.insert_segments(
                pid,
                [
                    {"start_ms": 0, "end_ms": 1000, "zh_text": "你好", "kh_text": "សួស្តី", "status": "NEEDS REVIEW"},
                    {"start_ms": 1200, "end_ms": 2200, "zh_text": "谢谢", "kh_text": "អរគុណ", "status": "Voiced", "tts_audio_path": str(clip_ok)},
                ],
            )
            segs = db.get_segments(pid)
            self.assertEqual(segs[0]["status"], "Ready")
            self.assertEqual(segs[1]["status"], "Voiced")

            db.update_segment(segs[0]["id"], status="NEEDS REVIEW")
            self.assertEqual(db.get_segment_by_id(segs[0]["id"])["status"], "Ready")
            db.update_segment(segs[0]["id"], status="TIMING REVIEW", tts_audio_path=str(clip_ok))
            self.assertEqual(db.get_segment_by_id(segs[0]["id"])["status"], "Voiced")

            # 3. Legacy SQLite rows with NEEDS REVIEW auto-clean on DB reopen
            db.conn.execute("UPDATE segments SET status='NEEDS REVIEW', tts_audio_path='' WHERE id=?", (segs[0]["id"],))
            db.conn.execute("UPDATE segments SET status='NEEDS REVIEW', tts_audio_path=? WHERE id=?", (str(clip_ok), segs[1]["id"]))
            db.conn.commit()
            db.close()

            db2 = Database(str(db_file))
            try:
                migrated = db2.get_segments(pid)
                self.assertEqual(migrated[0]["status"], "Ready")
                self.assertEqual(migrated[1]["status"], "Voiced")
            finally:
                db2.close()

            # 4. MainWindow table renders ONLY '● Ready' and '● Voiced' and unvoiced filter works accurately
            win = MainWindow(db=Database(str(db_file)))
            try:
                win.project_id = pid
                win._refresh_table()
                self.assertEqual(win.table.item(0, 6).text(), "● Ready")
                self.assertEqual(win.table.item(1, 6).text(), "● Voiced")
                idx_unv = win.combo_table_filter.findData("unvoiced")
                if idx_unv >= 0:
                    win.combo_table_filter.setCurrentIndex(idx_unv)
                    win._apply_table_filter()
                    self.assertFalse(win.table.isRowHidden(0), "Ready row must remain visible under Unvoiced filter!")
                    self.assertTrue(win.table.isRowHidden(1), "Voiced row must be hidden under Unvoiced filter!")
            finally:
                self._cleanup_window(win)

    def test_18_five_qa_sync_inspectors_zero_skip_and_orig_dub_timing_sync(self):
        """Verify 5 QA & Timing-Sync AI Inspectors catch skipped translations, missing/silent voices, and original-vs-dub timing drift/overlaps."""
        import re
        import wave
        import numpy as np
        from core.ai_relay_orchestrator import (
            ALL_BUILTIN_AI_SPECIALISTS,
            FIVE_QA_SYNC_INSPECTORS,
            RelaySharedContext,
            UnifiedAIRelayHub,
        )
        from core.database import Database
        from core.dubbing_fitter import DubbingFitter, STTVerifier
        from core.translator import ZHtoKHTranslator

        self.assertEqual(len(FIVE_QA_SYNC_INSPECTORS), 5)
        self.assertEqual(len(ALL_BUILTIN_AI_SPECIALISTS), 25)

        def _write_pcm_wav(path: Path, dur_s: float, amp: float = 0.28):
            sr = 44100
            n = int(sr * dur_s)
            t = np.linspace(0, dur_s, n, dtype=np.float32)
            pcm = (np.sin(2 * np.pi * 340 * t) * amp * 32767).astype(np.int16)
            stereo = np.column_stack((pcm, pcm))
            path.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(stereo.tobytes())

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            work_dir = td_p / "proj_qa_sync"
            work_dir.mkdir(parents=True, exist_ok=True)
            db = Database(str(td_p / "qa_sync.db"))
            try:
                pid = db.create_project("qa_sync_ep1", "", "voice")
                db_gl = [{"src_term": "林总", "kh_term": "អ្នកនាង លីន"}]
                db.insert_segments(
                    pid,
                    [
                        {"start_ms": 1000, "end_ms": 2200, "zh_text": "你好林总", "kh_text": "សួស្តី អ្នកនាង លីន"},
                        {"start_ms": 2500, "end_ms": 4000, "zh_text": "顾寒：我一直在等你。", "kh_text": ""},
                        {"start_ms": 4200, "end_ms": 5500, "zh_text": "快点走吧", "kh_text": "快点走吧"},
                        {"start_ms": 5800, "end_ms": 7200, "zh_text": "林总回家了", "kh_text": "林总 ទៅផ្ទះហើយ 你好"},
                    ],
                )
                db.recompute_segment_timing_gaps(pid)
                segs_init = db.get_segments(pid)
                # Verify recompute_segment_timing_gaps populated target_start_ms and gap_after_ms cleanly
                self.assertEqual(segs_init[1]["target_start_ms"], 2500)
                self.assertEqual(segs_init[0]["gap_after_ms"], 300)

                hub = UnifiedAIRelayHub.for_project(work_dir, duration_sec=60.0, cooldown_ms=10)
                hub.ctx.locked_glossary["林总"] = "អ្នកនាង លីន"

                # --- Part A: Inspectors 1 & 2 (Zero-Skip Translation & Khmer Character Integrity) ---
                with patch.object(
                    ZHtoKHTranslator,
                    "_query_free_mirrors",
                    side_effect=lambda q, retries=3: "\n".join("ខ្ញុំរង់ចាំឯងយូរហើយ" for _ in str(q).split("\n") if _.strip()),
                ):
                    rescued_map, tr_qa_stats, tr_qa_ho = hub.run_qa_translation_stage(
                        segs_init,
                        db_glossary=db_gl,
                        api_url="google-free",
                        model="google-free",
                        on_row_fixed=lambda sid, ck: db.update_segment(sid, kh_text=ck, status="Ready"),
                    )
                self.assertEqual(tr_qa_stats["skipped_detected"], 2)
                self.assertEqual(tr_qa_stats["rescued_count"], 2)
                self.assertEqual(tr_qa_stats["chars_cleaned"], 1)
                self.assertEqual(tr_qa_stats["still_missing"], 0)
                self.assertEqual(tr_qa_stats["coverage_pct"], 100.0)
                self.assertEqual(tr_qa_ho.from_stage, "qa_sync_team")

                segs_after_tr = db.get_segments(pid)
                for r in segs_after_tr:
                    self.assertTrue(bool(re.search(r"[\u1780-\u17d3]", r["kh_text"])), f"Row {r['id']} missing Khmer!")
                    self.assertFalse(bool(re.search(r"[\u4e00-\u9fff]", r["kh_text"])), f"Row {r['id']} still has CJK!")
                self.assertIn("អ្នកនាង លីន", segs_after_tr[3]["kh_text"])

                # --- Part B: Inspectors 3, 4 & 5 (Every-Row Voice Completeness + Original vs Dub Timing Sync) ---
                clip_dir = work_dir / "tts"
                c1 = clip_dir / f"seg_{segs_after_tr[0]['id']}.wav"
                c2 = clip_dir / f"seg_{segs_after_tr[1]['id']}.wav"
                c3 = clip_dir / f"seg_{segs_after_tr[2]['id']}.wav"
                c4 = clip_dir / f"seg_{segs_after_tr[3]['id']}.wav"

                # Row 1: OVERLONG audible clip (1.9s in 1.2s slot before Row 2 at 2500ms -> must pitch-safe tempo fit!)
                _write_pcm_wav(c1, dur_s=1.95, amp=0.28)
                db.update_segment(segs_after_tr[0]["id"], tts_audio_path=str(c1), status="Voiced", final_start_ms=1000, final_end_ms=2950)

                # Row 2: DEAD-SILENT clip + DRIFTED final_start_ms=0 (classic 00:00 bug!) -> must rescue voice + snap to 2500ms!
                _write_pcm_wav(c2, dur_s=0.90, amp=0.0)
                db.update_segment(segs_after_tr[1]["id"], tts_audio_path=str(c2), status="Voiced", final_start_ms=0, final_end_ms=900)

                # Row 3: MISSING clip file on disk -> must rescue voice + align to 4200ms!
                db.update_segment(segs_after_tr[2]["id"], tts_audio_path="", status="Ready", final_start_ms=0, final_end_ms=0)

                # Row 4: Clean already in-sync audible clip
                _write_pcm_wav(c4, dur_s=1.10, amp=0.28)
                db.update_segment(segs_after_tr[3]["id"], tts_audio_path=str(c4), status="Voiced", final_start_ms=5800, final_end_ms=6900)

                rescued_voices = []

                class MockRescueTTS:
                    def _is_generate_clip_overridden(self):
                        return False

                    def generate_complete_uncut_clip(self, chunks, profile_key, out_wav, **kwargs):
                        rescued_voices.append(profile_key)
                        _write_pcm_wav(Path(out_wav), dur_s=0.95, amp=0.28)
                        return {"ok": True, "chunks_ok": len(chunks), "chunks_total": len(chunks)}

                fitter = DubbingFitter(
                    tts_engine=MockRescueTTS(),
                    verifier=STTVerifier(backend="none"),
                    pipeline_cfg={"enable_stt_verify": False},
                )
                v_stats, v_ho = hub.run_qa_voice_sync_stage(
                    db.get_segments(pid),
                    clip_dir=clip_dir,
                    fitter=fitter,
                    default_voice="female",
                    db=db,
                    on_row_updated=lambda sid, upd: db.update_segment(sid, **upd),
                )
                self.assertEqual(v_ho.from_stage, "qa_sync_team")
                self.assertEqual(v_ho.to_stage, "render_team")
                self.assertEqual(v_stats["missing_voice_detected"], 2)
                self.assertEqual(v_stats["missing_voice_rescued"], 2)
                self.assertGreaterEqual(v_stats["tempo_resynced"], 1)
                self.assertEqual(v_stats["in_sync_pct"], 100.0)
                self.assertLessEqual(v_stats["avg_start_drift_ms"], 80)

                synced = db.get_segments(pid)
                # Row 1 stayed at 1000ms and was tempo-fitted so it finishes cleanly BEFORE Row 2 starts!
                self.assertEqual(synced[0]["final_start_ms"], 1000)
                self.assertLessEqual(synced[0]["final_end_ms"], synced[1]["final_start_ms"])
                # Row 2 snapped back from 00:00 to 2500ms and has audible rescued audio!
                self.assertEqual(synced[1]["final_start_ms"], 2500)
                self.assertEqual(synced[1]["status"], "Voiced")
                # Row 3 rescued from missing WAV and aligned to 4200ms!
                self.assertEqual(synced[2]["final_start_ms"], 4200)
                self.assertTrue(Path(synced[2]["tts_audio_path"]).exists())
                # Row 4 remained locked at 5800ms with zero overlap!
                self.assertEqual(synced[3]["final_start_ms"], 5800)
                self.assertLessEqual(synced[2]["final_end_ms"], synced[3]["final_start_ms"])

                # Verify Blackboard persisted both QA reports cleanly across restarts
                reloaded = RelaySharedContext(work_dir=work_dir)
                self.assertEqual(reloaded.qa_sync_report["translation"]["coverage_pct"], 100.0)
                self.assertEqual(reloaded.qa_sync_report["voice_timing"]["in_sync_pct"], 100.0)

                # Verify Windows [WinError 5] Access is denied resilience during safe_replace_file
                src_lock = td_p / "seg_64350_sfit.wav"
                dst_lock = td_p / "seg_64350.wav"
                _write_pcm_wav(src_lock, dur_s=0.4, amp=0.2)
                _write_pcm_wav(dst_lock, dur_s=0.6, amp=0.2)
                with patch.object(Path, "replace", side_effect=PermissionError(5, "Access is denied")), \
                        patch("shutil.copyfile", side_effect=PermissionError(5, "Access is denied")):
                    fallback_path = DubbingFitter.safe_replace_file(src_lock, dst_lock, retries=2)
                self.assertEqual(Path(fallback_path), src_lock)
                self.assertTrue(Path(fallback_path).exists())
            finally:
                db.close()

    def test_19_dubbed_preview_mutes_original_audio_and_never_bleeds_both(self):
        """Verify dubbed preview contains ONLY Khmer dubbed audio (zero original audio bleed), even with stale orig_volume or Keep BGM toggles."""
        import subprocess
        import wave
        import numpy as np
        from core.media_engine import MediaEngine

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)
            # 1. Create source video with LOUD 1200Hz original audio + dubbed Khmer clip with 320Hz audio
            src_vid = td_p / "src_1200hz.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=160x120:d=2.0",
                    "-f", "lavfi", "-i", "sine=frequency=1200:sample_rate=44100:duration=2.0",
                    "-c:v", "libx264", "-c:a", "aac", "-shortest", str(src_vid),
                ],
                check=True,
            )
            dub_wav = td_p / "dub_320hz.wav"
            sr = 44100
            t = np.linspace(0, 1.4, int(sr * 1.4), dtype=np.float32)
            pcm = (np.sin(2 * np.pi * 320 * t) * 0.4 * 32767).astype(np.int16)
            with wave.open(str(dub_wav), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(np.column_stack((pcm, pcm)).tobytes())

            # 2. Build preview with bgm_volume=0.0 even when stale edits["orig_volume"]=0.45 exists -> original 1200Hz MUST be 0!
            prev_mp4 = td_p / "_tmp_preview.mp4"
            MediaEngine.build_fast_preview_video(
                video_path=str(src_vid),
                segments=[{"id": 1, "start_ms": 200, "end_ms": 1600, "final_start_ms": 200, "final_end_ms": 1600, "tts_audio_path": str(dub_wav)}],
                out_preview_mp4=str(prev_mp4),
                bgm_volume=0.0,
                voice_gain=2.0,
                edits={"keep_bgm_only": 0, "mute_original_audio": 0, "orig_volume": 0.45},
            )
            self.assertTrue(prev_mp4.exists() and prev_mp4.stat().st_size > 2000)

            # Decode preview audio to PCM and verify via FFT: 320Hz dubbed voice present, 1200Hz original audio ABSENT!
            check_wav = td_p / "prev_decoded.wav"
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(prev_mp4), "-vn", "-ar", "44100", "-ac", "1", str(check_wav)],
                check=True,
            )
            with wave.open(str(check_wav), "rb") as wf:
                samples = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            # Analyze window [0.4s .. 1.4s] where both 1200Hz source and 320Hz dub overlap
            seg_arr = samples[int(0.4 * sr) : int(1.4 * sr)]
            freqs = np.fft.rfftfreq(len(seg_arr), 1.0 / sr)
            spec = np.abs(np.fft.rfft(seg_arr))
            energy_dub_320 = float(np.max(spec[(freqs >= 290) & (freqs <= 350)]))
            energy_orig_1200 = float(np.max(spec[(freqs >= 1170) & (freqs <= 1230)]))
            self.assertGreater(energy_dub_320, 500.0, "Dubbed 320Hz voice must be clearly audible in preview!")
            self.assertLess(
                energy_orig_1200,
                energy_dub_320 * 0.02,
                f"Original 1200Hz audio bled into dubbed preview! orig={energy_orig_1200:.1f} vs dub={energy_dub_320:.1f}",
            )

            # 3. Verify MainWindow Keep BGM Only toggle ON -> OFF resets bgm_slider=0 & mute_original_audio=1,
            #    and touching an unrelated Inspector setting does NOT accidentally enable Keep BGM Only!
            win = self._new_main_window(td_p)
            try:
                pid = win.db.create_project("prev_mute_test", str(src_vid), "voice")
                win.project_id = pid
                win.video_path = str(src_vid)
                win._sync_db_to_inspector_and_controls()
                self.assertFalse(win.btn_keep_bgm_only.isChecked())

                # Toggle unrelated Inspector setting -> Keep BGM Only must stay OFF!
                tabs = win.integrated_inspector.inspector_tabs
                tabs.chk_zoom.setChecked(not tabs.chk_zoom.isChecked())
                self.app.processEvents()
                self.assertFalse(win.btn_keep_bgm_only.isChecked())

                # Toggle Keep BGM Only ON -> bumps slider to 35%; toggle OFF -> resets slider to 0% & mutes original!
                with patch.object(win, "_rebuild_smooth_preview"):
                    win._on_toggle_keep_bgm_only(True)
                    self.assertEqual(win.bgm_slider.value(), 35)
                    win._on_toggle_keep_bgm_only(False)
                    self.assertEqual(win.bgm_slider.value(), 0)
                    ed_after = win.db.get_project_edits(pid)
                    self.assertEqual(int(ed_after.get("keep_bgm_only", 0)), 0)
                    self.assertEqual(int(ed_after.get("mute_original_audio", 0)), 1)
            finally:
                self._cleanup_window(win)

    def test_20_dub_all_rows_zero_silent_skips_and_best_audio_retention(self):
        """Verify 100% every-row audible dubbing: safe worker cap, silent-cache rejection, best-audible retention, partial-chunk retention & short/imperfect rescue."""
        import subprocess
        import wave
        import numpy as np
        from core.ai_relay_orchestrator import QASyncInspectorCouncil, get_video_speed_profile
        from core.cache_manager import SmartTTSCache
        from core.dubbing_fitter import DubbingFitter, STTVerifier
        from core.tts_engine import KhmerTTSEngine

        # 1. Safe Edge-TTS concurrency cap (<= 6 workers) prevents Microsoft 429 burst drops on 20-core PCs
        for dur, cnt in ((60.0, 20), (900.0, 200), (7200.0, 1500)):
            sp = get_video_speed_profile(duration_sec=dur, line_count=cnt)
            self.assertLessEqual(sp["tts_workers"], 6)

        def _make_wav(path: Path, dur_s: float = 0.6, amp: float = 0.30):
            sr = 44100
            n = int(sr * dur_s)
            t = np.linspace(0, dur_s, n, dtype=np.float32)
            pcm = (np.sin(2 * np.pi * 340 * t) * amp * 32767).astype(np.int16)
            path.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(np.column_stack((pcm, pcm)).tobytes())

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_p = Path(td)

            # 2. Partial-chunk retention: 4/5 chunks succeed -> MUST keep real audible WAV instead of returning ok=False!
            valid_mp3 = td_p / "v24.mp3"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=340:sample_rate=24000:duration=0.35",
                    "-ar", "24000", "-ac", "1", "-b:a", "48k", str(valid_mp3),
                ],
                check=True,
            )
            vb = valid_mp3.read_bytes()
            tts = KhmerTTSEngine()

            def _mock_4_of_5(self_tts, specs, strict_voice, pitch, rate_str):
                flags = []
                for idx, (_t, out_p) in enumerate(specs):
                    if idx < 4:
                        Path(out_p).write_bytes(vb)
                        flags.append(True)
                    else:
                        flags.append(False)
                return flags

            part_wav = str(td_p / "partial_4of5.wav")
            with patch.object(KhmerTTSEngine, "_synth_many_chunks", _mock_4_of_5), \
                    patch.object(KhmerTTSEngine, "_synth_chunk_with_retries", return_value=False):
                res_p = tts.generate_complete_uncut_clip(["ក", "ខ", "គ", "ឃ", "ង"], "female", part_wav)
            self.assertTrue(res_p["ok"], "4/5 audible chunks must be kept instead of discarded to silence!")
            self.assertEqual(res_p["chunks_ok"], 4)
            self.assertFalse(res_p["all_words_complete"])
            self.assertTrue(DubbingFitter.is_audible_wav(part_wav))

            # 3. Silent-cache rejection + best-audible WAV retention across failed retries
            cache = SmartTTSCache(str(td_p / "tts_cache_silent"))
            silent_poison = td_p / "poison_silent.wav"
            _make_wav(silent_poison, dur_s=0.5, amp=0.0)
            self.assertFalse(DubbingFitter.is_audible_wav(silent_poison))
            cache.store_audio(str(silent_poison), "សួស្តី", "female", "uncut", "1.00")

            attempt_n = [0]

            class FlakyRetryTTS:
                def _is_generate_clip_overridden(self):
                    return False

                def generate_complete_uncut_clip(self, chunks, profile_key, out_wav, **kwargs):
                    attempt_n[0] += 1
                    if attempt_n[0] == 1:
                        _make_wav(Path(out_wav), dur_s=0.65, amp=0.30)
                        return {"ok": True, "chunks_ok": len(chunks), "chunks_total": len(chunks)}
                    # Later attempts fail/wipe dest_wav -> fitter MUST restore Attempt 1's audible WAV!
                    Path(out_wav).unlink(missing_ok=True)
                    return {"ok": False, "chunks_ok": 0, "chunks_total": len(chunks)}

            class StrictFailVerifier:
                def verify(self, **kwargs):
                    return {"passed": False, "recognized_text": "", "similarity": 0.4, "ending_intact": False}

            fitter = DubbingFitter(
                tts_engine=FlakyRetryTTS(),
                verifier=StrictFailVerifier(),
                pipeline_cfg={"enable_stt_verify": True, "stt_max_retries": 3},
            )
            fitter._tts_cache = cache
            out_kept = str(td_p / "seg_kept.wav")
            fitter.synthesize_and_fit_segment(
                {"id": 10, "start_ms": 0, "end_ms": 900, "kh_text": "សួស្តី"},
                "female",
                out_kept,
            )
            self.assertGreaterEqual(attempt_n[0], 1, "Dead-silent cached WAV MUST be rejected & re-synthesized!")
            self.assertTrue(DubbingFitter.is_audible_wav(out_kept), "Best audible WAV from attempt 1 MUST be preserved!")

            # 4. QA Inspector 3 rescues BOTH short 1-word silent rows AND untranslated rows (never leaves silent!)
            short_sil = td_p / "short_sil.wav"
            _make_wav(short_sil, dur_s=0.5, amp=0.0)
            segs_qa = [
                {"id": 1, "start_ms": 0, "end_ms": 700, "zh_text": "好", "kh_text": "បាទ", "status": "Voiced", "tts_audio_path": str(short_sil)},
                {"id": 2, "start_ms": 900, "end_ms": 1700, "zh_text": "走吧", "kh_text": "", "status": "Ready", "tts_audio_path": ""},
            ]

            class RescueAllTTS:
                def _is_generate_clip_overridden(self):
                    return False

                def generate_complete_uncut_clip(self, chunks, profile_key, out_wav, **kwargs):
                    _make_wav(Path(out_wav), dur_s=0.55, amp=0.30)
                    return {"ok": True, "chunks_ok": len(chunks), "chunks_total": len(chunks)}

            fitter2 = DubbingFitter(
                tts_engine=RescueAllTTS(),
                verifier=STTVerifier(backend="none"),
                pipeline_cfg={"enable_stt_verify": False},
            )
            qa_stats, _qa_ho = QASyncInspectorCouncil.audit_and_resync_voices_and_timing(
                segs_qa, clip_dir=td_p / "tts_qa", fitter=fitter2, default_voice="female"
            )
            self.assertEqual(qa_stats["missing_voice_detected"], 2)
            self.assertEqual(qa_stats["missing_voice_rescued"], 2)
            self.assertTrue(DubbingFitter.is_audible_wav(short_sil))
            self.assertTrue(DubbingFitter.is_audible_wav(td_p / "tts_qa" / "seg_2.wav"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

# -*- coding: utf-8 -*-
"""
tests/e2e_full_scan_to_export_test.py
Complete End-to-End Deep Test (Start of Tool -> Scan -> Free AI Translate -> Parallel Dub
-> Subtitle Over Mask + Looping Watermark Left-Right / Top-Bottom & Opacity -> Export MP4 -> Alert Check).
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

from core.database import Database
from core.deep_diagnostic import DeepToolDiagnostic
from core.free_ai_providers import FREE_AI_PROVIDERS, TOOL_LINKS, FreeAIRouter, detect_provider_for_key
from core.legacy_bridge import LegacyCompatibilityAdapter
from core.media_engine import MediaEngine
from core.project_manager import ProjectManager
from core.translator import ZHtoKHTranslator
from core.translators.providers import UnifiedLLMClient
from ui.api_pool_dialog import APIKeyPoolDialog
from ui.dialogs.deep_diagnostic_dialog import DeepDiagnosticDialog
from ui.timeline_widget import CapCutTimelineWidget
from ui.video_editor import VideoPreviewEditor
from ui.workflow_view import WorkflowViewDialog


class E2EFullScanToExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory(prefix="b2small_e2e_")
        self.tmp_dir = Path(self.tmp_obj.name)

    def tearDown(self):
        self.tmp_obj.cleanup()

    def test_01_free_ai_apis_links_and_workflow_hub(self):
        """Verifies Zero-Key Free AI Router, auto-key provider detection, Recap generate(), API Pool & Workflow UI."""
        self.assertGreaterEqual(len(FREE_AI_PROVIDERS), 6)
        self.assertGreaterEqual(len(TOOL_LINKS), 5)
        self.assertEqual(detect_provider_for_key("gsk_abc123")["id"], "groq-free")
        self.assertEqual(detect_provider_for_key("sk-or-v1-xyz")["id"], "openrouter-free")
        self.assertEqual(detect_provider_for_key("")["id"], "pollinations-free")

        # Verify mocked Pollinations Zero-Key call works across UnifiedLLMClient & ZHtoKHTranslator
        with patch.object(
            FreeAIRouter,
            "call_pollinations_free",
            return_value=('{"1": "សួស្តីមិត្តភក្តិ!"}', "pollinations:openai"),
        ):
            cli = UnifiedLLMClient(provider="free", model_name="openai")
            txt = cli.generate(system_prompt="sys", user_prompt="hello", json_mode=True)
            self.assertIn("សួស្តីមិត្តភក្តិ", txt)
            parsed = cli.generate_json("hello")
            self.assertEqual(parsed.get("1"), "សួស្តីមិត្តភក្តិ!")

            tr = ZHtoKHTranslator(api_key="", base_url="https://text.pollinations.ai/openai", model="openai")
            self.assertTrue(tr._is_free_llm_ai())
            j = tr._call_llm_json("test")
            self.assertEqual(j.get("1"), "សួស្តីមិត្តភក្តិ!")

        # UI dialogs open cleanly without crashes
        db = Database(self.tmp_dir / "api.db")
        try:
            dlg_api = APIKeyPoolDialog(db=db, lang="en")
            self.assertGreaterEqual(dlg_api.combo_provider.count(), 6)
            dlg_api._activate_zero_key_free_ai()
            self.assertEqual(db.get_setting("api_url"), "https://text.pollinations.ai/openai")
            dlg_api.close()

            wf = WorkflowViewDialog(lang="en")
            self.assertEqual(wf.tabs.count(), 4)  # Flow, Metrics, Log, Workflow & Free Links
            wf.close()
        finally:
            db.conn.close()

    def test_02_subtitle_above_mask_and_loop_watermark_ui_and_persistence(self):
        """
        Verifies:
          - Subtitle layer sits STRICTLY IN FRONT OF Mask overlays in VideoPreviewEditor
          - Text Loop Watermark supports Left-Right & Top-Bottom modes, Move X/Y drag + slider, Opacity & DB/.vfxproj persistence
        """
        vpe = VideoPreviewEditor()
        try:
            vpe.segments = [
                {"id": 1, "start_ms": 0, "end_ms": 2000, "zh_text": "你好", "kh_text": "សួស្តីអ្នកទាំងអស់គ្នា!"}
            ]
            vpe.edits["burn_subs"] = 1
            vpe.edits["mask_enabled"] = 1
            vpe.edits["masks_json"] = json.dumps([
                {"id": 1, "name": "Bottom Mask", "enabled": 1, "mode": "solid", "x": 0.05, "y": 0.72, "w": 0.90, "h": 0.24, "strength": 1.0}
            ])
            vpe._init_masks_from_edits()
            vpe.edits.update({
                "text_wm_enabled": 1,
                "text_wm_text": "@Channel_KH_Loop",
                "text_wm_direction": "left_right",
                "text_wm_x": 0.45,
                "text_wm_y": 0.18,
                "text_wm_size": 30,
                "text_wm_color": "#00E5FF",
                "text_wm_opacity": 0.55,
                "text_wm_speed": 150,
            })
            vpe._load_edits_into_controls()
            vpe._render_overlays()

            # Z-Order assertion: Video Mask < Subtitle < Loop Text Watermark
            self.assertTrue(vpe.mask_items)
            self.assertGreater(vpe.sub_live_item.zValue(), vpe.mask_items[0].zValue())
            self.assertGreater(vpe.text_wm_item.zValue(), vpe.sub_live_item.zValue())
            self.assertTrue(vpe.text_wm_item.isVisible())
            self.assertAlmostEqual(vpe.text_wm_item.opacity(), 0.55, delta=0.04)

            # Verify drag/move & Top-Bottom switch
            pos_lr_0 = vpe.text_wm_item.x()
            vpe.text_wm_item.update_animation_step(0.4)
            pos_lr_1 = vpe.text_wm_item.x()
            self.assertNotAlmostEqual(pos_lr_0, pos_lr_1, places=1)

            vpe.combo_text_wm_dir.setCurrentIndex(2)  # Top -> Bottom
            vpe._sync_ui_to_edits()
            self.assertEqual(vpe.edits["text_wm_direction"], "top_bottom")
            y0 = vpe.text_wm_item.y()
            vpe.text_wm_item.update_animation_step(0.4)
            y1 = vpe.text_wm_item.y()
            self.assertNotAlmostEqual(y0, y1, places=1)

            # Move callback syncs X/Y sliders
            vpe._on_text_wm_dragged(0.80, 0.25)
            self.assertEqual(vpe.sl_text_wm_x.value(), 80)
            self.assertEqual(vpe.sl_text_wm_y.value(), 25)
        finally:
            vpe._wm_anim_timer.stop()
            vpe.close()

        # Persistence in SQLite & .vfxproj
        db = Database(self.tmp_dir / "wm.db")
        try:
            pid = db.create_project("WMTest", "sample.mp4", "voice")
            db.update_project_edits(
                pid,
                text_wm_enabled=1,
                text_wm_text="សួស្តី Loop",
                text_wm_direction="top_bottom",
                text_wm_x=0.80,
                text_wm_y=0.25,
                text_wm_opacity=0.45,
            )
            loaded = db.get_project_edits(pid)
            self.assertEqual(loaded["text_wm_enabled"], 1)
            self.assertEqual(loaded["text_wm_text"], "សួស្តី Loop")
            self.assertEqual(loaded["text_wm_direction"], "top_bottom")
            self.assertAlmostEqual(float(loaded["text_wm_opacity"]), 0.45, places=2)
        finally:
            db.conn.close()

        proj_file = ProjectManager.save_project(
            str(self.tmp_dir / "test.vfxproj"),
            "sample.mp4",
            [],
            loaded,
        )
        proj_loaded = ProjectManager.load_project(proj_file)
        self.assertEqual(proj_loaded["settings"]["text_wm_direction"], "top_bottom")

    def test_03_full_start_to_export_deep_diagnostic_and_alerts(self):
        """
        Runs DeepToolDiagnostic.run_full_scan_to_export() from Stage 1 (Boot/HW/FFmpeg/DB)
        to Stage 7 (Final H.264+AAC MP4 + Pixel Verification of Subtitle OVER Black Mask + Reports)
        and verifies Success Alert generation + DeepDiagnosticDialog UI row alerts.
        """
        report = DeepToolDiagnostic.run_full_scan_to_export(keep_temp=False, test_live_network=False)
        self.assertTrue(report["overall_ok"], f"Deep scan-to-export failed: {report}")
        self.assertEqual(report["failed"], 0)
        self.assertEqual(len(report["stages"]), 7)
        self.assertIn("PASSED", report["alert_title"])

        # Verify DeepDiagnosticDialog handles report stage population & action triggers cleanly
        triggered = []
        dlg = DeepDiagnosticDialog(action_handler=lambda a: triggered.append(a), auto_start=False)
        for idx, rec in enumerate(report["stages"], start=1):
            dlg._on_stage_update(idx * 14, rec)
        self.assertEqual(dlg.table.rowCount(), 7)
        btn_fix = dlg.table.cellWidget(1, 3)
        self.assertIsNotNone(btn_fix)
        btn_fix.click()
        self.assertEqual(triggered, ["open_api_keys"])
        dlg.close()

    def test_04_reload_old_dubbed_project_timeline_and_null_edits_recovery(self):
        """
        Regression test for reopening old dubbed projects & .vfxproj files:
          1. TimelineCanvas paints all track headers (0..112px) and Sub/Dub tracks cleanly
             without NameError(Path) when dubbed segments exist.
          2. VideoPreviewEditor.load_project_edits() handles NULL legacy columns cleanly.
          3. Database.save_project_edits / get_masks / insert_segments preserve dubbed paths
             across SQLite & .vfxproj round-trips.
        """
        dub_wav = self.tmp_dir / "line_001.wav"
        dub_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")

        # 1. Verify Timeline widget paints headers, subtitle clips & dub clips cleanly
        tl = CapCutTimelineWidget()
        try:
            tl.resize(920, 150)
            tl.canvas.resize(920, 122)
            segs = [
                {"id": 1, "start_ms": 0, "end_ms": 18000, "zh_text": "你好", "kh_text": "សួស្តី", "tts_audio_path": str(dub_wav), "status": "Voiced"},
                {"id": 2, "start_ms": 20000, "end_ms": 42000, "zh_text": "再见", "kh_text": "លាហើយ", "tts_audio_path": str(self.tmp_dir / "missing.wav"), "status": "Translated"},
            ]
            # Add many extra lines (like a 1471-line full movie) + malformed None row
            for i in range(3, 252):
                st = i * 2200
                segs.append({"id": i, "start_ms": st, "end_ms": st + 1600, "zh_text": "A", "kh_text": "ខ", "tts_audio_path": str(dub_wav) if i % 2 == 0 else ""})
            segs.append({"id": 999, "start_ms": None, "end_ms": None, "zh_text": "", "kh_text": ""})

            tl.set_data(600000, segs)
            tl.set_position(599999)
            tl.set_position(1500)
            self.assertIn(str(dub_wav), tl.canvas._tts_exists_cache)
            self.assertTrue(tl.canvas._tts_exists_cache[str(dub_wav)])

            pix = tl.canvas.grab()
            img = pix.toImage()
            self.assertFalse(img.isNull())
            # Left track-header panel (0..112px): background is dark slate (#131822 -> rgb(19, 24, 34)),
            # painted track labels/M/S buttons produce non-background brighter pixels in header rows.
            header_colors = {
                img.pixelColor(x, y).rgb()
                for x in range(8, 108, 4)
                for y in range(28, 114, 4)
            }
            self.assertGreater(len(header_colors), 3, "Left track headers failed to paint!")

            # Subtitle & KH Dub track region (x > 118) must paint colored clip blocks (not uniform empty slate)
            track_colors = {
                img.pixelColor(x, y).rgb()
                for x in range(120, 420, 8)
                for y in range(58, 114, 6)
            }
            self.assertGreater(len(track_colors), 3, "Subtitle/Dub timeline clips failed to paint!")
        finally:
            tl.close()

        # 2. Old DB NULL columns + save_project_edits + get_masks + insert_segments
        db = Database(self.tmp_dir / "legacy_old.db")
        try:
            pid = db.create_project("Legacy_Drama_Ep01", "", "voice")
            edits = db.get_project_edits(pid)
            with db.conn:
                db.conn.execute(
                    """UPDATE project_edits
                       SET logo_scale=NULL, logo_opacity=NULL, sub_style=NULL, sub_y=NULL,
                           sub_font_size=NULL, brightness=NULL, contrast=NULL, saturation=NULL,
                           custom_bgm_vol=NULL, dub_volume=NULL
                       WHERE project_id=?""",
                    (pid,),
                )
            null_edits = db.get_project_edits(pid)
            null_edits["ducking_db"] = None
            null_edits["sub_outline"] = None
            null_edits["lut_preset"] = None
            null_edits["burn_subs"] = 1

            vpe = VideoPreviewEditor()
            try:
                vpe.segments = segs[-3:]  # includes None start_ms/end_ms row
                vpe.load_project_edits(null_edits)
                self.assertEqual(vpe.spin_font.value(), 24)
            finally:
                vpe._wm_anim_timer.stop()
                vpe.close()

            db.save_project_edits(pid, {"masks_json": json.dumps([{"id": "m1", "x": 0.05, "y": 0.75, "w": 0.9, "h": 0.2, "enabled": True}])})
            self.assertEqual(len(db.get_masks(pid)), 1)

            db.insert_segments(
                pid,
                [{"start_ms": 0, "end_ms": 2000, "zh_text": "你好", "kh_text": "សួស្តី", "tts_audio_path": str(dub_wav), "status": "Voiced"}],
            )
            saved_segs = db.get_segments(pid)
            self.assertEqual(len(saved_segs), 1)
            self.assertEqual(saved_segs[0]["tts_audio_path"], str(dub_wav))

            # 3. .vfxproj save -> reload -> SQLite restore preserves dubbed audio path
            vfx_file = str(self.tmp_dir / "legacy_restore.vfxproj")
            ProjectManager.save_project(vfx_file, "", saved_segs, {"text_wm_direction": "left_right"})
            loaded_proj = ProjectManager.load_project(vfx_file)
            restored_rows = LegacyCompatibilityAdapter.to_sqlite_segments(loaded_proj["segments"])
            pid2 = db.create_project("Restored_VFX", "", "voice")
            db.insert_segments(pid2, restored_rows)
            reloaded_segs = db.get_segments(pid2)
            self.assertEqual(len(reloaded_segs), 1)
            self.assertEqual(reloaded_segs[0]["tts_audio_path"], str(dub_wav))
        finally:
            db.close()

    def test_05_single_and_anticopyright_export_and_three_color_ui(self):
        """
        Verifies:
          1. Single Export + Anti-Copyright Export works cleanly on small clips (480x270),
             non-ASCII/quote/bracket paths, 0-byte corrupted WAVs, None edits, and all-FX chains.
          2. ExportVideoDialog preserves original audio when no dubbed clips exist and handles empty bgm_volume_pct.
          3. Unified 3-Color Studio Palette (Dark Slate + Neutral Text/Border + Studio Blue Accent) with zero rainbow QSS.
        """
        import subprocess
        from ui.export_dialog import ExportVideoDialog
        from ui.theme import THEMES, build_stylesheet

        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        src_mp4 = self.tmp_dir / "ep 1's [clip].mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=480x270:d=2",
                "-f", "lavfi", "-i", "sine=f=440:d=2",
                "-c:v", "libx264", "-c:a", "aac", str(src_mp4),
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=cflags,
        )

        good_wav = self.tmp_dir / "good.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=f=520:d=0.9", str(good_wav)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=cflags,
        )
        corrupt_wav = self.tmp_dir / "corrupt_empty.wav"
        corrupt_wav.write_bytes(b"")

        db = Database(self.tmp_dir / "export_fix.db")
        try:
            pid = db.create_project("ExportFix", str(src_mp4), "voice")
            edits = db.get_project_edits(pid)
            edits.update({
                "anti_copyright_enabled": 1,
                "anti_copyright_level": "strong",
                "anti_copyright_flip": 1,
                "anti_copyright_border": 1,
                "auto_blur_chinese": 1,
                "auto_timed_blur": 1,
                "burn_subs": 1,
                "lut_preset": "anti_copyright_lut",
                "text_wm_enabled": 1,
                "text_wm_text": "@Clean3Color",
                "text_wm_direction": "left_right",
                "hook_enabled": 1,
                "hook_text": "Viral Episode 01",
                "brightness": None,
                "contrast": None,
                "saturation": None,
                "custom_bgm_vol": None,
            })
            segs = [
                {"id": 1, "start_ms": 100, "end_ms": 1200, "zh_text": "你好", "kh_text": "សួស្តី", "tts_audio_path": str(good_wav)},
                {"id": 2, "start_ms": 1300, "end_ms": 1800, "zh_text": "测试", "kh_text": "តេស្ត", "tts_audio_path": str(corrupt_wav)},
            ]

            out_single = str(self.tmp_dir / "out's [single_ac].mp4")
            rendered = MediaEngine.render_final_video(
                str(src_mp4), segs, out_single, bgm_volume=0.0, edits=edits,
                resolution="1080p", quality_preset="ultrafast",
            )
            self.assertTrue(Path(rendered).exists() and Path(rendered).stat().st_size > 2048)

            out_ac_preview = str(self.tmp_dir / "ac_4zone.mp4")
            ac_res = MediaEngine.apply_anti_copyright(
                str(src_mp4), out_ac_preview,
                level="medium", mirror_flip=True, add_frame_border=True,
                auto_blur_chinese=True, auto_timed_blur=False, segments=[],
            )
            self.assertTrue(Path(ac_res).exists() and Path(ac_res).stat().st_size > 2048)

            # 2. ExportVideoDialog allows Single Export without dubbed voices & empty bgm setting
            db.set_setting("bgm_volume_pct", "")
            captured = {}

            def _fake_render(**kwargs):
                captured.update(kwargs)
                Path(kwargs["output_mp4"]).write_bytes(b"MP4OK" * 600)
                return kwargs["output_mp4"]

            dlg = ExportVideoDialog(project_id=pid, video_path=str(src_mp4), preview_video_path="", db=db)
            try:
                fake_out = str(self.tmp_dir / "dlg_single.mp4")
                dlg.edit_output_path.setText(fake_out)
                with patch("core.media_engine.MediaEngine.render_final_video", side_effect=lambda *a, **kw: _fake_render(
                    video_path=a[0] if len(a) > 0 else kw.get("video_path"),
                    segments=a[1] if len(a) > 1 else kw.get("segments"),
                    output_mp4=a[2] if len(a) > 2 else kw.get("output_mp4"),
                    bgm_volume=a[3] if len(a) > 3 else kw.get("bgm_volume"),
                    edits=a[4] if len(a) > 4 else kw.get("edits"),
                )):
                    dlg._start_export_process()
                    self.assertIsNotNone(dlg._worker)
                    dlg._worker.wait(5000)
                self.assertEqual(captured.get("bgm_volume"), 1.0)
                self.assertEqual(captured.get("edits", {}).get("mute_original_audio"), 0)
            finally:
                dlg.close()
                dlg.deleteLater()
                self.app.processEvents()
        finally:
            db.close()

        # 3. Verify 3-Color Studio Palette Consistency (no rainbow accents)
        t = THEMES["obsidian"]
        self.assertEqual(t["accent_primary"], "#3B82F6")
        self.assertEqual(t["accent_ai"], "#3B82F6")
        self.assertEqual(t["accent_success"], "#3B82F6")
        qss = build_stylesheet("obsidian")
        for forbidden in ("#00E5FF", "#7C3AED", "#D97706", "#10B981", "#E11D48"):
            self.assertNotIn(forbidden, qss)

        tl = CapCutTimelineWidget()
        try:
            for btn in (tl.btn_fill_gaps, tl.btn_dub_missing, tl.btn_auto_sfx):
                ss = btn.styleSheet()
                for forbidden in ("#7C3AED", "#10B981", "#A78BFA", "#34D399"):
                    self.assertNotIn(forbidden, ss)
        finally:
            tl.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

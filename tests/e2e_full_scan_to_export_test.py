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
from core.media_engine import MediaEngine
from core.project_manager import ProjectManager
from core.translator import ZHtoKHTranslator
from core.translators.providers import UnifiedLLMClient
from ui.api_pool_dialog import APIKeyPoolDialog
from ui.dialogs.deep_diagnostic_dialog import DeepDiagnosticDialog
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


if __name__ == "__main__":
    unittest.main(verbosity=2)

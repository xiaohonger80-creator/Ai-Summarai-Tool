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
        for rel in ("core/free_ai_providers.py", "core/project_manager.py", "ui/workflow_view.py", "ui/main_window.py"):
            ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)


if __name__ == "__main__":
    unittest.main(verbosity=2)

# -*- coding: utf-8 -*-
"""
tests/test_close_project_keep_old.py
End-to-end headless Qt verification that closing an active project (directly via Tool
or right after ExportVideoDialog) returns the Studio UI to a clean empty ready state
while keeping 100% of project records, segments, edits, and workspace audio intact
inside Old Projects (RecentProjectsDialog / SQLite).
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QMessageBox

from core.database import Database
from core.media_engine import MediaEngine
from ui.export_dialog import ExportVideoDialog
from ui.main_window import MainWindow, RecentProjectsDialog


class CloseProjectKeepOldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory(prefix="b2small_closeproj_")
        self.tmp_dir = Path(self.tmp_obj.name)
        self.db = Database(db_path=self.tmp_dir / "test_dub.db")
        self.created_proj_ids = []

    def tearDown(self):
        for pid in self.created_proj_ids:
            wdir = Path(f"data/workspace/proj_{pid}")
            if wdir.exists():
                shutil.rmtree(wdir, ignore_errors=True)
        try:
            self.db.close()
        except Exception:
            pass
        self.tmp_obj.cleanup()

    def _create_populated_project(self):
        dummy_mp4 = self.tmp_dir / "drama_ep01.mp4"
        dummy_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)

        pid = self.db.create_project("Drama_EP01", str(dummy_mp4), "voice")
        self.created_proj_ids.append(pid)

        work_dir = Path(f"data/workspace/proj_{pid}")
        clips_dir = work_dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        wav_path = clips_dir / "seg_1.wav"
        wav_path.write_bytes(b"RIFF" + b"\x00" * 1024)

        self.db.insert_segments(pid, [
            {"start_ms": 0, "end_ms": 2200, "zh_text": "你好，请问这是哪里？", "kh_text": "សួស្តី តើទីនេះជាកន្លែងណា?", "status": "Voiced"},
            {"start_ms": 2300, "end_ms": 4800, "zh_text": "快走！别回头！", "kh_text": "ឆាប់ទៅ! កុំងាកក្រោយឲ្យសោះ!", "status": "Ready"},
        ])
        segs = self.db.get_segments(pid)
        self.db.update_segment(segs[0]["id"], tts_audio_path=str(wav_path), status="Voiced")
        self.db.update_project_edits(
            pid,
            edits_dict={
                "lut_preset": "warm_cinema",
                "sub_style": "classic_box",
                "text_wm_enabled": 1,
                "text_wm_text": "@ChannelTest",
                "mask_enabled": 1,
            },
        )
        return pid, dummy_mp4, wav_path

    def test_01_export_dialog_close_project_flag_and_state(self):
        """Verifies ExportVideoDialog exposes the post-export Close Project button & sets close_project_requested."""
        pid, dummy_mp4, _ = self._create_populated_project()
        with patch.object(MediaEngine, "_probe_resolution", return_value=(1080, 1920)), \
             patch.object(MediaEngine, "get_encoder_label", return_value="CPU x264"):
            dlg = ExportVideoDialog(
                parent=None,
                project_id=pid,
                video_path=str(dummy_mp4),
                preview_video_path=str(dummy_mp4),
                db=self.db,
                lang="kh",
            )
        try:
            self.assertFalse(dlg.close_project_requested)
            self.assertTrue(hasattr(dlg, "btn_close_project"))
            self.assertTrue(dlg.box_results.isHidden())

            fake_out = str(self.tmp_dir / "drama_ep01_KhmerDub_1080p.mp4")
            Path(fake_out).write_bytes(b"\x00" * 4096)
            dlg._on_export_finished(fake_out)
            self.assertFalse(dlg.box_results.isHidden())
            self.assertFalse(dlg.btn_close_project.isHidden())

            dlg._close_project_and_return()
            self.assertTrue(dlg.close_project_requested)
            self.assertEqual(dlg.result(), ExportVideoDialog.Accepted)
        finally:
            dlg.close()
            dlg.deleteLater()
            self.app.processEvents()

    def test_02_mainwindow_close_project_preserves_old_projects_and_reloads(self):
        """Verifies MainWindow.close_current_project resets Tool UI cleanly without deleting DB/workspace data."""
        pid, dummy_mp4, wav_path = self._create_populated_project()

        with patch.object(MediaEngine, "probe_video_info", return_value=(5000, 1080, 1920)), \
             patch.object(MediaEngine, "_probe_resolution", return_value=(1080, 1920)), \
             patch.object(MediaEngine, "get_duration_ms", return_value=5000), \
             patch.object(MediaEngine, "get_encoder_label", return_value="CPU x264"):
            win = MainWindow(db=self.db)
            try:
                # Simulate reopening the populated project into MainWindow
                win.project_id = pid
                win.video_path = str(dummy_mp4)
                win._set_short_filename(dummy_mp4.name)
                win.stack.setCurrentIndex(1)
                win._refresh_table()
                edits = self.db.get_project_edits(pid)
                segs = self.db.get_segments(pid)
                win.video_editor.load_video(str(dummy_mp4), edits, segs, pre_wh=(1080, 1920), pre_dur_ms=5000)
                win.timeline_tracks.set_data(5000, segs)
                win._update_button_states()

                self.assertEqual(win.project_id, pid)
                self.assertEqual(win.table.rowCount(), 2)
                self.assertEqual(win.stack.currentIndex(), 1)
                self.assertTrue(win.btn_close_project.isEnabled())
                self.assertTrue(win.act_tool_close_project.isEnabled())

                # User types a watermark tweak in UI before closing -> must auto-save to Old Projects DB
                win.video_editor.edit_text_wm_text.setText("@UpdatedWatermark")

                # Cancelling the confirmation dialog keeps the project open
                with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                    res_cancel = win.close_current_project(confirm=True)
                self.assertFalse(res_cancel)
                self.assertEqual(win.project_id, pid)

                # Confirming close (or post-export confirm=False) closes cleanly
                closed = win.close_current_project(confirm=False)
                self.assertTrue(closed)

                # Tool UI must now be completely clean & ready for new work
                self.assertIsNone(win.project_id)
                self.assertEqual(win.video_path, "")
                self.assertEqual(win._clip_markers, [])
                self.assertEqual(win.table.rowCount(), 0)
                self.assertEqual(win.stack.currentIndex(), 0)
                self.assertEqual(win.video_editor.original_video_path, "")
                self.assertEqual(win.video_editor.segments, [])
                self.assertEqual(win.video_editor.edits, {})
                self.assertFalse(win.btn_close_project.isEnabled())
                self.assertFalse(win.act_tool_close_project.isEnabled())
                self.assertFalse(win.btn_extract.isEnabled())
                self.assertFalse(win.btn_translate.isEnabled())
                self.assertFalse(win.btn_dub.isEnabled())
                self.assertFalse(win.btn_anti_copyright.isEnabled())
                self.assertFalse(win.btn_export.isEnabled())
                self.assertEqual(win.pbar.value(), 0)

                # Old Projects (SQLite DB + workspace TTS WAV + edits) MUST remain 100% preserved
                all_projs = self.db.list_projects()
                matched = [p for p in all_projs if int(p["id"]) == pid]
                self.assertEqual(len(matched), 1)
                self.assertEqual(int(matched[0]["line_count"]), 2)
                self.assertTrue(wav_path.exists())

                saved_segs = self.db.get_segments(pid)
                self.assertEqual(len(saved_segs), 2)
                self.assertEqual(saved_segs[0]["kh_text"], "សួស្តី តើទីនេះជាកន្លែងណា?")
                self.assertEqual(saved_segs[0]["tts_audio_path"], str(wav_path))

                saved_edits = self.db.get_project_edits(pid)
                self.assertEqual(saved_edits.get("lut_preset"), "warm_cinema")
                self.assertEqual(saved_edits.get("text_wm_text"), "@UpdatedWatermark")

                # RecentProjectsDialog must display the closed project so user can reopen anytime
                recent_dlg = RecentProjectsDialog(self.db, "kh", parent=win)
                try:
                    self.assertGreaterEqual(recent_dlg.table.rowCount(), 1)
                    listed_ids = [int(recent_dlg.table.item(r, 0).text()) for r in range(recent_dlg.table.rowCount())]
                    self.assertIn(pid, listed_ids)
                finally:
                    recent_dlg.close()
            finally:
                win.close()

    def test_03_post_export_roundtrip_close_and_reopen_old_project(self):
        """Verifies full flow: Export -> Close Project in Tool -> Keep Old Project -> Reopen from Old Projects."""
        pid, dummy_mp4, wav_path = self._create_populated_project()

        with patch.object(MediaEngine, "probe_video_info", return_value=(5000, 1080, 1920)), \
             patch.object(MediaEngine, "_probe_resolution", return_value=(1080, 1920)), \
             patch.object(MediaEngine, "get_duration_ms", return_value=5000), \
             patch.object(MediaEngine, "get_encoder_label", return_value="CPU x264"):
            win = MainWindow(db=self.db)
            try:
                # 1. Start with active project
                win.project_id = pid
                win.video_path = str(dummy_mp4)
                win.stack.setCurrentIndex(1)
                win._refresh_table()
                edits = self.db.get_project_edits(pid)
                segs = self.db.get_segments(pid)
                win.video_editor.load_video(str(dummy_mp4), edits, segs, pre_wh=(1080, 1920), pre_dur_ms=5000)
                win._update_button_states()

                # 2. Simulate running ExportVideoDialog & clicking Close Project after export
                def fake_export_exec(dlg_self):
                    fake_out = str(self.tmp_dir / "exported_roundtrip.mp4")
                    Path(fake_out).write_bytes(b"\x00" * 4096)
                    dlg_self._on_export_finished(fake_out)
                    dlg_self._close_project_and_return()
                    return ExportVideoDialog.Accepted

                with patch.object(ExportVideoDialog, "exec", fake_export_exec):
                    win._run_export_video()
                self.app.processEvents()

                # 3. MainWindow returned to clean unloaded state
                self.assertIsNone(win.project_id)
                self.assertEqual(win.video_path, "")
                self.assertEqual(win.stack.currentIndex(), 0)
                self.assertEqual(win.table.rowCount(), 0)
                self.assertFalse(win.btn_close_project.isEnabled())

                # 4. Reopen same project from Old Projects (RecentProjectsDialog)
                proj_row = [p for p in self.db.list_projects() if int(p["id"]) == pid][0]

                def fake_recent_exec(rdlg_self):
                    rdlg_self.selected_project = proj_row
                    return RecentProjectsDialog.Accepted

                with patch.object(RecentProjectsDialog, "exec", fake_recent_exec):
                    win._open_projects_dialog()

                self.assertEqual(win.project_id, pid)
                self.assertEqual(win.video_path, str(dummy_mp4))
                self.assertEqual(win.stack.currentIndex(), 1)
                self.assertEqual(win.table.rowCount(), 2)
                self.assertTrue(win.btn_close_project.isEnabled())
                self.assertTrue(wav_path.exists())
                self.assertEqual(win.video_editor.edits.get("lut_preset"), "warm_cinema")
            finally:
                win.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

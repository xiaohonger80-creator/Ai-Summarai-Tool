# -*- coding: utf-8 -*-
"""
tests/test_download_center.py
Section 8 Comprehensive Test Suite for Download Center:
  1. Blender open movie: rights check -> queue download -> VTT subtitle -> translate -> export + credit + Khmer frame check
  2. Unknown licence blocked + Ask Permission (EN+KH) + explicit proof required
  3. DRM / paid content & official view_only streaming portals blocked from downloading
  4. Queue pause / cancel in the middle -> retry -> completion + non-overwrite safety
  5. Khmer / Chinese UTF-8 filename & Khmer subtitle formatting + Search Adapters (mocked HTTP, key scrubbing)
  6. Local video translation intact + DownloadCenterDialog UI tabs (Paste, Search, Browser, Queue, Library)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QCoreApplication, Qt, QUrl
from PySide6.QtWidgets import QApplication

from core.database import Database
from core.dependency_checker import DependencyChecker
from core.download_center import DownloadQueueManager, convert_vtt_to_srt, scan_library
from core.media_engine import MediaEngine
from core.rights_checker import (
    SourcesRepository,
    apply_rights_decision,
    build_ask_permission_message,
    inspect_url_without_download,
    load_rights_sidecar,
    normalize_licence,
)
from core.search_adapters import (
    BlenderPeerTubeAdapter,
    InternetArchiveAdapter,
    WikimediaCommonsAdapter,
    YouTubeCreativeCommonsAdapter,
    search_sources,
)
from core.social_downloader import SocialVideoDownloader, ensure_unique_stem, sanitize_utf8_filename
from ui.download_center_dialog import HAS_WEBENGINE, DownloadCenterDialog
from ui.main_window import MainWindow


class DownloadCenterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory(prefix="b2small_dc_")
        self.tmp_dir = Path(self.tmp_obj.name)
        self.dl_dir = self.tmp_dir / "downloads"
        self.dl_dir.mkdir(parents=True, exist_ok=True)
        self.db = Database(db_path=self.tmp_dir / "test_dc.db")
        self.repo = SourcesRepository(Path("config/sources.json"))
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

    def _make_sample_mp4(self, path: Path):
        ff_ok, ff_bin = DependencyChecker.check_ffmpeg()
        if ff_ok and ff_bin:
            cmd = [
                ff_bin, "-y",
                "-f", "lavfi", "-i", "color=c=#161922:s=320x240:d=1.5",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(path),
            ]
            subprocess.run(cmd, capture_output=True, timeout=20)
        if not path.exists() or path.stat().st_size < 100:
            path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096)

    def test_01_blender_open_movie_rights_download_translate_export_credit(self):
        """Blender Open Movie: inspect -> download -> .rights.json -> VTT subtitle -> translate -> export + credit."""
        url = "https://video.blender.org/w/spring-open-movie"
        sample_mp4 = self.dl_dir / "Spring - Blender Open Movie.mp4"
        self._make_sample_mp4(sample_mp4)
        sample_vtt = self.dl_dir / "Spring - Blender Open Movie.en.vtt"
        sample_vtt.write_text(
            "WEBVTT\n\n00:00:00.100 --> 00:00:01.400\nSpring is here in the forest.\n",
            encoding="utf-8",
        )

        mock_info = {
            "title": "Spring - Blender Open Movie",
            "uploader": "Blender Animation Studio",
            "license": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "duration": 464,
            "thumbnail": "https://video.blender.org/static/thumbnails/spring.jpg",
            "subtitles": {"en": [{"ext": "vtt"}]},
        }

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def extract_info(self, target_url, download=False):
                return mock_info
            def prepare_filename(self, info):
                return str(sample_mp4)

        with patch("yt_dlp.YoutubeDL", FakeYDL):
            ins = inspect_url_without_download(url, sources_repo=self.repo, probe_metadata=True)

        self.assertTrue(ins.approved_source)
        self.assertEqual(ins.licence_code, "cc_by")
        self.assertTrue(ins.allow_download)
        self.assertTrue(ins.requires_credit)
        self.assertEqual(ins.available_subtitles, ["en"])

        # Enqueue & complete download via mocked download_single_url
        q_mgr = DownloadQueueManager(max_concurrent=2)
        completed_payloads = []
        q_mgr.translate_requested.connect(completed_payloads.append)

        fake_dl_res = {
            "ok": True,
            "error": "",
            "video_path": str(sample_mp4.resolve()),
            "subtitle_paths": [str(sample_vtt.resolve())],
            "title": "Spring - Blender Open Movie",
            "owner": "Blender Animation Studio",
            "duration_sec": 464,
        }
        with patch.object(SocialVideoDownloader, "download_single_url", return_value=fake_dl_res):
            q_mgr.enqueue_from_rights(ins, output_dir=str(self.dl_dir), quality="720p", translate_after=True)
            deadline = time.time() + 5.0
            while not completed_payloads and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.02)

        self.assertEqual(len(completed_payloads), 1)
        sidecar = load_rights_sidecar(sample_mp4)
        self.assertIsNotNone(sidecar)
        self.assertEqual(sidecar["owner"], "Blender Animation Studio")
        self.assertEqual(sidecar["licence_code"], "cc_by")

        # MainWindow handoff with original VTT -> segments -> export SRT + credit + Khmer ASS frame
        with patch.object(MediaEngine, "probe_video_info", return_value=(1500, 320, 240)), \
             patch.object(MediaEngine, "_probe_resolution", return_value=(320, 240)), \
             patch.object(MediaEngine, "get_duration_ms", return_value=1500), \
             patch.object(MediaEngine, "get_encoder_label", return_value="CPU x264"):
            win = MainWindow(db=self.db)
            try:
                with patch.object(win, "_run_translate"):
                    win._on_download_center_translate_handoff(completed_payloads[0])
                self.created_proj_ids.append(win.project_id)
                segs = self.db.get_segments(win.project_id)
                self.assertEqual(len(segs), 1)
                self.assertIn("Spring is here", segs[0]["zh_text"])

                # Native reviewer edits Khmer line -> ID match preserves timestamps -> export SRT + credit
                win.db.update_segment(segs[0]["id"], kh_text="និទាឃរដូវបានមកដល់ក្នុងព្រៃហើយ។", status="Ready")
                out_srt = self.tmp_dir / "Spring_KH.srt"
                with patch("ui.main_window.QFileDialog.getSaveFileName", return_value=(str(out_srt), "")):
                    win._export_srt("kh")

                self.assertTrue(out_srt.exists())
                self.assertIn("និទាឃរដូវបានមកដល់ក្នុងព្រៃហើយ", out_srt.read_text(encoding="utf-8"))
                credit_txt = self.tmp_dir / "Spring_KH_credit.txt"
                self.assertTrue(credit_txt.exists())
                credit_body = credit_txt.read_text(encoding="utf-8")
                self.assertIn("Blender Animation Studio", credit_body)
                self.assertIn("CC BY", credit_body)

                # Verify real Khmer shaping ASS frame export if FFmpeg is installed
                ff_ok, _ = DependencyChecker.check_ffmpeg()
                if ff_ok:
                    segs_kh = self.db.get_segments(win.project_id)
                    frame_png = self.tmp_dir / "khmer_preview_frame.png"
                    MediaEngine.render_exact_preview_frame(
                        video_path=str(sample_mp4),
                        segments=segs_kh,
                        edits={"burn_subs": 1, "sub_style": "classic_box"},
                        timestamp_ms=500,
                        out_image_path=str(frame_png),
                    )
                    self.assertTrue(frame_png.exists() and frame_png.stat().st_size > 200)
            finally:
                q_mgr.shutdown()
                win.close()
                self.app.processEvents()

    def test_02_unknown_licence_blocked_and_ask_permission_workflow(self):
        """Unknown/Standard licence is strictly blocked unless user attaches explicit permission proof."""
        url = "https://www.youtube.com/watch?v=unknownVid123"
        mock_info = {
            "title": "Sample Drama Clip",
            "uploader": "Drama Creator",
            "license": "Standard YouTube License",
            "duration": 120,
        }

        class FakeYDL:
            def __init__(self, opts): pass
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def extract_info(self, target_url, download=False): return mock_info

        with patch("yt_dlp.YoutubeDL", FakeYDL):
            ins = inspect_url_without_download(url, sources_repo=self.repo, probe_metadata=True)

        self.assertEqual(ins.licence_code, "unknown")
        self.assertFalse(ins.allow_download)
        self.assertEqual(ins.translate_policy, "no")

        q_mgr = DownloadQueueManager()
        with self.assertRaises(ValueError):
            q_mgr.enqueue_from_rights(ins, output_dir=str(self.dl_dir))

        msg = build_ask_permission_message(url, ins.title, ins.owner)
        self.assertIn("Drama Creator", msg)
        self.assertIn("សួស្តី Drama Creator", msg)

        # Written permission ticked WITHOUT proof text or proof file stays BLOCKED
        apply_rights_decision(ins, user_confirmed_permission=True, proof_note="")
        self.assertFalse(ins.allow_download)

        # Written permission WITH proof text unlocks download
        apply_rights_decision(ins, user_confirmed_permission=True, proof_note="Email approval 2026-12-05")
        self.assertTrue(ins.allow_download)
        self.assertEqual(ins.licence_code, "written_permission")

    def test_03_drm_paid_and_view_only_blocked(self):
        """DRM, paid/subscriber videos, and official view_only drama/anime portals are strictly blocked."""
        # 1. DRM exception from yt-dlp
        class DrmYDL:
            def __init__(self, opts): pass
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def extract_info(self, target_url, download=False):
                raise RuntimeError("ERROR: This video is DRM protected with Widevine")

        with patch("yt_dlp.YoutubeDL", DrmYDL):
            drm_res = inspect_url_without_download("https://vimeo.com/999999", sources_repo=self.repo)
        self.assertTrue(drm_res.has_drm_or_paid)
        self.assertFalse(drm_res.allow_download)
        self.assertIn("DRM", drm_res.blocked_reason)

        # 2. Official view_only streaming portal (e.g. Viki / WeTV / Crunchyroll)
        vo_res = inspect_url_without_download("https://www.viki.com/tv/12345c-drama", sources_repo=self.repo)
        self.assertTrue(vo_res.approved_source)
        self.assertEqual(vo_res.source_mode, "view_only")
        self.assertFalse(vo_res.allow_download)
        self.assertIn("View Only", vo_res.blocked_reason)

    def test_04_cancel_retry_and_no_overwrite(self):
        """Cancel/pause mid-download then retry to completion; originals never overwritten."""
        existing = self.dl_dir / "My Clip.mp4"
        existing.write_bytes(b"ORIGINAL_DO_NOT_TOUCH")
        self.assertEqual(ensure_unique_stem(self.dl_dir, "My Clip", ".mp4"), "My Clip_1")

        ins = inspect_url_without_download("https://archive.org/details/test_pd_film", sources_repo=self.repo, probe_metadata=False)
        ins.licence_code = "public_domain"
        ins.title = "My Clip"
        apply_rights_decision(ins)
        self.assertTrue(ins.allow_download)

        q_mgr = DownloadQueueManager(max_concurrent=1)
        out_second = self.dl_dir / "My Clip_1.mp4"
        attempt_counter = {"n": 0}

        def fake_dl_with_cancel_then_ok(**kwargs):
            attempt_counter["n"] += 1
            if attempt_counter["n"] == 1:
                stop_ev = kwargs["stop_event"]
                stop_ev.set()
                return {"ok": False, "cancelled": True, "error": "Paused / Cancelled", "video_path": "", "subtitle_paths": []}
            out_second.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)
            return {"ok": True, "error": "", "video_path": str(out_second.resolve()), "subtitle_paths": []}

        with patch.object(SocialVideoDownloader, "download_single_url", side_effect=fake_dl_with_cancel_then_ok):
            task = q_mgr.enqueue_from_rights(ins, output_dir=str(self.dl_dir), translate_after=False)
            deadline = time.time() + 4.0
            while task.status == "downloading" or task.status == "queued":
                if time.time() > deadline:
                    break
                self.app.processEvents()
                time.sleep(0.02)
            self.assertEqual(task.status, "cancelled")

            # Retry cleanly
            q_mgr.retry_task(task.task_id)
            deadline = time.time() + 4.0
            while task.status in ("downloading", "queued"):
                if time.time() > deadline:
                    break
                self.app.processEvents()
                time.sleep(0.02)

        q_mgr.shutdown()
        self.assertEqual(task.status, "completed")
        # Original file stayed untouched!
        self.assertEqual(existing.read_bytes(), b"ORIGINAL_DO_NOT_TOUCH")
        self.assertTrue(out_second.exists())

    def test_05_khmer_filename_subtitles_and_search_adapters(self):
        """Khmer/Chinese UTF-8 filename safety, VTT->SRT shaping, and mocked official Search Adapters."""
        kh_name = sanitize_utf8_filename('រឿងភាគចិន/វគ្គ១: "ស្នេហាអមតៈ" 中文?')
        self.assertIn("រឿងភាគចិន", kh_name)
        self.assertIn("中文", kh_name)
        for bad_c in ('/', ':', '"', '?'):
            self.assertNotIn(bad_c, kh_name)

        vtt_p = self.tmp_dir / "kh_sample.vtt"
        vtt_p.write_text(
            "WEBVTT\n\n00:00:01.000 --> 00:00:03.500\n<b>សួស្តី! តើអ្នកសុខសប្បាយទេ?</b>\n",
            encoding="utf-8",
        )
        srt_p = convert_vtt_to_srt(vtt_p)
        srt_txt = srt_p.read_text(encoding="utf-8")
        self.assertIn("00:00:01,000 --> 00:00:03,500", srt_txt)
        self.assertIn("សួស្តី! តើអ្នកសុខសប្បាយទេ?", srt_txt)
        self.assertNotIn("<b>", srt_txt)

        # Mocked HTTP adapters (Blender PeerTube, Archive.org, Wikimedia Commons, YouTube CC)
        def fake_get(url, **kwargs):
            resp = MagicMock()
            resp.status_code = 200
            resp.raise_for_status = lambda: None
            if "video.blender.org" in url:
                resp.json.return_value = {
                    "data": [{
                        "uuid": "abc-123",
                        "name": "Blender 3D Test",
                        "duration": 180,
                        "thumbnailPath": "/thumb.jpg",
                        "licence": {"id": 1, "label": "Attribution"},
                        "channel": {"displayName": "Blender Studio"},
                    }]
                }
            elif "archive.org" in url:
                resp.json.return_value = {
                    "response": {
                        "docs": [{
                            "identifier": "classic_drama_01",
                            "title": "Classic Drama 1940",
                            "creator": "Public Studio",
                            "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/",
                            "runtime": "05:10",
                        }]
                    }
                }
            elif "commons.wikimedia.org" in url:
                resp.json.return_value = {
                    "query": {
                        "pages": [{
                            "title": "File:Anim_3D.webm",
                            "imageinfo": [{
                                "url": "https://upload.wikimedia.org/Anim_3D.webm",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Anim_3D.webm",
                                "mediatype": "VIDEO",
                                "extmetadata": {
                                    "LicenseShortName": {"value": "CC BY-SA 4.0"},
                                    "Artist": {"value": "<a>Animator</a>"},
                                },
                            }],
                        }]
                    }
                }
            elif "youtube.googleapis.com/youtube/v3/search" in url:
                self.assertEqual(kwargs["params"]["type"], "video")
                self.assertEqual(kwargs["params"]["videoLicense"], "creativeCommon")
                resp.json.return_value = {
                    "items": [{
                        "id": {"videoId": "ccVid1"},
                        "snippet": {"title": "CC AI Drama Short", "channelTitle": "OpenAI Creator"},
                    }]
                }
            elif "youtube.googleapis.com/youtube/v3/videos" in url:
                resp.json.return_value = {
                    "items": [{"id": "ccVid1", "contentDetails": {"duration": "PT2M15S"}, "status": {"license": "creativeCommon"}}]
                }
            return resp

        with patch("core.search_adapters.requests.get", side_effect=fake_get):
            res_all, warns = search_sources(
                query="drama",
                source_filter="all",
                category="All",
                youtube_api_key="SECRET_KEY_MUST_NOT_LEAK",
                sources_repo=self.repo,
            )

        self.assertEqual(warns, [])
        domains = {r.source_domain for r in res_all}
        self.assertIn("video.blender.org", domains)
        self.assertIn("archive.org", domains)
        self.assertIn("commons.wikimedia.org", domains)
        self.assertIn("youtube.com", domains)
        self.assertIn("viki.com", domains)  # view_only Drama portal present without download option

        # Verify YouTube API errors scrub secret key
        with patch("core.search_adapters.requests.get", side_effect=RuntimeError("GET https://x?key=SECRET_KEY_MUST_NOT_LEAK failed")):
            try:
                YouTubeCreativeCommonsAdapter.search("test", api_key="SECRET_KEY_MUST_NOT_LEAK")
                self.fail("Expected error")
            except Exception as exc:
                self.assertNotIn("SECRET_KEY_MUST_NOT_LEAK", str(exc))

    def test_06_download_center_ui_and_local_translation_intact(self):
        """DownloadCenterDialog tabs + Browser domain guard + local file translation regression check."""
        dlg = DownloadCenterDialog(db=self.db, lang="kh", output_dir=str(self.dl_dir))
        try:
            self.assertEqual(dlg.tabs.count(), 5)
            self.assertFalse(dlg.chk_own_video.isChecked())
            self.assertFalse(dlg.chk_written_perm.isChecked())
            self.assertFalse(dlg.btn_add_selected.isEnabled())

            if HAS_WEBENGINE and hasattr(dlg, "web_page"):
                self.assertTrue(dlg.web_page.acceptNavigationRequest(QUrl("https://video.blender.org/w/123"), None, True))
                with patch.object(dlg, "_on_browser_unapproved_url"):
                    blocked = dlg.web_page.acceptNavigationRequest(QUrl("https://unknown-unapproved-site.example/x"), None, True)
                    self.assertFalse(blocked)
        finally:
            dlg.close()
            dlg.deleteLater()
            self.app.processEvents()

        # Verify local video workflow remains intact
        local_mp4 = self.tmp_dir / "local_clip.mp4"
        self._make_sample_mp4(local_mp4)
        with patch.object(MediaEngine, "probe_video_info", return_value=(1500, 320, 240)), \
             patch.object(MediaEngine, "get_encoder_label", return_value="CPU x264"):
            win = MainWindow(db=self.db)
            try:
                win._load_video(str(local_mp4))
                self.created_proj_ids.append(win.project_id)
                self.assertIsNotNone(win.project_id)
                self.assertEqual(win.stack.currentIndex(), 1)
                self.assertTrue(win.btn_extract.isEnabled())
            finally:
                win.close()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)

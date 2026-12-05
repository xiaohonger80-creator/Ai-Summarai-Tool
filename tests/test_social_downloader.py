# -*- coding: utf-8 -*-
"""
tests/test_social_downloader.py
Verifies restored SocialVideoDownloader & SocialLinkImportDialog with expanded 80+ / 100+ sites:
  - Curated site catalog count (>= 80 platforms across social, drama, anime, 3D, live, news)
  - Clean URL extraction from mixed Chinese / Khmer / English share captions
  - Format selector & UTF-8 filename sanitization
  - Mocked download_urls() & SocialLinkImportDialog UI flow into MainWindow
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

from core.social_downloader import (
    SUPPORTED_SITES_BY_CATEGORY,
    SocialVideoDownloader,
    build_format_selector,
    detect_site_name,
    get_supported_sites_count,
    get_ytdlp_extractor_count,
    sanitize_utf8_filename,
)
from ui.social_link_dialog import SocialLinkImportDialog


class SocialDownloaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_01_supported_sites_count_and_detection(self):
        cnt = get_supported_sites_count()
        self.assertGreaterEqual(cnt, 85)
        self.assertGreaterEqual(len(SUPPORTED_SITES_BY_CATEGORY), 4)
        self.assertGreater(get_ytdlp_extractor_count(), 1000)

        self.assertIn("Douyin", detect_site_name("https://v.douyin.com/iABC123/"))
        self.assertIn("TikTok", detect_site_name("https://vm.tiktok.com/ZM8abc/"))
        self.assertIn("Bilibili", detect_site_name("https://www.bilibili.com/video/BV1xx411c7mD"))
        self.assertIn("Xiaohongshu", detect_site_name("http://xhslink.com/a/abc123"))
        self.assertIn("Vimeo", detect_site_name("https://vimeo.com/1234567"))
        self.assertIn("Dailymotion", detect_site_name("https://www.dailymotion.com/video/x8abc"))
        self.assertIn("NicoNico", detect_site_name("https://www.nicovideo.jp/watch/sm123"))
        self.assertIn("Viki", detect_site_name("https://www.viki.com/tv/123"))

    def test_02_extract_urls_from_noisy_asian_share_text(self):
        noisy = (
            "7.48 复制打开抖音，看看【Drama】https://v.douyin.com/abc123/】\n"
            "សូមមើលរឿងនេះ៖ https://www.bilibili.com/video/BV12345！\n"
            "小红书分享：http://xhslink.com/xyz789。\n"
            "Duplicate: https://v.douyin.com/abc123/\n"
            "Archive: https://archive.org/details/classic_movie, YouTube: https://youtu.be/dQw4w9WgXcQ)"
        )
        urls = SocialVideoDownloader.extract_urls(noisy, max_count=50)
        self.assertEqual(
            urls,
            [
                "https://v.douyin.com/abc123/",
                "https://www.bilibili.com/video/BV12345",
                "http://xhslink.com/xyz789",
                "https://archive.org/details/classic_movie",
                "https://youtu.be/dQw4w9WgXcQ",
            ],
        )

    def test_03_formats_filenames_and_mocked_download(self):
        self.assertIn("height<=1080", build_format_selector("1080p"))
        self.assertIn("height<=720", build_format_selector("720p"))
        self.assertIn("bestvideo+bestaudio", build_format_selector("best"))
        san = sanitize_utf8_filename('រឿង_ភាគ១: "Test"?')
        self.assertIn("រឿង_ភាគ១", san)
        self.assertIn("Test", san)
        for bad in (':', '"', '?'):
            self.assertNotIn(bad, san)

        with tempfile.TemporaryDirectory() as tmp:
            out_mp4 = Path(tmp) / "clip_123.mp4"
            out_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 512)

            class FakeYDL:
                def __init__(self, opts):
                    self.opts = opts
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    pass
                def extract_info(self, url, download=True):
                    return {"id": "123", "title": "clip", "ext": "mp4"}
                def prepare_filename(self, info):
                    return str(out_mp4)

            with patch("yt_dlp.YoutubeDL", FakeYDL):
                files = SocialVideoDownloader.download_urls(
                    ["https://www.bilibili.com/video/BV12345"],
                    output_dir=tmp,
                    quality="1080p",
                )
            self.assertEqual(len(files), 1)
            self.assertTrue(Path(files[0]).exists())

    def test_04_social_link_dialog_ui_and_signal(self):
        dlg = SocialLinkImportDialog(parent=None, output_dir="data/downloads", lang="kh")
        try:
            dlg.txt_urls.setPlainText(
                "https://v.douyin.com/abc123/\nhttps://www.bilibili.com/video/BV12345"
            )
            self.app.processEvents()
            self.assertIn("2 Links", dlg.lbl_count.text())
            self.assertIn("Douyin", dlg.lbl_count.text())
            self.assertIn("Bilibili", dlg.lbl_count.text())

            received = []
            dlg.import_requested.connect(lambda files, merge: received.append((files, merge)))
            dlg.radio_merge.setChecked(True)
            dlg._on_completed(["a.mp4", "b.mp4"])
            self.assertEqual(received, [(["a.mp4", "b.mp4"], True)])
        finally:
            dlg.close()
            dlg.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)

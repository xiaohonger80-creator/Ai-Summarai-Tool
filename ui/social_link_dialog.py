# -*- coding: utf-8 -*-
"""
ui/social_link_dialog.py - Classic Fast Social & Multi-Site Video Importer (100+ Sites)
Supports TikTok, Douyin (抖音), YouTube/Shorts, Facebook, Instagram, X (Twitter), Bilibili,
Xiaohongshu, Kuaishou, Weibo, Vimeo, Dailymotion, Twitch, Kick, Rumble, Odysee, PeerTube,
Niconico, AcFun, Naver, VK, OK.ru, Blender Video, Internet Archive, and 1,700+ yt-dlp extractors.
"""

from __future__ import annotations

import threading
from pathlib import Path
from PySide6.QtCore import Qt, Signal, QThread
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QTextBrowser,
    QVBoxLayout,
)

from core.social_downloader import (
    SUPPORTED_SITES_BY_CATEGORY,
    SocialVideoDownloader,
    detect_site_name,
    get_supported_sites_count,
    get_ytdlp_extractor_count,
)


class SocialDownloadWorker(QThread):
    progress_signal = Signal(dict)
    log_signal = Signal(str)
    completed_signal = Signal(list)
    failed_signal = Signal(str)

    def __init__(self, urls: list, output_dir: str, quality: str = "best"):
        super().__init__()
        self.urls = urls
        self.output_dir = output_dir
        self.quality = quality
        self.stop_event = threading.Event()

    def run(self):
        try:
            files = SocialVideoDownloader.download_urls(
                urls=self.urls,
                output_dir=self.output_dir,
                progress_cb=lambda data: self.progress_signal.emit(data),
                log_cb=lambda msg: self.log_signal.emit(msg),
                stop_event=self.stop_event,
                quality=self.quality,
            )
            self.completed_signal.emit(files)
        except Exception as e:
            self.failed_signal.emit(str(e))

    def cancel(self):
        self.stop_event.set()


class SocialLinkImportDialog(QDialog):
    """
    Dialog សម្រាប់បិទភ្ជាប់ Links ពី 100+ Sites (TikTok, Douyin, YouTube, FB, Bilibili, Vimeo, Drama/Anime Sites...)
    រួចទាញយកវីដេអូ MP4 ចូលក្នុង Timeline ភ្លាមៗ!
    """

    import_requested = Signal(list, bool)  # (paths, should_merge)

    def __init__(self, parent=None, output_dir: str = "data/downloads", lang: str = "kh"):
        super().__init__(parent)
        self.output_dir = output_dir
        self.lang = lang if lang in ("kh", "en") else "kh"
        self.worker = None

        sites_n = get_supported_sites_count()
        self.setWindowTitle(
            f"🔗 នាំចូលវីដេអូពី Social & Video Sites ({sites_n}+ Sites)"
            if self.lang == "kh"
            else f"🔗 Import Video from Social & Video Sites ({sites_n}+ Sites)"
        )
        self.setMinimumSize(640, 540)
        # Studio 3-color palette (#0F1117 base, #161922 surface, #2563EB accent)
        self.setStyleSheet("""
            QDialog { background-color: #0F1117; color: #F1F5F9; font-family: 'Segoe UI', 'Kantumruy Pro', 'Noto Sans Khmer', sans-serif; }
            QLabel { color: #F1F5F9; }
            QPlainTextEdit, QComboBox {
                background-color: #161922;
                color: #F1F5F9;
                border: 1px solid #2C323C;
                border-radius: 6px;
                padding: 8px;
                font-family: Consolas, 'Courier New', monospace;
                font-size: 12px;
            }
            QPushButton {
                background-color: #161922;
                color: #F1F5F9;
                border: 1px solid #2C323C;
                border-radius: 6px;
                padding: 6px 14px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #1E2430; border-color: #2563EB; }
            QPushButton#BtnPrimary {
                background-color: #2563EB;
                color: #FFFFFF;
                border: none;
                font-size: 13px;
                font-weight: bold;
                padding: 8px 18px;
            }
            QPushButton#BtnPrimary:hover { background-color: #1D4ED8; }
            QProgressBar {
                border: 1px solid #2C323C;
                border-radius: 5px;
                text-align: center;
                background-color: #161922;
                color: #FFFFFF;
                font-weight: bold;
                height: 20px;
            }
            QProgressBar::chunk {
                background-color: #2563EB;
                border-radius: 4px;
            }
            QRadioButton {
                color: #F1F5F9;
                font-size: 12px;
                spacing: 8px;
            }
        """)

        self._build_ui()
        self._check_clipboard_on_start()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 14, 16, 14)

        sites_n = get_supported_sites_count()
        ext_n = get_ytdlp_extractor_count()
        ext_txt = f" ({ext_n:,} Extractors)" if ext_n else ""

        hdr_row = QHBoxLayout()
        lbl_hdr = QLabel(
            f"📥 នាំចូលវីដេអូពី 100+ Sites (គាំទ្រ {sites_n}+ វេបសាយល្បីៗ{ext_txt})"
            if self.lang == "kh"
            else f"📥 Import Video Links ({sites_n}+ Popular Sites{ext_txt})"
        )
        lbl_hdr.setStyleSheet("font-size: 14px; font-weight: bold; color: #3B82F6;")
        hdr_row.addWidget(lbl_hdr, 1)

        self.btn_sites_list = QPushButton(f"🌐 មើលបញ្ជី {sites_n}+ Sites" if self.lang == "kh" else f"🌐 View {sites_n}+ Sites")
        self.btn_sites_list.clicked.connect(self._show_supported_sites)
        hdr_row.addWidget(self.btn_sites_list)
        layout.addLayout(hdr_row)

        lbl_sub = QLabel(
            "គាំទ្រ៖ TikTok, Douyin (抖音), YouTube/Shorts, Facebook, Instagram, X, Bilibili, Xiaohongshu, "
            "Kuaishou, Weibo, Vimeo, Dailymotion, Twitch, Kick, Rumble, Odysee, PeerTube, NicoNico, AcFun, "
            "Naver, VK, OK.ru, Blender, Internet Archive និង Direct .mp4/.m3u8 Links (រហូតដល់ ៥០ Links ព្រមគ្នា)!"
        )
        lbl_sub.setWordWrap(True)
        lbl_sub.setStyleSheet("color: #94A3B8; font-size: 11px;")
        layout.addWidget(lbl_sub)

        # Tool strip
        action_bar = QHBoxLayout()
        self.lbl_count = QLabel("រកឃើញ: 0 Links")
        self.lbl_count.setStyleSheet("color: #3B82F6; font-weight: bold;")

        btn_paste = QPushButton("📋 បិទភ្ជាប់ (Paste)")
        btn_paste.clicked.connect(self._paste_clipboard)

        btn_clear = QPushButton("🧹 សម្អាត (Clear)")
        btn_clear.clicked.connect(self._clear_text)

        action_bar.addWidget(self.lbl_count, 1)
        action_bar.addWidget(btn_paste)
        action_bar.addWidget(btn_clear)
        layout.addLayout(action_bar)

        # Multi-line Text Area
        self.txt_urls = QPlainTextEdit()
        self.txt_urls.setPlaceholderText(
            "បិទភ្ជាប់ Link វីដេអូនៅទីនេះ... ឧទាហរណ៍៖\n"
            "https://v.douyin.com/xyz/\n"
            "https://www.tiktok.com/@user/video/123456789\n"
            "https://www.bilibili.com/video/BV1xxxxxx\n"
            "https://www.youtube.com/watch?v=abcdef123\n"
            "https://www.dailymotion.com/video/x8xxxx\n"
            "(អាច Copy អត្ថបទដែលមាន Link មក Paste បាន កម្មវិធីនឹងចម្រាញ់យក Link ដោយស្វ័យប្រវត្តិ)"
        )
        self.txt_urls.textChanged.connect(self._on_text_changed)
        layout.addWidget(self.txt_urls, 1)

        # Quality & Import Mode Options
        mode_box = QFrame()
        mode_box.setStyleSheet("background-color: #161922; border: 1px solid #2C323C; border-radius: 6px; padding: 6px;")
        mode_v = QVBoxLayout(mode_box)
        mode_v.setContentsMargins(8, 6, 8, 6)
        mode_v.setSpacing(6)

        q_row = QHBoxLayout()
        lbl_q = QLabel("📐 កម្រិតគុណភាព (Quality):" if self.lang == "kh" else "📐 Quality:")
        lbl_q.setStyleSheet("font-weight: bold; font-size: 11px;")
        q_row.addWidget(lbl_q)

        self.cb_quality = QComboBox()
        self.cb_quality.addItem("Best Auto (MP4 H.264 + AAC)", "best")
        self.cb_quality.addItem("1080p Full HD", "1080p")
        self.cb_quality.addItem("720p Fast Download", "720p")
        self.cb_quality.addItem("480p Data Saver", "480p")
        q_row.addWidget(self.cb_quality, 1)
        mode_v.addLayout(q_row)

        lbl_mode = QLabel("⚙ ជម្រើសនៃការបញ្ចូលទៅកាន់ Studio:")
        lbl_mode.setStyleSheet("font-weight: bold; font-size: 11px;")
        mode_v.addWidget(lbl_mode)

        self.radio_merge = QRadioButton("🎬 បញ្ចូលជាភាគបន្តគ្នាលើ Timeline តែមួយ (Auto-Merge All)")
        self.radio_merge.setChecked(True)
        self.radio_merge.setToolTip("ភ្ជាប់វីដេអូទាំងអស់បញ្ចូលគ្នាជាគម្រោងសម្រាយរឿងតែមួយដោយស្វ័យប្រវត្តិ")

        self.radio_single = QRadioButton("📁 បើកវីដេអូដំបូង ហើយរក្សាទុកវីដេអូផ្សេងទៀតក្នុង Folder")
        self.radio_single.setToolTip("បើកវីដេអូទីមួយមកកាត់តភ្លាមៗ ហើយឯកសារផ្សេងទៀតរក្សាទុកក្នុងកុំព្យូទ័រ")

        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.radio_merge)
        self.mode_group.addButton(self.radio_single)

        mode_v.addWidget(self.radio_merge)
        mode_v.addWidget(self.radio_single)
        layout.addWidget(mode_box)

        # Progress Section
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color: #3B82F6; font-size: 11px; font-weight: 600;")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        # Bottom Buttons
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)

        self.btn_cancel = QPushButton("បោះបង់ (Cancel)")
        self.btn_cancel.clicked.connect(self._on_cancel)

        self.btn_start = QPushButton("🚀 ចាប់ផ្តើមទាញយក (Download)")
        self.btn_start.setObjectName("BtnPrimary")
        self.btn_start.clicked.connect(self._start_download)

        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_cancel)
        btn_layout.addWidget(self.btn_start)
        layout.addLayout(btn_layout)

    def _show_supported_sites(self):
        dlg = QDialog(self)
        sites_n = get_supported_sites_count()
        ext_n = get_ytdlp_extractor_count()
        dlg.setWindowTitle(f"🌐 Supported Sites ({sites_n}+ Major Platforms / {ext_n:,} Extractors)")
        dlg.resize(620, 480)
        dlg.setStyleSheet(self.styleSheet())
        v = QVBoxLayout(dlg)
        tb = QTextBrowser()
        tb.setStyleSheet("background: #161922; color: #F1F5F9; border: 1px solid #2C323C; border-radius: 6px; padding: 10px;")
        html_parts = [f"<h3 style='color:#3B82F6;'>Supported Video & Social Platforms ({sites_n}+ Sites)</h3>"]
        for cat, items in SUPPORTED_SITES_BY_CATEGORY.items():
            html_parts.append(f"<h4 style='color:#F1F5F9; margin-bottom:4px;'>{cat}</h4><p style='color:#94A3B8;'>")
            html_parts.append(" • ".join(f"<b>{name}</b> ({dom})" for name, dom in items))
            html_parts.append("</p>")
        if ext_n:
            html_parts.append(f"<p style='color:#3B82F6;'><b>Plus {ext_n:,} total extractors supported by yt-dlp engine.</b></p>")
        tb.setHtml("".join(html_parts))
        v.addWidget(tb, 1)
        btn_ok = QPushButton("OK")
        btn_ok.setObjectName("BtnPrimary")
        btn_ok.clicked.connect(dlg.accept)
        v.addWidget(btn_ok, alignment=Qt.AlignRight)
        dlg.exec()

    def _check_clipboard_on_start(self):
        try:
            text = QApplication.clipboard().text()
        except Exception:
            text = ""
        if text and ("http://" in text or "https://" in text):
            urls = SocialVideoDownloader.extract_urls(text, max_count=50)
            if urls:
                self.txt_urls.setPlainText("\n".join(urls))

    def _paste_clipboard(self):
        text = QApplication.clipboard().text()
        if text:
            urls = SocialVideoDownloader.extract_urls(text, max_count=50)
            if urls:
                cur_text = self.txt_urls.toPlainText().strip()
                self.txt_urls.setPlainText(cur_text + "\n" + "\n".join(urls) if cur_text else "\n".join(urls))
            else:
                self.txt_urls.appendPlainText(text)

    def _clear_text(self):
        self.txt_urls.clear()

    def _on_text_changed(self):
        text = self.txt_urls.toPlainText()
        urls = SocialVideoDownloader.extract_urls(text, max_count=50)
        sites = list(dict.fromkeys(detect_site_name(u) for u in urls))
        site_hint = f" [{', '.join(sites[:4])}{'...' if len(sites) > 4 else ''}]" if sites else ""
        self.lbl_count.setText(
            f"រកឃើញ: {len(urls)} Links{site_hint}" + (" (អតិបរមា 50)" if len(urls) >= 50 else "")
        )
        if len(urls) > 1:
            self.radio_merge.setText(f"🎬 បញ្ចូលវីដេអូទាំង {len(urls)} ជាភាគបន្តគ្នាលើ Timeline តែមួយ (Auto-Merge All)")
        else:
            self.radio_merge.setText("🎬 បញ្ចូលជាភាគបន្តគ្នាលើ Timeline តែមួយ (Auto-Merge All)")

    def _start_download(self):
        text = self.txt_urls.toPlainText()
        urls = SocialVideoDownloader.extract_urls(text, max_count=50)

        if not urls:
            QMessageBox.warning(
                self, "គ្មាន Link",
                "សូមបិទភ្ជាប់ Link វីដេអូយ៉ាងតិចមួយ (TikTok, Douyin, YouTube, Bilibili, FB, IG...)"
            )
            return

        self.btn_start.setEnabled(False)
        self.btn_cancel.setText("⏹ ផ្អាកការទាញយក (Stop)")
        self.txt_urls.setReadOnly(True)
        self.cb_quality.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setText(f"កំពុងរៀបចំទាញយក {len(urls)} វីដេអូ...")

        quality = self.cb_quality.currentData() or "best"
        self.worker = SocialDownloadWorker(urls, self.output_dir, quality=quality)
        self.worker.progress_signal.connect(self._on_progress)
        self.worker.log_signal.connect(self._on_log)
        self.worker.completed_signal.connect(self._on_completed)
        self.worker.failed_signal.connect(self._on_failed)
        self.worker.start()

    def _on_progress(self, data: dict):
        idx = data.get("index", 1)
        tot = data.get("total", 1)
        pct = data.get("percent", 0.0)
        spd = data.get("speed_bytes", 0) or 0
        eta = data.get("eta_sec", 0) or 0
        fn = data.get("filename", "")
        site = data.get("site", "")

        spd_mb = round(spd / (1024 * 1024), 2)
        overall_pct = int(((idx - 1) / float(tot)) * 100.0 + (pct / float(tot)))
        self.progress_bar.setValue(min(100, max(0, overall_pct)))

        site_tag = f"[{site}] " if site else ""
        self.lbl_status.setText(
            f"កំពុងទាញយក [{idx}/{tot}] {site_tag}{pct:.1f}% ({spd_mb} MB/s, ETA: {eta}s) — {fn[:30]}"
        )

    def _on_log(self, msg: str):
        self.lbl_status.setText(msg)

    def _on_completed(self, downloaded_files: list):
        self.btn_start.setEnabled(True)
        self.btn_cancel.setText("បិទ (Close)")
        self.txt_urls.setReadOnly(False)
        self.cb_quality.setEnabled(True)

        if not downloaded_files:
            QMessageBox.warning(
                self, "ទាញយកមិនបាន",
                "មិនអាចទាញយកវីដេអូបានទេ។ សូមពិនិត្យមើល Link ឬការតភ្ជាប់ Internet ឡើងវិញ។"
            )
            return

        should_merge = self.radio_merge.isChecked() and len(downloaded_files) > 1
        self.import_requested.emit(downloaded_files, should_merge)
        self.accept()

    def _on_failed(self, err_msg: str):
        self.btn_start.setEnabled(True)
        self.btn_cancel.setText("បោះបង់ (Cancel)")
        self.txt_urls.setReadOnly(False)
        self.cb_quality.setEnabled(True)
        QMessageBox.critical(self, "កំហុស", f"ការទាញយកជួបបញ្ហា: {err_msg}")

    def _on_cancel(self):
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.lbl_status.setText("កំពុងផ្អាក...")
            self.worker.wait(2000)
        self.reject()

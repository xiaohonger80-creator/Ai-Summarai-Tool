# -*- coding: utf-8 -*-
"""
ui/download_center_dialog.py
Unified Legal Download Center for Ai Summarai Studio (PySide6):
  Tab 1: Paste Link & Rights Gate (80+ yt-dlp sites, Terms notice, extract_info no-download check)
  Tab 2: Search (Drama / Anime / 3D Movie / AI Drama via Blender PeerTube, Archive.org, Wikimedia, YouTube CC, View-Only Directory)
  Tab 3: Built-in Browser (PySide6 QWebEngineView with approved-domain guard, codec check & Check Video)
  Tab 4: Queue (2 concurrent QThread workers, progress/speed/ETA, pause/resume/cancel/retry)
  Tab 5: Library (downloaded media paired with .rights.json, credit export & Translate button)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QObject, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.dependency_checker import DependencyChecker
from core.download_center import (
    DownloadQueueManager,
    DownloadTask,
    YTDlpUpdateWorker,
    scan_library,
)
from core.rights_checker import (
    RightsInspectionResult,
    SourcesRepository,
    apply_rights_decision,
    build_ask_permission_message,
    inspect_url_without_download,
    write_credit_file,
)
from core.search_adapters import SearchResult, search_sources
from core.social_downloader import SocialVideoDownloader

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWebEngineCore import QWebEnginePage
    HAS_WEBENGINE = True
except Exception:
    QWebEngineView = None
    QWebEnginePage = object
    HAS_WEBENGINE = False


# =====================================================================
# Background Workers (Non-blocking UI)
# =====================================================================

class InspectLinksWorker(QThread):
    item_checked = Signal(object)  # RightsInspectionResult
    finished_all = Signal(list)

    def __init__(self, urls: List[str], repo: SourcesRepository, parent=None):
        super().__init__(parent)
        self.urls = urls
        self.repo = repo

    def run(self):
        results: List[RightsInspectionResult] = []
        for u in self.urls:
            if self.isInterruptionRequested():
                break
            res = inspect_url_without_download(u, sources_repo=self.repo, probe_metadata=True)
            results.append(res)
            self.item_checked.emit(res)
        self.finished_all.emit(results)


class SearchSourcesWorker(QThread):
    completed = Signal(list, list)

    def __init__(
        self,
        query: str,
        source_filter: str,
        lic_filter: str,
        category: str,
        yt_api_key: str,
        repo: SourcesRepository,
        parent=None,
    ):
        super().__init__(parent)
        self.query = query
        self.source_filter = source_filter
        self.lic_filter = lic_filter
        self.category = category
        self.yt_api_key = yt_api_key
        self.repo = repo

    def run(self):
        items, warnings = search_sources(
            query=self.query,
            source_filter=self.source_filter,
            lic_filter=self.lic_filter,
            category=self.category,
            youtube_api_key=self.yt_api_key,
            sources_repo=self.repo,
        )
        self.completed.emit(items, warnings)


class SiteSimulateWorker(QThread):
    done = Signal(str, dict)

    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self.url = url

    def run(self):
        res = SocialVideoDownloader.simulate_site(self.url)
        self.done.emit(self.url, res)


# =====================================================================
# Approved-Domain Guarded WebEngine Page
# =====================================================================

if HAS_WEBENGINE:
    class ApprovedWebPage(QWebEnginePage):
        external_link_blocked = Signal(QUrl, str)

        def __init__(self, repo: SourcesRepository, parent=None):
            super().__init__(parent)
            self.repo = repo

        def acceptNavigationRequest(self, url: QUrl, nav_type, isMainFrame: bool) -> bool:
            s = url.toString()
            low = s.lower()
            if not isMainFrame or low in ("about:blank", "") or low.startswith(("data:", "chrome-error:")):
                return True
            approved, _mode, _src = self.repo.is_approved_url(s)
            if approved:
                return True
            self.external_link_blocked.emit(url, s)
            return False


# =====================================================================
# Main Download Center Dialog
# =====================================================================

class DownloadCenterDialog(QDialog):
    """
    Studio-grade Download Center integrating Rights Check, 80+ Sources Registry,
    Legal Multi-Source Search, Guarded Built-in Browser, Concurrent Queue & Library Handoff.
    """

    translate_handoff_requested = Signal(dict)  # {"video_path", "subtitle_paths", "rights_record"}

    def __init__(
        self,
        db=None,
        lang: str = "kh",
        output_dir: str = "data/downloads",
        queue_manager: Optional[DownloadQueueManager] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.lang = lang if lang in ("kh", "en") else "kh"
        self.output_dir = str(output_dir)
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)
        self.repo = SourcesRepository()
        self.queue_mgr = queue_manager or DownloadQueueManager(max_concurrent=2, parent=self)

        self._inspected: List[RightsInspectionResult] = []
        self._inspect_worker: Optional[InspectLinksWorker] = None
        self._search_worker: Optional[SearchSourcesWorker] = None
        self._sim_worker: Optional[SiteSimulateWorker] = None
        self._upd_worker: Optional[YTDlpUpdateWorker] = None
        self._current_search_results: List[SearchResult] = []
        self._library_items: List[Dict[str, Any]] = []
        self._selected_category = "All"

        self.setWindowTitle(self._t(
            "📥 មជ្ឈមណ្ឌលទាញយក និងផ្ទៀងផ្ទាត់កម្មសិទ្ធិ (Download Center • 80+ Sites)",
            "📥 Download Center — Search, Browse, Rights Check & Translate (80+ Sites)",
        ))
        self.setMinimumSize(1020, 680)
        self.resize(1140, 740)
        self._apply_studio_theme()
        self._build_ui()
        self._connect_queue_signals()
        self._refresh_runtime_banner()
        self._refresh_queue_table()
        self._refresh_library_table()
        self._check_clipboard_on_open()

    def _t(self, kh: str, en: str) -> str:
        return kh if self.lang == "kh" else en

    def _apply_studio_theme(self):
        # Strictly clean 3-Color Studio Palette (#0F1117 base, #161922 surface, #2563EB accent)
        self.setStyleSheet("""
            QDialog, QWidget {
                background-color: #0F1117;
                color: #F1F5F9;
                font-family: 'Segoe UI', 'Kantumruy Pro', 'Noto Sans Khmer', sans-serif;
                font-size: 11.5px;
            }
            QFrame#StudioCard {
                background-color: #161922;
                border: 1px solid #262B36;
                border-radius: 8px;
            }
            QTabWidget::pane {
                border: 1px solid #262B36;
                background-color: #161922;
                border-radius: 6px;
            }
            QTabBar::tab {
                background-color: #161922;
                color: #94A3B8;
                border: 1px solid #262B36;
                border-bottom: none;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                padding: 7px 14px;
                margin-right: 4px;
                font-weight: 600;
            }
            QTabBar::tab:selected {
                background-color: #2563EB;
                color: #FFFFFF;
                border-color: #2563EB;
            }
            QPlainTextEdit, QLineEdit, QComboBox, QTableWidget {
                background-color: #0F1117;
                color: #F1F5F9;
                border: 1px solid #2C323C;
                border-radius: 6px;
                padding: 5px 8px;
                selection-background-color: #2563EB;
            }
            QHeaderView::section {
                background-color: #161922;
                color: #94A3B8;
                border: none;
                border-bottom: 1px solid #262B36;
                padding: 6px;
                font-weight: 700;
            }
            QPushButton {
                background-color: #161922;
                color: #F1F5F9;
                border: 1px solid #2C323C;
                border-radius: 6px;
                padding: 6px 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                border-color: #2563EB;
                background-color: #1E2430;
            }
            QPushButton:disabled {
                color: #64748B;
                border-color: #1E2430;
                background-color: #0F1117;
            }
            QPushButton#PrimaryBtn {
                background-color: #2563EB;
                color: #FFFFFF;
                border: 1px solid #2563EB;
                font-weight: 700;
            }
            QPushButton#PrimaryBtn:hover {
                background-color: #1D4ED8;
            }
            QPushButton#ChipBtn:checked {
                background-color: #2563EB;
                color: #FFFFFF;
                border-color: #2563EB;
            }
        """)

    # -----------------------------------------------------------------
    # Layout Construction
    # -----------------------------------------------------------------

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Header & Engine Runtime Strip
        hdr = QFrame()
        hdr.setObjectName("StudioCard")
        hdr_l = QHBoxLayout(hdr)
        hdr_l.setContentsMargins(10, 8, 10, 8)
        hdr_l.setSpacing(8)

        title_lbl = QLabel(self._t(
            "📥 Download Center — ស្វែងរក • ពិនិត្យកម្មសិទ្ធិ • ទាញយក • បកប្រែ",
            "📥 Download Center — Search • Rights Gate • Queue • Translate",
        ))
        title_lbl.setStyleSheet("font-size: 13.5px; font-weight: 800; color: #F1F5F9;")
        hdr_l.addWidget(title_lbl)

        self.lbl_runtime = QLabel("Checking yt-dlp / FFmpeg / JS...")
        self.lbl_runtime.setStyleSheet("color: #94A3B8; font-size: 11px;")
        hdr_l.addWidget(self.lbl_runtime, 1)

        self.btn_update_ytdlp = QPushButton("⬆️ Update yt-dlp")
        self.btn_update_ytdlp.clicked.connect(self._on_update_ytdlp)
        hdr_l.addWidget(self.btn_update_ytdlp)

        self.btn_sources_cfg = QPushButton(self._t("📋 បញ្ជី Site (sources.json)", "📋 Sources (sources.json)"))
        self.btn_sources_cfg.clicked.connect(self._open_sources_manager)
        hdr_l.addWidget(self.btn_sources_cfg)

        self.btn_api_key = QPushButton(self._t("🔑 YouTube CC Key", "🔑 YouTube CC Key"))
        self.btn_api_key.clicked.connect(self._configure_youtube_api_key)
        hdr_l.addWidget(self.btn_api_key)

        root.addWidget(hdr)

        # Main Tab Hub
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_paste_tab(), self._t("🔗 បិទភ្ជាប់ Link & ពិនិត្យសិទ្ធិ", "🔗 Paste Link & Rights"))
        self.tabs.addTab(self._build_search_tab(), self._t("🔎 ស្វែងរក (Drama/Anime/3D/AI)", "🔎 Search"))
        self.tabs.addTab(self._build_browser_tab(), self._t("🌐 Browser ក្នុង Tool", "🌐 Browser"))
        self.tabs.addTab(self._build_queue_tab(), self._t("⏬ ជួរទាញយក (Queue)", "⏬ Queue"))
        self.tabs.addTab(self._build_library_tab(), self._t("📚 បណ្ណាល័យ & បកប្រែ (Library)", "📚 Library"))
        root.addWidget(self.tabs, 1)

        # Global bottom Translate-after-download indicator + Close
        foot = QHBoxLayout()
        self.lbl_footer_info = QLabel(self._t(
            "⚖️ គោលការណ៍៖ គ្មានការរំលង DRM/Paywall • ឯកសារដើមមិនត្រូវបានសរសេរជាន់ឡើយ • រក្សាទុក <video>.rights.json",
            "⚖️ Strict Rules: No DRM/login bypass • Originals never overwritten • Saves <video>.rights.json",
        ))
        self.lbl_footer_info.setStyleSheet("color: #94A3B8; font-size: 10.5px;")
        foot.addWidget(self.lbl_footer_info, 1)

        btn_close = QPushButton(self._t("បិទផ្ទាំង (Close)", "Close"))
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

    # -----------------------------------------------------------------
    # Tab 1: Paste Link & Rights Gate
    # -----------------------------------------------------------------

    def _build_paste_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # Top link input bar
        top_row = QHBoxLayout()
        self.lbl_link_count = QLabel(self._t("រកឃើញ: 0 Links", "Detected: 0 Links"))
        self.lbl_link_count.setStyleSheet("color: #3B82F6; font-weight: 700;")
        top_row.addWidget(self.lbl_link_count)
        top_row.addStretch()

        btn_paste = QPushButton(self._t("📋 បិទភ្ជាប់", "📋 Paste"))
        btn_paste.clicked.connect(self._paste_urls)
        top_row.addWidget(btn_paste)

        btn_add_local = QPushButton(self._t("📁 ជ្រើសរើសឯកសារផ្ទាល់ខ្លួន", "📁 Add My Local Video"))
        btn_add_local.clicked.connect(self._add_local_own_video)
        top_row.addWidget(btn_add_local)

        btn_clear = QPushButton(self._t("🧹 សម្អាត", "🧹 Clear"))
        btn_clear.clicked.connect(lambda: self.txt_urls.clear())
        top_row.addWidget(btn_clear)

        self.btn_test_site = QPushButton(self._t("🧪 Test Site (--simulate)", "🧪 Test Site (--simulate)"))
        self.btn_test_site.clicked.connect(self._on_simulate_first_url)
        top_row.addWidget(self.btn_test_site)

        self.btn_check_links = QPushButton(self._t("🔍 ពិនិត្យសិទ្ធិ និងព័ត៌មាន (Check)", "🔍 Check Links (No Download)"))
        self.btn_check_links.setObjectName("PrimaryBtn")
        self.btn_check_links.clicked.connect(self._on_check_links_clicked)
        top_row.addWidget(self.btn_check_links)
        lay.addLayout(top_row)

        self.txt_urls = QPlainTextEdit()
        self.txt_urls.setMaximumHeight(92)
        self.txt_urls.setPlaceholderText(self._t(
            "បិទភ្ជាប់ Link វីដេអូ ១ ឬច្រើននៅទីនេះ (ឧ. Blender Open Movies, Archive.org, Wikimedia, YouTube CC, TikTok/Douyin)...",
            "Paste 1 or more video URLs here (e.g. Blender Video, Archive.org, Wikimedia, YouTube CC, social sites)...",
        ))
        self.txt_urls.textChanged.connect(self._on_urls_changed)
        lay.addWidget(self.txt_urls)

        # Split: Inspected Links Table (Left) + Detailed Rights Decision & Confirmation Card (Right)
        split = QSplitter(Qt.Horizontal)

        self.tbl_checked = QTableWidget(0, 5)
        self.tbl_checked.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_checked.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_checked.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_checked.verticalHeader().setVisible(False)
        self.tbl_checked.setHorizontalHeaderLabels([
            self._t("ចំណងជើង", "Title"),
            self._t("ប្រភព", "Source"),
            self._t("ម្ចាស់", "Owner"),
            self._t("អាជ្ញាប័ណ្ណ", "Licence"),
            self._t("ស្ថានភាព", "Status"),
        ])
        self.tbl_checked.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tbl_checked.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tbl_checked.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.tbl_checked.currentCellChanged.connect(lambda r, _c, _pr, _pc: self._show_inspection_detail(r))
        split.addWidget(self.tbl_checked)

        # Right Detail Card
        det = QFrame()
        det.setObjectName("StudioCard")
        det_v = QVBoxLayout(det)
        det_v.setContentsMargins(10, 10, 10, 10)
        det_v.setSpacing(6)

        self.lbl_det_title = QLabel(self._t("ជ្រើសរើស Link ដើម្បីមើលព័ត៌មានកម្មសិទ្ធិ", "Select a checked link to inspect rights"))
        self.lbl_det_title.setWordWrap(True)
        self.lbl_det_title.setStyleSheet("font-weight: 700; font-size: 12.5px;")
        det_v.addWidget(self.lbl_det_title)

        self.lbl_det_meta = QLabel("")
        self.lbl_det_meta.setWordWrap(True)
        self.lbl_det_meta.setStyleSheet("color: #94A3B8; font-size: 11px;")
        det_v.addWidget(self.lbl_det_meta)

        self.lbl_terms_notice = QLabel("")
        self.lbl_terms_notice.setWordWrap(True)
        self.lbl_terms_notice.setOpenExternalLinks(True)
        self.lbl_terms_notice.setStyleSheet("color: #94A3B8; font-size: 10.5px; background: #0F1117; border: 1px solid #262B36; border-radius: 5px; padding: 6px;")
        self.lbl_terms_notice.setVisible(False)
        det_v.addWidget(self.lbl_terms_notice)

        self.lbl_policy_banner = QLabel("")
        self.lbl_policy_banner.setWordWrap(True)
        self.lbl_policy_banner.setStyleSheet("color: #F1F5F9; font-weight: 600; background: #0F1117; border: 1px solid #2563EB; border-radius: 5px; padding: 6px;")
        self.lbl_policy_banner.setVisible(False)
        det_v.addWidget(self.lbl_policy_banner)

        # Explicit Owner / Written Permission (NEVER auto-checked!)
        self.chk_own_video = QCheckBox(self._t(
            "✓ នេះជាវីដេអូផ្ទាល់ខ្លួនរបស់ខ្ញុំ (My own original video)",
            "✓ This is my own original video / channel upload",
        ))
        self.chk_own_video.toggled.connect(self._on_rights_confirmation_changed)
        det_v.addWidget(self.chk_own_video)

        self.chk_written_perm = QCheckBox(self._t(
            "✓ ខ្ញុំមានការអនុញ្ញាតជាលាយលក្ខណ៍អក្សរពីម្ចាស់ដើម (Written permission)",
            "✓ I have written permission from the copyright owner",
        ))
        self.chk_written_perm.toggled.connect(self._on_rights_confirmation_changed)
        det_v.addWidget(self.chk_written_perm)

        perm_row = QHBoxLayout()
        self.txt_proof_note = QLineEdit()
        self.txt_proof_note.setPlaceholderText(self._t("កំណត់ចំណាំ/អ៊ីមែលអនុញ្ញាត...", "Type permission note or owner credit..."))
        self.txt_proof_note.textChanged.connect(lambda _: self._on_rights_confirmation_changed())
        perm_row.addWidget(self.txt_proof_note, 1)

        self.btn_attach_proof = QPushButton(self._t("📎 ភ្ជាប់ឯកសារ", "📎 Proof"))
        self.btn_attach_proof.clicked.connect(self._browse_proof_file)
        perm_row.addWidget(self.btn_attach_proof)
        det_v.addLayout(perm_row)

        self.lbl_proof_file = QLabel("")
        self.lbl_proof_file.setStyleSheet("color: #94A3B8; font-size: 10px;")
        det_v.addWidget(self.lbl_proof_file)

        # Blocking helpers row (Ask Permission / Approve Domain / View in Browser)
        help_row = QHBoxLayout()
        self.btn_ask_permission = QPushButton(self._t("✉️ ស្នើសុំការអនុញ្ញាត", "✉️ Ask Permission"))
        self.btn_ask_permission.clicked.connect(self._open_ask_permission_dialog)
        help_row.addWidget(self.btn_ask_permission)

        self.btn_approve_domain = QPushButton(self._t("➕ អនុញ្ញាត Site នេះ", "➕ Approve Source"))
        self.btn_approve_domain.clicked.connect(self._approve_selected_domain)
        self.btn_approve_domain.setVisible(False)
        help_row.addWidget(self.btn_approve_domain)

        self.btn_open_ext_browser = QPushButton(self._t("🌐 មើលក្នុង Browser", "🌐 Watch in Browser"))
        self.btn_open_ext_browser.clicked.connect(self._open_selected_in_browser)
        help_row.addWidget(self.btn_open_ext_browser)
        det_v.addLayout(help_row)

        det_v.addStretch()

        # Download options & Enqueue CTA
        opt_row = QHBoxLayout()
        opt_row.addWidget(QLabel(self._t("គុណភាព៖", "Quality:")))
        self.cb_quality = QComboBox()
        self.cb_quality.addItem("Best (MP4 H.264)", "best")
        self.cb_quality.addItem("1080p HD", "1080p")
        self.cb_quality.addItem("720p Fast", "720p")
        self.cb_quality.addItem("Audio Only (.m4a)", "audio")
        opt_row.addWidget(self.cb_quality)

        self.chk_translate_after = QCheckBox(self._t("🚀 បកប្រែភ្លាមក្រោយទាញយក", "🚀 Translate after download"))
        self.chk_translate_after.setChecked(True)
        opt_row.addWidget(self.chk_translate_after, 1)
        det_v.addLayout(opt_row)

        cta_row = QHBoxLayout()
        self.btn_add_selected = QPushButton(self._t("⏬ បន្ថែមចូលជួរទាញយក (Queue)", "⏬ Add Selected to Queue"))
        self.btn_add_selected.setObjectName("PrimaryBtn")
        self.btn_add_selected.setEnabled(False)
        self.btn_add_selected.clicked.connect(self._enqueue_selected)
        cta_row.addWidget(self.btn_add_selected, 1)

        self.btn_add_all_permitted = QPushButton(self._t("⏬ ទាញយកទាំងអស់ដែលអនុញ្ញាត", "⏬ Queue All Permitted"))
        self.btn_add_all_permitted.clicked.connect(self._enqueue_all_permitted)
        cta_row.addWidget(self.btn_add_all_permitted)
        det_v.addLayout(cta_row)

        split.addWidget(det)
        split.setStretchFactor(0, 55)
        split.setStretchFactor(1, 45)
        lay.addWidget(split, 1)
        return w

    # -----------------------------------------------------------------
    # Tab 2: Search (Drama / Anime / 3D Movie / AI Drama)
    # -----------------------------------------------------------------

    def _build_search_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        # Query + Filter Strip
        f_row = QHBoxLayout()
        self.edit_search_q = QLineEdit()
        self.edit_search_q.setPlaceholderText(self._t(
            "វាយពាក្យស្វែងរក (ឧ. Spring Blender, Classic Drama, Animation, Sci-Fi)...",
            "Search keyword (e.g. Blender Spring, short film, animation, sci-fi)...",
        ))
        self.edit_search_q.returnPressed.connect(self._on_search_clicked)
        f_row.addWidget(self.edit_search_q, 2)

        self.cb_search_source = QComboBox()
        self.cb_search_source.addItem(self._t("ប្រភពទាំងអស់ (All Sources)", "All Sources"), "all")
        self.cb_search_source.addItem("Blender Video (Open Movies)", "blender")
        self.cb_search_source.addItem("Internet Archive (Movies)", "archive")
        self.cb_search_source.addItem("Wikimedia Commons (Video)", "wikimedia")
        self.cb_search_source.addItem("YouTube Creative Commons (API Key)", "youtube_cc")
        self.cb_search_source.addItem(self._t("🌐 វេបសាយផ្លូវការ (View Only)", "🌐 Official Streaming (View Only)"), "view_only")
        f_row.addWidget(self.cb_search_source, 1)

        self.cb_search_lic = QComboBox()
        self.cb_search_lic.addItem(self._t("អាជ្ញាប័ណ្ណទាំងអស់", "All Licences"), "all")
        self.cb_search_lic.addItem("Public Domain / CC0", "pd_cc0")
        self.cb_search_lic.addItem("CC BY / CC BY-SA", "cc_by_sa")
        self.cb_search_lic.addItem("NC Allowed (Non-Commercial)", "nc_allowed")
        f_row.addWidget(self.cb_search_lic, 1)

        self.btn_search_go = QPushButton(self._t("🔎 ស្វែងរក", "🔎 Search"))
        self.btn_search_go.setObjectName("PrimaryBtn")
        self.btn_search_go.clicked.connect(self._on_search_clicked)
        f_row.addWidget(self.btn_search_go)
        lay.addLayout(f_row)

        # Category Chips (Drama, Anime, 3D Movie, AI Drama)
        chip_row = QHBoxLayout()
        chip_row.addWidget(QLabel(self._t("ប្រភេទ៖", "Categories:")))
        self._cat_chips: Dict[str, QPushButton] = {}
        for cat_key, cat_lbl in (
            ("All", self._t("ទាំងអស់ (All)", "All")),
            ("Drama", "🎭 Drama"),
            ("Anime", "⛩️ Anime"),
            ("3D Movie", "🧊 3D Movie"),
            ("AI Drama", "🤖 AI Drama"),
        ):
            btn = QPushButton(cat_lbl)
            btn.setObjectName("ChipBtn")
            btn.setCheckable(True)
            btn.setChecked(cat_key == "All")
            btn.clicked.connect(lambda _=False, ck=cat_key: self._select_category_chip(ck))
            self._cat_chips[cat_key] = btn
            chip_row.addWidget(btn)
        chip_row.addStretch()
        lay.addLayout(chip_row)

        self.lbl_search_status = QLabel("")
        self.lbl_search_status.setStyleSheet("color: #94A3B8; font-size: 11px;")
        lay.addWidget(self.lbl_search_status)

        self.tbl_search = QTableWidget(0, 6)
        self.tbl_search.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_search.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_search.verticalHeader().setVisible(False)
        self.tbl_search.verticalHeader().setDefaultSectionSize(44)
        self.tbl_search.setHorizontalHeaderLabels([
            self._t("ចំណងជើង", "Title"),
            self._t("ម្ចាស់ / ប្រភព", "Owner / Source"),
            self._t("រយៈពេល", "Length"),
            self._t("អាជ្ញាប័ណ្ណ", "Licence Badge"),
            self._t("ប្រភេទ", "Category"),
            self._t("សកម្មភាព", "Action"),
        ])
        self.tbl_search.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tbl_search.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_search, 1)
        return w

    # -----------------------------------------------------------------
    # Tab 3: Built-in WebEngine Browser
    # -----------------------------------------------------------------

    def _build_browser_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        nav = QHBoxLayout()
        self.btn_br_back = QPushButton("◀")
        self.btn_br_fwd = QPushButton("▶")
        self.btn_br_reload = QPushButton("🔄")
        self.edit_br_url = QLineEdit("https://video.blender.org")
        self.btn_br_go = QPushButton(self._t("ទៅ", "Go"))
        self.btn_br_open_ext = QPushButton(self._t("🌐 បើកក្នុង Browser ក្រៅ", "🌐 Open in External Browser"))
        self.btn_br_check_video = QPushButton(self._t("🔍 ពិនិត្យវីដេអូនេះ", "🔍 Check This Video"))
        self.btn_br_check_video.setObjectName("PrimaryBtn")

        for b in (self.btn_br_back, self.btn_br_fwd, self.btn_br_reload):
            b.setFixedWidth(34)
            nav.addWidget(b)
        nav.addWidget(self.edit_br_url, 1)
        nav.addWidget(self.btn_br_go)
        nav.addWidget(self.btn_br_open_ext)
        nav.addWidget(self.btn_br_check_video)
        lay.addLayout(nav)

        # Quick Approved Bookmarks Strip
        bm = QHBoxLayout()
        bm.addWidget(QLabel(self._t("ប្រភពអនុញ្ញាត៖", "Approved:")))
        for label, url in (
            ("Blender Video", "https://video.blender.org"),
            ("Blender Studio", "https://studio.blender.org/films/"),
            ("Internet Archive", "https://archive.org/details/movies"),
            ("Wikimedia Commons", "https://commons.wikimedia.org/wiki/Main_Page"),
            ("Viki (View Only)", "https://www.viki.com"),
            ("WeTV (View Only)", "https://wetv.vip"),
        ):
            b = QPushButton(label)
            b.setStyleSheet("padding: 3px 8px; font-size: 10.5px;")
            b.clicked.connect(lambda _=False, u=url: self._navigate_browser(u))
            bm.addWidget(b)
        bm.addStretch()
        lay.addLayout(bm)

        # Codec warning banner (revealed automatically if WebEngine lacks H.264/AAC playback)
        self.banner_codec = QFrame()
        self.banner_codec.setObjectName("StudioCard")
        bc_l = QHBoxLayout(self.banner_codec)
        bc_l.setContentsMargins(8, 6, 8, 6)
        self.lbl_codec_warn = QLabel(self._t(
            "⚠️ Built-in Browser ប្រហែលមិនគាំទ្រ Codec វីដេអូ H.264 លើទំព័រនេះទេ — ចុច 'Open in External Browser' ដើម្បីមើល ឬ 'Check This Video'។",
            "⚠️ Standard PySide6 WebEngine lacks proprietary H.264 playback on some pages. Use 'Open in External Browser' to watch or 'Check This Video' to inspect metadata.",
        ))
        self.lbl_codec_warn.setWordWrap(True)
        bc_l.addWidget(self.lbl_codec_warn, 1)
        btn_ext_fallback = QPushButton(self._t("🌐 Open in Browser", "🌐 Open in Browser"))
        btn_ext_fallback.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.edit_br_url.text().strip())))
        bc_l.addWidget(btn_ext_fallback)
        self.banner_codec.setVisible(False)
        lay.addWidget(self.banner_codec)

        can_webengine = bool(HAS_WEBENGINE and (QApplication.instance() is None or QApplication.testAttribute(Qt.AA_ShareOpenGLContexts)))
        if can_webengine:
            self.web_view = QWebEngineView()
            self.web_page = ApprovedWebPage(self.repo, parent=self.web_view)
            self.web_view.setPage(self.web_page)
            self.web_page.external_link_blocked.connect(self._on_browser_unapproved_url)
            self.web_view.urlChanged.connect(lambda u: self.edit_br_url.setText(u.toString()))
            self.web_view.loadFinished.connect(self._on_browser_load_finished)
            self.btn_br_back.clicked.connect(self.web_view.back)
            self.btn_br_fwd.clicked.connect(self.web_view.forward)
            self.btn_br_reload.clicked.connect(self.web_view.reload)
            self.btn_br_go.clicked.connect(lambda: self._navigate_browser(self.edit_br_url.text()))
            self.edit_br_url.returnPressed.connect(lambda: self._navigate_browser(self.edit_br_url.text()))
            self.web_view.setUrl(QUrl("https://video.blender.org"))
            lay.addWidget(self.web_view, 1)
        else:
            self.web_view = None
            fallback = QFrame()
            fallback.setObjectName("StudioCard")
            fl = QVBoxLayout(fallback)
            fl.setAlignment(Qt.AlignCenter)
            fl.addWidget(QLabel(self._t(
                "QtWebEngineWidgets មិនដំណើរការក្នុង environment នេះទេ។ ចុច 'Open in External Browser' រួចប្រើ 'Check This Video'។",
                "QtWebEngineWidgets is unavailable in this environment. Click 'Open in External Browser' or use 'Check This Video'.",
            )))
            lay.addWidget(fallback, 1)

        self.btn_br_open_ext.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.edit_br_url.text().strip())))
        self.btn_br_check_video.clicked.connect(self._check_browser_current_url)
        return w

    # -----------------------------------------------------------------
    # Tab 4: Queue
    # -----------------------------------------------------------------

    def _build_queue_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        bar.addWidget(QLabel(self._t("⏳ ល្បឿនទាញយកព្រមគ្នា៖ 2 ឯកសារ (សុវត្ថិភាពលើកុំព្យូទ័រទាប)", "⏳ Concurrent Workers: 2 (Low-Spec Safe)")))
        bar.addStretch()
        btn_clear_done = QPushButton(self._t("🧹 សម្អាតជួរដែលរួចរាល់", "🧹 Clear Finished"))
        btn_clear_done.clicked.connect(self._clear_finished_queue)
        bar.addWidget(btn_clear_done)
        lay.addLayout(bar)

        self.tbl_queue = QTableWidget(0, 7)
        self.tbl_queue.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_queue.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_queue.verticalHeader().setVisible(False)
        self.tbl_queue.setHorizontalHeaderLabels([
            self._t("ចំណងជើង", "Title"),
            self._t("ប្រភព", "Source"),
            self._t("អាជ្ញាប័ណ្ណ", "Licence"),
            self._t("កម្រិត", "Quality"),
            self._t("ភាគរយ / ល្បឿន", "Progress / Speed"),
            self._t("ស្ថានភាព", "Status / Error"),
            self._t("បញ្ជា", "Controls"),
        ])
        self.tbl_queue.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tbl_queue.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.tbl_queue.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_queue, 1)
        return w

    # -----------------------------------------------------------------
    # Tab 5: Library
    # -----------------------------------------------------------------

    def _build_library_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        self.lbl_lib_dir = QLabel(f"📁 {Path(self.output_dir).resolve()}")
        self.lbl_lib_dir.setStyleSheet("color: #94A3B8; font-size: 11px;")
        bar.addWidget(self.lbl_lib_dir, 1)

        btn_open_dir = QPushButton(self._t("📂 បើកថតឯកសារ", "📂 Open Folder"))
        btn_open_dir.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self.output_dir).resolve()))))
        bar.addWidget(btn_open_dir)

        btn_refresh = QPushButton(self._t("🔄 ផ្ទុកឡើងវិញ", "🔄 Refresh"))
        btn_refresh.clicked.connect(self._refresh_library_table)
        bar.addWidget(btn_refresh)
        lay.addLayout(bar)

        self.tbl_library = QTableWidget(0, 6)
        self.tbl_library.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_library.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_library.verticalHeader().setVisible(False)
        self.tbl_library.verticalHeader().setDefaultSectionSize(42)
        self.tbl_library.setHorizontalHeaderLabels([
            self._t("ឯកសារ / ចំណងជើង", "File / Title"),
            self._t("ម្ចាស់ដើម", "Owner"),
            self._t("អាជ្ញាប័ណ្ណ", "Licence"),
            self._t("Subtitle ដើម", "Subtitles"),
            self._t("ទំហំ", "Size"),
            self._t("បកប្រែ", "Action"),
        ])
        self.tbl_library.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tbl_library.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_library, 1)
        return w

    # -----------------------------------------------------------------
    # Runtime Health & Top Controls
    # -----------------------------------------------------------------

    def _refresh_runtime_banner(self):
        info = DependencyChecker.check_download_runtime()
        yt_txt = f"yt-dlp {info['yt_dlp']['version']}" if info["yt_dlp"]["ok"] else "yt-dlp MISSING"
        ff_txt = "FFmpeg OK" if info["ffmpeg"]["ok"] else "FFmpeg MISSING"
        js_txt = f"JS:{info['js_runtime']['name']}" if info["js_runtime"]["ok"] else "JS Runtime Missing (Node/Deno)"
        self.lbl_runtime.setText(f"[{yt_txt} • {ff_txt} • {js_txt}]")
        if info["fixes"]:
            self.lbl_runtime.setToolTip("\n".join(info["fixes"]))
            self.lbl_runtime.setStyleSheet("color: #F1F5F9; font-size: 11px;")
        else:
            self.lbl_runtime.setStyleSheet("color: #3B82F6; font-size: 11px; font-weight: 600;")

    def _on_update_ytdlp(self):
        if self._upd_worker and self._upd_worker.isRunning():
            return
        self.btn_update_ytdlp.setEnabled(False)
        self.btn_update_ytdlp.setText("⏳ Updating...")
        self._upd_worker = YTDlpUpdateWorker(self)
        self._upd_worker.finished_signal.connect(self._on_ytdlp_updated)
        self._upd_worker.start()

    def _on_ytdlp_updated(self, ok: bool, msg: str):
        self.btn_update_ytdlp.setEnabled(True)
        self.btn_update_ytdlp.setText("⬆️ Update yt-dlp")
        self._refresh_runtime_banner()
        if ok:
            QMessageBox.information(self, "yt-dlp", msg)
        else:
            QMessageBox.warning(self, "yt-dlp", msg)

    def _configure_youtube_api_key(self):
        cur = self._get_youtube_api_key()
        key, ok = QInputDialog.getText(
            self,
            "YouTube Data API v3 Key",
            self._t(
                "បញ្ចូល YouTube Data API v3 Key ផ្ទាល់ខ្លួនរបស់អ្នក (រក្សាទុកក្នុងកុំព្យូទ័រ local ប៉ុណ្ណោះ; daily quota applies):",
                "Enter your own YouTube Data API v3 Key (saved locally only; daily quota limits apply):",
            ),
            QLineEdit.Password,
            cur,
        )
        if ok:
            clean = key.strip()
            if self.db is not None:
                self.db.set_setting("youtube_api_key", clean)
            QMessageBox.information(
                self, "API Key",
                self._t("បានរក្សាទុក Key ក្នុងម៉ាស៊ីនរួចរាល់ (មិនផ្សព្វផ្សាយឬ log ឡើយ)។", "Saved API key locally.")
            )

    def _get_youtube_api_key(self) -> str:
        if self.db is not None:
            return str(self.db.get_setting("youtube_api_key", "") or "").strip()
        return ""

    def _open_sources_manager(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(self._t("📋 បញ្ជីប្រភពអនុញ្ញាត (config/sources.json)", "📋 Approved Sources (config/sources.json)"))
        dlg.resize(780, 480)
        dlg.setStyleSheet(self.styleSheet())
        v = QVBoxLayout(dlg)

        sources = self.repo.load_sources()
        tbl = QTableWidget(len(sources), 5)
        tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        tbl.verticalHeader().setVisible(False)
        tbl.setHorizontalHeaderLabels(["Name", "Domain", "Mode", "Categories", "Last Tested"])
        tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for r, s in enumerate(sources):
            tbl.setItem(r, 0, QTableWidgetItem(str(s.get("name") or "")))
            tbl.setItem(r, 1, QTableWidgetItem(str(s.get("domain") or "")))
            tbl.setItem(r, 2, QTableWidgetItem(str(s.get("mode") or "")))
            tbl.setItem(r, 3, QTableWidgetItem(", ".join(s.get("categories") or [])))
            tbl.setItem(r, 4, QTableWidgetItem(str(s.get("last_tested") or "Not tested")))
        v.addWidget(tbl, 1)

        row = QHBoxLayout()
        btn_add = QPushButton(self._t("➕ បន្ថែម Site ដោយមានហេតុផល", "➕ Add Source with Reason"))
        def _do_add():
            dom, ok1 = QInputDialog.getText(dlg, "Add Source", "Domain (e.g. mychannel.example.org):")
            if not ok1 or not dom.strip():
                return
            reason, ok2 = QInputDialog.getText(dlg, "Reason Required", "Reason / licence justification:")
            if not ok2 or not reason.strip():
                QMessageBox.warning(dlg, "Required", "A reason is required to approve a new domain.")
                return
            mode_choice, ok3 = QInputDialog.getItem(dlg, "Mode", "Access mode:", ["view_only", "download"], 0, False)
            if not ok3:
                return
            try:
                self.repo.add_custom_source(dom.strip(), dom.strip(), ["Drama", "General"], reason.strip(), mode=mode_choice)
                dlg.accept()
                self._open_sources_manager()
            except Exception as e:
                QMessageBox.warning(dlg, "Error", str(e))
        btn_add.clicked.connect(_do_add)
        row.addWidget(btn_add)
        row.addStretch()
        btn_c = QPushButton("OK")
        btn_c.clicked.connect(dlg.accept)
        row.addWidget(btn_c)
        v.addLayout(row)
        dlg.exec()

    # -----------------------------------------------------------------
    # Tab 1 Actions
    # -----------------------------------------------------------------

    def _check_clipboard_on_open(self):
        try:
            txt = QApplication.clipboard().text()
        except Exception:
            txt = ""
        if txt and ("http://" in txt or "https://" in txt):
            urls = SocialVideoDownloader.extract_urls(txt, max_count=50)
            if urls:
                self.txt_urls.setPlainText("\n".join(urls))

    def _paste_urls(self):
        txt = QApplication.clipboard().text()
        if not txt:
            return
        urls = SocialVideoDownloader.extract_urls(txt, max_count=50)
        cur = self.txt_urls.toPlainText().strip()
        add_s = "\n".join(urls) if urls else txt.strip()
        self.txt_urls.setPlainText(f"{cur}\n{add_s}" if cur else add_s)

    def _add_local_own_video(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            self._t("ជ្រើសរើសវីដេអូផ្ទាល់ខ្លួន", "Select Your Own Video File(s)"),
            "",
            "Videos (*.mp4 *.mkv *.mov *.avi *.webm)",
        )
        if not files:
            return
        for fp in files:
            res = RightsInspectionResult(
                url=str(Path(fp).resolve()),
                domain="local",
                approved_source=True,
                source_name="My Own Files & Channels",
                source_mode="download",
                title=Path(fp).stem,
                owner="Me",
                licence_code="own",
            )
            apply_rights_decision(res, user_confirmed_own=False)
            # Keep user_confirmed_own UNCHECKED by default until user ticks it in panel!
            self._inspected.append(res)
        self._reload_checked_table()
        if self._inspected:
            self.tbl_checked.selectRow(len(self._inspected) - 1)

    def _on_urls_changed(self):
        urls = SocialVideoDownloader.extract_urls(self.txt_urls.toPlainText(), max_count=50)
        self.lbl_link_count.setText(self._t(f"រកឃើញ: {len(urls)} Links", f"Detected: {len(urls)} Links"))

    def _on_simulate_first_url(self):
        urls = SocialVideoDownloader.extract_urls(self.txt_urls.toPlainText(), max_count=1)
        if not urls:
            QMessageBox.information(self, "Test Site", self._t("សូមបញ្ចូល Link ១ ជាមុនសិន។", "Paste at least one URL first."))
            return
        if self._sim_worker and self._sim_worker.isRunning():
            return
        self.btn_test_site.setEnabled(False)
        self.btn_test_site.setText("⏳ Testing...")
        self._sim_worker = SiteSimulateWorker(urls[0], parent=self)
        self._sim_worker.done.connect(self._on_simulate_finished)
        self._sim_worker.start()

    def _on_simulate_finished(self, url: str, res: dict):
        self.btn_test_site.setEnabled(True)
        self.btn_test_site.setText(self._t("🧪 Test Site (--simulate)", "🧪 Test Site (--simulate)"))
        if res.get("ok"):
            self.repo.mark_tested(url)
            QMessageBox.information(
                self, "Site Test Passed (--simulate)",
                f"✅ Extractor: {res.get('extractor')}\nTitle: {res.get('title')}\n\nRecorded last_tested in config/sources.json.",
            )
        else:
            QMessageBox.warning(self, "Site Test Failed", f"⚠️ --simulate failed:\n{res.get('error')}")

    def _on_check_links_clicked(self):
        urls = SocialVideoDownloader.extract_urls(self.txt_urls.toPlainText(), max_count=50)
        if not urls:
            QMessageBox.warning(self, self._t("គ្មាន Link", "No URL"), self._t("សូមបញ្ចូល Link យ៉ាងតិច ១។", "Please enter at least one URL."))
            return
        self._start_link_inspection(urls)

    def _start_link_inspection(self, urls: List[str]):
        if self._inspect_worker and self._inspect_worker.isRunning():
            return
        self._inspected = []
        self.tbl_checked.setRowCount(0)
        self.btn_check_links.setEnabled(False)
        self.btn_check_links.setText("⏳ Checking Rights...")
        self._inspect_worker = InspectLinksWorker(urls, self.repo, parent=self)
        self._inspect_worker.item_checked.connect(self._on_single_item_checked)
        self._inspect_worker.finished_all.connect(self._on_all_items_checked)
        self._inspect_worker.start()

    def _on_single_item_checked(self, res: RightsInspectionResult):
        self._inspected.append(res)
        self._reload_checked_table()
        if self.tbl_checked.rowCount() == 1:
            self.tbl_checked.selectRow(0)

    def _on_all_items_checked(self, _results: list):
        self.btn_check_links.setEnabled(True)
        self.btn_check_links.setText(self._t("🔍 ពិនិត្យសិទ្ធិ និងព័ត៌មាន (Check)", "🔍 Check Links (No Download)"))
        if self._inspected and self.tbl_checked.currentRow() < 0:
            self.tbl_checked.selectRow(0)

    def _reload_checked_table(self):
        self.tbl_checked.setRowCount(len(self._inspected))
        for r, item in enumerate(self._inspected):
            st_txt = (
                "⛔ View Only" if item.source_mode == "view_only"
                else ("⛔ DRM/Paid" if (item.has_drm_or_paid or item.has_access_restriction)
                      else ("⛔ Unapproved" if not item.approved_source
                            else ("✅ Allowed" if item.allow_download else "🔒 Blocked")))
            )
            self.tbl_checked.setItem(r, 0, QTableWidgetItem(item.title or item.url[:48]))
            self.tbl_checked.setItem(r, 1, QTableWidgetItem(item.source_name or item.domain))
            self.tbl_checked.setItem(r, 2, QTableWidgetItem(item.owner or "-"))
            self.tbl_checked.setItem(r, 3, QTableWidgetItem(item.licence_label))
            self.tbl_checked.setItem(r, 4, QTableWidgetItem(st_txt))

    def _selected_inspection(self) -> Optional[RightsInspectionResult]:
        r = self.tbl_checked.currentRow()
        if 0 <= r < len(self._inspected):
            return self._inspected[r]
        return None

    def _show_inspection_detail(self, row: int):
        if not (0 <= row < len(self._inspected)):
            return
        item = self._inspected[row]

        for cb in (self.chk_own_video, self.chk_written_perm):
            cb.blockSignals(True)
        self.chk_own_video.setChecked(item.user_confirmed_own)
        self.chk_written_perm.setChecked(item.user_confirmed_permission)
        self.txt_proof_note.blockSignals(True)
        self.txt_proof_note.setText(item.proof_note)
        self.txt_proof_note.blockSignals(False)
        for cb in (self.chk_own_video, self.chk_written_perm):
            cb.blockSignals(False)

        self.lbl_proof_file.setText(f"Proof: {Path(item.proof_file).name}" if item.proof_file else "")
        self.lbl_det_title.setText(item.title or item.url)

        dur_s = f"{item.duration_sec // 60}:{item.duration_sec % 60:02d}" if item.duration_sec else "--:--"
        subs_s = ", ".join(item.available_subtitles[:5]) if item.available_subtitles else "None detected"
        self.lbl_det_meta.setText(
            f"Source: {item.source_name or item.domain} ({item.domain}) • Owner: {item.owner or '-'} • Length: {dur_s}\n"
            f"Licence: {item.licence_label} • Subtitles: {subs_s}"
        )

        if item.terms_url or item.source_note:
            link_html = f" <a href='{item.terms_url}' style='color:#3B82F6;'>Terms of Service</a>" if item.terms_url else ""
            self.lbl_terms_notice.setText(
                f"⚠️ Platform notice: Terms may forbid downloading even when the creator agrees — prefer asking the creator for the original file.{link_html}"
                + (f"\nNote: {item.source_note}" if item.source_note else "")
            )
            self.lbl_terms_notice.setVisible(True)
        else:
            self.lbl_terms_notice.setVisible(False)

        if item.blocked_reason:
            self.lbl_policy_banner.setText(f"⛔ {item.blocked_reason}")
        else:
            self.lbl_policy_banner.setText(
                f"✅ {item.policy_notes}\n"
                f"Translate: {item.translate_policy} • Share/Export: {item.export_policy}"
            )
        self.lbl_policy_banner.setVisible(True)

        self.btn_approve_domain.setVisible(not item.approved_source)
        can_dl = bool(item.allow_download)
        self.btn_add_selected.setEnabled(can_dl)
        self.chk_translate_after.setEnabled(item.translate_policy != "no")
        if item.translate_policy == "no":
            self.chk_translate_after.setChecked(False)

    def _on_rights_confirmation_changed(self):
        item = self._selected_inspection()
        if not item:
            return
        apply_rights_decision(
            item,
            user_confirmed_own=self.chk_own_video.isChecked(),
            user_confirmed_permission=self.chk_written_perm.isChecked(),
            proof_note=self.txt_proof_note.text(),
            proof_file=item.proof_file,
        )
        r = self.tbl_checked.currentRow()
        self._reload_checked_table()
        if r >= 0:
            self.tbl_checked.selectRow(r)
        self._show_inspection_detail(r)

    def _browse_proof_file(self):
        item = self._selected_inspection()
        if not item:
            return
        fp, _ = QFileDialog.getOpenFileName(self, "Select Permission Proof (PDF/TXT/Image)", "", "All Files (*.*)")
        if fp:
            item.proof_file = fp
            self._on_rights_confirmation_changed()

    def _open_ask_permission_dialog(self):
        item = self._selected_inspection()
        url = item.url if item else (self.txt_urls.toPlainText().splitlines()[0] if self.txt_urls.toPlainText().strip() else "")
        title = item.title if item else ""
        owner = item.owner if item else ""
        msg = build_ask_permission_message(url=url, title=title, owner=owner)

        dlg = QDialog(self)
        dlg.setWindowTitle(self._t("✉️ ស្នើសុំការអនុញ្ញាតពីម្ចាស់វីដេអូ", "✉️ Ask Permission (EN + KH)"))
        dlg.resize(560, 380)
        dlg.setStyleSheet(self.styleSheet())
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(self._t(
            "ចម្លងសារនេះហើយផ្ញើទៅម្ចាស់វីដេអូដោយផ្ទាល់ (Tool មិនផ្ញើជំនួសទេ)៖",
            "Copy this message and send it directly to the video owner yourself:",
        )))
        ed = QPlainTextEdit(msg)
        v.addWidget(ed, 1)
        row = QHBoxLayout()
        row.addStretch()
        btn_cp = QPushButton(self._t("📋 ចម្លង (Copy)", "📋 Copy Message"))
        btn_cp.setObjectName("PrimaryBtn")
        btn_cp.clicked.connect(lambda: (QApplication.clipboard().setText(ed.toPlainText()), dlg.accept()))
        row.addWidget(btn_cp)
        dlg.exec()

    def _approve_selected_domain(self):
        item = self._selected_inspection()
        if not item:
            return
        reason, ok = QInputDialog.getText(
            self, "Approve Source",
            f"Enter reason for adding '{item.domain}' to config/sources.json:"
        )
        if not ok or not reason.strip():
            return
        self.repo.add_custom_source(item.domain, item.domain, ["Drama", "General"], reason.strip(), mode="download")
        item.approved_source = True
        item.source_mode = "download"
        item.source_name = item.domain
        apply_rights_decision(
            item,
            user_confirmed_own=item.user_confirmed_own,
            user_confirmed_permission=item.user_confirmed_permission,
            proof_note=item.proof_note,
            proof_file=item.proof_file,
        )
        self._reload_checked_table()
        self._show_inspection_detail(self.tbl_checked.currentRow())

    def _open_selected_in_browser(self):
        item = self._selected_inspection()
        if not item:
            return
        self.tabs.setCurrentIndex(2)
        self._navigate_browser(item.url)

    def _enqueue_selected(self):
        item = self._selected_inspection()
        if not item:
            return
        try:
            self.queue_mgr.enqueue_from_rights(
                item,
                output_dir=self.output_dir,
                quality=self.cb_quality.currentData() or "best",
                translate_after=self.chk_translate_after.isChecked(),
            )
            self.tabs.setCurrentIndex(3)
        except Exception as e:
            QMessageBox.warning(self, "Rights Check", str(e))

    def _enqueue_all_permitted(self):
        added = 0
        for item in self._inspected:
            if item.allow_download:
                try:
                    self.queue_mgr.enqueue_from_rights(
                        item,
                        output_dir=self.output_dir,
                        quality=self.cb_quality.currentData() or "best",
                        translate_after=self.chk_translate_after.isChecked(),
                    )
                    added += 1
                except Exception:
                    pass
        if added:
            self.tabs.setCurrentIndex(3)
        else:
            QMessageBox.information(self, "Queue", self._t("មិនមាន Link ដែលអនុញ្ញាតឲ្យទាញយកទេ។", "No permitted links ready to queue."))

    # -----------------------------------------------------------------
    # Tab 2: Search Actions
    # -----------------------------------------------------------------

    def _select_category_chip(self, cat_key: str):
        self._selected_category = cat_key
        for k, btn in self._cat_chips.items():
            btn.setChecked(k == cat_key)
        self._on_search_clicked()

    def _on_search_clicked(self):
        if self._search_worker and self._search_worker.isRunning():
            return
        self.btn_search_go.setEnabled(False)
        self.lbl_search_status.setText("⏳ Searching official APIs...")
        self._search_worker = SearchSourcesWorker(
            query=self.edit_search_q.text().strip(),
            source_filter=self.cb_search_source.currentData() or "all",
            lic_filter=self.cb_search_lic.currentData() or "all",
            category=self._selected_category,
            yt_api_key=self._get_youtube_api_key(),
            repo=self.repo,
            parent=self,
        )
        self._search_worker.completed.connect(self._on_search_completed)
        self._search_worker.start()

    def _on_search_completed(self, items: List[SearchResult], warnings: List[str]):
        self.btn_search_go.setEnabled(True)
        self._current_search_results = items
        warn_s = (" | " + " ; ".join(warnings)) if warnings else ""
        self.lbl_search_status.setText(f"Found {len(items)} results{warn_s}")

        self.tbl_search.setRowCount(len(items))
        for r, it in enumerate(items):
            self.tbl_search.setItem(r, 0, QTableWidgetItem(it.title))
            self.tbl_search.setItem(r, 1, QTableWidgetItem(f"{it.owner} ({it.source_name})"))
            self.tbl_search.setItem(r, 2, QTableWidgetItem(it.formatted_duration()))
            self.tbl_search.setItem(r, 3, QTableWidgetItem(it.licence_label))
            self.tbl_search.setItem(r, 4, QTableWidgetItem(it.category))

            if it.mode == "view_only":
                btn = QPushButton(self._t("🌐 មើលប៉ុណ្ណោះ", "🌐 Watch Only"))
                btn.clicked.connect(lambda _=False, u=it.url: (self.tabs.setCurrentIndex(2), self._navigate_browser(u)))
            else:
                btn = QPushButton(self._t("🔍 ពិនិត្យ/ទាញយក", "🔍 Check / Queue"))
                btn.setObjectName("PrimaryBtn")
                btn.clicked.connect(lambda _=False, res=it: self._inspect_search_result(res))
            self.tbl_search.setCellWidget(r, 5, btn)

    def _inspect_search_result(self, sr: SearchResult):
        self.txt_urls.setPlainText(sr.url)
        self.tabs.setCurrentIndex(0)
        self._start_link_inspection([sr.url])

    # -----------------------------------------------------------------
    # Tab 3: Browser Actions
    # -----------------------------------------------------------------

    def _navigate_browser(self, raw_url: str):
        u_txt = (raw_url or "").strip()
        if not u_txt:
            return
        if "://" not in u_txt:
            u_txt = "https://" + u_txt
        approved, _mode, _src = self.repo.is_approved_url(u_txt)
        if not approved:
            self._on_browser_unapproved_url(QUrl(u_txt), u_txt)
            return
        if self.web_view is not None:
            self.banner_codec.setVisible(False)
            self.web_view.setUrl(QUrl(u_txt))
        else:
            self.edit_br_url.setText(u_txt)
            QDesktopServices.openUrl(QUrl(u_txt))

    def _on_browser_unapproved_url(self, qurl: QUrl, url_str: str):
        dom = self.repo.find_source_for_url(url_str)
        if dom:
            return
        ans = QMessageBox.question(
            self,
            self._t("ប្រភពក្រៅបញ្ជីអនុញ្ញាត", "Unapproved Domain"),
            self._t(
                f"គេហទំព័រនេះ ({url_str[:65]}) មិនមានក្នុងបញ្ជីអនុញ្ញាត config/sources.json ទេ។\nតើអ្នកចង់បើកវានៅក្នុង Browser ធម្មតារបស់កុំព្យូទ័រឬ?",
                f"This domain ({url_str[:65]}) is not in config/sources.json.\nOpen it in your normal external browser?",
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if ans == QMessageBox.Yes:
            QDesktopServices.openUrl(qurl)

    def _on_browser_load_finished(self, ok: bool):
        if not ok or self.web_view is None:
            return
        js = "(function(){var v=document.createElement('video'); return v && v.canPlayType ? v.canPlayType('video/mp4; codecs=\"avc1.42E01E, mp4a.40.2\"') : '';})()"
        self.web_view.page().runJavaScript(js, self._on_codec_probe_result)

    def _on_codec_probe_result(self, can_play: Any):
        supported = bool(str(can_play or "").strip())
        self.banner_codec.setVisible(not supported)

    def _check_browser_current_url(self):
        cur_url = self.web_view.url().toString() if self.web_view is not None else self.edit_br_url.text().strip()
        if not cur_url or cur_url.startswith("about:"):
            return
        self.txt_urls.setPlainText(cur_url)
        self.tabs.setCurrentIndex(0)
        self._start_link_inspection([cur_url])

    # -----------------------------------------------------------------
    # Tab 4 & 5: Queue + Library Synchronization
    # -----------------------------------------------------------------

    def _connect_queue_signals(self):
        self.queue_mgr.task_added.connect(lambda _: self._refresh_queue_table())
        self.queue_mgr.task_updated.connect(lambda _: self._refresh_queue_table())
        self.queue_mgr.task_completed.connect(lambda _: (self._refresh_queue_table(), self._refresh_library_table()))
        self.queue_mgr.task_failed.connect(lambda _tid, _err: self._refresh_queue_table())
        self.queue_mgr.library_changed.connect(self._refresh_library_table)
        self.queue_mgr.translate_requested.connect(self._on_queue_translate_requested)

    def _on_queue_translate_requested(self, payload: dict):
        self.translate_handoff_requested.emit(payload)
        if self.isVisible():
            self.accept()

    def _clear_finished_queue(self):
        self.queue_mgr.clear_finished()
        self._refresh_queue_table()

    def _refresh_queue_table(self):
        tasks = self.queue_mgr.tasks
        self.tbl_queue.setRowCount(len(tasks))
        for r, t in enumerate(tasks):
            self.tbl_queue.setItem(r, 0, QTableWidgetItem(t.title))
            self.tbl_queue.setItem(r, 1, QTableWidgetItem(t.source_domain))
            self.tbl_queue.setItem(r, 2, QTableWidgetItem(t.licence_label))
            self.tbl_queue.setItem(r, 3, QTableWidgetItem(t.quality))

            spd_mb = round((t.speed_bytes or 0.0) / (1024 * 1024), 2)
            prog_s = f"{t.percent:.1f}% ({spd_mb} MB/s)" if t.status == "downloading" else f"{t.percent:.1f}%"
            self.tbl_queue.setItem(r, 4, QTableWidgetItem(prog_s))
            self.tbl_queue.setItem(r, 5, QTableWidgetItem(f"{t.status}: {t.error_message}" if t.error_message else t.status))

            cell = QWidget()
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(2, 2, 2, 2)
            cl.setSpacing(4)
            if t.status in ("downloading", "queued"):
                bp = QPushButton("⏸")
                bp.setFixedWidth(28)
                bp.setToolTip("Pause")
                bp.clicked.connect(lambda _=False, tid=t.task_id: self.queue_mgr.pause_task(tid))
                cl.addWidget(bp)
                bc = QPushButton("✕")
                bc.setFixedWidth(28)
                bc.setToolTip("Cancel")
                bc.clicked.connect(lambda _=False, tid=t.task_id: self.queue_mgr.cancel_task(tid))
                cl.addWidget(bc)
            elif t.status in ("paused", "failed", "cancelled"):
                br = QPushButton("↻")
                br.setFixedWidth(28)
                br.setToolTip("Resume / Retry")
                br.clicked.connect(lambda _=False, tid=t.task_id: self.queue_mgr.retry_task(tid))
                cl.addWidget(br)
            elif t.status == "completed" and t.output_path:
                bt = QPushButton(self._t("⚡ បកប្រែ", "⚡ Translate"))
                bt.setObjectName("PrimaryBtn")
                bt.clicked.connect(lambda _=False, task=t: self._send_task_to_translation(task))
                cl.addWidget(bt)
            self.tbl_queue.setCellWidget(r, 6, cell)

    def _send_task_to_translation(self, task: DownloadTask):
        if task.rights_record.get("policy", {}).get("translate", "yes") == "no":
            QMessageBox.warning(self, "Licence", "Translation is blocked under this item's licence.")
            return
        self.queue_mgr.translate_requested.emit({
            "video_path": task.output_path,
            "subtitle_paths": task.subtitle_paths,
            "rights_record": task.rights_record,
        })

    def _refresh_library_table(self):
        self._library_items = scan_library(self.output_dir)
        self.tbl_library.setRowCount(len(self._library_items))
        for r, it in enumerate(self._library_items):
            self.tbl_library.setItem(r, 0, QTableWidgetItem(f"{it['title']}\n({it['filename']})"))
            self.tbl_library.setItem(r, 1, QTableWidgetItem(str(it["owner"])))
            self.tbl_library.setItem(r, 2, QTableWidgetItem(str(it["licence_label"])))
            subs_lbl = f"{len(it['subtitle_paths'])} file(s)" if it["subtitle_paths"] else "Speech / OCR"
            self.tbl_library.setItem(r, 3, QTableWidgetItem(subs_lbl))
            self.tbl_library.setItem(r, 4, QTableWidgetItem(f"{it['size_mb']} MB"))

            act_w = QWidget()
            al = QHBoxLayout(act_w)
            al.setContentsMargins(2, 2, 2, 2)
            al.setSpacing(4)

            btn_tr = QPushButton(self._t("⚡ បកប្រែ", "⚡ Translate"))
            btn_tr.setObjectName("PrimaryBtn")
            can_tr = it.get("policy", {}).get("translate", "yes") != "no"
            btn_tr.setEnabled(can_tr)
            btn_tr.clicked.connect(lambda _=False, item=it: self._translate_library_item(item))
            al.addWidget(btn_tr)

            btn_cr = QPushButton("📝")
            btn_cr.setFixedWidth(28)
            btn_cr.setToolTip("Write _credit.txt")
            btn_cr.clicked.connect(lambda _=False, item=it: self._write_credit_for_item(item))
            al.addWidget(btn_cr)
            self.tbl_library.setCellWidget(r, 5, act_w)

    def _translate_library_item(self, item: Dict[str, Any]):
        if item.get("policy", {}).get("translate", "yes") == "no":
            QMessageBox.warning(self, "Licence", "Translation is blocked under this item's licence.")
            return
        self.queue_mgr.translate_requested.emit({
            "video_path": item["video_path"],
            "subtitle_paths": item["subtitle_paths"],
            "rights_record": item["rights_record"],
        })

    def _write_credit_for_item(self, item: Dict[str, Any]):
        rec = item.get("rights_record") or {}
        if not rec:
            QMessageBox.information(self, "Credit", "No .rights.json record found next to this file.")
            return
        cp = write_credit_file(item["video_path"], rec)
        QMessageBox.information(self, "Credit Saved", f"✅ Credit file saved:\n{cp}")

    def closeEvent(self, event):
        if self._inspect_worker and self._inspect_worker.isRunning():
            self._inspect_worker.requestInterruption()
            self._inspect_worker.wait(1000)
        if self._search_worker and self._search_worker.isRunning():
            self._search_worker.wait(1000)
        if hasattr(self, "web_view") and self.web_view is not None:
            try:
                self.web_view.stop()
                self.web_view.setUrl(QUrl("about:blank"))
                if hasattr(self, "web_page") and self.web_page is not None:
                    self.web_view.setPage(None)
                    self.web_page.deleteLater()
            except Exception:
                pass
        super().closeEvent(event)

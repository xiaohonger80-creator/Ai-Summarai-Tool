import re
import shutil
import threading
import time
from pathlib import Path
from PySide6.QtCore import Qt, QThread, Signal, QUrl, QEvent, QTimer, QPoint
from PySide6.QtGui import QIcon, QPixmap, QFont, QColor, QBrush, QCursor, QPainter
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QFileDialog,
    QComboBox, QProgressBar, QLabel, QLineEdit, QMessageBox,
    QDialog, QFormLayout, QFrame, QStackedWidget, QStackedLayout, QMenu, QSlider, QSplitter, QSpinBox,
    QPlainTextEdit, QTextEdit, QAbstractItemView, QInputDialog
)
from core.database import Database
from core.long_video_engine import LongVideoStreamEngine
from core.media_engine import MediaEngine
from core.srt_handler import SRTHandler
from ui.i18n import tr
from ui.theme import THEMES, build_stylesheet, apply_app_palette
from ui.video_editor import VideoPreviewEditor
from ui.batch_dialog import BatchDubbingDialog
from ui.timeline_widget import CapCutTimelineWidget
from ui.multi_clip_dialog import MultiClipComposerDialog

# Static default voices to avoid importing heavy AI modules at startup
DEFAULT_VOICES = {
    "Female (Sreymom)": "female",
    "Male (Piseth)": "male",
}
from ui.glossary_dialog import GlossaryDialog
from ui.find_replace_dialog import FindReplaceDialog
from ui.updater_dialog import PackageUpdaterDialog
from ui.social_link_dialog import SocialLinkImportDialog
from core.license_manager import get_active_license_status
from ui.license_dialog import LicenseActivationDialog
from ui.export_dialog import ExportVideoDialog
from ui.workflow_view import WorkflowViewDialog


class PipelineWorker(QThread):
    progress = Signal(int, str)
    finished_ok = Signal(str)
    failed = Signal(str)
    stopped = Signal(str)

    def __init__(self, task_fn):
        super().__init__()
        self.task_fn = task_fn

    def _emit_progress(self, pct: int, msg: str):
        if self.isInterruptionRequested():
            raise InterruptedError("⏹ បានបញ្ឈប់ដោយសុវត្ថិភាព — ទិន្នន័យដែលធ្វើរួចត្រូវបានរក្សាទុក!")
        self.progress.emit(pct, msg)

    def run(self):
        try:
            msg = self.task_fn(self._emit_progress)
            if self.isInterruptionRequested():
                self.stopped.emit("⏹ បានបញ្ឈប់ដោយសុវត្ថិភាព — ទិន្នន័យដែលធ្វើរួចត្រូវបានរក្សាទុក!")
            else:
                self.finished_ok.emit(msg)
        except InterruptedError as ie:
            self.stopped.emit(str(ie))
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.failed.emit(f"កំហុសដំណើរការ (Process Error): {e}")


class SettingsDialog(QDialog):
    """Built-In Free AI & Local Whisper / Studio Settings (Zero External Paid Keys)."""
    def __init__(self, db: Database, lang: str = "en", parent=None):
        super().__init__(parent)
        self.db = db
        self.lang = lang
        self.setWindowTitle(tr(lang, "dlg_title"))
        self.setMinimumWidth(620)

        layout = QVBoxLayout(self)
        layout.setSpacing(14)

        banner = QLabel(
            "🧠 Built-In Free AI Studio Active ($0 Free • 0 Paid External APIs)\n"
            "• 🕵️ Story Analyst: វិភាគ និងផ្គុំសាច់រឿងចូលគ្នា ០០:០០ → ចប់ + ទាញ Glossary ចូលមុនពេលបកប្រែ\n"
            "• 👥 5 ZH→KH Translation Experts: អត្ថន័យបង្កប់, ចាក់សោ Glossary, ភាសានិយាយខ្មែរ, ត្រូវចង្វាក់មាត់, ត្រួតពិនិត្យតួអង្គ"
        )
        banner.setWordWrap(True)
        banner.setStyleSheet(
            "background: rgba(59, 130, 246, 0.12); border: 1px solid #3B82F6; "
            "border-radius: 6px; padding: 8px 10px; color: #E2E8F0; font-size: 11px;"
        )
        layout.addWidget(banner)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setSpacing(10)

        self.preset_combo = QComboBox()
        self.preset_combo.addItems([
            "🧠 Built-In Free Smart AI (0-Key Auto: Story Analyst + 5 Experts)",
            "🦙 100% Local Offline (Ollama Built-In Engine)",
            "🌸 Built-In Pollinations Free LLM (0-Key, Story Context)",
            "🌐 Built-In 7-Mirror Free Translator (0-Key, Offline Fallback)",
        ])
        self.preset_combo.currentIndexChanged.connect(self._apply_preset)

        saved_api_url = (self.db.get_setting("api_url", "built-in-smart") or "built-in-smart").strip()
        if any(ext in saved_api_url.lower() for ext in ("googleapis.com", "openai.com", "groq.com", "openrouter.ai")):
            saved_api_url = "built-in-smart"
        self.api_url = QLineEdit(saved_api_url)
        self.api_url.setReadOnly(True)
        self.api_url.setVisible(False)

        api_key_widget = QWidget()
        api_key_container = QVBoxLayout(api_key_widget)
        api_key_container.setContentsMargins(0, 0, 0, 0)
        api_key_container.setSpacing(6)
        self.api_key = QPlainTextEdit()
        self.api_key.setVisible(False)
        saved_keys_list = self.db.get_api_keys()
        if saved_keys_list:
            self.api_key.setPlainText("\n".join(saved_keys_list))

        pool_bar = QHBoxLayout()
        pool_bar.setContentsMargins(0, 0, 0, 0)
        pool_bar.setSpacing(8)
        self.lbl_pool_count = QLabel("")
        self.lbl_pool_count.setWordWrap(True)
        self.lbl_pool_count.setStyleSheet("font-size: 10.5px; color: #3B82F6; font-weight: 600;")

        self.btn_pool = QPushButton("🔑 Test / Pool")
        self.btn_pool.setVisible(False)
        self.btn_pool.clicked.connect(self._open_api_pool)
        pool_bar.addWidget(self.lbl_pool_count, 1)

        api_key_container.addWidget(self.api_key)
        api_key_container.addLayout(pool_bar)
        self._update_key_pool_badge()

        saved_model = (self.db.get_setting("model", "built-in-smart") or "built-in-smart").strip()
        if any(ext in saved_model.lower() for ext in ("gemini-", "gpt-", "llama-3.3-70b-versatile", ":free")) or not saved_model:
            saved_model = "built-in-smart" if "localhost" not in saved_api_url.lower() else "qwen2.5:7b"

        # Built-In Free AI & Local Ollama Models ONLY (Zero Paid External APIs)
        RECOMMENDED_MODELS = [
            ("🧠 built-in-smart (Built-In Auto Ensemble: Story Analyst + 5 Experts)", "built-in-smart"),
            ("🌸 openai (Built-In Pollinations 0-Key Free LLM)", "openai"),
            ("🌸 qwen-coder (Built-In Pollinations Qwen Free — Chinese Specialist)", "qwen-coder"),
            ("🌐 google-free (Built-In 7-Mirror Free Translator + Token Glossary Lock)", "google-free"),
            ("🦙 qwen2.5:7b (Local Ollama — Best Offline Chinese-to-Khmer)", "qwen2.5:7b"),
            ("🦙 qwen2.5:3b (Local Ollama — Lightweight Low-RAM PC)", "qwen2.5:3b"),
            ("🦙 qwen2.5:14b (Local Ollama — Studio High Accuracy)", "qwen2.5:14b"),
            ("💎 gemma2:9b (Local Ollama — Google Open Weights)", "gemma2:9b"),
            ("🦙 llama3.2:3b (Local Ollama — Ultra Low-RAM Local)", "llama3.2:3b"),
        ]

        self.model_name = QComboBox()
        self.model_name.setEditable(True)
        self.model_name.setInsertPolicy(QComboBox.NoInsert)
        self.model_name.setFixedHeight(30)
        self.model_name.setStyleSheet("""
            QComboBox {
                background: #181B21;
                border: 1px solid #2C323C;
                border-radius: 6px;
                padding: 3px 28px 3px 10px;
                color: #F1F5F9;
                font-size: 11.5px;
                font-weight: 600;
            }
            QComboBox:focus, QComboBox:hover {
                border-color: #3B82F6;
            }
            QComboBox::drop-down {
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: 24px;
                border-left: 1px solid #2C323C;
                border-top-right-radius: 6px;
                border-bottom-right-radius: 6px;
                background: #20242C;
            }
            QComboBox::down-arrow {
                width: 0;
                height: 0;
                border-left: 4.5px solid transparent;
                border-right: 4.5px solid transparent;
                border-top: 5.5px solid #3B82F6;
            }
            QComboBox QAbstractItemView {
                background: #181B21;
                color: #F1F5F9;
                selection-background-color: #3B82F6;
                selection-color: #FFFFFF;
                border: 1px solid #2C323C;
                outline: none;
                padding: 4px;
            }
        """)
        for label, mid in RECOMMENDED_MODELS:
            self.model_name.addItem(label, mid)

        matched_idx = -1
        for i in range(self.model_name.count()):
            if self.model_name.itemData(i) == saved_model:
                matched_idx = i
                break
        if matched_idx >= 0:
            self.model_name.setCurrentIndex(matched_idx)
        else:
            self.model_name.insertItem(0, f"⚙️ {saved_model} (Custom / Saved)", saved_model)
            self.model_name.setCurrentIndex(0)

        # Auto-detect built-in preset index
        self.preset_combo.blockSignals(True)
        url_l = saved_api_url.lower()
        mod_l = saved_model.lower()
        if "localhost" in url_l or "127.0.0.1" in url_l:
            self.preset_combo.setCurrentIndex(1)
        elif "pollinations" in url_l:
            self.preset_combo.setCurrentIndex(2)
        elif url_l == "google-free" or mod_l == "google-free":
            self.preset_combo.setCurrentIndex(3)
        else:
            self.preset_combo.setCurrentIndex(0)
        self.preset_combo.blockSignals(False)

        self.api_url.textChanged.connect(self._on_api_url_changed)
        self.model_name.currentIndexChanged.connect(self._on_model_changed)

        self.asr_combo = QComboBox()
        self.asr_combo.addItems([
            "Local Whisper Base (int8 CPU — Balanced Complete Scan)",
            "Local Whisper Small (int8 CPU — High Accuracy Chinese)",
            "Local Whisper Tiny (int8 CPU — Fastest Low-RAM)",
        ])
        saved_asr_idx = max(0, min(2, int(self.db.get_setting("asr_mode", "0"))))
        self.asr_combo.setCurrentIndex(saved_asr_idx)

        self.voice_combo = QComboBox()
        self.voice_combo.addItems(list(DEFAULT_VOICES.keys()))
        saved_voice = self.db.get_setting("kh_voice_label", "Female (Sreymom)")
        if saved_voice in DEFAULT_VOICES:
            self.voice_combo.setCurrentText(saved_voice)

        self.ocr_y_spin = QSpinBox()
        self.ocr_y_spin.setRange(0, 90)
        self.ocr_y_spin.setSuffix("%")
        self.ocr_y_spin.setValue(int(self.db.get_setting("ocr_y_pct", "72")))

        self.ocr_h_spin = QSpinBox()
        self.ocr_h_spin.setRange(8, 60)
        self.ocr_h_spin.setSuffix("%")
        self.ocr_h_spin.setValue(int(self.db.get_setting("ocr_h_pct", "28")))

        form.addRow(tr(lang, "lbl_preset"), self.preset_combo)
        form.addRow(tr(lang, "lbl_model"), self.model_name)
        form.addRow("Built-In Engine:", api_key_widget)
        lbl_free_links = QLabel(
            "🦙 100% Offline AI Option: "
            "<a style='color:#38BDF8;' href='https://ollama.com/download'>Install Local Ollama (Optional 100% Offline)</a>"
        )
        lbl_free_links.setOpenExternalLinks(True)
        lbl_free_links.setStyleSheet("font-size: 10.5px; color: #94A3B8;")
        form.addRow("Offline Pack:", lbl_free_links)
        form.addRow(tr(lang, "lbl_asr"), self.asr_combo)
        form.addRow(tr(lang, "lbl_voice"), self.voice_combo)
        form.addRow(tr(lang, "lbl_ocr_y"), self.ocr_y_spin)
        form.addRow(tr(lang, "lbl_ocr_h"), self.ocr_h_spin)
        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton(tr(lang, "btn_cancel"))
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton(tr(lang, "btn_save"))
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._save)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _update_key_pool_badge(self):
        self.lbl_pool_count.setText(
            "✅ Built-In Free AI Active (Story Analyst + 5 ZH→KH Experts • 0 Paid Keys)"
        )
        self.lbl_pool_count.setStyleSheet("font-size: 10.5px; color: #3B82F6; font-weight: 600;")

    def _open_api_pool(self):
        pass

    def _on_pool_keys_saved(self, keys_str: str):
        pass

    def _get_current_model(self) -> str:
        idx = self.model_name.currentIndex()
        if idx >= 0:
            data = self.model_name.itemData(idx)
            if data:
                return str(data).strip()
        raw = self.model_name.currentText().strip()
        if raw:
            token = re.split(r"[\s\(\[\{]+", raw)[0].strip()
            token = re.sub(r"^[^\w\-:\.]+", "", token)
            return token or raw
        url_l = self.api_url.text().strip().lower()
        if url_l == "google-free":
            return "google-free"
        if "localhost" in url_l or "127.0.0.1" in url_l:
            return "qwen2.5:7b"
        if "pollinations" in url_l:
            return "openai"
        return "built-in-smart"

    def _set_model_by_id(self, model_id: str):
        for i in range(self.model_name.count()):
            if self.model_name.itemData(i) == model_id:
                self.model_name.setCurrentIndex(i)
                return
        self.model_name.setEditText(model_id)

    def _apply_preset(self, idx: int):
        if idx == 0:
            self.api_url.setText("built-in-smart")
            self._set_model_by_id("built-in-smart")
        elif idx == 1:
            self.api_url.setText("http://localhost:11434/v1")
            self._set_model_by_id("qwen2.5:7b")
        elif idx == 2:
            self.api_url.setText("https://text.pollinations.ai/openai")
            self._set_model_by_id("openai")
        elif idx == 3:
            self.api_url.setText("google-free")
            self._set_model_by_id("google-free")

    def _on_api_url_changed(self, text: str):
        url = text.strip().lower()
        self.preset_combo.blockSignals(True)
        if "localhost" in url or "127.0.0.1" in url:
            self.preset_combo.setCurrentIndex(1)
        elif "pollinations" in url:
            self.preset_combo.setCurrentIndex(2)
        elif url == "google-free":
            self.preset_combo.setCurrentIndex(3)
            self._set_model_by_id("google-free")
        else:
            self.preset_combo.setCurrentIndex(0)
        self.preset_combo.blockSignals(False)

    def _on_model_changed(self, idx: int):
        mid = self.model_name.itemData(idx)
        if not mid:
            return
        mid_str = str(mid).lower()
        if mid_str == "google-free":
            self.api_url.setText("google-free")
        elif mid_str in ("openai", "qwen-coder"):
            self.api_url.setText("https://text.pollinations.ai/openai")
        elif mid_str == "built-in-smart":
            self.api_url.setText("built-in-smart")
        elif ":" in mid_str or mid_str.startswith(("qwen", "llama", "gemma")):
            self.api_url.setText("http://localhost:11434/v1")

    def _save(self):
        try:
            final_url = self.api_url.text().strip() or "built-in-smart"
            final_model = self._get_current_model()
            if final_url.lower() == "google-free":
                final_model = "google-free"
            elif final_url.lower() == "built-in-smart":
                final_model = final_model or "built-in-smart"
            self.db.set_setting("api_url", final_url)
            self.db.set_setting("model", final_model)
            self.db.set_setting("asr_mode", str(self.asr_combo.currentIndex()))
            self.db.set_setting("kh_voice_label", self.voice_combo.currentText())
            self.db.set_setting("ocr_y_pct", str(self.ocr_y_spin.value()))
            self.db.set_setting("ocr_h_pct", str(self.ocr_h_spin.value()))
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Error", f"មិនអាចរក្សាទុកការកំណត់បានទេ: {e}")


class RecentProjectsDialog(QDialog):
    """Modal dialog to browse, reopen, or delete saved SQLite dubbing projects."""
    def __init__(self, db: Database, lang: str = "en", parent=None):
        super().__init__(parent)
        self.db = db
        self.lang = lang
        self.selected_project = None

        self.setWindowTitle(tr(lang, "proj_dlg_title"))
        self.resize(720, 420)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        self.table = QTableWidget(0, 5)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setHorizontalHeaderLabels([
            "ID",
            tr(lang, "proj_col_name"),
            tr(lang, "proj_col_lines"),
            tr(lang, "proj_col_date"),
            tr(lang, "proj_col_file"),
        ])
        self.table.setColumnHidden(0, True)
        self.table.setColumnWidth(2, 75)
        self.table.setColumnWidth(3, 145)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.doubleClicked.connect(self._accept_selected)
        layout.addWidget(self.table)

        btns = QHBoxLayout()
        self.btn_delete = QPushButton(tr(lang, "btn_del_proj"))
        self.btn_delete.clicked.connect(self._delete_selected)

        btns.addWidget(self.btn_delete)
        btns.addStretch()

        btn_cancel = QPushButton(tr(lang, "btn_cancel"))
        btn_cancel.clicked.connect(self.reject)

        self.btn_open = QPushButton(tr(lang, "btn_load_proj"))
        self.btn_open.setObjectName("PrimaryBtn")
        self.btn_open.clicked.connect(self._accept_selected)

        btns.addWidget(btn_cancel)
        btns.addWidget(self.btn_open)
        layout.addLayout(btns)

        self._populate()

    def _populate(self):
        self.projects = self.db.list_projects()
        self.table.setRowCount(len(self.projects))
        for row, p in enumerate(self.projects):
            vpath = p.get("video_path") or ""
            exists = bool(vpath and Path(vpath).exists())
            file_display = Path(vpath).name if exists else (f"⚠ Missing: {Path(vpath).name}" if vpath else "SRT Only")

            lines_item = QTableWidgetItem(str(p["line_count"]))
            lines_item.setTextAlignment(Qt.AlignCenter)

            date_item = QTableWidgetItem(str(p["created_at"])[:16])
            date_item.setTextAlignment(Qt.AlignCenter)

            self.table.setItem(row, 0, QTableWidgetItem(str(p["id"])))
            self.table.setItem(row, 1, QTableWidgetItem(p["name"]))
            self.table.setItem(row, 2, lines_item)
            self.table.setItem(row, 3, date_item)
            self.table.setItem(row, 4, QTableWidgetItem(file_display))

        if self.projects:
            self.table.selectRow(0)

    def _accept_selected(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.projects):
            return
        self.selected_project = self.projects[row]
        self.accept()

    def _delete_selected(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.projects):
            return
        proj = self.projects[row]
        self.db.delete_project(proj["id"])
        # Clean up cached audio/frames folder to keep low-spec disk space free
        shutil.rmtree(f"data/workspace/proj_{proj['id']}", ignore_errors=True)
        self._populate()


class AICaptionDialog(QDialog):
    """Generates Viral Khmer Title, Hook, Description & Hashtags ready to copy-paste."""
    def __init__(self, caption_text: str, lang: str = "en", parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr(lang, "tools_caption"))
        self.resize(560, 420)

        layout = QVBoxLayout(self)
        self.editor = QPlainTextEdit(caption_text)
        self.editor.setStyleSheet(
            "background-color: #161A23; color: #F8FAFC; border: 1px solid #262C3A; "
            "border-radius: 8px; padding: 10px; font-size: 13px;"
        )
        layout.addWidget(self.editor, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_copy = QPushButton("📋 Copy All")
        btn_copy.setObjectName("BtnGreen")
        btn_copy.clicked.connect(lambda: (QApplication.clipboard().setText(self.editor.toPlainText()), self.accept()))
        btn_close = QPushButton(tr(lang, "btn_cancel"))
        btn_close.clicked.connect(self.reject)
        btns.addWidget(btn_close)
        btns.addWidget(btn_copy)
        layout.addLayout(btns)


class MainWindow(QMainWindow):
    def __init__(self, db=None):
        super().__init__()
        self.db = db if db is not None else Database()
        self.lang = self.db.get_setting("ui_lang", "en")
        self.project_id = None
        self.video_path = ""
        self._clip_markers = []
        self.worker = None
        self._cancel_event = threading.Event()
        self._hw_encoder_label = "🚀 Fast Engine"

        # Lightweight Audio Preview Player for individual row TTS playback
        self.row_player = QMediaPlayer(self)
        self.row_audio_out = QAudioOutput(self)
        self.row_audio_out.setVolume(1.0)
        self.row_player.setAudioOutput(self.row_audio_out)

        self.setMinimumSize(1024, 640)
        self.resize(1180, 700)
        self.setAcceptDrops(True)

        self._bg_pixmap = None
        bg_candidate = Path("assets/app_bg_blurred.jpg")
        if bg_candidate.exists():
            self._bg_pixmap = QPixmap(str(bg_candidate))

        self._build_ui()
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            self.video_editor.player.playbackStateChanged.connect(
                lambda st: self.row_player.stop() if st == QMediaPlayer.PlayingState else None
            )
        try:
            apply_app_palette(QApplication.instance(), self.db.get_setting("ui_theme", "capcut"))
        except Exception:
            pass
        self._apply_language()
        self._restore_main_controls_from_db()
        self._sync_db_to_inspector_and_controls()
        self._probe_encoder_async()

        # Real-time System Hardware Performance Monitor (CPU, RAM, GPU)
        from core.system_monitor import SystemMonitorWorker
        self.sys_monitor = SystemMonitorWorker(self)
        self.sys_monitor.metrics_updated.connect(self._on_sys_metrics_updated)
        self.sys_monitor.start()

        QApplication.instance().installEventFilter(self)
        self._update_check_timer = QTimer(self)
        self._update_check_timer.setSingleShot(True)
        self._update_check_timer.timeout.connect(self._check_update_silently)
        self._update_check_timer.start(2500)

    def _on_sys_metrics_updated(self, badge_text: str, tooltip_text: str):
        if hasattr(self, "lbl_encoder"):
            self.lbl_encoder.setText(badge_text)
            self.lbl_encoder.setToolTip(tooltip_text)
        wf = getattr(self, "_workflow_dialog", None)
        if wf is not None:
            try:
                wf.update_hw_metrics(badge_text)
            except Exception:
                pass

    def closeEvent(self, event):
        wf = getattr(self, "_workflow_dialog", None)
        if wf is not None:
            try:
                wf.close()
            except Exception:
                pass
        if hasattr(self, "_update_check_timer"):
            try:
                self._update_check_timer.stop()
            except Exception:
                pass
        if hasattr(self, "_cancel_event"):
            self._cancel_event.set()
        try:
            MediaEngine.cancel_all_processes()
        except Exception:
            pass
        for attr in ("worker", "_probe_thread"):
            th = getattr(self, attr, None)
            if th is not None:
                try:
                    if th.isRunning():
                        th.requestInterruption()
                        th.quit()
                        if not th.wait(3000):
                            th.terminate()
                            th.wait(500)
                except Exception:
                    pass
        if hasattr(self, "sys_monitor") and self.sys_monitor.isRunning():
            self.sys_monitor.stop()
            if not self.sys_monitor.wait(2500):
                self.sys_monitor.terminate()
                self.sys_monitor.wait(500)
        try:
            if hasattr(self, "row_player"):
                self.row_player.stop()
                self.row_player.setSource(QUrl())
        except Exception:
            pass
        try:
            if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
                self.video_editor.player.stop()
                self.video_editor.player.setSource(QUrl())
        except Exception:
            pass
        try:
            if hasattr(self, "db") and self.db is not None:
                self.db.close()
        except Exception:
            pass
        super().closeEvent(event)

    def paintEvent(self, event):
        if hasattr(self, "_bg_pixmap") and self._bg_pixmap and not self._bg_pixmap.isNull():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.drawPixmap(self.rect(), self._bg_pixmap)
            # Luxury dark translucent tint (#0B0D10DE) so text and timeline maintain 100% clarity
            painter.fillRect(self.rect(), QColor(11, 13, 16, 210))
            painter.end()
        super().paintEvent(event)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and self.isActiveWindow():
            # ពិនិត្យមើលថាតើអ្នកកំពុងវាយអក្សរក្នុងប្រអប់ Input ឬកំពុងកែ Cell ក្នុងតារាងឬអត់
            focus_w = QApplication.focusWidget()
            is_typing = (
                isinstance(focus_w, (QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox))
                or self.table.state() == QAbstractItemView.EditingState
            )

            key = event.key()
            mods = event.modifiers()

            # 1. Ctrl + Space៖ លេង/ផ្អាក (Play/Pause) បានគ្រប់ពេល ទោះកំពុងវាយអក្សរក៏ដោយ
            if key == Qt.Key_Space and (mods & Qt.ControlModifier):
                self.video_editor.toggle_play()
                return True

            # 2. បើមិនកំពុងវាយអក្សរទេ អនុញ្ញាតឲ្យប្រើក្តារចុចបញ្ជាវីដេអូពេញលេញដូច CapCut!
            if not is_typing:
                if key == Qt.Key_Space or key == Qt.Key_K:
                    # Play / Pause
                    self.video_editor.toggle_play()
                    return True

                elif key == Qt.Key_Left:
                    if mods & Qt.ShiftModifier:
                        # Shift + Left៖ ខារថយក្រោយលឿន 5 វិនាទី
                        self.video_editor.step_ms(-5000)
                    elif mods & Qt.ControlModifier:
                        # Ctrl + Left៖ លោតទៅជួរអត្ថបទមុន (|<)
                        self.video_editor.prev_segment()
                    else:
                        # Left Arrow៖ ខារថយក្រោយ 2 វិនាទី (<)
                        self.video_editor.step_ms(-2000)
                    return True

                elif key == Qt.Key_Right:
                    if mods & Qt.ShiftModifier:
                        # Shift + Right៖ ខារទៅមុខលឿន 5 វិនាទី
                        self.video_editor.step_ms(5000)
                    elif mods & Qt.ControlModifier:
                        # Ctrl + Right៖ លោតទៅជួរបន្ទាប់ (>|)
                        self.video_editor.next_segment()
                    else:
                        # Right Arrow៖ ខារទៅមុខ 2 វិនាទី (>)
                        self.video_editor.step_ms(2000)
                    return True

                elif key == Qt.Key_J:
                    # J៖ ខារថយក្រោយ 3 វិនាទី (ស្តង់ដារកាត់ត CapCut/Premiere)
                    self.video_editor.step_ms(-3000)
                    return True

                elif key == Qt.Key_L:
                    # L៖ ខារទៅមុខ 3 វិនាទី (ស្តង់ដារកាត់ត CapCut/Premiere)
                    self.video_editor.step_ms(3000)
                    return True

                elif key == Qt.Key_Comma:
                    # គ្រាប់ចុច < (,)៖ ថយក្រោយ 1 ហ្វ្រេម / 0.1 វិនាទី (ស៊ីម៉ោងឲ្យចំបបូរមាត់)
                    self.video_editor.step_ms(-100)
                    return True

                elif key == Qt.Key_Period:
                    # គ្រាប់ចុច > (.)៖ ទៅមុខ 1 ហ្វ្រេម / 0.1 វិនាទី
                    self.video_editor.step_ms(100)
                    return True

                elif key == Qt.Key_Home:
                    # Home៖ ត្រឡប់ទៅដើមវីដេអូ 00:00
                    self.video_editor.seek_to_ms(0)
                    return True

        return super().eventFilter(obj, event)

    def _set_short_filename(self, filename: str):
        elided = self.lbl_file.fontMetrics().elidedText(filename, Qt.ElideMiddle, 175)
        self.lbl_file.setText(elided)
        self.lbl_file.setToolTip(filename)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # =====================================================================
        # 1. CAPCUT TOP HEADER BAR (44px Fixed Height — Zero Overflow)
        # =====================================================================
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_bar.setFixedHeight(44)
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(8, 4, 8, 4)
        top_layout.setSpacing(5)

        # 1A. Left Group: Logo + Title + Filename Pill + GPU Status Badge
        logo_path = Path(__file__).resolve().parent.parent / "assets" / "icon.png"
        if logo_path.exists():
            self.lbl_logo = QLabel()
            pix = QPixmap(str(logo_path)).scaled(26, 26, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.lbl_logo.setPixmap(pix)
            top_layout.addWidget(self.lbl_logo)

        self.lbl_title = QLabel()
        self.lbl_title.setObjectName("AppTitle")
        self.lbl_title.setMinimumWidth(118)
        top_layout.addWidget(self.lbl_title)

        self.lbl_file = QLabel()
        self.lbl_file.setObjectName("FilePill")
        self.lbl_file.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.lbl_file.setFixedHeight(28)
        self.lbl_file.setMaximumWidth(135)
        top_layout.addWidget(self.lbl_file)

        self.lbl_encoder = QLabel(tr(self.lang, "mode_fast_copy"))
        self.lbl_encoder.setStyleSheet(
            "background-color: #20242C; color: #F1F5F9; border: 1px solid #2C323C; "
            "border-radius: 6px; padding: 2px 6px; font-size: 10.5px; font-weight: 600;"
        )
        top_layout.addWidget(self.lbl_encoder)

        # In-Window Responsive Workspace Switcher Pill Bar (No Separate Windows!)
        ws_switcher = QFrame()
        ws_switcher.setStyleSheet(
            "QFrame { background: #11141B; border: 1px solid #283042; border-radius: 7px; }"
        )
        ws_lay = QHBoxLayout(ws_switcher)
        ws_lay.setContentsMargins(3, 2, 3, 2)
        ws_lay.setSpacing(3)

        self.btn_top_dub = QPushButton("🎙️ Dub")
        self.btn_top_dub.setCheckable(True)
        self.btn_top_dub.setChecked(True)
        self.btn_top_dub.setFixedHeight(26)
        self.btn_top_dub.setToolTip("🎙️ ទម្រង់កាត់ត និងបញ្ចូលសំឡេងស្តង់ដារ (Standard Dubbing Workspace)")
        self.btn_top_dub.clicked.connect(lambda: self._switch_workspace_mode("dub"))
        ws_lay.addWidget(self.btn_top_dub)

        self.btn_top_aio = QPushButton("🚀 AI Studio")
        self.btn_top_aio.setCheckable(True)
        self.btn_top_aio.setFixedHeight(26)
        self.btn_top_aio.setToolTip("🚀 ប្តូរផ្ទាំងធ្វើការទៅជា AI Studio (Extract, Story Recap, Multi-Speaker & Batch Auto-Split ក្នុងផ្ទាំងតែមួយ)")
        self.btn_top_aio.clicked.connect(lambda: self._switch_workspace_mode("ai_studio"))
        ws_lay.addWidget(self.btn_top_aio)

        self.btn_top_videofx = QPushButton("🎬 VideoFX")
        self.btn_top_videofx.setCheckable(True)
        self.btn_top_videofx.setFixedHeight(26)
        self.btn_top_videofx.setToolTip("🎬 ប្តូរផ្ទាំងធ្វើការទៅជា VideoFX (3D .cube LUTs, Masking & Animated .ASS Text ក្នុងផ្ទាំងតែមួយ)")
        self.btn_top_videofx.clicked.connect(lambda: self._switch_workspace_mode("videofx"))
        ws_lay.addWidget(self.btn_top_videofx)

        self.btn_top_combined = QPushButton("⚡ រួមគ្នា")
        self.btn_top_combined.setCheckable(True)
        self.btn_top_combined.setFixedHeight(26)
        self.btn_top_combined.setToolTip("⚡ ដាក់បញ្ចូលគ្នាទាំងអស់ក្នុងផ្ទាំងតែមួយ (Visual Inspector + AI Studio + VideoFX + Batch Queue)")
        self.btn_top_combined.clicked.connect(lambda: self._switch_workspace_mode("combined"))
        ws_lay.addWidget(self.btn_top_combined)

        top_layout.addWidget(ws_switcher)

        top_layout.addStretch()

        # 1B. Center Group: Consolidated Tools Menu Button
        self.btn_tools = QPushButton("🛠️ Tools ▾" if self.lang != "kh" else "🛠️ ឧបករណ៍ ▾")
        self.btn_tools.setObjectName("BtnTools")
        self.tools_menu = QMenu(self)

        # Subtitle SRT Menu
        self.srt_menu = QMenu("📝 ឯកសារ SRT (Subtitles)" if self.lang == "kh" else "📝 SRT Subtitles", self)
        self.act_imp_zh = self.srt_menu.addAction("", lambda: self._import_srt("zh"))
        self.act_imp_kh = self.srt_menu.addAction("", lambda: self._import_srt("kh"))
        self.srt_menu.addSeparator()
        self.act_exp_kh = self.srt_menu.addAction("", lambda: self._export_srt("kh"))
        self.act_exp_zh = self.srt_menu.addAction("", lambda: self._export_srt("zh"))
        self.act_exp_both = self.srt_menu.addAction("", lambda: self._export_srt("both"))
        self.act_exp_ass = self.srt_menu.addAction("", self._export_ass)
        self.srt_menu.addSeparator()
        self.act_glossary = self.srt_menu.addAction("", self._open_glossary)
        self.act_caption = self.srt_menu.addAction("", self._open_ai_caption)

        # Tools Menu Actions (using && so Qt never turns & into _ underscore)
        self.act_tool_projects = self.tools_menu.addAction("📁 គម្រោងចាស់ៗ (Projects)", self._open_projects_dialog)
        self.act_tool_close_project = self.tools_menu.addAction(
            "🔒 បិទ Project បច្ចុប្បន្ន (ទុកក្នុង Old Projects)",
            lambda: self.close_current_project(confirm=True),
        )
        self.act_tool_close_project.setEnabled(False)
        self.act_tool_batch = self.tools_menu.addAction("🎞️ បញ្ចូលច្រើន (Batch Composer)", self._open_multi_video_composer)
        self.act_tool_viral_shorts = self.tools_menu.addAction("⚡ Auto-Cut Viral Shorts (កាត់ឈុតខ្លីៗស្វ័យប្រវត្តិ)", self._run_auto_cut_viral_shorts)
        self.tools_menu.addMenu(self.srt_menu)
        self.act_tool_glossary = self.tools_menu.addAction("📖 វចនានុក្រម (Glossary)", self._open_glossary)
        self.act_tool_find_replace = self.tools_menu.addAction("🔍 កែពាក្យខុស (Find && Replace)", self._open_find_replace)
        self.act_tool_review_qa = self.tools_menu.addAction("🧑‍🏫 ត្រួតពិនិត្យ && របាយការណ៍ (Human Review && QA)", self._open_review_dialog)
        self.act_tool_clean_zh = self.tools_menu.addAction("🧹 សម្អាតអក្សរចិនចេញពីតារាង (Clean Chinese in Script)", self._clean_chinese_from_khmer_script)
        self.act_tool_voice_clone = self.tools_menu.addAction("🎙️ ក្លូនសំឡេងមនុស្ស (Voice Clone)", self._open_voice_clone_studio)
        self.act_tool_voice_clone.setVisible(False)
        self.act_tool_speaker_map = self.tools_menu.addAction("🗣️ កំណត់សំឡេងតួអង្គ (Multi-Speaker Role Mapper)", self._open_speaker_mapper_dialog)
        self.act_tool_setup_mgr = self.tools_menu.addAction("🛠️ ពិនិត្យប្រព័ន្ធ && ម៉ូដែល AI (Setup && Models Manager)", self._open_setup_manager_dialog)
        self.act_tool_deep_diag = self.tools_menu.addAction("🧪 តេស្តប្រព័ន្ធទាំងមូល Start -> Export (Deep Self-Test)", self._open_deep_diagnostic_dialog)
        self.act_tool_videofx = self.tools_menu.addAction("🎬 VideoFX Studio (3D LUTs, Masking && Text)", self._open_videofx_studio)
        self.act_tool_aio_studio = self.tools_menu.addAction("🚀 All-in-One AI Studio (Recap, Dub && FX)", self._open_all_in_one_studio)
        self.act_tool_caption = self.tools_menu.addAction("🔥 ចំណងជើង && Hook សង្ខេប (AI Social Caption)", self._open_ai_caption)
        self.act_tool_redo = self.tools_menu.addAction("🔄 កំណត់ឡើងវិញ / Re-do Workflow (Reset Steps)", self._open_reset_project_dialog)
        self.workflow_submenu = self.tools_menu.addMenu("🔀 Workflow Views (មើលដំណើរការផ្ទាល់)")
        self.workflow_submenu.addAction("🔀 Visual Pipeline Flow (Flowchart ផ្ទាល់)", lambda: self._open_workflow_view(0, False))
        self.workflow_submenu.addAction("📊 Live Stage Metrics (ស្ថិតិដំណើរការ)", lambda: self._open_workflow_view(1, False))
        self.workflow_submenu.addAction("📜 Live Process Log (កំណត់ត្រាផ្ទាល់)", lambda: self._open_workflow_view(2, False))
        self.workflow_submenu.addAction("🔗 Workflow & Free AI Links (តំណភ្ជាប់)", lambda: self._open_workflow_view(3, False))
        self.workflow_submenu.addSeparator()
        self.workflow_submenu.addAction("📌 Mini Live Monitor (ផ្ទាំងតូចជាប់លើអេក្រង់)", lambda: self._open_workflow_view(0, True))
        self.tools_menu.addSeparator()
        self.act_tool_settings = self.tools_menu.addAction("⚙️ ការកំណត់ AI (Settings)", self._open_settings)
        self.btn_tools.setMenu(self.tools_menu)
        top_layout.addWidget(self.btn_tools)

        # 1B-2. Series Profile & Character Voice Memory Selector (Feature 1)
        self.active_series_profile_id = int(self.db.get_setting("active_series_profile_id", "0") or 0)
        self.combo_series_profile = QComboBox()
        self.combo_series_profile.setFixedHeight(28)
        self.combo_series_profile.setMinimumWidth(115)
        self.combo_series_profile.setMaximumWidth(145)
        self.combo_series_profile.setStyleSheet(
            "QComboBox { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 11px; font-weight: 600; } "
            "QComboBox:hover { border-color: #3B82F6; } "
            "QComboBox::drop-down { border: none; width: 18px; } "
            "QComboBox QAbstractItemView { background: #181B21; color: #F1F5F9; selection-background-color: #3B82F6; }"
        )
        self.combo_series_profile.setToolTip(
            "📚 Series Profile (សំណុំរឿងភាគ): ផ្ទុកសំឡេងតួអង្គ, Glossary, Subtitle/Mask Layout និង Intro/Outro ដោយស្វ័យប្រវត្តិគ្រប់ភាគ"
        )
        self.combo_series_profile.currentIndexChanged.connect(self._on_series_profile_selected)
        top_layout.addWidget(self.combo_series_profile)

        self.btn_save_series_profile = QPushButton("💾")
        self.btn_save_series_profile.setObjectName("BtnGlass")
        self.btn_save_series_profile.setFixedSize(28, 28)
        self.btn_save_series_profile.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; padding: 2px 4px; font-size: 12px; color: #F1F5F9; } "
            "QPushButton:hover { border-color: #3B82F6; background: #282D37; }"
        )
        self.btn_save_series_profile.setToolTip("រក្សាទុក / អាប់ដេតសំណុំរឿងភាគបច្ចុប្បន្ន (Save Series Profile)")
        self.btn_save_series_profile.clicked.connect(self._on_save_series_profile)
        top_layout.addWidget(self.btn_save_series_profile)

        self.btn_del_series_profile = QPushButton("🗑")
        self.btn_del_series_profile.setObjectName("BtnGlass")
        self.btn_del_series_profile.setFixedSize(28, 28)
        self.btn_del_series_profile.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; padding: 2px 4px; font-size: 12px; color: #94A3B8; } "
            "QPushButton:hover { border-color: #3B82F6; color: #F1F5F9; background: #282D37; }"
        )
        self.btn_del_series_profile.setToolTip("លុបសំណុំរឿងភាគដែលកំពុងជ្រើសរើស (Delete Series Profile)")
        self.btn_del_series_profile.clicked.connect(self._on_delete_series_profile)
        top_layout.addWidget(self.btn_del_series_profile)
        self._reload_series_profiles_combo()

        # Retain references for signal and backward compatibility
        self.btn_projects = QPushButton()
        self.btn_projects.clicked.connect(self._open_projects_dialog)
        self.btn_batch = QPushButton()
        self.btn_batch.clicked.connect(self._open_multi_video_composer)
        self.btn_srt = QPushButton()
        self.btn_srt.setMenu(self.srt_menu)
        self.btn_glossary = QPushButton()
        self.btn_glossary.clicked.connect(self._open_glossary)
        self.btn_find_replace = QPushButton()
        self.btn_find_replace.clicked.connect(self._open_find_replace)
        self.btn_voice_clone = QPushButton()
        self.btn_voice_clone.clicked.connect(self._open_voice_clone_studio)
        self.btn_settings = QPushButton()
        self.btn_settings.clicked.connect(self._open_settings)

        top_layout.addStretch()

        # 1C. Right Group: Update + Theme + License + Language + Emerald Export CTA (Built-In AI Only)
        self.btn_api_pool = QPushButton("🔑 API Keys" if self.lang != "kh" else "🔑 កូនសោ API")
        self.btn_api_pool.setObjectName("BtnGlass")
        self.btn_api_pool.setVisible(False)
        self.btn_api_pool.clicked.connect(self._open_api_pool)

        self.btn_update_pkg = QPushButton("🔄 អាប់ដេត" if self.lang == "kh" else "🔄 Update")
        self.btn_update_pkg.setObjectName("BtnGlass")
        self.btn_update_pkg.setToolTip("ទាញយកកញ្ចប់កូដអាប់ដេតថ្មី")
        self.btn_update_pkg.clicked.connect(self._open_package_updater)

        self.btn_theme = QPushButton("🎨 Theme ▾" if self.lang == "en" else "🎨 រូបរាង ▾")
        self.btn_theme.setObjectName("BtnGlass")
        self.btn_theme.setFixedWidth(82)
        self.btn_theme.setToolTip("Switch Theme (Obsidian / Midnight / Daylight)")
        self.theme_menu = QMenu(self)
        self.theme_actions = {}
        for key, info in THEMES.items():
            if key == "capcut":
                continue
            act = self.theme_menu.addAction(info["name_en"], lambda k=key: self._set_theme(k))
            self.theme_actions[key] = act
        self.btn_theme.setMenu(self.theme_menu)

        self.btn_license = QPushButton("🛡️ License")
        self.btn_license.setObjectName("BtnGlass")
        self.btn_license.setToolTip("ព័ត៌មានអាជ្ញាប័ណ្ណ (License Info & Activation)")
        self.btn_license.clicked.connect(self._open_license_dialog)
        self._update_license_badge()

        self.btn_lang = QPushButton()
        self.btn_lang.setObjectName("BtnGlass")
        self.btn_lang.setFixedWidth(68)
        self.btn_lang.setToolTip("Switch UI Language (English / ខ្មែរ)")
        self.btn_lang.clicked.connect(self._toggle_language)

        self.btn_export = QPushButton()
        self.btn_export.setObjectName("BtnGreen")
        self.btn_export.setEnabled(False)
        self.export_menu = QMenu(self)
        self.act_export_single = self.export_menu.addAction("🎬 Export Single Combined Video (.mp4)", self._run_export_video)
        self.act_export_split = self.export_menu.addAction("📦 Export Split by Episode (EP01.mp4, EP02.mp4...)", self._run_export_split_episodes)
        self.act_export_shorts = self.export_menu.addAction("⚡ Auto-Cut Viral Shorts 9:16 (កាត់ឈុតខ្លីៗ ១០–២០ ឈុត)", self._run_auto_cut_viral_shorts)
        self.export_menu.addSeparator()
        self.act_export_ac = self.export_menu.addAction("🛡️ Export ជាមួយ AI Anti-Copyright (កាត់ផ្តាច់ Copyright)...", self._open_export_with_anti_copyright)
        self.act_export_social = self.export_menu.addAction("📲 Export Social Pack (រៀបចំផុស && ចំណងជើង .txt/.json)", self._run_export_social_pack)
        self.btn_export.setMenu(self.export_menu)

        for w in (self.btn_api_pool, self.btn_update_pkg, self.btn_theme, self.btn_license, self.btn_lang, self.btn_export):
            top_layout.addWidget(w)

        root.addWidget(top_bar)

        # =====================================================================
        # 2. CONNECTED 4-STEP WORKFLOW STEPPER BAR (40px Height)
        # =====================================================================
        self.step_bar = QFrame()
        self.step_bar.setObjectName("StepBar")
        self.step_bar.setFixedHeight(40)
        step_layout = QHBoxLayout(self.step_bar)
        step_layout.setContentsMargins(10, 3, 10, 3)
        step_layout.setSpacing(6)

        # Step 1: Open Video
        self.btn_open = QPushButton()
        self.btn_open.setObjectName("BtnBlue")
        self.btn_open.clicked.connect(self._browse_video)
        step_layout.addWidget(self.btn_open)

        lbl_sep1 = QLabel("›")
        lbl_sep1.setStyleSheet("color: #343B4C; font-size: 16px; font-weight: 800;")
        step_layout.addWidget(lbl_sep1)

        # Step 2: Mode + Scan
        self.extract_mode = QComboBox()
        self.extract_mode.addItems(["", "", ""])
        self.extract_mode.setMinimumWidth(148)
        self.extract_mode.setFixedHeight(28)
        self.extract_mode.setStyleSheet(
            "background: #181C24; border: 1px solid #252A36; border-radius: 6px; padding: 2px 8px; font-size: 11px;"
        )
        step_layout.addWidget(self.extract_mode)

        self.btn_extract = QPushButton()
        self.btn_extract.setObjectName("BtnCyan")
        self.btn_extract.setEnabled(False)
        self.btn_extract.clicked.connect(self._run_extract)
        self.btn_extract.setVisible(False)

        self.btn_translate = QPushButton()
        self.btn_translate.setObjectName("BtnViolet")
        self.btn_translate.setEnabled(False)
        self.btn_translate.setContextMenuPolicy(Qt.CustomContextMenu)
        self.btn_translate.customContextMenuRequested.connect(self._show_translate_context_menu)
        self.btn_translate.clicked.connect(self._run_translate)
        self.btn_translate.setVisible(False)

        self.combo_trans_style = QComboBox()
        self.combo_trans_style.setFixedHeight(30)
        self.combo_trans_style.setStyleSheet(
            "QComboBox { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 11px; font-weight: 600; } "
            "QComboBox::drop-down { border: none; } "
            "QComboBox QAbstractItemView { background: #181B21; color: #F1F5F9; selection-background-color: #3B82F6; }"
        )
        self.combo_trans_style.addItem("✨ Spoken Khmer v2 (Intent + Bible)", "multi_pass")
        self.combo_trans_style.addItem("🧪 Legacy Multi-Pass (A/B Compare)", "legacy_multi_pass")
        self.combo_trans_style.addItem("🎭 Literal Dub", "literal")
        self.combo_trans_style.addItem("🔥 AI Recap", "recap")
        self.combo_trans_style.setCurrentIndex(0)
        self.combo_trans_style.setToolTip(
            "រចនាប័ទ្មបកប្រែ៖ Spoken Khmer v2 (Story Bible + EN Intent + AutoChecks + Critic + Grapheme Fit), Legacy Multi-Pass, Literal, ឬ AI Recap"
        )
        self.extract_mode.currentIndexChanged.connect(self._on_main_controls_changed)
        self.combo_trans_style.currentIndexChanged.connect(self._on_main_controls_changed)
        step_layout.addWidget(self.combo_trans_style)

        self.btn_dub = QPushButton()
        self.btn_dub.setObjectName("BtnAmber")
        self.btn_dub.setEnabled(False)
        self.btn_dub.setContextMenuPolicy(Qt.CustomContextMenu)
        self.btn_dub.customContextMenuRequested.connect(self._show_dub_context_menu)
        self.btn_dub.clicked.connect(self._run_dub_voice)
        self.btn_dub.setVisible(False)

        lbl_sep4 = QLabel("›")
        lbl_sep4.setStyleSheet("color: #343B4C; font-size: 16px; font-weight: 800;")
        step_layout.addWidget(lbl_sep4)

        # Unified 1-Click Pipeline Button: Scan -> Clean -> Translate -> Dub & Fit -> Preview (Stops for Review before Export)
        self.btn_make_dubbing = QPushButton("🎬 Make Dubbing")
        self.btn_make_dubbing.setFixedHeight(30)
        self.btn_make_dubbing.setCursor(Qt.PointingHandCursor)
        self.btn_make_dubbing.setStyleSheet(
            "QPushButton { background: #3B82F6; "
            "color: #FFFFFF; border: 1px solid #3B82F6; border-radius: 6px; padding: 2px 14px; "
            "font-size: 11.5px; font-weight: 700; } "
            "QPushButton:hover { background: #2563EB; border-color: #2563EB; } "
            "QPushButton:disabled { background: #20242C; color: #94A3B8; border-color: #2C323C; }"
        )
        self.btn_make_dubbing.setToolTip(
            "🎬 Make Dubbing (ចុចតែម្តងដំណើរការទាំងអស់ ហើយឈប់ឲ្យពិនិត្យមុន Export)៖\n"
            "[1/5] Scan ZH → [2/5] Clean Noise & Fix Overlaps → [3/5] Translate KH → "
            "[4/5] Generate Voice & Timing Fit → [5/5] Build Preview (រួចរាល់សម្រាប់ពិនិត្យ និងចុច Export Video តាមក្រោយ)"
        )
        self.btn_make_dubbing.setContextMenuPolicy(Qt.CustomContextMenu)
        self.btn_make_dubbing.customContextMenuRequested.connect(self._show_make_dubbing_menu)
        self.btn_make_dubbing.clicked.connect(lambda: self._run_make_dubbing_pipeline(force_rescan=False))
        self.btn_one_click_auto = self.btn_make_dubbing  # Backward-compatible alias
        step_layout.addWidget(self.btn_make_dubbing)

        lbl_sep5 = QLabel("›")
        lbl_sep5.setStyleSheet("color: #343B4C; font-size: 16px; font-weight: 800;")
        step_layout.addWidget(lbl_sep5)

        # AI Anti-Copyright Button & Level Selector
        self.btn_anti_copyright = QPushButton("🛡️ កាត់ផ្តាច់ Copyright (Auto) ▾")
        self.btn_anti_copyright.setObjectName("BtnGlass")
        self.btn_anti_copyright.setFixedHeight(30)
        self.btn_anti_copyright.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; "
            "padding: 2px 10px; color: #F1F5F9; font-size: 11px; font-weight: 600; } "
            "QPushButton:hover { background: #282D37; border-color: #3B82F6; color: #FFFFFF; } "
            "QPushButton:disabled { color: #94A3B8; border-color: #2C323C; background: #181B21; }"
        )
        self.btn_anti_copyright.setEnabled(False)
        self.anti_copyright_menu = QMenu(self)
        self.anti_copyright_menu.setStyleSheet("""
            QMenu { background: #181B21; color: #F1F5F9; border: 1px solid #2C323C; border-radius: 6px; padding: 4px; }
            QMenu::item { padding: 6px 14px; border-radius: 4px; font-size: 11px; }
            QMenu::item:selected { background: #20242C; color: #3B82F6; }
        """)
        self.act_ac_light = self.anti_copyright_menu.addAction("🟢 កម្រិតស្រាល (Natural Safe)", lambda: self._apply_anti_copyright_preset("light"))
        self.act_ac_medium = self.anti_copyright_menu.addAction("🟡 កម្រិតមធ្យម (Standard Bypass - Recom.)", lambda: self._apply_anti_copyright_preset("medium"))
        self.act_ac_strong = self.anti_copyright_menu.addAction("🔴 កម្រិតខ្លាំង (Max Fingerprint Break)", lambda: self._apply_anti_copyright_preset("strong"))
        self.anti_copyright_menu.addSeparator()
        self.act_ac_custom = self.anti_copyright_menu.addAction("⚙️ កំណត់ជម្រើសលម្អិត (Advanced Anti-Copyright Settings)...", self._open_anti_copyright_dialog)
        self.btn_anti_copyright.setMenu(self.anti_copyright_menu)
        step_layout.addWidget(self.btn_anti_copyright)

        step_layout.addStretch()

        # Quick-Access Studio Buttons extracted from Tools Menu (placed on Step Bar so Top Bar never clips)
        self.btn_top_redo = QPushButton("🔄 កំណត់ឡើងវិញ" if self.lang == "kh" else "🔄 Re-do")
        self.btn_top_redo.setObjectName("BtnGlass")
        self.btn_top_redo.setFixedHeight(28)
        self.btn_top_redo.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 10.5px; font-weight: 600; } "
            "QPushButton:hover { background: #282D37; border-color: #3B82F6; color: #FFFFFF; }"
        )
        self.btn_top_redo.setToolTip("🔄 កំណត់ឡើងវិញ / Re-do Workflow (Reset Steps)")
        self.btn_top_redo.clicked.connect(self._open_reset_project_dialog)
        step_layout.addWidget(self.btn_top_redo)

        self.btn_top_setup = QPushButton("⚙️ Setup && AI")
        self.btn_top_setup.setObjectName("BtnGlass")
        self.btn_top_setup.setFixedHeight(28)
        self.btn_top_setup.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 10.5px; font-weight: 600; } "
            "QPushButton:hover { background: #282D37; border-color: #3B82F6; color: #FFFFFF; }"
        )
        self.btn_top_setup.setToolTip("🛠️ ពិនិត្យប្រព័ន្ធ & ម៉ូដែល AI (Setup & Models Manager)")
        self.btn_top_setup.clicked.connect(self._open_setup_manager_dialog)
        step_layout.addWidget(self.btn_top_setup)

        self.btn_step_projects = QPushButton("📁 Projects")
        self.btn_step_projects.setObjectName("BtnGlass")
        self.btn_step_projects.setFixedHeight(28)
        self.btn_step_projects.setToolTip("📁 បើកគម្រោងចាស់ៗ (Recent Projects)")
        self.btn_step_projects.clicked.connect(self._open_projects_dialog)
        step_layout.addWidget(self.btn_step_projects)

        self.btn_close_project = QPushButton("🔒 បិទ Project" if self.lang == "kh" else "🔒 Close Project")
        self.btn_close_project.setObjectName("BtnGlass")
        self.btn_close_project.setFixedHeight(28)
        self.btn_close_project.setEnabled(False)
        self.btn_close_project.setStyleSheet(
            "QPushButton { background: #161922; border: 1px solid #2C323C; border-radius: 6px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 10.5px; font-weight: 600; } "
            "QPushButton:hover { background: #20242C; border-color: #2563EB; color: #FFFFFF; } "
            "QPushButton:disabled { color: #64748B; border-color: #20242C; background: #11141B; }"
        )
        self.btn_close_project.setToolTip(
            "បិទ Project បច្ចុប្បន្នចេញពីផ្ទាំង Tool ដើម្បីចាប់ផ្តើមការងារថ្មី (ទិន្នន័យត្រូវបានរក្សាទុកក្នុង Old Projects ទាំងអស់)"
        )
        self.btn_close_project.clicked.connect(lambda: self.close_current_project(confirm=True))
        step_layout.addWidget(self.btn_close_project)

        self.btn_step_voice_clone = QPushButton("🎙️ Voice Clone")
        self.btn_step_voice_clone.setObjectName("BtnGlass")
        self.btn_step_voice_clone.setFixedHeight(28)
        self.btn_step_voice_clone.setToolTip("🎙️ ក្លូនសំឡេងមនុស្សពិត (Voice Clone Studio)")
        self.btn_step_voice_clone.clicked.connect(self._open_voice_clone_studio)
        self.btn_step_voice_clone.setVisible(False)
        step_layout.addWidget(self.btn_step_voice_clone)

        self.btn_step_roles = QPushButton("🗣️ តួអង្គ" if self.lang == "kh" else "🗣️ Roles")
        self.btn_step_roles.setObjectName("BtnGlass")
        self.btn_step_roles.setFixedHeight(28)
        self.btn_step_roles.setToolTip("🗣️ កំណត់សំឡេងតួអង្គ (Multi-Speaker Role Mapper)")
        self.btn_step_roles.clicked.connect(self._open_speaker_mapper_dialog)
        step_layout.addWidget(self.btn_step_roles)

        self.btn_workflow_views = QPushButton("🔀 មើលដំណើរការ ▾" if self.lang == "kh" else "🔀 Workflow Views ▾")
        self.btn_top_workflow = self.btn_workflow_views  # alias safety without touching btn_step_roles
        self.btn_workflow_views.setObjectName("BtnGlass")
        self.btn_workflow_views.setFixedHeight(28)
        self.btn_workflow_views.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 10.5px; font-weight: 600; } "
            "QPushButton:hover { background: #282D37; border-color: #3B82F6; color: #FFFFFF; }"
        )
        self.btn_workflow_views.setToolTip("បើកផ្ទាំងមើលដំណើរការកម្មវិធីផ្ទាល់ Real-Time (Flowchart / Metrics / Console Log / Mini HUD)")
        self.workflow_views_menu = QMenu(self)
        self.workflow_views_menu.setStyleSheet("""
            QMenu { background: #181B21; color: #F1F5F9; border: 1px solid #2C323C; border-radius: 6px; padding: 4px; }
            QMenu::item { padding: 6px 14px; border-radius: 4px; font-size: 11px; }
            QMenu::item:selected { background: #20242C; color: #3B82F6; }
        """)
        self.act_wf_flow = self.workflow_views_menu.addAction("🔀 Visual Pipeline Flow (Flowchart ផ្ទាល់)", lambda: self._open_workflow_view(0, False))
        self.act_wf_metrics = self.workflow_views_menu.addAction("📊 Live Stage Metrics (តារាងស្ថិតិផ្ទាល់)", lambda: self._open_workflow_view(1, False))
        self.act_wf_log = self.workflow_views_menu.addAction("📜 Live Process Log (កំណត់ត្រា Real-Time)", lambda: self._open_workflow_view(2, False))
        self.act_wf_links = self.workflow_views_menu.addAction("🔗 Workflow & Free AI Links (តំណភ្ជាប់)", lambda: self._open_workflow_view(3, False))
        self.act_wf_diag = self.workflow_views_menu.addAction("🧪 Deep Self-Test (Start -> Export Alert)", self._open_deep_diagnostic_dialog)
        self.workflow_views_menu.addSeparator()
        self.act_wf_mini = self.workflow_views_menu.addAction("📌 Mini Live Monitor (ផ្ទាំងតូចជាប់លើអេក្រង់)", lambda: self._open_workflow_view(0, True))
        self.act_wf_auto = self.workflow_views_menu.addAction("⚡ Auto-Open Workflow ពេលចាប់ផ្តើមដំណើរការ")
        self.act_wf_auto.setCheckable(True)
        self.act_wf_auto.setChecked(False)
        self.btn_workflow_views.setMenu(self.workflow_views_menu)
        step_layout.addWidget(self.btn_workflow_views)

        self.btn_import_social = QPushButton("🔗 Social Link")
        self.btn_import_social.setObjectName("BtnGlass")
        self.btn_import_social.setToolTip("នាំចូលវីដេអូពី 100+ Sites (TikTok, Douyin, YouTube, FB, Bilibili, Vimeo... Paste Link)")
        self.btn_import_social.clicked.connect(self._open_social_link_importer)
        step_layout.addWidget(self.btn_import_social)

        self.btn_clean_noise = QPushButton("🧹 សម្អាតសំរាម" if self.lang == "kh" else "🧹 Clean Noise")
        self.btn_clean_noise.setObjectName("BtnGlass")
        self.btn_clean_noise.setToolTip("លុបអក្សរ Watermark ដដែលៗ និងជួរសំរាមដោយស្វ័យប្រវត្តិ")
        self.btn_clean_noise.clicked.connect(self._run_clean_noise)
        self.btn_clean_noise.setVisible(False)

        root.addWidget(self.step_bar)

        # =====================================================================
        # 3. CAPCUT 3-COLUMN STUDIO WORKSPACE (42% Left | 34% Center | 24% Right)
        # =====================================================================
        top_split = QSplitter(Qt.Horizontal)
        top_split.setChildrenCollapsible(False)

        # --- PANE 1 (LEFT 42%): Media & Bilingual Script Studio ---
        left_pane = QFrame()
        left_pane.setObjectName("TopBar")
        left_v = QVBoxLayout(left_pane)
        left_v.setContentsMargins(6, 6, 6, 6)
        left_v.setSpacing(4)

        # Left Stack: Page 0 = CapCut "+ Import" DropZone | Page 1 = Subtitle & Voice Table
        self.stack = QStackedWidget()

        drop_zone = QFrame()
        drop_zone.setObjectName("DropZone")
        dz_layout = QVBoxLayout(drop_zone)
        dz_layout.setAlignment(Qt.AlignCenter)
        dz_layout.setSpacing(10)

        dz_icon = QLabel()
        if logo_path.exists():
            dz_pix = QPixmap(str(logo_path)).scaled(135, 135, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            dz_icon.setPixmap(dz_pix)
        else:
            dz_icon.setText("🎬")
            dz_icon.setStyleSheet("font-size: 42px;")
        dz_icon.setAlignment(Qt.AlignCenter)

        self.dz_text = QLabel()
        self.dz_text.setObjectName("DropTitle")
        self.dz_text.setAlignment(Qt.AlignCenter)

        self.dz_hint = QLabel()
        self.dz_hint.setObjectName("DropHint")
        self.dz_hint.setAlignment(Qt.AlignCenter)

        self.dz_btn = QPushButton()
        self.dz_btn.setObjectName("BtnBlue")
        self.dz_btn.setFixedWidth(200)
        self.dz_btn.clicked.connect(self._browse_video)

        self.dz_social_btn = QPushButton("🔗 នាំចូលពី Social Link (TikTok/Douyin/YT)")
        self.dz_social_btn.setObjectName("BtnGlass")
        self.dz_social_btn.setFixedWidth(270)
        self.dz_social_btn.clicked.connect(self._open_social_link_importer)

        dz_layout.addWidget(dz_icon)
        dz_layout.addWidget(self.dz_text)
        dz_layout.addWidget(self.dz_hint)
        dz_layout.addSpacing(6)
        dz_layout.addWidget(self.dz_btn, alignment=Qt.AlignCenter)
        dz_layout.addWidget(self.dz_social_btn, alignment=Qt.AlignCenter)

        self.table = QTableWidget(0, 7)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(48)
        self.table.setColumnHidden(0, True)
        self.table.setColumnWidth(1, 74)    # Timecode stacked (00:00.2 / 00:05.6)
        self.table.setColumnWidth(4, 115)   # Voice (Female/Male/Inner Thought)
        self.table.setColumnWidth(5, 34)    # Play button (▶)
        self.table.setColumnWidth(6, 72)    # State (● Voiced)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.itemChanged.connect(self._on_cell_edited)
        self.table.cellClicked.connect(self._on_row_clicked)

        # Transcript Table Container with Studio Quick Toolbar & Centered Empty State Overlay
        table_container = QWidget()
        table_container_v = QVBoxLayout(table_container)
        table_container_v.setContentsMargins(0, 0, 0, 0)
        table_container_v.setSpacing(4)

        # Compact Studio Quick Toolbar above Script Table
        script_toolbar = QHBoxLayout()
        script_toolbar.setContentsMargins(2, 2, 2, 2)
        script_toolbar.setSpacing(6)

        # 1. Bulk Voice Selector
        self.combo_bulk_voice = QComboBox()
        self.combo_bulk_voice.setFixedHeight(27)
        self.combo_bulk_voice.setStyleSheet(
            "QComboBox { background: #181C24; border: 1px solid #2A3142; border-radius: 5px; "
            "padding: 2px 6px; color: #F4F6FB; font-size: 11px; } "
            "QComboBox::drop-down { border: none; width: 14px; }"
        )
        self.combo_bulk_voice.addItem("🎙 Bulk Voice...", "")
        self.combo_bulk_voice.addItem("🎙 Set Selected -> Female", "female")
        self.combo_bulk_voice.addItem("🎙 Set Selected -> Male", "male")
        self.combo_bulk_voice.addItem("🎙 Set ALL Rows -> Female", "all_female")
        self.combo_bulk_voice.addItem("🎙 Set ALL Rows -> Male", "all_male")
        self.combo_bulk_voice.setToolTip("កំណត់សំឡេងតួអង្គច្រើនជួរព្រមគ្នា (Bulk Voice Assignment)")
        self.combo_bulk_voice.currentIndexChanged.connect(self._on_bulk_voice_selected)

        # 2. Global Khmer TTS Speed Multiplier
        self.combo_tts_speed = QComboBox()
        self.combo_tts_speed.setFixedHeight(27)
        self.combo_tts_speed.setStyleSheet(
            "QComboBox { background: #181C24; border: 1px solid #2A3142; border-radius: 5px; "
            "padding: 2px 6px; color: #F4F6FB; font-size: 11px; } "
            "QComboBox::drop-down { border: none; width: 14px; }"
        )
        self.combo_tts_speed.addItem("⚡ 0.90x", 0.90)
        self.combo_tts_speed.addItem("⚡ 1.00x", 1.00)
        self.combo_tts_speed.addItem("⚡ 1.10x", 1.10)
        self.combo_tts_speed.addItem("⚡ 1.20x", 1.20)
        self.combo_tts_speed.addItem("⚡ 1.30x", 1.30)
        self.combo_tts_speed.setCurrentIndex(1)
        self.combo_tts_speed.setToolTip("ល្បឿនអានសំឡេងខ្មែរទូទៅ (Global Khmer TTS Speed Multiplier)")
        self.combo_tts_speed.currentIndexChanged.connect(self._on_tts_speed_changed)
        self.tts_speed_mult = 1.0

        # 3. Auto Chinese Subtitle Blur Toggle
        self.btn_bottom_blur = QPushButton("🌫 Auto Blur Chinese")
        self.btn_bottom_blur.setObjectName("BtnGlass")
        self.btn_bottom_blur.setFixedHeight(27)
        self.btn_bottom_blur.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 5px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 11px; font-weight: 600; } "
            "QPushButton:hover { background: #282D37; border-color: #3B82F6; color: #FFFFFF; } "
            "QPushButton:checked { background: #1E3A8A; border-color: #3B82F6; color: #FFFFFF; }"
        )
        self.btn_bottom_blur.setCheckable(True)
        self.btn_bottom_blur.setToolTip("បើក/បិទ Blur បាំងអក្សរចិនក្នុងវីដេអូដោយស្វ័យប្រវត្តិតែ 1 Click (Auto Blur Chinese Subtitles)")
        self.btn_bottom_blur.clicked.connect(self._toggle_bottom_blur)

        # 3B. Auto Clean Leaked Chinese Text in Script Table
        self.btn_clean_chinese = QPushButton("🧹 Clean ZH")
        self.btn_clean_chinese.setObjectName("BtnGlass")
        self.btn_clean_chinese.setFixedHeight(27)
        self.btn_clean_chinese.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 5px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 11px; font-weight: 600; } "
            "QPushButton:hover { background: #282D37; border-color: #3B82F6; color: #FFFFFF; }"
        )
        self.btn_clean_chinese.setToolTip("លុបអក្សរចិនដែលជ្រុះក្នុងជួរខ្មែរទាំងអស់ដោយស្វ័យប្រវត្តិតែ 1 Click (Auto Clean Chinese in Script)")
        self.btn_clean_chinese.clicked.connect(self._clean_chinese_from_khmer_script)

        # 4. Table Filter
        self.combo_table_filter = QComboBox()
        self.combo_table_filter.setFixedHeight(27)
        self.combo_table_filter.setStyleSheet(
            "QComboBox { background: #181C24; border: 1px solid #2A3142; border-radius: 5px; "
            "padding: 2px 6px; color: #F4F6FB; font-size: 11px; } "
            "QComboBox::drop-down { border: none; width: 14px; }"
        )
        self.combo_table_filter.addItem("🔍 All Lines", "all")
        self.combo_table_filter.addItem("⚠️ Untranslated Only", "untranslated")
        self.combo_table_filter.addItem("🎙️ Missing Audio", "unvoiced")
        self.combo_table_filter.addItem("👩 Female Only", "female")
        self.combo_table_filter.addItem("👨 Male Only", "male")
        self.combo_table_filter.setToolTip("ចម្រាញ់មើលតែជួរដែលត្រូវការ (Table Filter)")
        self.combo_table_filter.currentIndexChanged.connect(self._apply_table_filter)

        script_toolbar.addWidget(self.combo_bulk_voice)
        script_toolbar.addWidget(self.combo_tts_speed)
        script_toolbar.addWidget(self.btn_bottom_blur)
        script_toolbar.addWidget(self.btn_clean_chinese)

        self.btn_review_qa = QPushButton("🧑‍🏫 Review QA")
        self.btn_review_qa.setObjectName("BtnGlass")
        self.btn_review_qa.setFixedHeight(27)
        self.btn_review_qa.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 5px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 11px; font-weight: 600; } "
            "QPushButton:hover { background: #282D37; border-color: #3B82F6; color: #FFFFFF; }"
        )
        self.btn_review_qa.setToolTip("បើកផ្ទាំង Human Review, Translation Memory, HTML Preview និង JSON/CSV Reports")
        self.btn_review_qa.clicked.connect(self._open_review_dialog)
        script_toolbar.addWidget(self.btn_review_qa)

        self.btn_story_bible = QPushButton("📖 Story Bible")
        self.btn_story_bible.setObjectName("BtnGlass")
        self.btn_story_bible.setFixedHeight(27)
        self.btn_story_bible.setStyleSheet(
            "QPushButton { background: #161922; border: 1px solid #2A3142; border-radius: 5px; "
            "padding: 2px 8px; color: #F1F5F9; font-size: 11px; font-weight: 600; } "
            "QPushButton:hover { border-color: #2563EB; color: #FFFFFF; }"
        )
        self.btn_story_bible.setToolTip("ពិនិត្យ/កែតម្រូវ Story Bible (តួអង្គ, សព្វនាមបង/អូន/ខ្ញុំ/ឯង, Glossary) មុន ឬក្រោយបកប្រែ")
        self.btn_story_bible.clicked.connect(self._open_story_bible_dialog)
        script_toolbar.addWidget(self.btn_story_bible)

        self.btn_toggle_inline_batch = QPushButton("📦 Batch Split")
        self.btn_toggle_inline_batch.setCheckable(True)
        self.btn_toggle_inline_batch.setFixedHeight(27)
        self.btn_toggle_inline_batch.setStyleSheet(
            "QPushButton { background: #181C24; border: 1px solid #2A3142; border-radius: 5px; "
            "padding: 2px 8px; color: #F4F6FB; font-size: 11px; font-weight: 600; } "
            "QPushButton:hover { border-color: #3B82F6; color: #60A5FA; } "
            "QPushButton:checked { background: #1E3A8A; border-color: #3B82F6; color: #FFFFFF; }"
        )
        self.btn_toggle_inline_batch.setToolTip("បើក/បិទ តារាង Batch Queue & Auto-Split Episodes (10m/15m/20m) ក្នុងផ្ទាំងតែមួយ")
        self.btn_toggle_inline_batch.toggled.connect(self._on_toggle_inline_batch_drawer)
        script_toolbar.addWidget(self.btn_toggle_inline_batch)

        script_toolbar.addStretch()
        script_toolbar.addWidget(self.combo_table_filter)

        table_container_v.addLayout(script_toolbar)

        table_stack_w = QWidget()
        table_stack = QStackedLayout(table_stack_w)
        table_stack.setStackingMode(QStackedLayout.StackAll)
        table_stack.addWidget(self.table)

        self.table_empty_state = QFrame()
        self.table_empty_state.setObjectName("EmptyStateFrame")
        self.table_empty_state.setStyleSheet(
            "QFrame#EmptyStateFrame { background: rgba(18, 21, 27, 0.95); border: 1px dashed #252A36; border-radius: 8px; }"
        )
        empty_layout = QVBoxLayout(self.table_empty_state)
        empty_layout.setAlignment(Qt.AlignCenter)
        empty_layout.setSpacing(8)

        lbl_empty_icon = QLabel("📝")
        lbl_empty_icon.setStyleSheet("font-size: 36px;")
        lbl_empty_icon.setAlignment(Qt.AlignCenter)

        self.lbl_empty_title = QLabel("មិនទាន់មានអត្ថបទរត់នៅឡើយទេ" if self.lang == "kh" else "No transcript loaded yet")
        self.lbl_empty_title.setStyleSheet("font-size: 14px; font-weight: 700; color: #F4F6FB;")
        self.lbl_empty_title.setAlignment(Qt.AlignCenter)

        self.lbl_empty_sub = QLabel(
            "ចុច 'បើកវីដេអូ' និង 'ស្កេនសំឡេង' ដើម្បីទាញយកអក្សរស្វ័យប្រវត្តិ" if self.lang == "kh"
            else "Click 'Open Video' and run 'Scan ZH' to auto-generate bilingual lines"
        )
        self.lbl_empty_sub.setStyleSheet("font-size: 11.5px; color: #8E95A5;")
        self.lbl_empty_sub.setAlignment(Qt.AlignCenter)

        empty_layout.addWidget(lbl_empty_icon)
        empty_layout.addWidget(self.lbl_empty_title)
        empty_layout.addWidget(self.lbl_empty_sub)

        table_stack.addWidget(self.table_empty_state)
        table_container_v.addWidget(table_stack_w, 1)

        self.stack.addWidget(drop_zone)
        self.stack.addWidget(table_container)
        left_v.addWidget(self.stack, 1)

        # Inline Collapsible Batch Queue & Auto-Episode Splitter Drawer (No Separate Window!)
        from ui.widgets.batch_queue_drawer import BatchQueueDrawer
        self.inline_batch_drawer = BatchQueueDrawer(parent=self)
        self.inline_batch_drawer.setVisible(False)
        self.inline_batch_drawer.queue_item_selected.connect(self._on_inline_batch_item_selected)
        left_v.addWidget(self.inline_batch_drawer)

        # --- PANE 2 (CENTER): Video Preview Player ---
        self.video_editor = VideoPreviewEditor()
        self.video_editor.set_database(self.db)
        self.video_editor.edits_changed.connect(self._on_edits_changed)
        self.video_editor.generate_hook_requested.connect(self._run_generate_viral_hook)

        center_pane = QFrame()
        center_pane.setObjectName("TopBar")
        center_v = QVBoxLayout(center_pane)
        center_v.setContentsMargins(8, 6, 8, 8)
        center_v.setSpacing(4)
        self.lbl_player_hdr = QLabel("🎬 Player — Live Khmer Dubbing Preview")
        self.lbl_player_hdr.setObjectName("SubTitle")
        center_v.addWidget(self.lbl_player_hdr)
        center_v.addWidget(self.video_editor, 1)

        # ប៊ូតុង 🔔 SFX ▾ នៅជាប់ប៊ូតុងបញ្ជា Player (|< < ▶ > >|)
        self.btn_sfx = QPushButton("🔔 SFX ▾")
        self.btn_sfx.setFixedHeight(26)
        self.btn_sfx.setToolTip("បន្ថែមសំឡេង Effect ត្រង់ម៉ោងវីដេអូបច្ចុប្បន្ន")
        self.btn_sfx.setStyleSheet(
            "background-color: #20242C; color: #F1F5F9; border: 1px solid #2C323C; border-radius: 5px; padding: 2px 8px; font-size: 10.5px; font-weight: 700;"
        )
        self.btn_sfx.clicked.connect(self._open_sfx_menu)
        self.video_editor.transport_layout.addWidget(self.btn_sfx)

        # --- PANE 3 (RIGHT): Unified Responsive Inspector (Classic Visual | AI Studio | VideoFX | Combined) ---
        right_pane = QFrame()
        right_pane.setObjectName("TopBar")
        right_pane.setMinimumWidth(325)
        right_pane.setMaximumWidth(580)
        right_v = QVBoxLayout(right_pane)
        right_v.setContentsMargins(10, 8, 10, 8)
        right_v.setSpacing(6)

        self.lbl_det = QLabel("⚙ Details & Visual Inspector")
        self.lbl_det.setStyleSheet("color: #00C4CC; font-weight: 800; font-size: 13px;")
        right_v.addWidget(self.lbl_det)

        # Wrap Classic Visual Inspector into a container widget so it can switch/combine seamlessly
        classic_inspector_w = QWidget()
        classic_v = QVBoxLayout(classic_inspector_w)
        classic_v.setContentsMargins(0, 0, 0, 0)
        classic_v.setSpacing(6)
        classic_v.addWidget(self.video_editor.preset_widget)
        if hasattr(self.video_editor, "inspector_nav_widget"):
            classic_v.addWidget(self.video_editor.inspector_nav_widget)
        self.video_editor.tabs.setMaximumHeight(16777215)
        classic_v.addWidget(self.video_editor.tabs, 1)

        from ui.widgets.integrated_workspace_panel import IntegratedInspectorContainer
        self.integrated_inspector = IntegratedInspectorContainer(classic_inspector_w, parent=self)
        self.integrated_inspector.mode_changed.connect(self._on_workspace_mode_changed)
        self.integrated_inspector.render_preview_requested.connect(self._on_integrated_render_preview)
        self.integrated_inspector.run_ai_pipeline_requested.connect(self._on_integrated_run_pipeline)
        self.integrated_inspector.save_vfxproj_requested.connect(self._on_integrated_save_vfxproj)
        self.integrated_inspector.load_vfxproj_requested.connect(self._on_integrated_load_vfxproj)
        self.integrated_inspector.speaker_mapper_requested.connect(self._open_speaker_mapper_dialog)
        self.integrated_inspector.inspector_tabs.emotion_tag_selected.connect(self._on_integrated_emotion_tag_selected)
        self.integrated_inspector.settings_changed.connect(self._on_integrated_settings_changed)
        self.integrated_inspector.perf_profile_changed.connect(self._on_integrated_perf_profile_changed)
        right_v.addWidget(self.integrated_inspector, 1)

        # Original Video Sound Slider + Keep BGM Only Vocal Remover Toggle (Feature 2)
        self.btn_keep_bgm_only = QPushButton("🎼 Keep BGM Only (បំបាត់សំឡេងនិយាយដើម)")
        self.btn_keep_bgm_only.setCheckable(True)
        self.btn_keep_bgm_only.setCursor(Qt.PointingHandCursor)
        self.btn_keep_bgm_only.setFixedHeight(28)
        self.btn_keep_bgm_only.setStyleSheet(
            "QPushButton { background: #20242C; border: 1px solid #2C323C; border-radius: 6px; "
            "padding: 3px 8px; color: #F1F5F9; font-size: 10.5px; font-weight: 600; } "
            "QPushButton:hover { border-color: #3B82F6; color: #FFFFFF; } "
            "QPushButton:checked { background: #1E3A8A; border: 1.5px solid #3B82F6; color: #FFFFFF; }"
        )
        self.btn_keep_bgm_only.setToolTip(
            "បំបាត់សំឡេងនិយាយចិនដើម (AI Vocal Remover) ដោយរក្សាទុកតែភ្លេង BGM និងសំឡេង Effect ដើមនៅក្រោមសំឡេងខ្មែរ"
        )
        self.btn_keep_bgm_only.toggled.connect(self._on_toggle_keep_bgm_only)
        right_v.addWidget(self.btn_keep_bgm_only)

        bgm_box = QHBoxLayout()
        self.lbl_bgm = QLabel()
        self.lbl_bgm.setObjectName("BgmLbl")
        saved_bgm = int(self.db.get_setting("bgm_volume_pct", "0"))
        self.bgm_slider = QSlider(Qt.Horizontal)
        self.bgm_slider.setRange(0, 100)
        self.bgm_slider.setValue(saved_bgm)
        self.bgm_slider.valueChanged.connect(self._on_bgm_changed)
        self.bgm_slider.sliderReleased.connect(self._rebuild_smooth_preview)
        self.lbl_bgm_val = QLabel(f"{saved_bgm}%")
        self.lbl_bgm_val.setFixedWidth(38)
        self.lbl_bgm_val.setObjectName("BgmValLbl")
        bgm_box.addWidget(self.lbl_bgm)
        bgm_box.addWidget(self.bgm_slider, 1)
        bgm_box.addWidget(self.lbl_bgm_val)
        right_v.addLayout(bgm_box)

        right_pane.setMinimumWidth(325)
        self.top_split = top_split
        self.left_pane = left_pane
        self.center_pane = center_pane
        self.right_pane = right_pane
        top_split.addWidget(left_pane)
        top_split.addWidget(center_pane)
        top_split.addWidget(right_pane)
        top_split.setStretchFactor(0, 45)
        top_split.setStretchFactor(1, 30)
        top_split.setStretchFactor(2, 25)
        top_split.setSizes([540, 370, 340])
        self._refresh_top_workspace_buttons("dub")

        # =====================================================================
        # 3. BOTTOM MULTI-TRACK VISUAL TIMELINE (Video + KH Sub + KH Dub Tracks)
        # =====================================================================
        self.timeline_tracks = CapCutTimelineWidget()
        self.timeline = self.timeline_tracks
        self.timeline_tracks.seek_requested.connect(self.video_editor.seek_to_ms)
        self.timeline_tracks.segment_selected.connect(self._on_timeline_segment_clicked)
        self.timeline_tracks.gap_action_requested.connect(self._on_timeline_gap_action)
        self.timeline_tracks.segment_action_requested.connect(self._on_timeline_segment_action)
        self.timeline_tracks.fill_gaps_clicked.connect(lambda: self._run_fill_timeline_gaps())
        self.timeline_tracks.dub_missing_clicked.connect(self._show_dub_missing_menu)
        self.timeline_tracks.auto_sfx_clicked.connect(self._run_auto_place_emotion_sfx)
        self.timeline_tracks.play_pause_requested.connect(self.video_editor.toggle_play)
        self.video_editor.playback_state_changed.connect(self.timeline_tracks.set_playing)
        self.video_editor.position_ms_changed.connect(self.timeline_tracks.set_position)
        self.video_editor.position_synced.connect(self.timeline_tracks.set_position)
        self.video_editor.duration_ms_changed.connect(
            lambda dur: self.timeline_tracks.set_data(dur, self.db.get_segments(self.project_id) if self.project_id else [])
        )

        main_v_split = QSplitter(Qt.Vertical)
        main_v_split.setChildrenCollapsible(False)
        main_v_split.addWidget(top_split)
        main_v_split.addWidget(self.timeline_tracks)
        main_v_split.setStretchFactor(0, 72)
        main_v_split.setStretchFactor(1, 28)
        main_v_split.setSizes([490, 165])

        root.addWidget(main_v_split, 1)

        # =====================================================================
        # 4. SLIM STATUS & PROGRESS FOOTER
        # =====================================================================
        footer = QHBoxLayout()
        footer.setContentsMargins(4, 0, 4, 0)
        footer.setSpacing(10)

        self.status_lbl = QLabel()
        self.status_lbl.setObjectName("StatusLbl")

        self.pbar = QProgressBar()
        self.pbar.setRange(0, 100)
        self.pbar.setValue(0)
        self.pbar.setTextVisible(True)
        self.pbar.setFormat("%p%")
        self.pbar.setFixedSize(165, 20)

        self.lbl_pbar_pct = QLabel("0%")
        self.lbl_pbar_pct.setFixedWidth(44)
        self.lbl_pbar_pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_pbar_pct.setStyleSheet(
            "color: #94A3B8; font-family: 'Consolas', monospace; font-size: 11.5px; font-weight: 700;"
        )

        self.btn_stop = QPushButton("⏹ Stop")
        self.btn_stop.setObjectName("BtnRose")
        self.btn_stop.setFixedHeight(26)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setToolTip("បញ្ឈប់ការស្កេន/បកប្រែភ្លាមៗ និងរក្សាទុកទិន្នន័យដែលធ្វើរួច")
        self.btn_stop.clicked.connect(self._stop_worker)

        footer.addWidget(self.status_lbl, 1)
        footer.addWidget(self.pbar)
        footer.addWidget(self.lbl_pbar_pct)
        footer.addWidget(self.btn_stop)
        root.addLayout(footer)

        self._apply_button_cursors(central)

    def _apply_button_cursors(self, parent_widget):
        from PySide6.QtWidgets import QPushButton, QToolButton
        for btn in parent_widget.findChildren(QPushButton):
            btn.setCursor(Qt.PointingHandCursor)
        for btn in parent_widget.findChildren(QToolButton):
            btn.setCursor(Qt.PointingHandCursor)

    def _probe_encoder_async(self):
        """Runs the 0.1s FFmpeg GPU check in a tiny background thread on startup."""
        class ProbeThread(QThread):
            done = Signal(str)
            def run(self):
                self.done.emit(MediaEngine.get_encoder_label())

        self._probe_thread = ProbeThread(self)
        self._probe_thread.done.connect(self._on_encoder_probed)
        self._probe_thread.start()

    def _on_encoder_probed(self, label: str):
        self._hw_encoder_label = label
        self._update_encoder_badge()

    def _on_edits_changed(self, ed: dict):
        if self.project_id:
            ed_to_save = {k: v for k, v in ed.items() if k != "project_id"}
            self.db.update_project_edits(self.project_id, edits_dict=ed_to_save)
        if hasattr(self, "btn_bottom_blur"):
            self.btn_bottom_blur.blockSignals(True)
            self.btn_bottom_blur.setChecked(bool(ed.get("mask_enabled", 0) or ed.get("auto_blur_chinese", 0)))
            self.btn_bottom_blur.blockSignals(False)
        if hasattr(self, "btn_keep_bgm_only") and "keep_bgm_only" in ed:
            self.btn_keep_bgm_only.blockSignals(True)
            self.btn_keep_bgm_only.setChecked(bool(ed.get("keep_bgm_only", 0)))
            self.btn_keep_bgm_only.blockSignals(False)
        if hasattr(self, "integrated_inspector") and not getattr(self, "_syncing_settings", False):
            self._syncing_settings = True
            try:
                lut_val = str(ed.get("lut_preset") or "none").strip()
                sync_patch = {
                    "mask_enabled": bool(ed.get("mask_enabled", 0)),
                    "bottom_cover_box": bool(ed.get("auto_blur_chinese", 0) or ed.get("mask_enabled", 0)),
                    "lut_enabled": bool(lut_val and lut_val.lower() != "none"),
                }
                if ed.get("sub_font_size"):
                    sync_patch["font_size"] = int(ed["sub_font_size"])
                if ed.get("sub_font_family"):
                    sync_patch["font_family"] = str(ed["sub_font_family"])
                if "keep_bgm_only" in ed:
                    cur_voc = str(self.integrated_inspector.inspector_tabs.combo_vocal.currentText() or "")
                    if bool(ed.get("keep_bgm_only", 0)):
                        if "duck" in cur_voc.lower() or not cur_voc:
                            sync_patch["vocal_removal_engine"] = "Demucs (htdemucs - True Vocal & BGM/SFX Stem Separation)"
                    else:
                        sync_patch["vocal_removal_engine"] = "Duck Original Audio -18dB"
                self.integrated_inspector.sync_from_settings(sync_patch)
            finally:
                self._syncing_settings = False
        self._update_encoder_badge()

    def _update_encoder_badge(self):
        if not hasattr(self, "lbl_encoder"):
            return
        edits = self.db.get_project_edits(self.project_id) if self.project_id else {}
        is_rendering = MediaEngine.needs_video_render(edits)
        if not getattr(self, "sys_monitor", None) or not self.sys_monitor.isRunning():
            if is_rendering:
                hw_label = getattr(self, "_hw_encoder_label", "🚀 Fast Engine")
                self.lbl_encoder.setText(hw_label)
            else:
                self.lbl_encoder.setText(tr(self.lang, "mode_fast_copy"))
        if is_rendering:
            self.lbl_encoder.setStyleSheet(
                "background-color: #20242C; color: #3B82F6; border: 1px solid #3B82F6; "
                "border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 700;"
            )
        else:
            self.lbl_encoder.setStyleSheet(
                "background-color: #20242C; color: #94A3B8; border: 1px solid #2C323C; "
                "border-radius: 6px; padding: 3px 9px; font-size: 11px; font-weight: 600;"
            )

    def _set_theme(self, theme_key: str):
        self.db.set_setting("ui_theme", theme_key)
        app = QApplication.instance()
        apply_app_palette(app, theme_key)
        app.setStyleSheet(build_stylesheet(theme_key))

    def _toggle_language(self):
        self.lang = "kh" if self.lang == "en" else "en"
        self.db.set_setting("ui_lang", self.lang)
        self._apply_language()

    def _apply_language(self):
        L = self.lang
        from core.updater import get_effective_app_version
        cur_ver = get_effective_app_version()
        title_text = f"{tr(L, 'app_title')} v{cur_ver}"
        self.setWindowTitle(title_text)
        self.lbl_title.setText(title_text)
        self.btn_lang.setText(tr(L, "lang_btn"))

        if not self.video_path and not self.project_id:
            self.lbl_file.setText(tr(L, "no_video"))
            self.status_lbl.setText(tr(L, "status_ready"))
        elif self.video_path:
            self._set_short_filename(Path(self.video_path).name)
            self.status_lbl.setText(tr(L, "status_loaded", name=Path(self.video_path).name))

        self.btn_open.setText(tr(L, "btn_open"))
        if hasattr(self, "btn_step_roles"):
            self.btn_step_roles.setText("🗣️ តួអង្គ" if L == "kh" else "🗣️ Roles")
        if hasattr(self, "btn_top_redo"):
            self.btn_top_redo.setText("🔄 កំណត់ឡើងវិញ" if L == "kh" else "🔄 Re-do / Reset")
        if hasattr(self, "btn_workflow_views"):
            self.btn_workflow_views.setText("🔀 មើលដំណើរការ ▾" if L == "kh" else "🔀 Workflow Views ▾")
        if hasattr(self, "act_wf_flow"):
            self.act_wf_flow.setText("🔀 Visual Pipeline Flow (Flowchart ផ្ទាល់)" if L == "kh" else "🔀 Visual Pipeline Flow")
            self.act_wf_metrics.setText("📊 Live Stage Metrics (តារាងស្ថិតិផ្ទាល់)" if L == "kh" else "📊 Live Stage Metrics")
            self.act_wf_log.setText("📜 Live Process Log (កំណត់ត្រា Real-Time)" if L == "kh" else "📜 Live Process Log")
            self.act_wf_links.setText("🔗 Workflow & Free AI Links (តំណភ្ជាប់)" if L == "kh" else "🔗 Workflow & Free AI Links")
            self.act_wf_diag.setText("🧪 Deep Self-Test (Start -> Export Alert)" if L == "kh" else "🧪 Deep Self-Test (Start -> Export)")
            self.act_wf_mini.setText("📌 Mini Live Monitor (ផ្ទាំងតូចជាប់លើអេក្រង់)" if L == "kh" else "📌 Mini Live Monitor")
            self.act_wf_auto.setText("⚡ Auto-Open Workflow ពេលចាប់ផ្តើមដំណើរការ" if L == "kh" else "⚡ Auto-Open Workflow on Task Start")
        if getattr(self, "_workflow_dialog", None) is not None:
            self._workflow_dialog.set_language(L)
        self.btn_import_social.setText("🔗 Social Link")
        if hasattr(self, "btn_tools"):
            self.btn_tools.setText("🛠️ Tools ▾" if L != "kh" else "🛠️ ឧបករណ៍ ▾")
        if hasattr(self, "act_tool_projects"):
            self.act_tool_projects.setText(tr(L, "btn_projects"))
            if hasattr(self, "act_tool_close_project"):
                self.act_tool_close_project.setText(
                    "🔒 បិទ Project បច្ចុប្បន្ន (ទុកក្នុង Old Projects)" if L == "kh"
                    else "🔒 Close Project (Keep in Old Projects)"
                )
            self.act_tool_batch.setText(tr(L, "btn_batch"))
            self.act_tool_glossary.setText("📖 វចនានុក្រម" if L == "kh" else "📖 Glossary")
            self.act_tool_find_replace.setText("🔍 កែពាក្យខុស" if L == "kh" else "🔍 Find && Replace")
            self.act_tool_voice_clone.setText("🎙️ ក្លូនសំឡេងមនុស្ស" if L == "kh" else "🎙️ Voice Clone")
            self.act_tool_settings.setText(tr(L, "btn_settings"))
        if hasattr(self, "btn_close_project"):
            self.btn_close_project.setText("🔒 បិទ Project" if L == "kh" else "🔒 Close Project")
        self.btn_projects.setText(tr(L, "btn_projects"))
        self.btn_batch.setText(tr(L, "btn_batch"))
        self.extract_mode.setItemText(0, tr(L, "mode_voice"))
        self.extract_mode.setItemText(1, tr(L, "mode_ocr"))
        self.extract_mode.setItemText(2, tr(L, "mode_hybrid"))
        self.btn_extract.setText(tr(L, "btn_extract"))
        self.btn_clean_noise.setText("🧹 សម្អាតសំរាម" if L == "kh" else "🧹 Clean Noise")
        self.btn_translate.setText(tr(L, "btn_translate"))
        self.btn_dub.setText(tr(L, "btn_dub"))
        if hasattr(self, "btn_make_dubbing"):
            self._update_button_states()
        self.btn_export.setText(tr(L, "btn_export") + " ▾")
        self.btn_glossary.setText("📖 វចនានុក្រម" if L == "kh" else "📖 Glossary")
        self.btn_find_replace.setText("🔍 កែពាក្យខុស (Replace)" if L == "kh" else "🔍 Find & Replace")
        self.btn_voice_clone.setText("🎙️ ក្លូនសំឡេងមនុស្ស" if L == "kh" else "🎙️ Voice Clone")
        self.btn_api_pool.setText("🔑 API Keys" if L != "kh" else "🔑 កូនសោ API")
        self.btn_settings.setText(tr(L, "btn_settings"))
        self.btn_update_pkg.setText("🔄 អាប់ដេតកូដ" if L == "kh" else "🔄 Update")
        self.btn_theme.setText("🎨 Theme ▾" if L == "en" else "🎨 រូបរាង ▾")
        if hasattr(self, "lbl_empty_title"):
            if L == "kh":
                self.lbl_empty_title.setText("មិនទាន់មានអត្ថបទរត់នៅឡើយទេ")
                self.lbl_empty_sub.setText("ចុច 'បើកវីដេអូ' ហើយចុច 'Make Dubbing' ដើម្បីដំណើរការទាំងអស់ជាស្វ័យប្រវត្តិ")
            else:
                self.lbl_empty_title.setText("No transcript loaded yet")
                self.lbl_empty_sub.setText("Click 'Open Video' then 'Make Dubbing' to run all steps before Export")

        self.btn_srt.setText(tr(L, "btn_srt"))
        self.act_imp_zh.setText(tr(L, "srt_imp_zh"))
        self.act_imp_kh.setText(tr(L, "srt_imp_kh"))
        self.act_exp_kh.setText(tr(L, "srt_exp_kh"))
        self.act_exp_zh.setText(tr(L, "srt_exp_zh"))
        self.act_exp_both.setText(tr(L, "srt_exp_both"))
        self.act_exp_ass.setText(tr(L, "srt_exp_ass"))
        self.act_glossary.setText(tr(L, "tools_glossary"))
        self.act_caption.setText(tr(L, "tools_caption"))

        self.dz_text.setText(tr(L, "dz_title"))
        self.dz_hint.setText(tr(L, "dz_hint"))
        self.dz_btn.setText(tr(L, "dz_btn"))
        self.dz_social_btn.setText(
            "🔗 នាំចូលពី 100+ Social & Video Sites" if L == "kh"
            else "🔗 Import from 100+ Social & Video Sites"
        )
        self.lbl_bgm.setText(tr(L, "lbl_bgm"))

        name_field = "name_kh" if L == "kh" else "name_en"
        for key, act in self.theme_actions.items():
            act.setText(THEMES[key][name_field])

        self._update_encoder_badge()

        self.table.setHorizontalHeaderLabels([
            "ID",
            tr(L, "col_time"),
            tr(L, "col_zh"),
            tr(L, "col_kh"),
            tr(L, "col_voice"),
            tr(L, "col_preview"),
            tr(L, "col_state"),
        ])
        # Refresh existing row dropdown labels when switching EN <-> KH
        for row in range(self.table.rowCount()):
            combo = self.table.cellWidget(row, 4)
            if isinstance(combo, QComboBox):
                cur_data = combo.currentData()
                combo.blockSignals(True)
                self._populate_voice_combo(combo, cur_data)
                combo.blockSignals(False)

    # --- Drag & Drop (Supports dropping 1 or up to 50 videos at once!) ---
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not urls:
            return
        valid_exts = {".mp4", ".mkv", ".mov", ".avi", ".flv"}
        files = [
            u.toLocalFile() for u in urls
            if Path(u.toLocalFile()).suffix.lower() in valid_exts
        ][:50]
        if len(files) == 1:
            self._load_video(files[0])
        elif len(files) > 1:
            self._merge_multiple_videos_into_workspace(files)

    def _on_source_video_relinked(self, new_path: str) -> None:
        """Persist a relinked (moved/renamed) source video for the current project everywhere."""
        if not new_path:
            return
        self.video_path = str(new_path)
        if self.project_id and self.db:
            try:
                self.db.update_project_video_path(self.project_id, self.video_path)
            except Exception as e:
                print(f"[Relink Source Warning] {e}")
        try:
            self._set_short_filename(Path(self.video_path).name)
        except Exception:
            pass
        if hasattr(self, "status_lbl"):
            self.status_lbl.setText(f"🔗 បានភ្ជាប់វីដេអូដើមឡើងវិញដោយស្វ័យប្រវត្តិ: {self.video_path}")

    def _ensure_source_video_available(self, interactive: bool = True) -> bool:
        """
        Make sure the project's source video still exists before Export / Make Dubbing.
        If the file was moved (e.g. into a sub-folder), find it automatically by name;
        otherwise ask the user to locate it once and save the new path to the project.
        """
        cur = str(self.video_path or "").strip()
        if cur and Path(cur).exists():
            return True
        if not self.project_id:
            return False
        from core.source_locator import locate_moved_video
        found = locate_moved_video(cur) if cur else ""
        if not found and interactive:
            QMessageBox.warning(
                self,
                "Ai Summarai",
                "រកមិនឃើញវីដេអូដើមនៅទីតាំងចាស់ទេ (ប្រហែលជាបានផ្លាស់ទី ឬប្តូរឈ្មោះ):\n"
                f"{cur or '(គ្មានទីតាំង)'}\n\n"
                "សូមជ្រើសរើសវីដេអូដើមម្តងទៀត ដើម្បីភ្ជាប់ទៅ Project វិញ (ទិន្នន័យបកប្រែ និងសំឡេងខ្មែរនៅដដែល)។",
            )
            start_dir = Path(cur).parent if cur else Path.home()
            hops = 0
            while not start_dir.exists() and start_dir != start_dir.parent and hops < 5:
                start_dir = start_dir.parent
                hops += 1
            new_path, _ = QFileDialog.getOpenFileName(
                self,
                "ជ្រើសរើសវីដេអូដើម (Locate Original Video)",
                str(start_dir),
                "Videos (*.mp4 *.mkv *.mov *.avi *.flv *.webm)",
            )
            if new_path and Path(new_path).exists():
                found = new_path
        if not found:
            return False
        self._on_source_video_relinked(found)
        return True

    def _browse_video(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, tr(self.lang, "btn_open"), "", "Videos (*.mp4 *.mkv *.mov *.avi *.flv)"
        )
        if not files:
            return
        if len(files) == 1:
            self._load_video(files[0])
        else:
            self._merge_multiple_videos_into_workspace(files[:50])

    def _open_social_link_importer(self):
        output_dir = Path("data/downloads")
        output_dir.mkdir(parents=True, exist_ok=True)
        dlg = SocialLinkImportDialog(self, output_dir=str(output_dir), lang=self.lang)
        dlg.import_requested.connect(self._on_social_download_completed)
        dlg.exec()

    def _on_social_download_completed(self, downloaded_files: list, should_merge: bool):
        if not downloaded_files:
            return
        if should_merge and len(downloaded_files) > 1:
            self._merge_multiple_videos_into_workspace(downloaded_files)
        else:
            self._load_video(downloaded_files[0])
            if len(downloaded_files) > 1:
                QMessageBox.information(
                    self, "Social Links Imported",
                    f"បានទាញយកវីដេអូទាំង {len(downloaded_files)} រួចរាល់!\n"
                    f"វីដេអូដំបូងត្រូវបានបើកលើ Timeline ហើយវីដេអូឯទៀតត្រូវបានរក្សាទុកក្នុង:\n"
                    f"{Path(downloaded_files[0]).parent}"
                )

    def _load_video(self, path: str):
        if not path or not Path(path).exists():
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.video_path = path
            self._clip_markers = []
            self.project_id = self.db.create_project(Path(path).stem, path, "voice")
            self._set_short_filename(Path(path).name)
            self.table.setRowCount(0)
            self.stack.setCurrentIndex(1)
            # Auto-apply active Series Profile (glossary, voice memory, edits layout, Intro/Outro) to newly loaded episode
            if getattr(self, "active_series_profile_id", 0) > 0:
                self._apply_series_profile_to_current_project(self.active_series_profile_id, quiet=True)
            edits = self.db.get_project_edits(self.project_id)

            # Probe duration + resolution in ONE fast call with timeout 2.5s (Zero UI Freeze)
            dur_ms, vw, vh = MediaEngine.probe_video_info(path)

            self.video_editor.load_video(self.video_path, edits, [], pre_wh=(vw, vh), pre_dur_ms=dur_ms)
            self.video_editor.set_original_volume(self.bgm_slider.value())
            if hasattr(self, "btn_keep_bgm_only"):
                self.btn_keep_bgm_only.blockSignals(True)
                self.btn_keep_bgm_only.setChecked(bool(edits.get("keep_bgm_only", 0)))
                self.btn_keep_bgm_only.blockSignals(False)
            if hasattr(self, "btn_bottom_blur"):
                self.btn_bottom_blur.setChecked(bool(edits.get("mask_enabled", 0) or edits.get("auto_blur_chinese", 0)))
            self.timeline_tracks.set_data(dur_ms, [], clip_markers=[])
            self._update_encoder_badge()
            self._update_button_states()
            msg_loaded = tr(self.lang, "status_loaded", name=Path(path).name)
            self._set_footer_progress(0, msg_loaded, "idle")
            self._sync_workflow_snapshot()
        finally:
            QApplication.restoreOverrideCursor()

    def _merge_multiple_videos_into_workspace(self, files: list):
        """តភ្ជាប់វីដេអូរហូតដល់ 50 ឈុតចូលគ្នាជា Timeline & Preview តែមួយដូច CapCut"""
        first_name = f"{Path(files[0]).stem}_Merged_{len(files)}Clips"
        proj_id = self.db.create_project(first_name, files[0], "voice")
        merged_mp4 = str(Path(f"data/workspace/proj_{proj_id}") / "merged_timeline.mp4")
        holder = {"markers": []}

        def task(emit):
            emit(20, f"កំពុងតភ្ជាប់វីដេអូចំនួន {len(files)} ឈុតចូល Timeline តែមួយ (-c copy)...")
            markers = MediaEngine.merge_clips_to_timeline(files, merged_mp4)
            holder["markers"] = markers
            with self.db.conn:
                self.db.conn.execute("UPDATE projects SET video_path=? WHERE id=?", (merged_mp4, proj_id))
            emit(100, "Done")
            return f"បានតភ្ជាប់វីដេអូចំនួន {len(files)} ឈុតចូលគ្នារួចរាល់! អាចចាក់ Preview ឬចុច 'Scan ZH' បានភ្លាម។"

        def on_merged():
            markers = holder["markers"]
            self.project_id = proj_id
            self.video_path = merged_mp4
            self._clip_markers = markers
            self._set_short_filename(f"{len(files)} Clips — {Path(files[0]).name}")
            self.table.setRowCount(0)
            self.stack.setCurrentIndex(1)
            if getattr(self, "active_series_profile_id", 0) > 0:
                self._apply_series_profile_to_current_project(self.active_series_profile_id, quiet=True)
            edits = self.db.get_project_edits(proj_id)
            self.video_editor.load_video(merged_mp4, edits, [])
            self.video_editor.set_original_volume(self.bgm_slider.value())
            if hasattr(self, "btn_keep_bgm_only"):
                self.btn_keep_bgm_only.blockSignals(True)
                self.btn_keep_bgm_only.setChecked(bool(edits.get("keep_bgm_only", 0)))
                self.btn_keep_bgm_only.blockSignals(False)
            if hasattr(self, "btn_bottom_blur"):
                self.btn_bottom_blur.setChecked(bool(edits.get("mask_enabled", 0) or edits.get("auto_blur_chinese", 0)))
            total_ms = markers[-1]["end_ms"] if markers else 60000
            self.timeline_tracks.set_data(total_ms, [], clip_markers=markers)
            self._update_encoder_badge()
            self._update_button_states()
            self._set_footer_progress(0, self.status_lbl.text(), "idle")
            self._sync_workflow_snapshot()

        self._run_worker(task, on_merged)

    def _open_multi_video_composer(self):
        has_active = bool(self.project_id and self.video_path and Path(self.video_path).exists())
        dlg = MultiClipComposerDialog(self.lang, parent=self, has_active_project=has_active)
        if dlg.exec() != QDialog.Accepted:
            return
        files = dlg.selected_files
        if dlg.action_mode == "viral_shorts":
            target_vid = files[0] if files else self.video_path
            self._run_auto_cut_viral_shorts(
                video_path=target_vid,
                max_clips=dlg.shorts_max_clips,
                min_sec=dlg.shorts_min_sec,
                max_sec=dlg.shorts_max_sec,
            )
            return
        if not files:
            return
        if dlg.action_mode == "batch":
            bgm_vol = round(self.bgm_slider.value() / 100.0, 2)
            bdlg = BatchDubbingDialog(self.db, self.lang, bgm_volume=bgm_vol, parent=self)
            bdlg.video_paths = list(files)
            bdlg._refresh_table()
            bdlg.exec()
        else:
            self._merge_multiple_videos_into_workspace(files)

    def _import_srt(self, target_lang: str):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr(self.lang, "srt_imp_zh" if target_lang == "zh" else "srt_imp_kh"),
            "",
            "Subtitle Files (*.srt)"
        )
        if not path:
            return

        parsed = SRTHandler.parse_srt(path)
        if not parsed:
            QMessageBox.warning(self, "Empty SRT", "No valid subtitle entries found in this SRT file.")
            return

        # Allow importing SRT even if no video is loaded yet (creates a script-only project)
        if not self.project_id:
            self.project_id = self.db.create_project(Path(path).stem, "", "srt")
            self._set_short_filename(Path(path).name)
            self.stack.setCurrentIndex(1)

        existing = self.db.get_segments(self.project_id)

        if target_lang == "kh" and existing:
            # Map imported Khmer lines onto existing Chinese timestamps by row order
            count = min(len(existing), len(parsed))
            for i in range(count):
                self.db.update_segment(existing[i]["id"], kh_text=parsed[i]["text"], status="Ready")
            # Append any extra Khmer lines if the SRT has more rows
            if len(parsed) > len(existing):
                extra = [
                    {
                        "start_ms": item["start_ms"],
                        "end_ms": item["end_ms"],
                        "zh_text": "",
                        "kh_text": item["text"],
                        "status": "Ready",
                    }
                    for item in parsed[len(existing):]
                ]
                with self.db.conn:
                    self.db.conn.executemany(
                        """INSERT INTO segments (project_id, seq_index, start_ms, end_ms, zh_text, kh_text, status)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        [
                            (self.project_id, len(existing) + idx + 1, e["start_ms"], e["end_ms"], "", e["kh_text"], "Ready")
                            for idx, e in enumerate(extra)
                        ],
                    )
        else:
            # Load fresh timeline from SRT
            items = [
                {
                    "start_ms": item["start_ms"],
                    "end_ms": item["end_ms"],
                    "zh_text": item["text"] if target_lang == "zh" else "",
                    "kh_text": item["text"] if target_lang == "kh" else "",
                    "status": "Ready",
                }
                for item in parsed
            ]
            self.db.insert_segments(self.project_id, items)

        self._refresh_table()
        self._update_button_states()
        self.status_lbl.setText(tr(self.lang, "status_srt_imported", count=len(parsed)))

    def _export_srt(self, mode: str):
        if not self.project_id:
            return
        segments = self.db.get_segments(self.project_id)
        if not segments:
            return

        default_name = f"{Path(self.video_path).stem}_{mode}.srt" if self.video_path else f"subtitles_{mode}.srt"
        out_path, _ = QFileDialog.getSaveFileName(self, "Export SRT", default_name, "Subtitle Files (*.srt)")
        if not out_path:
            return

        written = SRTHandler.export_srt(segments, out_path, mode=mode)
        self.status_lbl.setText(tr(self.lang, "status_srt_exported", count=written, name=Path(out_path).name))

    def _export_ass(self):
        if not self.project_id:
            return
        segments = self.db.get_segments(self.project_id)
        if not segments:
            return
        default_name = f"{Path(self.video_path).stem}_kh.ass" if self.video_path else "subtitles_kh.ass"
        out_path, _ = QFileDialog.getSaveFileName(self, tr(self.lang, "srt_exp_ass"), default_name, "ASS Subtitle (*.ass)")
        if not out_path:
            return
        edits = self.db.get_project_edits(self.project_id)
        MediaEngine.write_ass_subtitles(segments, edits, out_path)
        self.status_lbl.setText(tr(self.lang, "status_srt_exported", count=len(segments), name=Path(out_path).name))

    def _open_glossary(self):
        dlg = GlossaryDialog(self.db, self.lang, self)
        res = dlg.exec()
        self._sync_glossary_everywhere()
        if res:
            self.status_lbl.setText("📖 បានរក្សាទុក & ភ្ជាប់ Glossary ទៅ Story Bible និង Series Profile រួចរាល់!")

    def _open_ai_caption(self):
        segments = self.db.get_segments(self.project_id) if self.project_id else []
        api_url = self.db.get_setting("api_url", "google-free")
        api_key = self.db.get_setting("api_key", "")
        model = self.db.get_setting("model", "google-free")
        from core.translator import ZHtoKHTranslator
        translator = ZHtoKHTranslator(api_key=api_key, base_url=api_url, model=model, glossary=self.db.get_glossary())
        caption = translator.generate_social_caption(segments)
        dlg = AICaptionDialog(caption, self.lang, self)
        dlg.exec()

    def _open_api_pool(self):
        from ui.api_pool_dialog import APIKeyPoolDialog
        dlg = APIKeyPoolDialog(self.db, parent=self, lang=self.lang)
        dlg.keys_saved.connect(lambda _k: self._sync_db_to_inspector_and_controls())
        if dlg.exec():
            self._sync_db_to_inspector_and_controls()
            self.status_lbl.setText("🔑 បានរក្សាទុក & ភ្ជាប់ API Key Pool ទៅគ្រប់ឧបករណ៍រួចរាល់!")

    def _open_deep_diagnostic_dialog(self):
        from ui.dialogs.deep_diagnostic_dialog import DeepDiagnosticDialog
        dlg = DeepDiagnosticDialog(
            db=self.db,
            action_handler=self._handle_diagnostic_action,
            auto_start=False,
            parent=self,
        )
        dlg.exec()

    def _handle_diagnostic_action(self, action_key: str):
        k = (action_key or "").strip().lower()
        if k == "open_setup":
            self._open_setup_manager_dialog()
        elif k == "open_api_keys":
            self._open_api_pool()
        elif k == "open_settings":
            self._open_settings()
        elif k == "open_logo_watermark":
            if hasattr(self, "video_editor") and hasattr(self.video_editor, "tabs"):
                self.video_editor.tabs.setCurrentIndex(0)
            self.activateWindow()
        elif k == "open_export":
            if self.project_id and self.video_path:
                self._run_export_video()
            else:
                QMessageBox.information(self, "Export Studio", "សូមបើកវីដេអូជាមុនសិន ដើម្បីបើក Export Studio។")

    def _open_settings(self):
        dlg = SettingsDialog(self.db, self.lang, self)
        if dlg.exec():
            self._sync_db_to_inspector_and_controls()
            self.status_lbl.setText(tr(self.lang, "status_settings_saved"))

    def _open_batch_dialog(self):
        bgm_vol = round(self.bgm_slider.value() / 100.0, 2)
        dlg = BatchDubbingDialog(self.db, self.lang, bgm_volume=bgm_vol, parent=self)
        dlg.exec()

    def _open_projects_dialog(self):
        dlg = RecentProjectsDialog(self.db, self.lang, self)
        if not dlg.exec() or not dlg.selected_project:
            return

        # 0. បញ្ឈប់ការចាក់សំឡេង និងវីដេអូចាស់ទាំងអស់ រួចដោះលែង File Lock
        if hasattr(self, "row_player"):
            self.row_player.stop()
            self.row_player.setSource(QUrl())
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            self.video_editor.pause()
            self.video_editor.player.stop()
            self.video_editor.player.setSource(QUrl())

        # 1. សម្អាតតារាងចាស់ចេញទាំងអស់ ការពារកុំឲ្យជាន់ Signal/Widget ចាស់
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(0)
        self.table.blockSignals(False)

        proj = dlg.selected_project
        self.project_id = proj["id"]
        raw_video_path = proj.get("video_path") or ""

        # If the original video moved, find it automatically by name, else let the user relink it
        if raw_video_path and not Path(raw_video_path).exists():
            from core.source_locator import locate_moved_video
            auto_found = locate_moved_video(raw_video_path)
            if auto_found:
                raw_video_path = auto_found
                self.db.update_project_video_path(self.project_id, auto_found)
        if raw_video_path and not Path(raw_video_path).exists():
            QMessageBox.warning(self, tr(self.lang, "proj_dlg_title"), tr(self.lang, "proj_video_missing"))
            new_path, _ = QFileDialog.getOpenFileName(
                self, tr(self.lang, "btn_open"), "", "Videos (*.mp4 *.mkv *.mov *.avi)"
            )
            if new_path and Path(new_path).exists():
                raw_video_path = new_path
                with self.db.conn:
                    self.db.conn.execute("UPDATE projects SET video_path=? WHERE id=?", (new_path, self.project_id))
            else:
                raw_video_path = ""
                self.status_lbl.setText("⚠️ វីដេអូដើមត្រូវបានប្តូរទីតាំង — បើកក្នុងរបៀបអត្ថបទ និងសំឡេង")

        proj_name = str(proj.get("name") or f"Project {self.project_id}")
        self.video_path = raw_video_path
        self._set_short_filename(Path(self.video_path).name if self.video_path else proj_name)
        self.stack.setCurrentIndex(1)
        self._refresh_table()

        edits = self.db.get_project_edits(self.project_id)
        segments = self.db.get_segments(self.project_id)
        
        # គណនា Duration ដោយសុវត្ថិភាពបំផុត មិនឲ្យធ្លាក់កូដជាដាច់ខាត
        max_end = max((int(s.get("end_ms") or 0) for s in segments), default=0) if segments else 0
        dur = 0
        if self.video_path and Path(self.video_path).exists():
            dur = int(MediaEngine.get_duration_ms(self.video_path) or 0)
        dur = max(60000, dur, (max_end + 2000) if max_end else 0)

        # ស្វែងរកឯកសារ Preview ណាដែលមានទំហំត្រឹមត្រូវ (> 1024 bytes)
        work_dir = Path(f"data/workspace/proj_{self.project_id}")
        preview_mp4 = None
        if work_dir.exists():
            valid_previews = sorted(
                [p for p in work_dir.glob("preview_stream_*.mp4") if p.exists() and p.stat().st_size > 1024],
                key=lambda p: p.stat().st_mtime,
                reverse=True
            )
            if valid_previews:
                preview_mp4 = valid_previews[0]
            elif (work_dir / "_tmp_preview.mp4").exists() and (work_dir / "_tmp_preview.mp4").stat().st_size > 1024:
                preview_mp4 = work_dir / "_tmp_preview.mp4"
            elif (work_dir / "preview_muxed.mp4").exists() and (work_dir / "preview_muxed.mp4").stat().st_size > 1024:
                preview_mp4 = work_dir / "preview_muxed.mp4"

        # ផ្ទុកវីដេអូតែម្តងគត់ (Zero Double-Switch Crash)
        self.video_editor.load_video(
            self.video_path,
            edits,
            segments,
            pre_dur_ms=dur,
            preview_path=str(preview_mp4) if preview_mp4 else "",
        )
        self.video_editor.set_original_volume(self.bgm_slider.value())
        if hasattr(self, "btn_keep_bgm_only"):
            self.btn_keep_bgm_only.blockSignals(True)
            self.btn_keep_bgm_only.setChecked(bool(edits.get("keep_bgm_only", 0)))
            self.btn_keep_bgm_only.blockSignals(False)
        if hasattr(self, "combo_series_profile"):
            sp_id = int(edits.get("series_profile_id") or 0)
            if sp_id > 0:
                self.combo_series_profile.blockSignals(True)
                idx_sp = self.combo_series_profile.findData(sp_id)
                if idx_sp >= 0:
                    self.combo_series_profile.setCurrentIndex(idx_sp)
                    self.active_series_profile_id = sp_id
                self.combo_series_profile.blockSignals(False)
        if hasattr(self, "btn_bottom_blur"):
            self.btn_bottom_blur.setChecked(bool(edits.get("mask_enabled", 0) or edits.get("auto_blur_chinese", 0)))
        self.timeline_tracks.set_data(dur, segments)
        self.timeline_tracks.set_sfx_events(self.db.get_sfx_events(self.project_id))
        self._update_encoder_badge()
        self._update_button_states()
        msg_proj = tr(self.lang, "status_proj_loaded", name=proj_name, count=len(segments))
        self._set_footer_progress(0, msg_proj, "idle")
        self._sync_workflow_snapshot()

    def _open_reset_project_dialog(self):
        """កំណត់ឡើងវិញនូវជំហាននានាក្នុងគម្រោងចាស់ (Reset & Re-do Workflow Steps)"""
        if not self.project_id:
            QMessageBox.information(self, "Ai Summarai", "សូមបើកគម្រោងជាមុនសិន!")
            return

        kh = self.lang == "kh"
        msg = QMessageBox(self)
        msg.setWindowTitle("🔄 Re-do / Reset Project Steps" if not kh else "🔄 កំណត់ឡើងវិញ / Re-do Workflow")
        msg.setText(
            "សូមជ្រើសរើសជំហានដែលអ្នកចង់កំណត់ឡើងវិញ (Reset) ក្នុងគម្រោងនេះ៖" if kh else
            "Choose which workflow steps you would like to reset in this project:"
        )
        btn_reset_audio = msg.addButton(
            "🎙️ 1. លុបតែសំឡេង (Reset Audio Only)" if kh else "🎙️ 1. Reset Audio Only",
            QMessageBox.ActionRole
        )
        btn_reset_trans = msg.addButton(
            "📝 2. លុបការបកប្រែ & សំឡេង (Reset Translate & Audio)" if kh else "📝 2. Reset Translate & Audio",
            QMessageBox.ActionRole
        )
        btn_reset_all = msg.addButton(
            "⚠️ 3. លុបគ្រប់ជួរទាំងអស់ (Full Project Reset)" if kh else "⚠️ 3. Full Project Reset",
            QMessageBox.ActionRole
        )
        btn_cancel = msg.addButton("❌ បោះបង់ (Cancel)" if kh else "❌ Cancel", QMessageBox.RejectRole)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked == btn_cancel or not clicked:
            return

        work_dir = Path(f"data/workspace/proj_{self.project_id}")
        clip_dir = work_dir / "tts"

        # Release player handles
        if hasattr(self, "row_player"):
            self.row_player.stop()
            self.row_player.setSource(QUrl())
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            self.video_editor.pause()

        if clicked == btn_reset_audio:
            with self.db.conn:
                self.db.conn.execute("UPDATE segments SET tts_audio_path='', status='Ready' WHERE project_id=?", (self.project_id,))
            if clip_dir.exists():
                for f in clip_dir.glob("*.wav"):
                    try: f.unlink(missing_ok=True)
                    except Exception: pass
            for p in work_dir.glob("preview_stream_*.mp4"):
                try: p.unlink(missing_ok=True)
                except Exception: pass
            (work_dir / "_tmp_preview.mp4").unlink(missing_ok=True)
            (work_dir / "preview_muxed.mp4").unlink(missing_ok=True)
            self.video_editor.set_dubbed_video_preview("")
            QMessageBox.information(self, "Ai Summarai", "✓ បានសម្អាតសំឡេងទាំងអស់រួចរាល់! អ្នកអាចចុច '៤. បញ្ចូលសំឡេងខ្មែរ' ឡើងវិញបាន។")

        elif clicked == btn_reset_trans:
            with self.db.conn:
                self.db.conn.execute("UPDATE segments SET kh_text='', tts_audio_path='', status='Ready' WHERE project_id=?", (self.project_id,))
            if clip_dir.exists():
                for f in clip_dir.glob("*.wav"):
                    try: f.unlink(missing_ok=True)
                    except Exception: pass
            for p in work_dir.glob("preview_stream_*.mp4"):
                try: p.unlink(missing_ok=True)
                except Exception: pass
            (work_dir / "_tmp_preview.mp4").unlink(missing_ok=True)
            (work_dir / "preview_muxed.mp4").unlink(missing_ok=True)
            self.video_editor.set_dubbed_video_preview("")
            QMessageBox.information(self, "Ai Summarai", "✓ បានសម្អាតការបកប្រែ និងសំឡេងរួចរាល់! អ្នកអាចចុច '៣. បកប្រែជាខ្មែរ' ឡើងវិញបាន។")

        elif clicked == btn_reset_all:
            with self.db.conn:
                self.db.conn.execute("DELETE FROM segments WHERE project_id=?", (self.project_id,))
            if clip_dir.exists():
                for f in clip_dir.glob("*.wav"):
                    try: f.unlink(missing_ok=True)
                    except Exception: pass
            for p in work_dir.glob("preview_stream_*.mp4"):
                try: p.unlink(missing_ok=True)
                except Exception: pass
            (work_dir / "_tmp_preview.mp4").unlink(missing_ok=True)
            (work_dir / "preview_muxed.mp4").unlink(missing_ok=True)
            self.video_editor.set_dubbed_video_preview("")
            QMessageBox.information(self, "Ai Summarai", "✓ បានសម្អាតគ្រប់ជួរទាំងអស់ក្នុងគម្រោងនេះរួចរាល់! អ្នកអាចចុច '២. ស្រង់អត្ថបទចិន' ឡើងវិញបាន។")

        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        self._refresh_table()
        segs = self.db.get_segments(self.project_id)
        dur = MediaEngine.get_duration_ms(self.video_path) if (self.video_path and Path(self.video_path).exists()) else 60000
        if segs:
            dur = max(dur, int(segs[-1].get("end_ms") or 0) + 1000)
        self.timeline_tracks.set_data(dur, segs, clip_markers=getattr(self, "_clip_markers", []))
        if hasattr(self, "video_editor"):
            self.video_editor.set_segments(segs)
        self._update_button_states()
        self._set_footer_progress(
            0,
            "🔄 បានកំណត់ជំហានគម្រោងឡើងវិញរួចរាល់" if kh else "🔄 Project workflow step reset",
            "idle",
        )
        self._sync_workflow_snapshot()

    def close_current_project(self, confirm: bool = True, save_edits: bool = True) -> bool:
        """
        Close the currently active project and return the Studio UI to a clean empty ready state,
        WITHOUT deleting any database records, translated segments, audio clips, or workspace files
        so the project remains 100% preserved inside Old Projects (📁 Projects).
        """
        if getattr(self, "worker", None) and self.worker.isRunning():
            QMessageBox.warning(
                self,
                "Ai Summarai",
                "⚠️ សូមចុច '⏹ Stop' ឬរង់ចាំដំណើរការកំពុងរត់បញ្ចប់សិន មុននឹងបិទ Project!",
            )
            return False

        if not self.project_id and not self.video_path:
            return True

        proj_name = Path(self.video_path).name if self.video_path else (
            f"Project #{self.project_id}" if self.project_id else "Project"
        )
        if confirm:
            reply = QMessageBox.question(
                self,
                "បិទ Project បច្ចុប្បន្ន (Close Project)",
                f"តើអ្នកចង់បិទ Project «{proj_name}» ដើម្បីត្រឡប់ទៅផ្ទាំងចាប់ផ្តើមថ្មីមែនទេ?\n\n"
                "✅ ទិន្នន័យ អត្ថបទ សំឡេងខ្មែរ និងការកំណត់ទាំងអស់នឹងនៅតែរក្សាទុកយ៉ាងមានសុវត្ថិភាព\n"
                "នៅក្នុង «📁 Projects (Old Projects)» ហើយអាចបើកមកវិញបានគ្រប់ពេល។",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if reply != QMessageBox.Yes:
                return False

        # 1. Save pending inspector edits to SQLite before detaching project
        if save_edits and self.project_id and hasattr(self, "video_editor"):
            try:
                if hasattr(self.video_editor, "_sync_ui_to_edits"):
                    self.video_editor._sync_ui_to_edits()
                ed_to_save = {
                    k: v for k, v in (getattr(self.video_editor, "edits", None) or {}).items()
                    if k != "project_id"
                }
                if ed_to_save:
                    self.db.update_project_edits(self.project_id, edits_dict=ed_to_save)
            except Exception as e:
                print(f"[Close Project Save Edits Warning] {e}")

        # 2. Clear active runtime pointers first so signal emissions see unloaded state
        #    (SQLite records and data/workspace/proj_<id> remain completely intact for Old Projects)
        self.project_id = None
        self.video_path = ""
        self._clip_markers = []

        # 3. Stop playback and release Windows file locks cleanly
        if hasattr(self, "row_player"):
            try:
                self.row_player.stop()
                self.row_player.setSource(QUrl())
            except Exception:
                pass
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "unload_video"):
            self.video_editor.unload_video()

        # 4. Reset Script Table and show DropZone empty workspace
        if hasattr(self, "table"):
            self.table.blockSignals(True)
            self.table.clearContents()
            self.table.setRowCount(0)
            self.table.clearSelection()
            self.table.setCurrentItem(None)
            self.table.blockSignals(False)
        if hasattr(self, "table_empty_state"):
            self.table_empty_state.show()
        if hasattr(self, "stack"):
            self.stack.setCurrentIndex(0)

        # 5. Reset Bottom Visual Timeline & Quick Studio Toggles
        if hasattr(self, "timeline_tracks"):
            self.timeline_tracks.set_data(0, [], clip_markers=[])
            self.timeline_tracks.set_sfx_events([])
            self.timeline_tracks.set_position(0)
        if hasattr(self, "btn_bottom_blur"):
            self.btn_bottom_blur.blockSignals(True)
            self.btn_bottom_blur.setChecked(False)
            self.btn_bottom_blur.blockSignals(False)
        if hasattr(self, "btn_keep_bgm_only"):
            self.btn_keep_bgm_only.blockSignals(True)
            self.btn_keep_bgm_only.setChecked(False)
            self.btn_keep_bgm_only.blockSignals(False)

        # 6. Refresh Header, Stepper Buttons, Footer & Live Workflow View
        if hasattr(self, "lbl_file"):
            self.lbl_file.setText(tr(self.lang, "no_video"))
            self.lbl_file.setToolTip("")
        self._update_encoder_badge()
        self._update_button_states()
        self._set_footer_progress(
            0,
            f"🔒 បានបិទ Project «{proj_name}» រួចរាល់ (ទិន្នន័យរក្សាទុកក្នុង Old Projects)។",
            "idle",
        )
        self._sync_workflow_snapshot()
        return True

    def _update_button_states(self):
        """ធ្វើសមកាលកម្មស្ថានភាពប៊ូតុងទាំង ៥ ឲ្យត្រូវតាមទិន្នន័យជាក់ស្តែងជានិច្ច ជាមួយនឹង Visual Stepper Bar"""
        has_project = bool(self.project_id)
        has_video = bool(self.video_path and Path(self.video_path).exists())
        segments = self.db.get_segments(self.project_id) if self.project_id else []
        has_lines = len(segments) > 0
        has_kh = any(bool((s.get("kh_text") or "").strip()) for s in segments)
        has_voiced = any(
            bool((s.get("tts_audio_path") or "") and Path(s["tts_audio_path"]).exists() and Path(s["tts_audio_path"]).stat().st_size > 512)
            for s in segments
        )

        self.btn_extract.setEnabled(has_video)
        self.btn_translate.setEnabled(has_lines)
        self.btn_dub.setEnabled(has_kh)
        self.btn_anti_copyright.setEnabled(has_video)
        self.btn_export.setEnabled(has_video)
        if hasattr(self, "btn_close_project"):
            self.btn_close_project.setEnabled(has_project or has_video)
        if hasattr(self, "act_tool_close_project"):
            self.act_tool_close_project.setEnabled(has_project or has_video)

        # Style Stepper Pills strictly in 3-Color Studio Palette (Completed check, Active Blue, Pending Slate)
        style_completed = (
            "QPushButton { background: #181B21; color: #3B82F6; border: 1px solid #3B82F6; "
            "border-radius: 6px; padding: 4px 12px; font-weight: 700; font-size: 11.5px; } "
            "QPushButton:hover { background: #20242C; border: 1.5px solid #3B82F6; color: #FFFFFF; padding: 3px 13px 5px 11px; } "
            "QPushButton:pressed { padding: 5px 11px 3px 13px; }"
        )
        style_active_blue = (
            "QPushButton { background: #3B82F6; "
            "color: #FFFFFF; border: 1px solid #3B82F6; border-radius: 6px; padding: 4px 12px; "
            "font-weight: 700; font-size: 11.5px; } "
            "QPushButton:hover { background: #2563EB; "
            "border: 1px solid #2563EB; padding: 3px 13px 5px 11px; } "
            "QPushButton:pressed { padding: 5px 11px 3px 13px; }"
        )
        style_active_cyan = style_active_blue
        style_active_violet = style_active_blue
        style_active_amber = style_active_blue
        style_pending = (
            "QPushButton { background: #20242C; color: #94A3B8; border: 1px solid #2C323C; "
            "border-radius: 6px; padding: 4px 10px; font-weight: 600; font-size: 11.5px; } "
            "QPushButton:hover { background: #282D37; border: 1px solid #3B82F6; color: #F1F5F9; padding: 3px 11px 5px 9px; } "
            "QPushButton:pressed { padding: 5px 9px 3px 11px; }"
        )

        kh = self.lang == "kh"

        # Step: Open Video
        self.btn_open.setCursor(Qt.PointingHandCursor)
        if has_video:
            self.btn_open.setText("✓ បើកវីដេអូ" if kh else "✓ Open Video")
            self.btn_open.setStyleSheet(style_completed)
        else:
            self.btn_open.setText("បើកវីដេអូ" if kh else "Open Video")
            self.btn_open.setStyleSheet(style_active_cyan)

        # Step: Scan Subtitles
        self.btn_extract.setCursor(Qt.PointingHandCursor)
        if has_lines:
            self.btn_extract.setText("✓ ស្កេនភាសាចិន" if kh else "✓ Scan ZH")
            self.btn_extract.setStyleSheet(style_completed)
        elif has_video:
            self.btn_extract.setText("ស្កេនភាសាចិន" if kh else "Scan ZH")
            self.btn_extract.setStyleSheet(style_active_cyan)
        else:
            self.btn_extract.setText("ស្កេនភាសាចិន" if kh else "Scan ZH")
            self.btn_extract.setStyleSheet(style_pending)

        # Step: AI Translate
        self.btn_translate.setCursor(Qt.PointingHandCursor)
        if has_kh:
            self.btn_translate.setText("✓ បកប្រែជាខ្មែរ" if kh else "✓ Translate KH")
            self.btn_translate.setStyleSheet(style_completed)
        elif has_lines:
            self.btn_translate.setText("បកប្រែជាខ្មែរ" if kh else "Translate KH")
            self.btn_translate.setStyleSheet(style_active_violet)
        else:
            self.btn_translate.setText("បកប្រែជាខ្មែរ" if kh else "Translate KH")
            self.btn_translate.setStyleSheet(style_pending)

        # Unified 1-Click Make Dubbing Button state (always clickable; highlights primary blue when ready)
        if hasattr(self, "btn_make_dubbing"):
            self.btn_make_dubbing.setCursor(Qt.PointingHandCursor)
            self.btn_make_dubbing.setEnabled(True)
            if has_voiced:
                self.btn_make_dubbing.setText("✓ Make Dubbing" if not kh else "✓ Make Dubbing")
                self.btn_make_dubbing.setStyleSheet(style_completed)
            elif has_video:
                self.btn_make_dubbing.setText("🎬 Make Dubbing")
                self.btn_make_dubbing.setStyleSheet(style_active_blue)
            else:
                self.btn_make_dubbing.setText("🎬 Make Dubbing")
                self.btn_make_dubbing.setStyleSheet(style_pending)

        # Step: AI Dubbing
        self.btn_dub.setCursor(Qt.PointingHandCursor)
        if has_voiced:
            self.btn_dub.setText("✓ បង្កើតសំឡេងខ្មែរ" if kh else "✓ Generate Voice")
            self.btn_dub.setStyleSheet(style_completed)
        elif has_kh:
            self.btn_dub.setText("បង្កើតសំឡេងខ្មែរ" if kh else "Generate Voice")
            self.btn_dub.setStyleSheet(style_active_amber)
        else:
            self.btn_dub.setText("បង្កើតសំឡេងខ្មែរ" if kh else "Generate Voice")
            self.btn_dub.setStyleSheet(style_pending)

    def _ensure_workflow_dialog(self) -> WorkflowViewDialog:
        if getattr(self, "_workflow_dialog", None) is None:
            self._workflow_dialog = WorkflowViewDialog(lang=self.lang, parent=self)
            self._workflow_dialog.stop_requested.connect(self._stop_worker)
            self._workflow_dialog.stage_triggered.connect(self._on_workflow_stage_clicked)
            self._workflow_dialog.deep_test_requested.connect(self._open_deep_diagnostic_dialog)
            if hasattr(self, "lbl_encoder"):
                self._workflow_dialog.update_hw_metrics(self.lbl_encoder.text())
        return self._workflow_dialog

    def _open_workflow_view(self, tab_idx: int = 0, compact: bool = False):
        wf = self._ensure_workflow_dialog()
        wf.set_language(self.lang)
        self._sync_workflow_snapshot()
        wf.set_view_mode(tab_index=tab_idx, compact=compact)
        wf.show()
        wf.raise_()
        wf.activateWindow()

    def _on_workflow_stage_clicked(self, stage_key: str):
        kh = self.lang == "kh"
        has_video = bool(self.video_path and Path(self.video_path).exists())
        segs = self.db.get_segments(self.project_id) if self.project_id else []
        if stage_key == "input":
            self._browse_video()
        elif stage_key == "scan":
            if not self.project_id or not has_video:
                QMessageBox.information(
                    self,
                    "Ai Summarai",
                    "🎬 សូមជ្រើសរើស ឬបើកវីដេអូជាមុនសិន (Step 01)!" if kh else "🎬 Please open or load a video first (Step 01)!",
                )
                self._browse_video()
                return
            self._run_extract()
        elif stage_key == "translate":
            if not self.project_id:
                QMessageBox.information(
                    self,
                    "Ai Summarai",
                    "🎬 សូមបើកវីដេអូ ឬ Project ជាមុនសិន!" if kh else "🎬 Please open a video or project first!",
                )
                self._browse_video()
                return
            if not segs:
                QMessageBox.information(
                    self,
                    "Ai Summarai",
                    "🔍 មិនទាន់មានអត្ថបទចិនសម្រាប់បកប្រែទេ! សូមចុច 'Scan ZH' (Step 02) ជាមុនសិន។"
                    if kh else
                    "🔍 No source lines extracted yet! Please run 'Scan ZH' (Step 02) first.",
                )
                return
            self._run_translate()
        elif stage_key == "dub":
            if not self.project_id or not segs:
                QMessageBox.information(
                    self,
                    "Ai Summarai",
                    "🔍 សូមស្កេន និងបកប្រែអត្ថបទជាមុនសិន!" if kh else "🔍 Please extract and translate subtitles first!",
                )
                return
            if not any((s.get("kh_text") or "").strip() for s in segs):
                QMessageBox.information(
                    self,
                    "Ai Summarai",
                    "🤖 មិនទាន់មានអត្ថបទខ្មែរសម្រាប់បង្កើតសំឡេងទេ! សូមចុច 'Translate KH' (Step 03) ជាមុនសិន។"
                    if kh else
                    "🤖 No Khmer translation found yet! Please run 'Translate KH' (Step 03) first.",
                )
                return
            self._run_dub_voice()
        elif stage_key == "fx":
            if hasattr(self, "video_editor") and has_video:
                self.video_editor._on_render_exact_frame()
            else:
                QMessageBox.information(
                    self,
                    "Ai Summarai",
                    "🎨 សូមបើកវីដេអូជាមុនសិន ដើម្បីអនុវត្ត VideoFX / Mask!" if kh else "🎨 Please open a video first to preview VideoFX / Mask!",
                )
                self._browse_video()
        elif stage_key == "export":
            if not self.project_id or not has_video:
                QMessageBox.information(
                    self,
                    "Ai Summarai",
                    "📦 សូមបើកវីដេអូជាមុនសិន មុននឹង Export!" if kh else "📦 Please open a video first before exporting!",
                )
                self._browse_video()
                return
            self._run_export_video()

    def _set_footer_progress(self, pct: int, msg: str = "", state: str = "running"):
        val = max(0, min(100, int(pct)))
        if hasattr(self, "pbar"):
            self.pbar.setValue(val)
        if hasattr(self, "lbl_pbar_pct"):
            self.lbl_pbar_pct.setText(f"{val}%")
            col = "#10B981" if (state == "done" or val >= 100) else (
                "#EF4444" if state == "error" else (
                    "#F59E0B" if state == "stopped" else ("#3B82F6" if val > 0 else "#94A3B8")
                )
            )
            self.lbl_pbar_pct.setStyleSheet(
                f"color: {col}; font-family: 'Consolas', monospace; font-size: 11.5px; font-weight: 800;"
            )
        if msg and hasattr(self, "status_lbl"):
            self.status_lbl.setText(msg)

    def _sync_workflow_snapshot(self, exported_name: str = ""):
        wf = getattr(self, "_workflow_dialog", None)
        if wf is None:
            return
        try:
            if not self.project_id:
                wf.sync_project_snapshot(
                    project_name="",
                    video_info="",
                    total_segs=0,
                    translated_segs=0,
                    dubbed_segs=0,
                    fx_summary="",
                    exported_name="",
                )
                return

            proj_name = Path(self.video_path).name if self.video_path else f"Project #{self.project_id}"
            segs = self.db.get_segments(self.project_id)
            total_s = len(segs)
            trans_s = sum(1 for s in segs if (s.get("kh_text") or "").strip())
            dub_s = sum(1 for s in segs if s.get("tts_audio_path") and Path(s["tts_audio_path"]).exists())
            edits = self.db.get_project_edits(self.project_id)

            # Include live v2 architecture status (Translation v2, Story Bible, RenderSpec, Parity SSIM)
            try:
                from core.translators.translation_v2_adapter import resolve_translation_engine
                from core.export_v2.capabilities import resolve_export_engine
                t_eng = resolve_translation_engine()
                e_eng = resolve_export_engine()
            except Exception:
                t_eng, e_eng = "v2", "v2"

            fx_bits = [f"Trans:{t_eng}", f"Exp:{e_eng}"]
            bible_p = Path(f"data/workspace/proj_{self.project_id}/checkpoints/story_bible_v2.json")
            if bible_p.exists():
                fx_bits.append("Bible:Locked")
            sp_id = int(getattr(self, "active_series_profile_id", 0) or 0)
            if sp_id > 0:
                sp_prof = self.db.get_series_profile(sp_id)
                if sp_prof:
                    fx_bits.append(f"Series:{sp_prof['series_name']}")
            v2_res = getattr(MediaEngine, "last_export_v2_result", None) or {}
            p_rep = v2_res.get("parity_report") or {}
            if p_rep.get("min_ssim"):
                fx_bits.append(f"SSIM:{p_rep['min_ssim']:.3f}")
            if edits.get("lut_preset") and edits.get("lut_preset") != "none":
                fx_bits.append(f"LUT:{edits['lut_preset']}")
            if edits.get("mask_enabled") or edits.get("auto_blur_chinese"):
                fx_bits.append("Mask")
            if edits.get("auto_timed_blur"):
                fx_bits.append("TimedBlur")
            if edits.get("anti_copyright_enabled"):
                fx_bits.append("AC")
            if edits.get("keep_bgm_only"):
                fx_bits.append("BGM-Only")
            wf.sync_project_snapshot(
                project_name=proj_name,
                video_info=f"Project #{self.project_id}",
                total_segs=total_s,
                translated_segs=trans_s,
                dubbed_segs=dub_s,
                fx_summary=" • ".join(fx_bits),
                exported_name=exported_name,
            )
        except Exception:
            pass

    def _sync_all_views(self, rebuild_subs: bool = False, refresh_inspector: bool = False) -> None:
        """
        Centralized workspace synchronizer: refreshes Table, Timeline Tracks, VideoPreviewEditor subtitles,
        Step Bar buttons, encoder badge, Workflow Flowchart snapshot, and optionally IntegratedInspector.
        """
        if not self.project_id:
            self._update_button_states()
            self._sync_workflow_snapshot()
            if refresh_inspector:
                self._sync_db_to_inspector_and_controls()
            return

        self._refresh_table()
        if hasattr(self, "combo_table_filter") and self.combo_table_filter.currentData() != "all":
            self._apply_table_filter()

        segs = self.db.get_segments(self.project_id)
        total_ms = 60000
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            total_ms = self.video_editor.player.duration() or total_ms
        if total_ms <= 60000 and self.video_path and Path(self.video_path).exists():
            try:
                dur_probe = MediaEngine.get_duration_ms(self.video_path)
                if dur_probe > total_ms:
                    total_ms = dur_probe
            except Exception:
                pass
        if segs:
            total_ms = max(total_ms, int(segs[-1].get("end_ms") or 0) + 1000)

        if hasattr(self, "timeline_tracks"):
            self.timeline_tracks.set_data(total_ms, segs, clip_markers=getattr(self, "_clip_markers", []))
            self.timeline_tracks.set_sfx_events(self.db.get_sfx_events(self.project_id))

        if hasattr(self, "video_editor"):
            self.video_editor.set_segments(segs)

        self._update_button_states()
        self._update_encoder_badge()
        self._sync_workflow_snapshot()
        if refresh_inspector:
            self._sync_db_to_inspector_and_controls()

    def _run_worker(self, fn, on_complete_extra=None, stage_key: str = ""):
        if self.worker and self.worker.isRunning():
            return
        self._cancel_event.clear()
        self._set_footer_progress(5, "⏳ កំពុងចាប់ផ្តើមដំណើរការ...", "running")
        self.btn_stop.setEnabled(True)
        self.btn_stop.setVisible(True)
        wf = getattr(self, "_workflow_dialog", None)
        if wf is None and hasattr(self, "act_wf_auto") and self.act_wf_auto.isChecked():
            self._open_workflow_view(0, False)
            wf = self._workflow_dialog
        if wf is not None:
            self._sync_workflow_snapshot()
            wf.on_stage_started(stage_key, "កំពុងចាប់ផ្តើមដំណើរការ...")
        self.worker = PipelineWorker(fn)
        self.worker.progress.connect(self._on_worker_progress)
        self.worker.finished_ok.connect(lambda msg: self._on_done(msg, on_complete_extra))
        self.worker.stopped.connect(self._on_stopped)
        self.worker.failed.connect(self._on_error)
        self.worker.start()

    def _stop_worker(self):
        self._cancel_event.set()
        MediaEngine.cancel_all_processes()
        if self.worker and self.worker.isRunning():
            self.worker.requestInterruption()
            self.btn_stop.setEnabled(False)
            self.status_lbl.setText("⏹ កំពុងបញ្ឈប់ដោយសុវត្ថិភាព និងរក្សាទុកទិន្នន័យ...")

    def _on_worker_progress(self, pct: int, msg: str):
        self._set_footer_progress(pct, msg, "running")
        self._update_table_cells_live()
        wf = getattr(self, "_workflow_dialog", None)
        if wf is not None:
            wf.on_stage_progress(pct, msg)

    def _on_done(self, msg: str, extra_fn=None):
        self.btn_stop.setEnabled(False)
        self._set_footer_progress(100, msg, "done")
        self._refresh_table()
        if extra_fn:
            extra_fn()
        self._update_button_states()
        self._ensure_preview_visible()
        wf = getattr(self, "_workflow_dialog", None)
        if wf is not None:
            wf.on_stage_finished(msg)
            self._sync_workflow_snapshot()

    def _on_stopped(self, msg: str):
        self.btn_stop.setEnabled(False)
        cur_p = self.pbar.value() if hasattr(self, "pbar") else 0
        self._set_footer_progress(cur_p, msg, "stopped")
        self._refresh_table()
        self._update_button_states()
        self._ensure_preview_visible()
        wf = getattr(self, "_workflow_dialog", None)
        if wf is not None:
            wf.on_stage_stopped(msg)
            self._sync_workflow_snapshot()

    def _on_error(self, err: str):
        self.btn_stop.setEnabled(False)
        self._set_footer_progress(0, tr(self.lang, "status_error"), "error")
        self._refresh_table()
        self._update_button_states()
        self._ensure_preview_visible()
        wf = getattr(self, "_workflow_dialog", None)
        if wf is not None:
            wf.on_stage_failed(err)
            self._sync_workflow_snapshot()
        QMessageBox.critical(self, "Error", err)

    def _ensure_preview_visible(self):
        """ធានាថាផ្ទាំង Video Preview មិនដែលក្លាយជាពណ៌ខ្មៅឡើយ ទោះបីមាន Error ក៏ដោយ"""
        if not hasattr(self, "video_editor") or not self.video_path or not Path(self.video_path).exists():
            return
        if self.video_editor.player.source().isEmpty():
            work_dir = Path(f"data/workspace/proj_{self.project_id}") if self.project_id else None
            previews = sorted(work_dir.glob("preview_stream_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True) if work_dir and work_dir.exists() else []
            preview_mp4 = previews[0] if previews else None
            if not preview_mp4 or not preview_mp4.exists():
                if work_dir and (work_dir / "_tmp_preview.mp4").exists():
                    preview_mp4 = work_dir / "_tmp_preview.mp4"
                elif work_dir and (work_dir / "preview_muxed.mp4").exists():
                    preview_mp4 = work_dir / "preview_muxed.mp4"

            if preview_mp4 and preview_mp4.exists():
                self.video_editor.set_dubbed_video_preview(str(preview_mp4))
            else:
                self.video_editor.set_dubbed_video_preview(self.video_path)

    def _run_extract(self):
        if not self.project_id:
            return
        if not self.video_path or not Path(self.video_path).exists():
            QMessageBox.warning(self, "Ai Summarai", "សូមបើកវីដេអូជាមុនសិន មុននឹងស្កេនអត្ថបទចិន!")
            return

        existing_segs = self.db.get_segments(self.project_id)
        replace_all = False
        if existing_segs:
            msg = QMessageBox(self)
            msg.setWindowTitle("Ai Summarai — ស្កេនអត្ថបទចិន (Scan ZH)")
            msg.setText(
                f"គម្រោងនេះមានអត្ថបទស្រង់រួចចំនួន {len(existing_segs)} ជួរហើយ!\n"
                "តើអ្នកចង់ស្កេនថ្មីជំនួសទាំងអស់ (Replace All) ឬស្កេនបន្ថែម (Append)?"
                if self.lang == "kh" else
                f"This project already has {len(existing_segs)} extracted lines.\n"
                "Do you want to Rescan & Replace All, or Append new lines?"
            )
            btn_replace = msg.addButton("🔄 ស្កេនថ្មីជំនួសទាំងអស់ (Replace All)" if self.lang == "kh" else "🔄 Replace All", QMessageBox.ActionRole)
            btn_append = msg.addButton("➕ ស្កេនបន្ថែម (Append)" if self.lang == "kh" else "➕ Append", QMessageBox.ActionRole)
            btn_cancel = msg.addButton("❌ បោះបង់ (Cancel)" if self.lang == "kh" else "❌ Cancel", QMessageBox.RejectRole)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked == btn_cancel or not clicked:
                return
            replace_all = (clicked == btn_replace)

        mode_idx = self.extract_mode.currentIndex()
        mode = "hybrid" if mode_idx == 2 else ("ocr" if mode_idx == 1 else "voice")
        asr_mode = int(self.db.get_setting("asr_mode", "0"))
        whisper_model = "small" if asr_mode == 1 else ("tiny" if asr_mode == 2 else "base")
        api_url = (self.db.get_setting("api_url", "built-in-smart") or "built-in-smart").strip()
        model_id = (self.db.get_setting("model", "built-in-smart") or "built-in-smart").strip()
        if any(ext in api_url.lower() for ext in ("googleapis.com", "openai.com", "groq.com", "openrouter.ai")):
            api_url = "built-in-smart"
            model_id = "built-in-smart"
        api_key = ""

        def task(emit):
            work_dir = Path(f"data/workspace/proj_{self.project_id}")
            work_dir.mkdir(parents=True, exist_ok=True)
            if replace_all:
                emit(5, "កំពុងសម្អាតទិន្នន័យចាស់...")
                with self.db.conn:
                    self.db.conn.execute("DELETE FROM segments WHERE project_id=?", (self.project_id,))
                clip_dir = work_dir / "tts"
                if clip_dir.exists():
                    for f in clip_dir.glob("*.wav"):
                        try:
                            f.unlink(missing_ok=True)
                        except Exception:
                            pass
                for p in work_dir.glob("preview_stream_*.mp4"):
                    try:
                        p.unlink(missing_ok=True)
                    except Exception:
                        pass
                (work_dir / "_tmp_preview.mp4").unlink(missing_ok=True)
                (work_dir / "preview_muxed.mp4").unlink(missing_ok=True)

            from core.ai_relay_orchestrator import UnifiedAIRelayHub
            vid_dur_s = (MediaEngine.get_duration_ms(self.video_path) / 1000.0) if (self.video_path and Path(self.video_path).exists()) else 0.0
            hub = UnifiedAIRelayHub.for_project(work_dir, video_path=self.video_path, duration_sec=vid_dur_s)
            crop_y = int(self.db.get_setting("ocr_y_pct", "72")) / 100.0
            crop_h = int(self.db.get_setting("ocr_h_pct", "28")) / 100.0
            items, _scan_handoff = hub.run_scan_stage(
                video_path=self.video_path,
                extract_mode=mode,
                whisper_model=whisper_model,
                api_url=api_url,
                crop_y=crop_y,
                crop_h=crop_h,
                progress_cb=lambda p, msg: emit(10 + int(p * 0.78), msg),
                stop_event=self._cancel_event,
            )
            self.db.insert_segments(self.project_id, items)
            self.db.fix_all_overlaps(self.project_id)

            scene_cnt = 0
            try:
                all_scanned = self.db.get_segments(self.project_id)
                analysis, _story_handoff = hub.run_story_stage(
                    all_scanned,
                    db_glossary=self.db.get_glossary(),
                    api_url=api_url,
                    model=model_id,
                    force_rebuild=True,
                    progress_cb=lambda p, m: emit(88 + int(p * 0.10), m),
                    stop_event=self._cancel_event,
                )
                scene_cnt = len(analysis.get("scene_arcs") or [])
            except Exception as _ana_err:
                print(f"[StoryDescriptor Post-Scan Info] {_ana_err}")
            self._last_relay_handoffs = list(hub.relay.handoffs)
            return f"Done — 5 Audio Listeners scanned {len(items)} lines (00:00→End) & 5 Movie Descriptors assembled {scene_cnt} scenes."

        def on_extract_done():
            if getattr(self, "active_series_profile_id", 0) > 0:
                prof = self.db.get_series_profile(self.active_series_profile_id)
                if prof and prof.get("default_voice_map"):
                    self._apply_series_voice_memory_to_segments(self.project_id, prof["default_voice_map"])
            self._sync_story_bible_to_project_and_speakers(self.project_id, overwrite_segments=False)
            self.btn_translate.setEnabled(True)
            self.table.blockSignals(True)
            self.table.clearContents()
            self.table.setRowCount(0)
            self.table.blockSignals(False)
            self._refresh_table()
            segs = self.db.get_segments(self.project_id)
            dur = MediaEngine.get_duration_ms(self.video_path) if (self.video_path and Path(self.video_path).exists()) else 60000
            if segs:
                dur = max(dur, int(segs[-1].get("end_ms") or 0) + 1000)
            self.timeline_tracks.set_data(dur, segs, clip_markers=getattr(self, "_clip_markers", []))
            if hasattr(self, "video_editor"):
                self.video_editor.set_segments(segs)
            self._update_button_states()
            if self.lang == "kh":
                self.status_lbl.setText(f"✓ ស្រង់អត្ថបទបានជោគជ័យ {len(segs)} ជួរ!")
            else:
                self.status_lbl.setText(f"✓ Extracted {len(segs)} lines successfully!")

        self._run_worker(task, on_extract_done, stage_key="scan")

    def _open_package_updater(self):
        dlg = PackageUpdaterDialog(
            self.db,
            lang=self.lang,
            run_worker_fn=self._run_worker,
            parent=self,
        )
        dlg.exec()

    def _update_license_badge(self):
        ok, msg, days, info = get_active_license_status()
        if ok:
            if days >= 30000:
                self.btn_license.setText("🛡️ Lifetime VIP")
                self.btn_license.setStyleSheet("border: 1px solid #2C323C; color: #F1F5F9; font-weight: 600; border-radius: 6px; padding: 4px 10px;")
            else:
                self.btn_license.setText(f"🛡️ {days} ថ្ងៃ" if self.lang == "kh" else f"🛡️ {days} Days")
                color = "#F1F5F9" if days > 7 else "#94A3B8"
                self.btn_license.setStyleSheet(f"border: 1px solid #2C323C; color: {color}; font-weight: 600; border-radius: 6px; padding: 4px 10px;")
        else:
            self.btn_license.setText("🛡️ ផុតកំណត់" if self.lang == "kh" else "🛡️ Expired")
            self.btn_license.setStyleSheet("border: 1px solid #3B82F6; color: #3B82F6; font-weight: 700; border-radius: 6px; padding: 4px 10px;")

    def _open_license_dialog(self):
        dlg = LicenseActivationDialog(parent=self, is_forced=False)
        if dlg.exec():
            self._update_license_badge()

    def _check_update_silently(self):
        try:
            from core.updater import InAppPackageUpdater, get_updater_config, GITHUB_MANIFEST_URL
            cfg = get_updater_config()
            if not cfg.get("auto_check_updates", True):
                return
            src = cfg.get("manifest_url") or cfg.get("github_repo_url") or GITHUB_MANIFEST_URL
            if not src:
                return

            def _bg():
                res = InAppPackageUpdater.check_for_updates(src)
                if res and res.get("has_update"):
                    rem_v = res.get("remote_version")
                    kh = self.lang == "kh"
                    QTimer.singleShot(0, lambda: self._apply_update_badge(rem_v, kh))

            t = threading.Thread(target=_bg, daemon=True)
            t.start()
        except Exception:
            pass

    def _apply_update_badge(self, rem_v: str, kh: bool):
        try:
            self.btn_update_pkg.setText(f"🔔 កំណែថ្មី v{rem_v}" if kh else f"🔔 Update v{rem_v}")
            self.btn_update_pkg.setStyleSheet("background-color: #3B82F6; color: #FFFFFF; font-weight: bold; border-radius: 6px; padding: 4px 10px;")
            self.btn_update_pkg.setToolTip(
                f"មានកំណែអាប់ដេតថ្មី v{rem_v} នៅលើ GitHub!\nចុចទីនេះដើម្បីទាញយកកូដថ្មីភ្លាមៗ" if kh
                else f"New version v{rem_v} available on GitHub!\nClick here to update code."
            )
            if hasattr(self, "status_lbl"):
                self.status_lbl.setText(f"🎉 មានកំណែថ្មី v{rem_v} នៅលើ GitHub! សូមចុចប៊ូតុង Update ដើម្បីបញ្ចូលកូដថ្មី។")
        except Exception:
            pass

    def _open_find_replace(self):
        if not self.project_id:
            return

        def on_updated(count: int, single: bool):
            self._sync_all_views()
            if self.lang == "kh":
                self.status_lbl.setText(f"✏️ បានកែពាក្យខុសចំនួន {count} ជួរ និងអាប់ដេតគ្រប់ផ្ទាំងរួចរាល់!")
            else:
                self.status_lbl.setText(f"✏️ Replaced text in {count} row(s) and synced all views!")

        def on_jump_row(row_idx: int):
            if 0 <= row_idx < self.table.rowCount():
                self.table.selectRow(row_idx)
                item = self.table.item(row_idx, 2) or self.table.item(row_idx, 1)
                if item:
                    self.table.scrollToItem(item)

        dlg = FindReplaceDialog(
            self.db,
            self.project_id,
            lang=self.lang,
            on_updated_cb=on_updated,
            on_jump_row_cb=on_jump_row,
            parent=self,
        )
        dlg.exec()

    def _open_voice_clone_studio(self):
        """បើកផ្ទាំង Voice Clone Studio (ក្លូន និងបង្កើតសំឡេងមនុស្សពិតខ្មែរ)"""
        from ui.voice_clone_dialog import VoiceCloneDialog
        dlg = VoiceCloneDialog(self.db, parent=self, lang=self.lang)
        dlg.voice_saved.connect(self._on_voice_cloned_or_selected)
        dlg.exec()

    def _open_videofx_studio(self):
        """ប្តូរទម្រង់ផ្ទាំងធ្វើការទៅជា VideoFX Studio ក្នុងផ្ទាំងតែមួយ (គ្មានផ្ទាំងលោតថ្មី)"""
        self._switch_workspace_mode("videofx")

    def _open_all_in_one_studio(self):
        """ប្តូរទម្រង់ផ្ទាំងធ្វើការទៅជា AI Studio ក្នុងផ្ទាំងតែមួយ (គ្មានផ្ទាំងលោតថ្មី)"""
        self._switch_workspace_mode("ai_studio")

    def _refresh_top_workspace_buttons(self, active_mode: str):
        mapping = [
            (getattr(self, "btn_top_dub", None), "dub", "#3B82F6"),
            (getattr(self, "btn_top_aio", None), "ai_studio", "#3B82F6"),
            (getattr(self, "btn_top_videofx", None), "videofx", "#3B82F6"),
            (getattr(self, "btn_top_combined", None), "combined", "#3B82F6"),
        ]
        for btn, key, color in mapping:
            if btn is None:
                continue
            is_act = (active_mode == key)
            btn.blockSignals(True)
            btn.setChecked(is_act)
            btn.blockSignals(False)
            if is_act:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {color}; color: #FFFFFF; border: 1px solid {color}; "
                    f"border-radius: 5px; padding: 2px 8px; font-size: 11px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background: transparent; color: #94A3B8; border: 1px solid transparent; "
                    "border-radius: 5px; padding: 2px 8px; font-size: 11px; font-weight: 600; } "
                    "QPushButton:hover { color: #F1F5F9; background: #20242C; }"
                )

    def _switch_workspace_mode(self, mode: str):
        """
        ប្តូរទម្រង់ផ្ទាំងធ្វើការ (Responsive Workspace Layout) ក្នុងកម្មវិធីតែមួយ៖
        - 'dub': ទម្រង់ស្តង់ដារ (42% Script | 34% Player | 24% Visual Inspector)
        - 'ai_studio': ទម្រង់ AI Studio (Script + Inline Batch Auto-Splitter | Player | AI Extract/Recap/Dub Inspector)
        - 'videofx': ទម្រង់ VideoFX Cinema (Compact Script | 46% Large Cinema Player | 3D .cube LUTs, Mask & .ASS Inspector)
        - 'combined': ដាក់បញ្ចូលគ្នាទាំងអស់ក្នុងផ្ទាំងតែមួយ (Script + Batch | Player | Visual + AI Studio + VideoFX Tabs)
        """
        if hasattr(self, "integrated_inspector"):
            self.integrated_inspector.set_workspace_mode(mode, emit_signal=False)
        self._apply_responsive_workspace_layout(mode)

    def _on_workspace_mode_changed(self, mode: str):
        self._apply_responsive_workspace_layout(mode)

    def _apply_responsive_workspace_layout(self, mode: str):
        self._refresh_top_workspace_buttons(mode)
        total_w = max(1100, self.width())

        if mode == "dub":
            if hasattr(self, "inline_batch_drawer"):
                self.inline_batch_drawer.setVisible(False)
            if hasattr(self, "btn_toggle_inline_batch"):
                self.btn_toggle_inline_batch.blockSignals(True)
                self.btn_toggle_inline_batch.setChecked(False)
                self.btn_toggle_inline_batch.blockSignals(False)
            if hasattr(self, "lbl_det"):
                self.lbl_det.setText("⚙ Details & Visual Inspector — 🎙️ Dubbing Mode")
            if hasattr(self, "lbl_player_hdr"):
                self.lbl_player_hdr.setText("🎬 Player — Live Khmer Dubbing Preview")
            if hasattr(self, "top_split"):
                self.top_split.setSizes([int(total_w * 0.42), int(total_w * 0.33), int(total_w * 0.25)])
            if hasattr(self, "status_lbl"):
                self.status_lbl.setText("🎙️ បានប្តូរទៅទម្រង់ Dubbing Studio ស្តង់ដារ (ក្នុងផ្ទាំងតែមួយ)")

        elif mode == "ai_studio":
            if hasattr(self, "inline_batch_drawer"):
                self.inline_batch_drawer.setVisible(True)
            if hasattr(self, "btn_toggle_inline_batch"):
                self.btn_toggle_inline_batch.blockSignals(True)
                self.btn_toggle_inline_batch.setChecked(True)
                self.btn_toggle_inline_batch.blockSignals(False)
            if hasattr(self, "lbl_det"):
                self.lbl_det.setText("🚀 AI Studio Inspector — Extract, Story Recap & Multi-Speaker")
            if hasattr(self, "lbl_player_hdr"):
                self.lbl_player_hdr.setText("🚀 AI Studio — Live Recap, Dubbing & Batch Auto-Split Workspace")
            if hasattr(self, "top_split"):
                self.top_split.setSizes([int(total_w * 0.38), int(total_w * 0.30), int(total_w * 0.32)])
            if hasattr(self, "status_lbl"):
                self.status_lbl.setText("🚀 បានប្តូរទៅទម្រង់ AI Studio (Extract, Story Recap, Multi-Speaker & Batch Auto-Split ក្នុងផ្ទាំងតែមួយ)")

        elif mode == "videofx":
            if hasattr(self, "inline_batch_drawer"):
                self.inline_batch_drawer.setVisible(False)
            if hasattr(self, "btn_toggle_inline_batch"):
                self.btn_toggle_inline_batch.blockSignals(True)
                self.btn_toggle_inline_batch.setChecked(False)
                self.btn_toggle_inline_batch.blockSignals(False)
            if hasattr(self, "lbl_det"):
                self.lbl_det.setText("🎬 VideoFX Inspector — 3D .cube LUTs, Masking & .ASS Text")
            if hasattr(self, "lbl_player_hdr"):
                self.lbl_player_hdr.setText("🎬 VideoFX Cinema Canvas — Live 3D LUT, Mask & Animated Text Preview")
            if hasattr(self, "top_split"):
                self.top_split.setSizes([int(total_w * 0.24), int(total_w * 0.44), int(total_w * 0.32)])
            if hasattr(self, "status_lbl"):
                self.status_lbl.setText("🎬 បានប្តូរទៅទម្រង់ VideoFX Cinema (ពង្រីកអេក្រង់វីដេអូ + 3D .cube LUTs, Masking & Animated Text)")

        elif mode == "combined":
            if hasattr(self, "inline_batch_drawer"):
                self.inline_batch_drawer.setVisible(True)
            if hasattr(self, "btn_toggle_inline_batch"):
                self.btn_toggle_inline_batch.blockSignals(True)
                self.btn_toggle_inline_batch.setChecked(True)
                self.btn_toggle_inline_batch.blockSignals(False)
            if hasattr(self, "lbl_det"):
                self.lbl_det.setText("⚡ All-in-One Combined Inspector (Visual + AI Studio + VideoFX)")
            if hasattr(self, "lbl_player_hdr"):
                self.lbl_player_hdr.setText("⚡ All-in-One Unified Studio — Dubbing, Recap, Batch & VideoFX")
            if hasattr(self, "top_split"):
                self.top_split.setSizes([int(total_w * 0.36), int(total_w * 0.31), int(total_w * 0.33)])
            if hasattr(self, "status_lbl"):
                self.status_lbl.setText("⚡ បានដាក់បញ្ចូលគ្នាទាំងអស់ (Visual Inspector + AI Studio + VideoFX + Batch Auto-Split) ក្នុងផ្ទាំងតែមួយ!")

    def _on_toggle_inline_batch_drawer(self, checked: bool):
        if hasattr(self, "inline_batch_drawer"):
            self.inline_batch_drawer.setVisible(checked)

    def _on_inline_batch_item_selected(self, item_dict: dict):
        vpath = item_dict.get("video_path", "")
        if vpath and Path(vpath).exists():
            self._load_video(vpath)

    def _on_integrated_emotion_tag_selected(self, emotion_tag: str):
        """បញ្ចូល Emotion Cue ([whisper], [laughing], [angry], [sad]) ទៅក្នុងជួរអក្សរខ្មែរដែលកំពុងជ្រើសរើសលើតារាង"""
        from core.legacy_bridge import LegacyCompatibilityAdapter
        row = self.table.currentRow()
        if row < 0 and self.table.rowCount() > 0:
            row = 0
        if 0 <= row < self.table.rowCount():
            kh_item = self.table.item(row, 3)
            if kh_item:
                new_txt = LegacyCompatibilityAdapter.apply_emotion_tag_to_text(kh_item.text(), emotion_tag)
                kh_item.setText(new_txt)
                self.status_lbl.setText(f"🎭 បានបញ្ចូលអារម្មណ៍ [{emotion_tag}] ទៅក្នុងជួរទី {row + 1}")

    def _on_integrated_render_preview(self, fx_settings: dict):
        """អនុវត្តការកំណត់ 3D LUT, Mask, និង Animated Text ពីផ្ទាំង VideoFX/AI Studio ទៅលើ Video Player ផ្ទាល់"""
        if not self.project_id:
            self.status_lbl.setText("ℹ️ សូមបើកវីដេអូជាមុនសិន ដើម្បីអនុវត្ត VideoFX លើវីដេអូផ្ទាល់!")
            return
        edits = self.db.get_project_edits(self.project_id)
        if fx_settings.get("bottom_cover_box") or fx_settings.get("mask_enabled"):
            edits["mask_enabled"] = 1
            edits["mask_mode"] = "blur"
            edits["auto_blur_chinese"] = 1
        elif "mask_enabled" in fx_settings and not fx_settings.get("bottom_cover_box"):
            edits["mask_enabled"] = 0

        has_mirror = bool(fx_settings.get("anti_cr_mirror"))
        has_zoom = bool(fx_settings.get("anti_cr_zoom"))
        if has_mirror or has_zoom:
            edits["anti_copyright_enabled"] = 1
            edits["anti_copyright_flip"] = 1 if has_mirror else int(edits.get("anti_copyright_flip", 0))
            if has_zoom:
                edits["anti_copyright_level"] = "medium"
        elif "anti_cr_mirror" in fx_settings or "anti_cr_zoom" in fx_settings:
            edits["anti_copyright_flip"] = 0

        if fx_settings.get("font_size"):
            edits["sub_font_size"] = int(fx_settings["font_size"])
        if fx_settings.get("lut_enabled"):
            raw_lut = str(fx_settings.get("lut_preset") or "").strip().lower()
            from core.lut_presets import LUT_PRESETS, LUT_PRESETS_BY_ID
            norm_lut = raw_lut.replace(".cube", "").replace("cinematic_", "").strip()
            matched_id = ""
            if raw_lut in LUT_PRESETS_BY_ID:
                matched_id = raw_lut
            elif norm_lut in LUT_PRESETS_BY_ID:
                matched_id = norm_lut
            else:
                for p in LUT_PRESETS:
                    pid = p["id"]
                    if pid != "none" and (pid in norm_lut or norm_lut in pid):
                        matched_id = pid
                        break
            edits["lut_preset"] = matched_id or "cinematic"
        elif "lut_enabled" in fx_settings:
            edits["lut_preset"] = "none"

        self.db.update_project_edits(self.project_id, edits_dict={k: v for k, v in edits.items() if k != "project_id"})
        self.video_editor.load_project_edits(self.db.get_project_edits(self.project_id))
        if hasattr(self, "btn_bottom_blur"):
            self.btn_bottom_blur.blockSignals(True)
            self.btn_bottom_blur.setChecked(bool(edits.get("mask_enabled", 0) or edits.get("auto_blur_chinese", 0)))
            self.btn_bottom_blur.blockSignals(False)
        self._rebuild_smooth_preview()
        self._sync_workflow_snapshot()
        self.status_lbl.setText("✨ បានអនុវត្ត VideoFX (3D LUT + Mask + Animated Text) ទៅលើ Live Video Preview រួចរាល់!")

    def _on_integrated_run_pipeline(self, ai_settings: dict):
        """ដំណើរការ AI Pipeline ពីផ្ទាំង AI Studio រួមបញ្ចូលគ្នា ដោយផ្ទាល់លើវីដេអូក្នុង MainWindow"""
        self._on_integrated_settings_changed(ai_settings or {})
        dub_mode = (ai_settings.get("dub_mode") or "").lower()
        if "recap" in dub_mode and hasattr(self, "combo_trans_style"):
            recap_idx = self.combo_trans_style.findData("recap")
            if recap_idx >= 0:
                self.combo_trans_style.setCurrentIndex(recap_idx)

        if not self.video_path or not Path(self.video_path).exists():
            self._browse_video()
            if not self.video_path:
                return
        self._run_make_dubbing_pipeline()

    def _on_integrated_save_vfxproj(self):
        from core.project_manager import ProjectManager
        default_dir = Path("data/studio_outputs")
        default_dir.mkdir(parents=True, exist_ok=True)
        stem = Path(self.video_path).stem if self.video_path else "studio_project"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Unified Studio Project (.vfxproj)",
            str(default_dir / f"{stem}.vfxproj"),
            "VideoFX Studio Project (*.vfxproj)",
        )
        if not out_path:
            return
        if self.project_id and hasattr(self, "video_editor") and hasattr(self.video_editor, "_sync_ui_to_edits"):
            try:
                self.video_editor._sync_ui_to_edits()
                ed_live = {k: v for k, v in (self.video_editor.edits or {}).items() if k != "project_id"}
                if ed_live:
                    self.db.update_project_edits(self.project_id, edits_dict=ed_live)
            except Exception:
                pass
        segs = self.db.get_segments(self.project_id) if self.project_id else []
        edits = self.db.get_project_edits(self.project_id) if self.project_id else {}
        settings = self.integrated_inspector.inspector_tabs.get_settings() if hasattr(self, "integrated_inspector") else {}
        batch_items = [it.to_dict() for it in self.inline_batch_drawer.batch_manager.items] if hasattr(self, "inline_batch_drawer") else []
        saved = ProjectManager.save_project(
            project_file_path=out_path,
            video_path=self.video_path or "",
            segments=segs,
            settings=settings,
            batch_items=batch_items,
            edits=edits,
        )
        self.status_lbl.setText(f"💾 បានរក្សាទុកគម្រោង .vfxproj រួចរាល់៖ {Path(saved).name}")

    def _on_integrated_load_vfxproj(self):
        from core.project_manager import ProjectManager
        from core.legacy_bridge import LegacyCompatibilityAdapter
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Load Unified Studio Project (.vfxproj)",
            "data/studio_outputs",
            "VideoFX Studio Project (*.vfxproj)",
        )
        if not path or not Path(path).exists():
            return
        try:
            data = ProjectManager.load_project(path)
        except Exception as e:
            QMessageBox.warning(self, "Project Load Error", f"មិនអាចអានឯកសារគម្រោង .vfxproj បានទេ៖\n{e}")
            return
        if not isinstance(data, dict):
            QMessageBox.warning(self, "Project Load Error", "ទម្រង់ .vfxproj មិនត្រឹមត្រូវទេ។")
            return

        vpath = str(data.get("video_path") or "").strip()
        if vpath and not Path(vpath).exists():
            sibling_candidate = Path(path).parent / Path(vpath).name
            if sibling_candidate.exists():
                vpath = str(sibling_candidate)

        if vpath and Path(vpath).exists():
            self._load_video(vpath)
        else:
            # Allow opening legacy/moved .vfxproj even when source video moved
            self.video_path = vpath
            self._clip_markers = []
            self.project_id = self.db.create_project(Path(path).stem, vpath, "voice")
            self._set_short_filename(Path(path).name)
            self.stack.setCurrentIndex(1)

        raw_segs = data.get("segments") or []
        if self.project_id and raw_segs:
            sqlite_segs = LegacyCompatibilityAdapter.to_sqlite_segments(raw_segs)
            self.db.insert_segments(self.project_id, sqlite_segs)

        if self.project_id and isinstance(data.get("edits"), dict):
            ed = {k: v for k, v in data["edits"].items() if k != "project_id"}
            if ed:
                self.db.update_project_edits(self.project_id, ed)
            loaded_ed = self.db.get_project_edits(self.project_id)
            if hasattr(self, "video_editor"):
                self.video_editor.load_project_edits(loaded_ed)
            if hasattr(self, "btn_keep_bgm_only"):
                self.btn_keep_bgm_only.blockSignals(True)
                self.btn_keep_bgm_only.setChecked(bool(loaded_ed.get("keep_bgm_only", 0)))
                self.btn_keep_bgm_only.blockSignals(False)
            if hasattr(self, "btn_bottom_blur"):
                self.btn_bottom_blur.blockSignals(True)
                self.btn_bottom_blur.setChecked(bool(loaded_ed.get("mask_enabled", 0) or loaded_ed.get("auto_blur_chinese", 0)))
                self.btn_bottom_blur.blockSignals(False)

        if hasattr(self, "integrated_inspector"):
            vfx_settings = dict(data.get("settings") or {})
            if isinstance(data.get("speaker_map"), dict) and data.get("speaker_map"):
                vfx_settings["speaker_map"] = dict(data["speaker_map"])
            if vfx_settings:
                self.integrated_inspector.sync_from_settings(vfx_settings)
                self._on_integrated_settings_changed(vfx_settings)
            else:
                self._sync_db_to_inspector_and_controls()

        self._refresh_table()
        loaded_segs = self.db.get_segments(self.project_id) if self.project_id else []
        dur_ms = MediaEngine.get_duration_ms(self.video_path) if (self.video_path and Path(self.video_path).exists()) else 60000
        if loaded_segs:
            dur_ms = max(dur_ms, int(loaded_segs[-1].get("end_ms") or 0) + 1000)
        if hasattr(self, "timeline_tracks"):
            self.timeline_tracks.set_data(dur_ms, loaded_segs)
        if hasattr(self, "video_editor"):
            self.video_editor.set_segments(loaded_segs)
        self._update_button_states()
        if not vpath or not Path(vpath).exists():
            msg_done = f"📁 បានបើក .vfxproj ({len(raw_segs)} lines — វីដេអូដើមត្រូវបានផ្លាស់ទី ឬមិនមាន): {Path(path).name}"
        else:
            msg_done = f"📁 បានបើកគម្រោង .vfxproj រួចរាល់ ({len(raw_segs)} lines)៖ {Path(path).name}"
        self._set_footer_progress(0, msg_done, "idle")
        self._sync_workflow_snapshot()

    def _open_speaker_mapper_dialog(self):
        """បើកផ្ទាំង Multi-Speaker Role Mapper Dialog និងភ្ជាប់តួអង្គពី Story Bible + Script + Series"""
        try:
            from ui.dialogs.speaker_mapper_dialog import SpeakerMapperDialog
            from config.settings import SubtitleSettings
            from core.translators.story_bible import load_story_bible

            cfg = SubtitleSettings.load()
            seeded_map = {k: dict(v) for k, v in (cfg.get("speaker_map") or {}).items() if isinstance(v, dict)}
            detected_speakers = list(seeded_map.keys())

            def _ensure_speaker(name: str, gender_hint: str = ""):
                nm = str(name or "").strip()
                if not nm:
                    return
                if nm not in detected_speakers:
                    detected_speakers.append(nm)
                if nm not in seeded_map:
                    g = self._normalize_gender_voice(gender_hint)
                    edge_id = "km-KH-PisethNeural" if g == "male" else "km-KH-SreymomNeural"
                    seeded_map[nm] = {"voice": edge_id, "rate": "+0%", "pitch": "+0Hz"}

            if self.project_id:
                bible_p = Path(f"data/workspace/proj_{self.project_id}/checkpoints/story_bible_v2.json")
                bible = load_story_bible(bible_p)
                if bible:
                    for ch in (bible.characters or []):
                        _ensure_speaker(ch.name, ch.gender)
                for s in self.db.get_segments(self.project_id):
                    zh = (s.get("zh_text") or "").strip()
                    m_sp = re.match(r"^([\u4e00-\u9fffA-Za-z0-9_\-]{1,12})\s*[:：]", zh)
                    if m_sp:
                        _ensure_speaker(m_sp.group(1), s.get("voice_override") or "")

            sp_id = int(getattr(self, "active_series_profile_id", 0) or 0)
            if sp_id > 0:
                prof = self.db.get_series_profile(sp_id)
                if prof:
                    for ch_name, v_code in (prof.get("default_voice_map", {}).get("speaker_voices") or {}).items():
                        _ensure_speaker(ch_name, v_code)

            dlg = SpeakerMapperDialog(
                speaker_map=seeded_map,
                detected_speakers=detected_speakers,
                parent=self,
            )
            dlg.speaker_map_saved.connect(self._on_speaker_map_saved)
            dlg.exec()
        except Exception as e:
            QMessageBox.critical(self, "Speaker Mapper Error", f"មិនអាចបើក Speaker Mapper បានទេ: {e}")

    def _on_speaker_map_saved(self, new_map: dict):
        """Sync saved SpeakerMapperDialog roles -> SubtitleSettings, Script Segments, Story Bible & Series Profile."""
        from config.settings import SubtitleSettings
        from core.translators.story_bible import load_story_bible, save_story_bible

        SubtitleSettings.set("speaker_map", new_map)
        speaker_voices = {
            str(name).strip(): self._normalize_gender_voice((cfg or {}).get("voice", "female"))
            for name, cfg in (new_map or {}).items()
            if str(name).strip() and isinstance(cfg, dict)
        }
        if not speaker_voices:
            return

        updated_segs = 0
        if self.project_id:
            updated_segs = self._apply_series_voice_memory_to_segments(
                self.project_id, {"speaker_voices": speaker_voices}, overwrite=True
            )
            bible_p = Path(f"data/workspace/proj_{self.project_id}/checkpoints/story_bible_v2.json")
            bible = load_story_bible(bible_p)
            if bible and bible.characters:
                changed_bible = False
                for ch in bible.characters:
                    if ch.name in speaker_voices and ch.gender != speaker_voices[ch.name]:
                        ch.gender = speaker_voices[ch.name]
                        changed_bible = True
                if changed_bible:
                    save_story_bible(bible, bible_p)

        sp_id = int(getattr(self, "active_series_profile_id", 0) or 0)
        if sp_id > 0:
            prof = self.db.get_series_profile(sp_id)
            if prof:
                vmap = dict(prof.get("default_voice_map") or {})
                merged_sp = dict(vmap.get("speaker_voices") or {})
                merged_sp.update(speaker_voices)
                vmap["speaker_voices"] = merged_sp
                self.db.save_series_profile(
                    series_name=prof["series_name"],
                    default_voice_map=vmap,
                    glossary=prof.get("glossary") or [],
                    edits_preset=prof.get("edits_preset") or {},
                    intro_path=prof.get("intro_path") or "",
                    outro_path=prof.get("outro_path") or "",
                )
                if self.project_id:
                    src_b = Path(f"data/workspace/proj_{self.project_id}/checkpoints/story_bible_v2.json")
                    if src_b.exists():
                        dest_b = Path(f"data/series_bibles/series_{sp_id}_bible.json")
                        dest_b.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_b, dest_b)

        if self.project_id:
            self._sync_all_views(rebuild_subs=False)
        self.status_lbl.setText(
            f"🎙️ បានរក្សាទុក & ភ្ជាប់សំឡេងតួអង្គ ({len(speaker_voices)} តួ, {updated_segs} ជួរ) រួចរាល់!"
        )

    def _open_setup_manager_dialog(self):
        """បើកផ្ទាំង Setup & Model Manager Modal (FFmpeg, NVENC GPU, Ollama)"""
        try:
            from ui.dialogs.setup_manager_dialog import SetupManagerDialog
            from config.settings import SubtitleSettings
            cfg = SubtitleSettings.load()
            dlg = SetupManagerDialog(
                ollama_url=cfg.get("ollama_url", "http://localhost:11434"),
                target_model=cfg.get("model_name", "qwen2.5:7b"),
                parent=self,
            )
            dlg.exec()
        except Exception as e:
            QMessageBox.critical(self, "Setup Manager Error", f"មិនអាចបើក Setup Manager បានទេ: {e}")

    def _open_review_dialog(self):
        """បើកផ្ទាំង Human Review, Translation Memory, HTML Preview និង JSON/CSV QA Reports"""
        if not self.project_id:
            QMessageBox.information(self, "Ai Summarai", "សូមបើកវីដេអូ ឬគម្រោងជាមុនសិន!")
            return
        try:
            from ui.dialogs.review_dialog import DubbingReviewDialog
            dlg = DubbingReviewDialog(
                db=self.db,
                project_id=self.project_id,
                video_path=self.video_path or "",
                reports_dir=f"data/workspace/proj_{self.project_id}/reports",
                redub_segments_cb=lambda ids: self._run_dub_voice(force_all=True, target_segment_ids=ids),
                parent=self,
            )
            dlg.exec()
            self._sync_all_views()
        except Exception as e:
            QMessageBox.critical(self, "Review QA Error", f"មិនអាចបើកផ្ទាំង Review QA បានទេ: {e}")

    def _open_story_bible_dialog(self):
        """បើកផ្ទាំងពិនិត្យ និងចាក់សោ Story Bible (តួអង្គ, សព្វនាម, Glossary)"""
        if not self.project_id:
            QMessageBox.information(self, "Ai Summarai", "សូមបើកវីដេអូ ឬគម្រោងជាមុនសិន!")
            return
        try:
            from ui.dialogs.story_bible_dialog import StoryBibleDialog
            sp_id = int(getattr(self, "active_series_profile_id", 0) or 0)
            if sp_id > 0:
                self._seed_project_bible_from_series(self.project_id, sp_id)
            bible_path = Path(f"data/workspace/proj_{self.project_id}/checkpoints/story_bible_v2.json")
            api_url = (self.db.get_setting("api_url", "built-in-smart") or "built-in-smart").strip()
            model = (self.db.get_setting("model", "built-in-smart") or "built-in-smart").strip()
            dlg = StoryBibleDialog(
                bible_path=bible_path,
                parent=self,
                segments=self.db.get_segments(self.project_id),
                db_glossary=self.db.get_glossary(),
                api_url=api_url,
                model=model,
            )
            if dlg.exec():
                self._sync_story_bible_to_project_and_speakers(self.project_id, overwrite_segments=True)
                self._sync_all_views(rebuild_subs=False)
                self.status_lbl.setText("📖 បានរក្សាទុក & ភ្ជាប់ Story Bible ទៅតួអង្គ, Glossary & Series រួចរាល់!")
        except Exception as e:
            QMessageBox.critical(self, "Story Bible Error", f"មិនអាចបើកផ្ទាំង Story Bible បានទេ: {e}")

    def _on_voice_cloned_or_selected(self, voice_key: str):
        """ពេលរក្សាទុកសំឡេងក្លូនថ្មី ឬជ្រើសរើសសំឡេង -> Refresh តារាង Subtitle ភ្លាមៗ"""
        self._refresh_table()
        if voice_key:
            kh = self.lang == "kh"
            self.status_lbl.setText(
                f"🎙️ បានបន្ថែមសំឡេងមនុស្សថ្មី ({voice_key})! អាចជ្រើសរើសក្នុងតារាងបានហើយ។" if kh
                else f"🎙️ New voice ({voice_key}) ready in table!"
            )

    def _run_clean_noise(self):
        if not self.project_id:
            return
        removed = self.db.clean_noise_segments(self.project_id)
        self._refresh_table()
        segs = self.db.get_segments(self.project_id)
        total_ms = self.video_editor.player.duration() or 60000
        if segs:
            total_ms = max(total_ms, segs[-1]["end_ms"] + 1000)
        self.timeline_tracks.set_data(total_ms, segs)

        if self.lang == "kh":
            self.status_lbl.setText(f"🧹 បានសម្អាតជួរសំរាម និង Watermark ចំនួន {removed} ជួររួចរាល់!")
        else:
            self.status_lbl.setText(f"🧹 Cleaned {removed} noise/watermark rows!")

    def _release_preview_audio_lock(self):
        """ដោះ File Lock ពី Player តែមួយភ្លែត (0.05s) មុននឹងប្តូរឈ្មោះ _tmp_preview.mp4 -> preview_muxed.mp4"""
        self.row_player.stop()
        self.row_player.setSource(QUrl())
        if hasattr(self, "video_editor"):
            self.video_editor.pause()
            self.video_editor.player.stop()
            self.video_editor.player.setSource(QUrl())

    def _apply_tmp_preview_to_player(self):
        """ប្តូរឯកសារ _tmp_preview.mp4 ទៅជា preview video ថ្មី ដោយមិនឲ្យជាន់ File Lock លើ Windows"""
        if not self.project_id or not self.video_path or not Path(self.video_path).exists():
            return
        work_dir = Path(f"data/workspace/proj_{self.project_id}")
        tmp_mp4 = work_dir / "_tmp_preview.mp4"
        if tmp_mp4.exists() and tmp_mp4.stat().st_size > 1024:
            new_preview_path = work_dir / f"preview_stream_{int(time.time() * 1000)}.mp4"
            used_fallback_same = False
            try:
                shutil.move(str(tmp_mp4), str(new_preview_path))
            except Exception:
                try:
                    shutil.copy2(str(tmp_mp4), str(new_preview_path))
                    tmp_mp4.unlink(missing_ok=True)
                except Exception:
                    self._release_preview_audio_lock()
                    new_preview_path = tmp_mp4
                    used_fallback_same = True

            if new_preview_path.exists() and new_preview_path.stat().st_size > 1024:
                self.video_editor.set_dubbed_video_preview(str(new_preview_path), force_reload=used_fallback_same)
                for old in work_dir.glob("preview_stream_*.mp4"):
                    if str(old.resolve()) != str(new_preview_path.resolve()):
                        try:
                            old.unlink(missing_ok=True)
                        except Exception:
                            pass
        else:
            previews = sorted(
                [p for p in work_dir.glob("preview_stream_*.mp4") if p.exists() and p.stat().st_size > 1024],
                key=lambda p: p.stat().st_mtime,
                reverse=True
            )
            if previews:
                self.video_editor.set_dubbed_video_preview(str(previews[0]))
            elif (work_dir / "preview_muxed.mp4").exists() and (work_dir / "preview_muxed.mp4").stat().st_size > 1024:
                self.video_editor.set_dubbed_video_preview(str(work_dir / "preview_muxed.mp4"))

    def _update_table_cells_live(self):
        """អាប់ដេតអក្សរខ្មែរក្នុងតារាងភ្លាមៗរៀងរាល់ ១០ ជួរ ដោយមិនបាច់សង់តារាងថ្មីទាំងមូល"""
        if not self.project_id:
            return
        now = time.time()
        min_gap = 1.0 if self.table.rowCount() > 400 else 0.25
        if hasattr(self, "_last_live_cell_time") and now - self._last_live_cell_time < min_gap:
            return
        self._last_live_cell_time = now
        try:
            segs = self.db.get_segments(self.project_id)
            if len(segs) != self.table.rowCount():
                return
            self.table.blockSignals(True)
            font_kh = QFont("Kantumruy Pro", 9)
            font_kh.setFamilies(["Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", "Segoe UI"])

            for row, seg in enumerate(segs):
                kh_item = self.table.item(row, 3)
                if kh_item:
                    if kh_item.text() != seg["kh_text"]:
                        kh_item.setText(seg["kh_text"])
                else:
                    kh_item = QTableWidgetItem(seg["kh_text"])
                    kh_item.setFont(font_kh)
                    self.table.setItem(row, 3, kh_item)

                st_item = self.table.item(row, 6)
                if st_item:
                    if st_item.text() != seg["status"]:
                        st_item.setText(seg["status"])
                        self._style_state_item(st_item, seg["status"])
                else:
                    st_item = QTableWidgetItem(seg["status"])
                    self._style_state_item(st_item, seg["status"])
                    self.table.setItem(row, 6, st_item)
            self.table.blockSignals(False)
        except Exception:
            pass

    def _rebuild_smooth_preview(self):
        """បង្កើត preview_muxed.mp4 ដោយមិនធ្វើឲ្យបាត់រូបភាពលើផ្ទាំង Preview ឡើយ"""
        if not self.project_id or not self.video_path or not Path(self.video_path).exists():
            return
        if self.worker and self.worker.isRunning():
            return

        segs = self.db.get_segments(self.project_id)
        sfx_list = self.db.get_sfx_events(self.project_id)
        edits = self.db.get_project_edits(self.project_id)
        keep_bgm_only = bool(edits.get("keep_bgm_only", 0))
        valid_audio = [s for s in segs if (s.get("tts_audio_path") or "") and Path(s["tts_audio_path"]).exists()]
        if not valid_audio and not sfx_list and not keep_bgm_only:
            self.video_editor.set_original_volume(self.bgm_slider.value())
            self._ensure_preview_visible()
            return

        tmp_mp4 = str(Path(f"data/workspace/proj_{self.project_id}") / "_tmp_preview.mp4")
        bgm_vol = round(self.bgm_slider.value() / 100.0, 2)
        if keep_bgm_only and bgm_vol <= 0.01:
            bgm_vol = 0.35
        elif not keep_bgm_only and bgm_vol <= 0.01:
            bgm_vol = 0.0

        def task(emit):
            msg_pv = "🎼 កំពុងបំបាត់សំឡេងនិយាយដើម & អាប់ដេត Clean BGM Preview..." if keep_bgm_only else "កំពុងអាប់ដេតសំឡេង Preview (-c:v copy)..."
            emit(40, msg_pv)
            ed_for_prev = self.db.get_project_edits(self.project_id)
            if not keep_bgm_only and bgm_vol <= 0.001:
                ed_for_prev["mute_original_audio"] = 1
                ed_for_prev["orig_volume"] = 0.0
            MediaEngine.build_fast_preview_video(
                self.video_path,
                segs,
                tmp_mp4,
                bgm_volume=bgm_vol,
                voice_gain=2.2,
                edits=ed_for_prev,
                sfx_events=self.db.get_sfx_events(self.project_id),
            )
            return (
                f"🎼 បើក Keep BGM Only ជោគជ័យ (ភ្លេងដើម {int(bgm_vol * 100)}%, បំបាត់សំឡេងនិយាយចិន)!"
                if keep_bgm_only
                else f"បានអាប់ដេតកម្រិតសំឡេងវីដេអូដើម ({self.bgm_slider.value()}%) រួចរាល់!"
            )

        self._run_worker(task, self._apply_tmp_preview_to_player, stage_key="fx")

    def _run_translate(self, force_all: bool = False, target_segment_ids: list = None):
        if not self.project_id:
            return
        segments = self.db.get_segments(self.project_id)
        if not segments:
            return
        api_url = (self.db.get_setting("api_url", "built-in-smart") or "built-in-smart").strip()
        api_key = ""
        model = (self.db.get_setting("model", "built-in-smart") or "built-in-smart").strip()
        if any(ext in api_url.lower() for ext in ("googleapis.com", "openai.com", "groq.com", "openrouter.ai")):
            api_url = "built-in-smart"
            model = "built-in-smart"

        # ពិនិត្យរកមើលប្រយោគដែលមានអក្សរខ្មែរពិតប្រាកដ (Unicode \u1780-\u17FF)
        def is_valid_khmer(t: str) -> bool:
            return bool(t and re.search(r"[\u1780-\u17ff]", t))

        if target_segment_ids is not None:
            t_set = set(target_segment_ids)
            target_segs = [s for s in segments if s["id"] in t_set]
        elif force_all:
            target_segs = segments
        else:
            pending_segs = [s for s in segments if not is_valid_khmer(s.get("kh_text") or "")]
            if not pending_segs:
                ret = QMessageBox.question(
                    self,
                    "Ai Summarai",
                    "គ្រប់ជួរទាំងអស់ត្រូវបានបកប្រែជាភាសាខ្មែររួចរាល់ហើយ!\nតើអ្នកចង់បកប្រែឡើងវិញទាំងអស់ (Retranslate All Lines) ឬទេ?",
                    QMessageBox.Yes | QMessageBox.No,
                )
                if ret == QMessageBox.Yes:
                    target_segs = segments
                else:
                    return
            else:
                target_segs = pending_segs

        if not target_segs:
            return

        translate_diag = {"ok_count": 0, "total": len(target_segs), "error": "", "empty_fail": False}

        def task(emit):
            # ជំហានទី ៣៖ ភ្ជាប់ UnifiedAIRelayHub (Team 2 Story Blackboard → Team 3 5-Experts → CPU Rest → Team 4)
            from core.translator import strip_chinese_from_khmer
            from core.ai_relay_orchestrator import UnifiedAIRelayHub
            work_dir = Path(f"data/workspace/proj_{self.project_id}")
            ckpt_dir = work_dir / "checkpoints"
            ckpt_dir.mkdir(parents=True, exist_ok=True)
            hub = UnifiedAIRelayHub.for_project(work_dir, video_path=self.video_path, line_count=len(target_segs))
            if force_all:
                for p in work_dir.glob("preview_stream_*.mp4"):
                    try: p.unlink(missing_ok=True)
                    except Exception: pass
                (work_dir / "_tmp_preview.mp4").unlink(missing_ok=True)
                (work_dir / "preview_muxed.mp4").unlink(missing_ok=True)
                ckpt_file = ckpt_dir / "translation_checkpoint.json"
                if ckpt_file.exists():
                    ckpt_file.unlink(missing_ok=True)

            if getattr(self, "active_series_profile_id", 0) > 0:
                self._seed_project_bible_from_series(self.project_id, self.active_series_profile_id)

            glossary = self.db.get_glossary()
            all_ctx_segs = self.db.get_segments(self.project_id)
            try:
                hub.run_story_stage(
                    all_ctx_segs,
                    db_glossary=glossary,
                    api_url=api_url,
                    model=model,
                    force_rebuild=bool(force_all),
                    progress_cb=lambda p, m: emit(2 + int(p * 0.06), m),
                    stop_event=self._cancel_event,
                )
                self._sync_story_bible_to_project_and_speakers(self.project_id, overwrite_segments=False)
                glossary = self.db.get_glossary()
            except Exception as _ana_err:
                print(f"[StoryDescriptor Pre-Translate Info] {_ana_err}")

            dub_style = self.combo_trans_style.currentData() if hasattr(self, "combo_trans_style") else "multi_pass"
            is_multipass_mode = dub_style in ("multi_pass", "legacy_multi_pass")

            def _save_chunk_to_db(chunk_map: dict):
                for seg_id, kh_text in chunk_map.items():
                    clean_kh = strip_chinese_from_khmer(kh_text) if kh_text else ""
                    if is_valid_khmer(clean_kh):
                        self.db.update_segment(seg_id, kh_text=clean_kh, status="Ready", tts_audio_path="")

            tr_data, tr_stats, _tr_ho = hub.run_translate_stage(
                target_segs,
                db_glossary=glossary,
                dub_style=dub_style,
                api_url=api_url,
                model=model,
                target_lang="Khmer (ភាសាខ្មែរ)",
                progress_cb=lambda p, m="": emit(max(9, min(98, int(p))), m or f"Spoken Khmer... {p}%"),
                batch_done_cb=_save_chunk_to_db,
                stop_event=self._cancel_event,
            )
            if is_multipass_mode:
                for row in (tr_data or []):
                    sid = int(row.get("id") or 0)
                    clean_kh = strip_chinese_from_khmer(row.get("kh_text") or "")
                    if sid and is_valid_khmer(clean_kh):
                        rev_st = "NEEDS REVIEW" if row.get("needs_review") else str(row.get("review_status") or "OK")
                        notes = str(row.get("critic_notes") or "").strip()
                        if not notes and (row.get("intent_en") or row.get("qa_flags")):
                            parts = []
                            if row.get("intent_en"):
                                parts.append(f"Intent: {row['intent_en']}")
                            if row.get("qa_flags"):
                                parts.append(f"Flags: {', '.join(row['qa_flags'])}")
                            notes = " | ".join(parts)
                        self.db.update_segment(
                            sid,
                            kh_text=clean_kh,
                            literal_kh_text=str(row.get("literal_kh_text") or row.get("intent_en") or ""),
                            critic_score=float(row.get("critic_score") or 8.0),
                            critic_notes=notes,
                            review_status=rev_st,
                            status="Ready",
                            tts_audio_path="",
                        )
            elif isinstance(tr_data, dict):
                for seg_id, kh_text in tr_data.items():
                    clean_kh = strip_chinese_from_khmer(kh_text) if kh_text else ""
                    if is_valid_khmer(clean_kh):
                        self.db.update_segment(seg_id, kh_text=clean_kh, status="Ready", tts_audio_path="")

            # អ្នកត្រួតពិនិត្យ ១ & ២ / ៥៖ ពិនិត្យជួរដែលរំលង/ខ្វះអក្សរខ្មែរ/លាយអក្សរចិន និងសង្គ្រោះឲ្យគ្រប់ ១០០%
            if not self._cancel_event.is_set():
                target_ids_qa = {int(s["id"]) for s in target_segs if s.get("id")}
                qa_rows = [
                    r for r in self.db.get_segments(self.project_id)
                    if not target_ids_qa or int(r.get("id") or 0) in target_ids_qa
                ]
                hub.run_qa_translation_stage(
                    qa_rows,
                    db_glossary=glossary,
                    api_url=api_url,
                    model=model,
                    on_row_fixed=lambda sid, ck: self.db.update_segment(sid, kh_text=ck, status="Ready", tts_audio_path=""),
                    progress_cb=lambda p, m: emit(94 + int(p * 0.05), m),
                    stop_event=self._cancel_event,
                )

            self._sync_story_bible_to_project_and_speakers(self.project_id, overwrite_segments=False)
            self._last_relay_handoffs = list(hub.relay.handoffs)

            target_ids = {int(s["id"]) for s in target_segs if s.get("id")}
            cur_rows = self.db.get_segments(self.project_id)
            ok_cnt = sum(
                1
                for r in cur_rows
                if (not target_ids or int(r.get("id") or 0) in target_ids)
                and is_valid_khmer(r.get("kh_text") or "")
            )
            translate_diag["ok_count"] = ok_cnt
            translate_diag["error"] = str(tr_stats.get("last_error") or "")

            if self._cancel_event.is_set():
                return f"⏹ បានផ្អាកការបកប្រែ ({ok_cnt}/{len(target_segs)} ជួរ)! ទិន្នន័យដែលធ្វើរួចត្រូវបានរក្សាទុកក្នុងគម្រោង។"

            if ok_cnt == 0 and len(target_segs) > 0:
                translate_diag["empty_fail"] = True
                return (
                    f"⚠️ មិនមានអក្សរខ្មែរត្រូវបានបកប្រែទេ (0/{len(target_segs)} ជួរ)! "
                    f"សូមពិនិត្យ API Key / Model ឬអ៊ីនធឺណិត។"
                )

            if ok_cnt < len(target_segs):
                return f"បកប្រែជាខ្មែរបាន {ok_cnt}/{len(target_segs)} ជួរ។ សូមចុច 'Translate KH' ម្តងទៀតដើម្បីបំពេញជួរដែលនៅសល់ ឬបន្តទៅ 'Dub Voice'!"

            return f"បកប្រែជាខ្មែររួចរាល់ ({ok_cnt} ជួរ)។ សូមចុចប៊ូតុង ៤. បញ្ចូលសំឡេងខ្មែរ (Dub)!"

        def on_complete():
            self.table.blockSignals(True)
            self.table.clearContents()
            self.table.setRowCount(0)
            self.table.blockSignals(False)
            self._refresh_table()
            segs = self.db.get_segments(self.project_id)
            dur = MediaEngine.get_duration_ms(self.video_path) if (self.video_path and Path(self.video_path).exists()) else 60000
            if segs:
                dur = max(dur, int(segs[-1].get("end_ms") or 0) + 1000)
            self.timeline_tracks.set_data(dur, segs, clip_markers=getattr(self, "_clip_markers", []))
            if hasattr(self, "video_editor"):
                self.video_editor.set_segments(segs)
            self._update_button_states()
            if translate_diag.get("empty_fail"):
                err_hint = translate_diag.get("error") or ""
                msg_w = (
                    f"⚠️ មិនអាចបកប្រែអត្ថបទជាភាសាខ្មែរបានទេ (0/{translate_diag['total']} ជួរ)។\n\n"
                    f"សូមពិនិត្យ ⚙️ Settings -> API Key / Model ឬការតភ្ជាប់អ៊ីនធឺណិត"
                    + (f"\n\nព័ត៌មានលម្អិត៖ {err_hint}" if err_hint else "")
                )
                self._set_footer_progress(0, "⚠️ ការបកប្រែមិនបានសម្រេច (0 ជួរ) — សូមពិនិត្យ API Key / Model", "error")
                QMessageBox.warning(self, "Translation Warning", msg_w)

        self._run_worker(task, on_complete, stage_key="translate")

    def _run_dub_voice(self, force_all: bool = False, target_segment_ids: list = None):
        """ជំហានទី ៤៖ បង្កើតតែឯកសារសំឡេងខ្មែរ (TTS) និងអាប់ដេតសំឡេងក្នុង Video Preview (គាំទ្រ Dub Missing & Redub All)"""
        if not self.project_id:
            return
        segments = self.db.get_segments(self.project_id)
        if not segments:
            return

        # បញ្ឈប់ការចាក់សំឡេងជាមុន ដោះលែង File Lock [WinError 32] លើ Windows
        if hasattr(self, "row_player"):
            self.row_player.stop()
            self.row_player.setSource(QUrl())
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            self.video_editor.pause()

        from core.dubbing_fitter import DubbingFitter as _DFCheck

        def _is_unvoiced(s):
            w = s.get("tts_audio_path") or ""
            has_txt = bool((s.get("kh_text") or s.get("zh_text") or "").strip())
            if s.get("status") != "Voiced" or not w or not Path(w).exists() or Path(w).stat().st_size <= 512:
                return True
            if has_txt and not _DFCheck.is_audible_wav(w):
                return True
            return False

        unvoiced_count = sum(1 for s in segments if _is_unvoiced(s))
        if target_segment_ids is None:
            from ui.dub_voice_dialog import DubVoiceSelectionDialog
            dlg = DubVoiceSelectionDialog(
                self.db,
                unvoiced_count=unvoiced_count,
                total_count=len(segments),
                lang=self.lang,
                parent=self,
            )
            if dlg.exec() != QDialog.Accepted:
                return
            voice_type, profile_key, voice_label, force_all = dlg.get_selection()
            if voice_type == "ai":
                self.db.set_setting("kh_voice_label", voice_label)
                default_voice = DEFAULT_VOICES.get(voice_label, "km-KH-SreymomNeural")
            else:
                default_voice = profile_key
        else:
            voice_label = self.db.get_setting("kh_voice_label", "Female (Sreymom)")
            default_voice = DEFAULT_VOICES.get(voice_label, "km-KH-SreymomNeural")

        bgm_vol = round(self.bgm_slider.value() / 100.0, 2)

        def task(emit):
            # ១. តម្រៀបម៉ោងគ្រប់ជួរឲ្យមិនជាន់គ្នាជាមុន (Strict Monotonic Slots)
            self.db.fix_all_overlaps(self.project_id)
            if force_all:
                with self.db.conn:
                    self.db.conn.execute("UPDATE segments SET tts_audio_path='', status='Ready' WHERE project_id=?", (self.project_id,))
            segments = self.db.get_segments(self.project_id)

            if target_segment_ids is not None:
                t_set = set(target_segment_ids)
                segs_to_process = [s for s in segments if s["id"] in t_set]
            else:
                segs_to_process = segments

            # ២. បកប្រែបន្ថែមដោយស្វ័យប្រវត្តិសម្រាប់ជួរណាដែលនៅខ្វះអត្ថបទខ្មែរ ដោយប្រើ Built-In Free AI ជានិច្ច
            missing_kh = [
                s for s in segs_to_process
                if (s.get("zh_text") or "").strip() and not re.search(r"[\u1780-\u17d3]", s.get("kh_text") or "")
            ]
            if missing_kh:
                emit(3, f"កំពុងបកប្រែបំពេញ {len(missing_kh)} ជួរដែលនៅខ្វះ (Built-In AI)...")
                from core.ai_relay_orchestrator import TranslationExpertsCouncil
                from core.translator import ZHtoKHTranslator, strip_chinese_from_khmer
                api_url, model = TranslationExpertsCouncil.sanitize_builtin_ai_route(
                    self.db.get_setting("api_url", "built-in-smart"),
                    self.db.get_setting("model", "built-in-smart"),
                )
                auto_tr = ZHtoKHTranslator(api_key="", base_url=api_url, model=model, glossary=self.db.get_glossary())
                filled_map = auto_tr.translate_segments(missing_kh, stop_event=self._cancel_event)
                for sid, kht in filled_map.items():
                    clean_kht = strip_chinese_from_khmer(kht) if kht else ""
                    if clean_kht and re.search(r"[\u1780-\u17d3]", clean_kht):
                        self.db.update_segment(sid, kh_text=clean_kht, status="Ready")
                segments = self.db.get_segments(self.project_id)
                if target_segment_ids is not None:
                    t_set = set(target_segment_ids)
                    segs_to_process = [s for s in segments if s["id"] in t_set]
                else:
                    segs_to_process = segments

            from core.tts_engine import KhmerTTSEngine
            from core.khmer_text_prep import KhmerTextPreparator
            from core.dubbing_fitter import DubbingFitter, STTVerifier
            from core.translators.multi_pass_translator import MultiPassKhmerTranslator
            from core.vad_timing import RealSpeechTimingAligner
            from core.dubbing_reports import DubbingReporter

            # Ensure real speech VAD slot & gap metadata exist before fitting
            has_gaps = any(int(s.get("target_end_ms") or 0) > 0 for s in segments)
            if not has_gaps and self.video_path and Path(self.video_path).exists():
                emit(6, "កំពុងវិភាគម៉ោងតួអង្គនិយាយពិត (VAD Real Speech Timing)...")
                try:
                    aligned = RealSpeechTimingAligner.align_segments_to_speech_timing(
                        self.video_path, segments, work_dir=f"data/workspace/proj_{self.project_id}"
                    )
                    for al in aligned:
                        self.db.update_segment(
                            int(al["id"]),
                            start_ms=int(al["start_ms"]),
                            end_ms=int(al["end_ms"]),
                            target_start_ms=int(al["target_start_ms"]),
                            target_end_ms=int(al["target_end_ms"]),
                            gap_before_ms=int(al["gap_before_ms"]),
                            gap_after_ms=int(al["gap_after_ms"]),
                        )
                    segments = self.db.get_segments(self.project_id)
                    if target_segment_ids is not None:
                        t_set = set(target_segment_ids)
                        segs_to_process = [s for s in segments if s["id"] in t_set]
                    else:
                        segs_to_process = segments
                except Exception:
                    pass

            from core.ai_relay_orchestrator import TranslationExpertsCouncil, UnifiedAIRelayHub
            vid_dur_s = (MediaEngine.get_duration_ms(self.video_path) / 1000.0) if (self.video_path and Path(self.video_path).exists()) else 0.0
            voice_hub = UnifiedAIRelayHub.for_project(
                f"data/workspace/proj_{self.project_id}",
                video_path=self.video_path,
                duration_sec=vid_dur_s,
                line_count=len(segs_to_process),
            )
            api_url_tr, model_tr = TranslationExpertsCouncil.sanitize_builtin_ai_route(
                self.db.get_setting("api_url", "built-in-smart"),
                self.db.get_setting("model", "built-in-smart"),
            )
            from core.translator import ZHtoKHTranslator
            helper_tr = MultiPassKhmerTranslator(
                legacy_translator=ZHtoKHTranslator(
                    api_key="",
                    base_url=api_url_tr,
                    model=model_tr,
                    glossary=self.db.get_glossary(),
                    story_analysis=voice_hub.ctx.story_analysis,
                ),
                glossary=self.db.get_glossary(),
            )
            tts = KhmerTTSEngine()
            fitter = DubbingFitter(
                tts_engine=tts,
                verifier=STTVerifier(backend="auto", api_key=""),
                translator_helper=helper_tr,
            )
            clip_dir = Path(f"data/workspace/proj_{self.project_id}/tts")
            clip_dir.mkdir(parents=True, exist_ok=True)

            total = len(segs_to_process)
            generated_count = [0]
            parallel_tasks = []

            for seg in segs_to_process:
                if self._cancel_event.is_set():
                    return "⏹ បានផ្អាកការបង្កើតសំឡេង! ជួរដែលធ្វើរួចត្រូវបានរក្សាទុក។"

                clip_path = str(clip_dir / f"seg_{seg['id']}.wav")
                raw_dur_ms = max(250, int(seg["end_ms"]) - int(seg["start_ms"]))
                raw_kh = (seg.get("kh_text") or "").strip()
                raw_zh = (seg.get("zh_text") or "").strip()
                kh_text = KhmerTextPreparator.clean_unicode(raw_kh)
                if kh_text and kh_text != raw_kh:
                    self.db.update_segment(seg["id"], kh_text=kh_text)
                spoken_text = kh_text or raw_kh or raw_zh

                if not spoken_text:
                    if not Path(clip_path).exists() or Path(clip_path).stat().st_size <= 512:
                        tts.generate_fallback_clip(raw_dur_ms, clip_path)
                    self.db.update_segment(seg["id"], tts_audio_path=clip_path, status="Voiced", review_status="OK")
                    generated_count[0] += 1
                    continue

                existing_wav = seg.get("tts_audio_path") or ""
                needs_synth = (
                    force_all
                    or target_segment_ids is not None
                    or seg.get("status") != "Voiced"
                    or not existing_wav
                    or not Path(existing_wav).exists()
                    or Path(existing_wav).stat().st_size <= 512
                    or not DubbingFitter.is_audible_wav(existing_wav)
                )
                if needs_synth:
                    chosen_voice = seg.get("voice_override") or ""
                    seg_for_tts = dict(seg)
                    if not (seg_for_tts.get("kh_text") or "").strip():
                        seg_for_tts["kh_text"] = spoken_text
                    parallel_tasks.append({
                        "seg": seg_for_tts,
                        "voice_key": chosen_voice,
                        "out_wav": clip_path,
                        "db": self.db,
                        "speed_mult": getattr(self, "tts_speed_mult", 1.0),
                        "raw_dur_ms": raw_dur_ms,
                    })
                else:
                    generated_count[0] += 1

            import threading as _th
            db_lock = _th.Lock()

            def _on_dub_item_done(task_info, fit_res, done_n, tot_n):
                seg = task_info["seg"]
                clip_path = str((fit_res or {}).get("out_wav") or task_info["out_wav"])
                raw_dur_ms = task_info["raw_dur_ms"]
                if not Path(clip_path).exists() or Path(clip_path).stat().st_size <= 512:
                    tts.generate_fallback_clip(raw_dur_ms, clip_path)
                rev_st = fit_res.get("status", "OK")
                upd_fields = dict(
                    tts_audio_path=clip_path,
                    status="Voiced",
                    review_status=rev_st,
                    stt_similarity=float(fit_res.get("stt_similarity", 1.0)),
                    fit_strategy=str(fit_res.get("strategy", "a_fit_as_is")),
                    stretch_ratio=float(fit_res.get("stretch_ratio", 1.0)),
                    final_start_ms=int(fit_res.get("final_start_ms", seg["start_ms"])),
                    final_end_ms=int(fit_res.get("final_end_ms", seg["end_ms"])),
                )
                if fit_res.get("rewritten_text"):
                    upd_fields["kh_text"] = fit_res["rewritten_text"]
                with db_lock:
                    self.db.update_segment(seg["id"], **upd_fields)
                    generated_count[0] += 1
                    cur_n = generated_count[0]
                emit(int((cur_n / max(1, total)) * 90), f"🎙️ [5 Voice AI • ប្រុស/ស្រី] អានគ្រប់ពាក្យ ({cur_n}/{total})...")

            self.db.recompute_segment_timing_gaps(self.project_id)
            voice_hub.run_voice_stage(
                parallel_tasks,
                fitter=fitter,
                tts_engine=tts,
                default_voice=default_voice,
                cancel_event=self._cancel_event,
                on_item_done=_on_dub_item_done,
                emit_cb=lambda m: emit(90, m),
            )

            # អ្នកត្រួតពិនិត្យ ៣-៥ / ៥៖ ផ្ទៀងផ្ទាត់សំឡេងគ្រប់ជួរ & តម្រូវម៉ោងសំឡេងដើមធៀបសំឡេងបកប្រែ
            if not self._cancel_event.is_set():
                voice_hub.run_qa_voice_sync_stage(
                    self.db.get_segments(self.project_id),
                    video_path=self.video_path or "",
                    clip_dir=clip_dir,
                    fitter=fitter,
                    tts_engine=tts,
                    default_voice=default_voice,
                    db=self.db,
                    speed_mult=getattr(self, "tts_speed_mult", 1.0),
                    on_row_updated=lambda sid, upd: self.db.update_segment(sid, **upd),
                    emit_cb=lambda m: emit(93, m),
                    cancel_event=self._cancel_event,
                )

            try:
                DubbingReporter.write_reports(
                    segments=self.db.get_segments(self.project_id),
                    out_dir=f"data/workspace/proj_{self.project_id}/reports",
                    original_video=self.video_path or "",
                )
            except Exception:
                pass

            preview_err_msg = [""]
            edits_now = self.db.get_project_edits(self.project_id)
            keep_bgm_only_flag = bool(edits_now.get("keep_bgm_only", 0))
            eff_prev_bgm = max(0.35, round(self.bgm_slider.value() / 100.0, 2)) if keep_bgm_only_flag else 0.0
            if not keep_bgm_only_flag:
                edits_now["mute_original_audio"] = 1
                edits_now["orig_volume"] = 0.0
                self.db.update_project_edits(self.project_id, mute_original_audio=1, orig_volume=0.0)
            if self.video_path and Path(self.video_path).exists():
                emit(94, "កំពុងអាប់ដេតសំឡេងខ្មែរក្នុង Video Preview (-c:v copy)...")
                try:
                    tmp_mp4 = str(Path(f"data/workspace/proj_{self.project_id}") / "_tmp_preview.mp4")
                    built_prev, _pv_ho = voice_hub.run_preview_stage(
                        video_path=self.video_path,
                        segments=self.db.get_segments(self.project_id),
                        out_preview_mp4=tmp_mp4,
                        bgm_volume=eff_prev_bgm,
                        voice_gain=2.2,
                        edits=edits_now,
                        sfx_events=self.db.get_sfx_events(self.project_id),
                        emit_cb=lambda m: emit(98, m),
                        cancel_event=self._cancel_event,
                    )
                    if not built_prev or not Path(built_prev).exists():
                        preview_err_msg[0] = "Preview mux returned empty file"
                except Exception as prev_err:
                    preview_err_msg[0] = str(prev_err)
                    print(f"[Preview Warning] Failed to update preview: {prev_err}")
            self._last_relay_handoffs = list(voice_hub.relay.handoffs)

            base_msg = tr(self.lang, "status_dub_done", count=generated_count[0])
            if preview_err_msg[0]:
                return f"{base_msg} (⚠️ Preview Audio Sync Notice: {preview_err_msg[0][:120]})"
            return base_msg

        def after_dub():
            edits_after = self.db.get_project_edits(self.project_id) if self.project_id else {}
            if not bool(edits_after.get("keep_bgm_only", 0)):
                # បិទសំឡេងដើម (0%) ស្វ័យប្រវត្តិ ធានាឮតែសំឡេងខ្មែរ 100% គ្មានសំឡេងចិនដើមលេចឮឡើយ
                self.bgm_slider.blockSignals(True)
                self.bgm_slider.setValue(0)
                self.bgm_slider.blockSignals(False)
                self.lbl_bgm_val.setText("0%")
                self.db.set_setting("bgm_volume_pct", "0")
                if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
                    self.video_editor.edits["orig_volume"] = 0.0
                    self.video_editor.edits["mute_original_audio"] = 1
                    self.video_editor.edits["dubbed_no_orig_audio"] = 1
                    self.video_editor.set_original_volume(0)
                if self.project_id:
                    self.db.update_project_edits(self.project_id, orig_volume=0.0, mute_original_audio=1)
            self._apply_tmp_preview_to_player()
            self.table.blockSignals(True)
            self.table.clearContents()
            self.table.setRowCount(0)
            self.table.blockSignals(False)
            self._refresh_table()
            fresh_segs = self.db.get_segments(self.project_id) if self.project_id else []
            dur_d = MediaEngine.get_duration_ms(self.video_path) if (self.video_path and Path(self.video_path).exists()) else 60000
            if fresh_segs:
                dur_d = max(dur_d, int(fresh_segs[-1].get("end_ms") or 0) + 1000)
            self.timeline_tracks.set_data(dur_d, fresh_segs, clip_markers=getattr(self, "_clip_markers", []))
            if hasattr(self, "video_editor"):
                self.video_editor.set_segments(fresh_segs)
            self._update_button_states()
            self._sync_workflow_snapshot()
            if self.video_path and Path(self.video_path).exists():
                self.btn_export.setEnabled(True)

        self._run_worker(task, after_dub, stage_key="dub")

    def _show_translate_context_menu(self, pos):
        if not self.project_id:
            return
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu { background: #181B21; color: #F1F5F9; border: 1px solid #2C323C; border-radius: 6px; padding: 4px; }
            QMenu::item { padding: 6px 14px; border-radius: 4px; font-size: 11px; }
            QMenu::item:selected { background: #20242C; color: #3B82F6; }
        """)
        kh = self.lang == "kh"
        act_missing = menu.addAction("🌐 បកប្រែតែជួរដែលខ្វះ (Translate Missing)" if kh else "🌐 Translate Missing Lines")
        act_missing.triggered.connect(lambda: self._run_translate(force_all=False))

        act_all = menu.addAction("🔄 បកប្រែឡើងវិញទាំងអស់ (Retranslate All)" if kh else "🔄 Retranslate All Lines")
        act_all.triggered.connect(lambda: self._run_translate(force_all=True))

        menu.addSeparator()
        act_gaps = menu.addAction("🔍 ស្កេន និងបំពេញចន្លោះ Timeline (Fill Gaps)" if kh else "🔍 Scan & Fill Timeline Gaps")
        act_gaps.triggered.connect(lambda: self._run_fill_timeline_gaps())

        menu.exec(self.btn_translate.mapToGlobal(pos))

    def _show_dub_context_menu(self, pos):
        if not self.project_id:
            return
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu { background: #181B21; color: #F1F5F9; border: 1px solid #2C323C; border-radius: 6px; padding: 4px; }
            QMenu::item { padding: 6px 14px; border-radius: 4px; font-size: 11px; }
            QMenu::item:selected { background: #20242C; color: #3B82F6; }
        """)
        kh = self.lang == "kh"
        act_missing = menu.addAction("🎙️ បង្កើតតែសំឡេងដែលខ្វះ (Dub Missing Audio)" if kh else "🎙️ Dub Missing Audio")
        act_missing.triggered.connect(lambda: self._run_dub_voice(force_all=False))

        act_all = menu.addAction("🔄 បង្កើតសំឡេងឡើងវិញទាំងអស់ (Redub All Lines)" if kh else "🔄 Redub All Lines")
        act_all.triggered.connect(lambda: self._run_dub_voice(force_all=True))

        menu.exec(self.btn_dub.mapToGlobal(pos))

    def _show_dub_missing_menu(self):
        """Called when clicking '🎙️ Dub Missing' on timeline toolbar"""
        if not self.project_id:
            return
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu { background: #181B21; color: #F1F5F9; border: 1px solid #2C323C; border-radius: 6px; padding: 4px; }
            QMenu::item { padding: 6px 14px; border-radius: 4px; font-size: 11px; }
            QMenu::item:selected { background: #20242C; color: #3B82F6; }
        """)
        kh = self.lang == "kh"
        act_missing = menu.addAction("🎙️ បង្កើតតែសំឡេងដែលខ្វះ (Dub Missing)" if kh else "🎙️ Dub Missing Audio")
        act_missing.triggered.connect(lambda: self._run_dub_voice(force_all=False))

        act_all = menu.addAction("🔄 បង្កើតសំឡេងឡើងវិញទាំងអស់ (Redub All)" if kh else "🔄 Redub All Audio")
        act_all.triggered.connect(lambda: self._run_dub_voice(force_all=True))

        menu.addSeparator()
        act_gaps = menu.addAction("🔍 ស្កេន និងបំពេញចន្លោះ Timeline (Fill Gaps)" if kh else "🔍 Scan & Fill Timeline Gaps")
        act_gaps.triggered.connect(lambda: self._run_fill_timeline_gaps())

        btn = getattr(self.timeline_tracks, "btn_dub_missing", None)
        if btn:
            menu.exec(btn.mapToGlobal(QPoint(0, btn.height())))
        else:
            menu.exec(QCursor.pos())

    def _detect_timeline_gaps(self, min_gap_ms: int = 1800) -> list:
        """រកមើលចន្លោះទំនេរលើ Timeline ដែលគ្មាន Subtitle / Dub Audio"""
        if not self.project_id:
            return []
        segs = self.db.get_segments(self.project_id)
        if not segs:
            return []
        segs = sorted(segs, key=lambda s: int(s.get("start_ms", 0)))
        total_dur_ms = 0
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            total_dur_ms = self.video_editor.player.duration()
        if not total_dur_ms and self.video_path and Path(self.video_path).exists():
            from core.media_engine import MediaEngine
            total_dur_ms = MediaEngine.get_duration_ms(self.video_path)
        if not total_dur_ms and segs:
            total_dur_ms = segs[-1]["end_ms"] + 5000

        gaps = []
        # 1. Lead gap (ពី 0ms ដល់ជួរទីមួយ)
        if segs[0]["start_ms"] >= min_gap_ms:
            gaps.append((0, segs[0]["start_ms"]))

        # 2. Inter-segment gaps (ចន្លោះរវាងជួរនីមួយៗ)
        for i in range(len(segs) - 1):
            cur_end = int(segs[i]["end_ms"])
            next_start = int(segs[i + 1]["start_ms"])
            if (next_start - cur_end) >= min_gap_ms:
                gaps.append((cur_end, next_start))

        # 3. Trailing gap (ពីជួរចុងក្រោយ ដល់ចប់វីដេអូ)
        if total_dur_ms - segs[-1]["end_ms"] >= min_gap_ms:
            gaps.append((segs[-1]["end_ms"], total_dur_ms))

        return gaps

    def _run_fill_timeline_gaps(self, target_gap: tuple = None):
        """
        ស្កេន និងបកប្រែចន្លោះទំនេរលើ Timeline (Fill Missing Gaps)
        target_gap=(start_ms, end_ms) បើចង់ស្កេនតែចន្លោះជាក់លាក់មួយ ឬ None បើស្កេនគ្រប់ចន្លោះ >= 1.8s
        """
        if not self.project_id or not self._ensure_source_video_available():
            QMessageBox.information(self, "Ai Summarai", "សូមបើកវីដេអូជាមុនសិន!")
            return

        existing_segs = self.db.get_segments(self.project_id)
        has_untranslated = any(
            (s.get("zh_text") or "").strip() and not re.search(r"[\u1780-\u17ff]", s.get("kh_text") or "")
            for s in existing_segs
        )
        has_unvoiced = any(
            s.get("status") != "Voiced" and (s.get("kh_text") or "").strip()
            for s in existing_segs
        )

        if target_gap is not None:
            gaps = [target_gap]
        else:
            gaps = self._detect_timeline_gaps(min_gap_ms=800)

        if not gaps and not has_untranslated and not has_unvoiced:
            QMessageBox.information(
                self,
                "Ai Summarai",
                "គ្មានចន្លោះទំនេរណាលើសពី 0.8 វិនាទីលើ Timeline ទេ!\n(គ្រប់វិនាទីទាំងអស់សុទ្ធតែមាន Subtitle/Dub រួចរាល់)",
            )
            return

        work_dir = Path(f"data/workspace/proj_{self.project_id}")
        work_dir.mkdir(parents=True, exist_ok=True)
        api_url = (self.db.get_setting("api_url", "built-in-smart") or "built-in-smart").strip()
        api_key = ""
        model = (self.db.get_setting("model", "built-in-smart") or "built-in-smart").strip()
        if any(ext in api_url.lower() for ext in ("googleapis.com", "openai.com", "groq.com", "openrouter.ai")):
            api_url = "built-in-smart"
            model = "built-in-smart"
        voice_label = self.db.get_setting("kh_voice_label", "Female (Sreymom)")
        default_voice = DEFAULT_VOICES.get(voice_label, "km-KH-SreymomNeural")

        def task(emit):
            try:
                import subprocess
                from core.transcriber import SpeechTranscriber
                from core.translator import ZHtoKHTranslator
                from core.tts_engine import KhmerTTSEngine
                from core.dubbing_fitter import DubbingFitter, STTVerifier
                from core.media_engine import MediaEngine
                from core.ai_relay_orchestrator import AudioScanListeningCouncil, UnifiedAIRelayHub

                gap_hub = UnifiedAIRelayHub.for_project(work_dir, video_path=self.video_path)
                asr = SpeechTranscriber()
                translator = ZHtoKHTranslator(
                    api_key=api_key,
                    base_url=api_url,
                    model=model,
                    glossary=self.db.get_glossary(),
                    story_analysis=gap_hub.ctx.story_analysis,
                )
                tts = KhmerTTSEngine()
                clip_dir = work_dir / "tts"
                clip_dir.mkdir(parents=True, exist_ok=True)

                total_gaps = len(gaps)
                total_added_segs = 0

                # ក. បកប្រែបំពេញជួរដែលមានស្រាប់តែមិនទាន់បកប្រែ (Fill Untranslated Existing Lines)
                untrans = [
                    s for s in self.db.get_segments(self.project_id)
                    if (s.get("zh_text") or "").strip() and not re.search(r"[\u1780-\u17ff]", s.get("kh_text") or "")
                ]
                if untrans:
                    emit(5, f"កំពុងបកប្រែបំពេញ {len(untrans)} ជួរដែលមិនទាន់បកប្រែ...")
                    from core.translator import strip_chinese_from_khmer
                    untrans_res = translator.translate_segments(untrans, stop_event=self._cancel_event)
                    for s in untrans:
                        sid = s.get("id")
                        if not sid:
                            continue
                        raw_k = untrans_res.get(sid, "") or untrans_res.get(s.get("start_ms"), "")
                        clean_k = strip_chinese_from_khmer(raw_k) if raw_k else ""
                        if clean_k and re.search(r"[\u1780-\u17ff]", clean_k):
                            self.db.update_segment(sid, kh_text=clean_k, status="Ready")
                            total_added_segs += 1

                # ខ. ស្កេន និងកាត់សំឡេងចន្លោះទំនេរលើ Timeline (Scan Audio Gaps)
                for g_idx, (g_start, g_end) in enumerate(gaps):
                    if self._cancel_event.is_set():
                        return "⏹ បានផ្អាកការបំពេញចន្លោះ!"

                    dur_ms = g_end - g_start
                    if dur_ms < 600:
                        continue

                    emit(int((g_idx / max(1, total_gaps)) * 75) + 10, f"កំពុងស្កេនចន្លោះ {g_idx+1}/{total_gaps} ({g_start//1000}s - {g_end//1000}s)...")

                    gap_wav = work_dir / f"_gap_{g_start}_{g_end}.wav"
                    cmd = [
                        "ffmpeg", "-y",
                        "-ss", f"{g_start / 1000.0:.3f}",
                        "-t", f"{dur_ms / 1000.0:.3f}",
                        "-i", str(self.video_path),
                        "-vn", "-acodec", "pcm_s16le",
                        "-ar", "16000", "-ac", "1",
                        str(gap_wav)
                    ]
                    try:
                        MediaEngine.run_ffmpeg_safe(cmd, fallback_cpu=False, cancel_event=self._cancel_event)
                    except Exception as ex:
                        print(f"[Gap Slice Error] {ex}")
                        continue

                    if not gap_wav.exists() or gap_wav.stat().st_size <= 1000:
                        continue

                    try:
                        raw_items = asr.transcribe_local(str(gap_wav), model_size="base")
                    except Exception as asr_err:
                        print(f"[Gap Transcribe Error] {asr_err}")
                        raw_items = []

                    try:
                        gap_wav.unlink(missing_ok=True)
                    except Exception:
                        pass

                    if not raw_items:
                        continue

                    adjusted_items = []
                    for it_idx, it in enumerate(raw_items):
                        abs_s = g_start + it.get("start_ms", 0)
                        abs_e = min(g_end, g_start + it.get("end_ms", 0))
                        if abs_e - abs_s >= 350:
                            seg_id = abs_s
                            adjusted_items.append({
                                "id": seg_id,
                                "start_ms": abs_s,
                                "end_ms": abs_e,
                                "zh_text": it.get("zh_text", ""),
                                "voice_override": it.get("voice_override", ""),
                                "status": "Ready",
                            })

                    if not adjusted_items:
                        continue

                    emit(int((g_idx / max(1, total_gaps)) * 75) + 15, f"កំពុងបកប្រែ {len(adjusted_items)} ជួរក្នុងចន្លោះនេះ...")
                    from core.translator import strip_chinese_from_khmer
                    translated_map = translator.translate_segments(adjusted_items, stop_event=self._cancel_event)
                    for it in adjusted_items:
                        sid = it.get("id") or it.get("start_ms")
                        raw_k = (
                            translated_map.get(sid, "")
                            or translated_map.get(it.get("start_ms"), "")
                            or it.get("kh_text", "")
                        )
                        it["kh_text"] = strip_chinese_from_khmer(raw_k)

                    self.db.append_segments(self.project_id, adjusted_items)
                    self.db.fix_all_overlaps(self.project_id)
                    total_added_segs += len(adjusted_items)

                # ដក Whisper ពី RAM & សម្រាក CPU មុនក្រុមបញ្ចូលសំឡេង ៥ រូប ដំណើរការ
                AudioScanListeningCouncil.unload_scan_models()

                # គ. ក្រុម AI សំឡេងខ្មែរ ៥ រូប (ប្រុស/ស្រី តែប៉ុណ្ណោះ) បង្កើតសំឡេងសម្រាប់គ្រប់ជួរដែលខ្វះ
                latest_segs = self.db.get_segments(self.project_id)
                unvoiced_segs = [
                    s for s in latest_segs
                    if s.get("status") != "Voiced" and (s.get("kh_text") or "").strip()
                ]
                if unvoiced_segs or total_added_segs > 0:
                    emit(85, f"🎙️ ក្រុមសំឡេងខ្មែរ ៥ រូប កំពុងបង្កើតសំឡេងសម្រាប់ {len(unvoiced_segs)} ជួរ...")
                    from core.translator import strip_chinese_from_khmer
                    from core.translators.multi_pass_translator import MultiPassKhmerTranslator
                    gap_fitter = DubbingFitter(
                        tts_engine=tts,
                        verifier=STTVerifier(backend="auto", api_key=""),
                        translator_helper=MultiPassKhmerTranslator(
                            legacy_translator=translator,
                            glossary=self.db.get_glossary(),
                        ),
                    )
                    gap_tasks = []
                    for s in unvoiced_segs:
                        sid = s.get("id") or s.get("start_ms")
                        if not sid:
                            continue
                        clean_kh = strip_chinese_from_khmer(s.get("kh_text") or "")
                        if clean_kh:
                            s_copy = dict(s, kh_text=clean_kh)
                            gap_tasks.append({
                                "seg": s_copy,
                                "voice_key": s.get("voice_override") or "",
                                "out_wav": str(clip_dir / f"seg_{sid}.wav"),
                                "db": self.db,
                                "speed_mult": getattr(self, "tts_speed_mult", 1.0),
                                "sid": sid,
                                "clean_kh": clean_kh,
                            })

                    if gap_tasks:
                        import threading as _gth
                        g_lock = _gth.Lock()

                        def _on_gap_voice_done(t_info, f_res, _d, _t):
                            cpath = t_info["out_wav"]
                            if Path(cpath).exists() and Path(cpath).stat().st_size > 256:
                                with g_lock:
                                    self.db.update_segment(
                                        t_info["sid"],
                                        kh_text=t_info["clean_kh"],
                                        tts_audio_path=cpath,
                                        status="Voiced",
                                    )

                        gap_hub.run_voice_stage(
                            gap_tasks,
                            fitter=gap_fitter,
                            tts_engine=tts,
                            default_voice=default_voice,
                            cancel_event=self._cancel_event,
                            on_item_done=_on_gap_voice_done,
                            emit_cb=lambda m: emit(90, m),
                        )
                        if not self._cancel_event.is_set():
                            gap_hub.run_qa_voice_sync_stage(
                                self.db.get_segments(self.project_id),
                                video_path=self.video_path or "",
                                clip_dir=clip_dir,
                                fitter=gap_fitter,
                                tts_engine=tts,
                                default_voice=default_voice,
                                db=self.db,
                                speed_mult=getattr(self, "tts_speed_mult", 1.0),
                                on_row_updated=lambda sid, upd: self.db.update_segment(sid, **upd),
                                emit_cb=lambda m: emit(93, m),
                                cancel_event=self._cancel_event,
                            )

                    emit(94, "កំពុងអាប់ដេតសំឡេងក្នុង Video Preview...")
                    try:
                        tmp_mp4 = str(Path(f"data/workspace/proj_{self.project_id}") / "_tmp_preview.mp4")
                        gap_ed = self.db.get_project_edits(self.project_id)
                        gap_keep_bgm = bool(gap_ed.get("keep_bgm_only", 0))
                        if not gap_keep_bgm:
                            gap_ed["mute_original_audio"] = 1
                            gap_ed["orig_volume"] = 0.0
                        gap_hub.run_preview_stage(
                            video_path=self.video_path,
                            segments=self.db.get_segments(self.project_id),
                            out_preview_mp4=tmp_mp4,
                            bgm_volume=0.35 if gap_keep_bgm else 0.0,
                            voice_gain=2.2,
                            edits=gap_ed,
                            sfx_events=self.db.get_sfx_events(self.project_id),
                            emit_cb=lambda m: emit(98, m),
                            cancel_event=self._cancel_event,
                        )
                    except Exception as pe:
                        print(f"[Preview Error] {pe}")

                    return f"ជោគជ័យ! បានស្កេន បកប្រែ និងបញ្ចូលសំឡេង {total_added_segs} ជួរក្នុងចន្លោះ Timeline!"
                else:
                    return "ពុំឃើញមានពាក្យនិយាយក្នុងចន្លោះដែលបានស្កេនទេ (អាចជាភ្លេង ឬសំឡេងស្ងាត់)។ អ្នកអាច Right-Click លើចន្លោះនោះដើម្បីបន្ថែមជួរនិយាយដោយដៃបាន!"
            except Exception as ex:
                import traceback
                traceback.print_exc()
                return f"⚠️ ដំណើរការបំពេញចន្លោះបានរក្សាទុកទិន្នន័យ (Notice): {ex}"

        def on_done():
            self._refresh_table()
            segs = self.db.get_segments(self.project_id)
            if hasattr(self, "video_editor"):
                self.video_editor.set_segments(segs)
            total_ms = self.video_editor.player.duration() or 60000
            if segs:
                total_ms = max(total_ms, segs[-1]["end_ms"] + 1000)
            self.timeline_tracks.set_data(total_ms, segs)
            self._apply_tmp_preview_to_player()
            self._update_button_states()

        self._run_worker(task, on_done)

    def _add_line_at_gap(self, start_ms: int, end_ms: int):
        """បន្ថែមជួរនិយាយថ្មីលើចន្លោះ Timeline ជាក់លាក់មួយ"""
        if not self.project_id:
            return
        dur_s = (end_ms - start_ms) / 1000.0
        text, ok = QInputDialog.getText(
            self,
            "បន្ថែមជួរនិយាយថ្មីលើ Timeline",
            f"ចន្លោះម៉ោង: {start_ms//1000}s ដល់ {end_ms//1000}s ({dur_s:.1f}s)\nសូមវាយអត្ថបទខ្មែរ (ឬចិន):",
            text="",
        )
        if ok and text.strip():
            clean_t = text.strip()
            is_khmer = bool(re.search(r"[\u1780-\u17ff]", clean_t))
            zh_text = "" if is_khmer else clean_t
            kh_text = clean_t if is_khmer else ""
            seg_id = self.db.add_single_segment(
                self.project_id,
                start_ms=start_ms,
                end_ms=end_ms,
                zh_text=zh_text,
                kh_text=kh_text,
                status="Ready" if kh_text else "Pending",
            )
            self.db.fix_all_overlaps(self.project_id)
            self._refresh_table()
            segs = self.db.get_segments(self.project_id)
            total_ms = self.video_editor.player.duration() or 60000
            if segs:
                total_ms = max(total_ms, segs[-1]["end_ms"] + 1000)
            self.timeline_tracks.set_data(total_ms, segs)
            if hasattr(self, "video_editor"):
                self.video_editor.set_segments(segs)

            if kh_text:
                self._run_dub_voice(force_all=False, target_segment_ids=[seg_id])
            elif zh_text:
                self._run_translate(force_all=False, target_segment_ids=[seg_id])

    def _on_timeline_gap_action(self, action: str, start_ms: int, end_ms: int):
        """ទទួល Action ពី Right-Click លើចន្លោះទំនេរនៃ Timeline"""
        if action == "scan":
            self._run_fill_timeline_gaps(target_gap=(start_ms, end_ms))
        elif action == "add":
            self._add_line_at_gap(start_ms, end_ms)

    def _on_timeline_segment_action(self, action: str, target_idx: int):
        """ទទួល Action ពី Right-Click លើ Segment Block នៃ Timeline"""
        segs = self.db.get_segments(self.project_id)
        if 0 <= target_idx < len(segs):
            seg = segs[target_idx]
            sid = seg["id"]
            if action == "redub":
                self._run_dub_voice(force_all=True, target_segment_ids=[sid])
            elif action == "retranslate":
                self._run_translate(force_all=True, target_segment_ids=[sid])
            elif action == "split":
                self._split_row_at_playhead(sid)
            elif action == "delete":
                self._delete_single_segment(sid)

    def _delete_single_segment(self, seg_id: int):
        """លុប Segment មួយជាក់លាក់ចេញពីគម្រោង"""
        self.db.delete_segments([seg_id])
        self._sync_all_views()
        self.status_lbl.setText(f"🗑️ បានលុបជួរ ID #{seg_id} និងធ្វើសមកាលកម្មគ្រប់ផ្ទាំងរួចរាល់!")

    def _on_bgm_changed(self, value: int):
        self.lbl_bgm_val.setText(f"{value}%")
        self.db.set_setting("bgm_volume_pct", str(value))
        # ប្តូរកម្រិតសំឡេងដើមលើ Video Preview ភ្លាមៗ (0% = ស្ងាត់សំឡេងចិនដើមទាំងស្រុង!)
        vol_f = round(max(0.0, min(1.0, value / 100.0)), 2)
        mute_flag = 1 if value <= 0 else 0
        if hasattr(self, "video_editor"):
            self.video_editor.set_original_volume(value)
            if hasattr(self.video_editor, "edits"):
                self.video_editor.edits["orig_volume"] = vol_f
                self.video_editor.edits["mute_original_audio"] = mute_flag
        if self.project_id:
            self.db.update_project_edits(self.project_id, orig_volume=vol_f, mute_original_audio=mute_flag)

    # =========================================================================
    # FEATURE 1: SERIES PROFILE & CHARACTER VOICE MEMORY
    # =========================================================================
    def _reload_series_profiles_combo(self):
        if not hasattr(self, "combo_series_profile"):
            return
        self.combo_series_profile.blockSignals(True)
        self.combo_series_profile.clear()
        self.combo_series_profile.addItem("📚 Series Profile (សំណុំរឿងភាគ)", 0)
        try:
            for p in self.db.list_series_profiles():
                self.combo_series_profile.addItem(f"📚 {p['series_name']}", int(p["id"]))
        except Exception:
            pass
        cur_id = int(getattr(self, "active_series_profile_id", 0) or 0)
        idx = self.combo_series_profile.findData(cur_id)
        self.combo_series_profile.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_series_profile.blockSignals(False)

    @staticmethod
    def _normalize_gender_voice(raw_voice: str) -> str:
        """Keep all voices strictly Female ('female') or Male ('male')."""
        v = str(raw_voice or "").strip().lower()
        if v == "male" or "piseth" in v or "ប្រុស" in v:
            return "male"
        return "female"

    def _apply_series_voice_memory_to_segments(self, project_id: int, voice_map: dict, overwrite: bool = False) -> int:
        """Applies remembered Series/Character voice overrides & speed settings to matching segments (Female/Male only)."""
        if not project_id or not isinstance(voice_map, dict):
            return 0
        def_label = voice_map.get("default_voice_label")
        if def_label:
            self.db.set_setting("kh_voice_label", str(def_label))
        if voice_map.get("tts_speed_mult"):
            try:
                spd = float(voice_map["tts_speed_mult"])
                self.tts_speed_mult = spd
                if hasattr(self, "combo_tts_speed"):
                    self.combo_tts_speed.blockSignals(True)
                    for i in range(self.combo_tts_speed.count()):
                        if abs(float(self.combo_tts_speed.itemData(i) or 1.0) - spd) < 0.02:
                            self.combo_tts_speed.setCurrentIndex(i)
                            break
                    self.combo_tts_speed.blockSignals(False)
            except Exception:
                pass

        speaker_voices = {
            str(k).strip(): self._normalize_gender_voice(v)
            for k, v in (voice_map.get("speaker_voices") or {}).items()
            if str(k).strip() and str(v).strip()
        }
        if not speaker_voices:
            return 0

        bible_line_speaker = {}
        try:
            from core.translators.story_bible import load_story_bible
            bible = load_story_bible(Path(f"data/workspace/proj_{project_id}/checkpoints/story_bible_v2.json"))
            if bible and bible.line_speakers:
                for row in bible.line_speakers:
                    if row.speaker:
                        bible_line_speaker[int(row.id)] = str(row.speaker).strip()
        except Exception:
            pass

        segs = self.db.get_segments(project_id)
        applied = 0
        # Sort longest character name/cue first to avoid partial match collisions
        sorted_cues = sorted(speaker_voices.items(), key=lambda kv: len(kv[0]), reverse=True)
        for seg in segs:
            if not overwrite and (seg.get("voice_override") or "").strip():
                continue
            sid = int(seg.get("id") or 0)
            b_sp = bible_line_speaker.get(sid, "")
            if b_sp and b_sp in speaker_voices:
                v_code = speaker_voices[b_sp]
                if (seg.get("voice_override") or "").strip() != v_code:
                    self.db.update_segment(sid, voice_override=v_code)
                    applied += 1
                continue
            hay = f"{seg.get('zh_text') or ''} {seg.get('kh_text') or ''}"
            for cue, v_code in sorted_cues:
                if cue in hay:
                    if (seg.get("voice_override") or "").strip() != v_code:
                        self.db.update_segment(sid, voice_override=v_code)
                        applied += 1
                    break
        return applied

    def _seed_project_bible_from_series(self, project_id: int, profile_id: int) -> None:
        """Seed or merge shared Series Story Bible + SQLite Glossary into the active episode checkpoints."""
        if not project_id or profile_id <= 0:
            return
        try:
            from core.translators.story_bible import load_story_bible, save_story_bible
            from core.translators.v2_schemas import GlossaryEntry

            series_bible_p = Path(f"data/series_bibles/series_{profile_id}_bible.json")
            proj_bible_p = Path(f"data/workspace/proj_{project_id}/checkpoints/story_bible_v2.json")
            series_bible = load_story_bible(series_bible_p)
            if not series_bible:
                return
            proj_bible = load_story_bible(proj_bible_p)
            if proj_bible is None:
                merged_g = series_bible.glossary_dict()
                for g in self.db.get_glossary():
                    s_t = (g.get("src_term") or "").strip()
                    k_t = (g.get("kh_term") or "").strip()
                    if s_t and k_t:
                        merged_g.setdefault(s_t, k_t)
                series_bible.glossary = [GlossaryEntry(source=k, target=v) for k, v in merged_g.items()]
                series_bible.line_speakers = []
                save_story_bible(series_bible, proj_bible_p)
            else:
                changed = False
                seen_chars = {c.name for c in proj_bible.characters}
                for ch in series_bible.characters:
                    if ch.name not in seen_chars:
                        proj_bible.characters.append(ch)
                        seen_chars.add(ch.name)
                        changed = True
                seen_rels = {(r.speaker_a, r.speaker_b) for r in proj_bible.relationships}
                for rel in series_bible.relationships:
                    if (rel.speaker_a, rel.speaker_b) not in seen_rels:
                        proj_bible.relationships.append(rel)
                        seen_rels.add((rel.speaker_a, rel.speaker_b))
                        changed = True
                seen_hon = {h.source_term for h in proj_bible.honorifics}
                for h in series_bible.honorifics:
                    if h.source_term not in seen_hon:
                        proj_bible.honorifics.append(h)
                        seen_hon.add(h.source_term)
                        changed = True
                mg = proj_bible.glossary_dict()
                for k, v in series_bible.glossary_dict().items():
                    if k not in mg:
                        mg[k] = v
                        changed = True
                if changed:
                    proj_bible.glossary = [GlossaryEntry(source=k, target=v) for k, v in mg.items()]
                    save_story_bible(proj_bible, proj_bible_p)
        except Exception:
            pass

    def _sync_glossary_everywhere(self) -> None:
        """Sync SQLite glossary -> active project Story Bible + active Series Profile + shared series bible."""
        try:
            from core.translators.story_bible import load_story_bible, save_story_bible
            from core.translators.v2_schemas import GlossaryEntry

            all_g = self.db.get_glossary()
            if self.project_id:
                bible_p = Path(f"data/workspace/proj_{self.project_id}/checkpoints/story_bible_v2.json")
                bible = load_story_bible(bible_p)
                if bible is not None:
                    merged = bible.glossary_dict()
                    for g in all_g:
                        s_t = (g.get("src_term") or "").strip()
                        k_t = (g.get("kh_term") or "").strip()
                        if s_t and k_t:
                            merged[s_t] = k_t
                    bible.glossary = [GlossaryEntry(source=k, target=v) for k, v in merged.items()]
                    save_story_bible(bible, bible_p)

            sp_id = int(getattr(self, "active_series_profile_id", 0) or 0)
            if sp_id > 0:
                prof = self.db.get_series_profile(sp_id)
                if prof:
                    segs = self.db.get_segments(self.project_id) if self.project_id else []
                    corpus = " ".join(f"{s.get('zh_text') or ''} {s.get('kh_text') or ''}" for s in segs)
                    series_glossary = []
                    for g in all_g:
                        src = (g.get("src_term") or "").strip()
                        kh = (g.get("kh_term") or "").strip()
                        cat = (g.get("category") or "general").strip()
                        if cat in ("series", "custom", "character", "names") or (src and (src in corpus or (kh and kh in corpus))):
                            series_glossary.append({"src_term": src, "kh_term": kh, "category": cat})
                    self.db.save_series_profile(
                        series_name=prof["series_name"],
                        default_voice_map=prof.get("default_voice_map") or {},
                        glossary=series_glossary[:300],
                        edits_preset=prof.get("edits_preset") or {},
                        intro_path=prof.get("intro_path") or "",
                        outro_path=prof.get("outro_path") or "",
                    )
        except Exception:
            pass
        self._sync_workflow_snapshot()

    def _sync_story_bible_to_project_and_speakers(self, project_id: int, overwrite_segments: bool = False) -> None:
        """Propagate Stage 1 Story Bible glossary, characters & gender voices into DB, Speaker Map, Segments & Series Profile."""
        if not project_id:
            return
        try:
            from config.settings import SubtitleSettings
            from core.translators.story_bible import load_story_bible

            bible_p = Path(f"data/workspace/proj_{project_id}/checkpoints/story_bible_v2.json")
            bible = load_story_bible(bible_p)
            if not bible:
                return

            # 1. Upsert Bible glossary -> SQLite Glossary
            tuples = [
                (g.source.strip(), g.target.strip(), "series")
                for g in (bible.glossary or [])
                if g.source.strip() and g.target.strip()
            ]
            if tuples:
                self.db.bulk_upsert_glossary(tuples)

            # 2. Seed character gender voices -> SubtitleSettings["speaker_map"] + Segments (Female / Male only)
            cfg = SubtitleSettings.load()
            sp_map = {k: dict(v) for k, v in (cfg.get("speaker_map") or {}).items() if isinstance(v, dict)}
            char_voices = {}
            for ch in (bible.characters or []):
                cname = (ch.name or "").strip()
                if not cname or ch.gender not in ("female", "male"):
                    continue
                char_voices[cname] = ch.gender
                edge_id = "km-KH-PisethNeural" if ch.gender == "male" else "km-KH-SreymomNeural"
                if cname not in sp_map or overwrite_segments:
                    prev_entry = sp_map.get(cname, {})
                    sp_map[cname] = {
                        "voice": edge_id,
                        "rate": str(prev_entry.get("rate") or "+0%"),
                        "pitch": str(prev_entry.get("pitch") or "+0Hz"),
                    }
            if sp_map:
                SubtitleSettings.set("speaker_map", sp_map)
            if char_voices:
                self._apply_series_voice_memory_to_segments(
                    project_id, {"speaker_voices": char_voices}, overwrite=overwrite_segments
                )

            # 3. Propagate into active Series Profile + shared series bible file
            sp_id = int(getattr(self, "active_series_profile_id", 0) or 0)
            if sp_id > 0:
                series_b_p = Path(f"data/series_bibles/series_{sp_id}_bible.json")
                series_b_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bible_p, series_b_p)
                prof = self.db.get_series_profile(sp_id)
                if prof:
                    vmap = dict(prof.get("default_voice_map") or {})
                    sp_v = dict(vmap.get("speaker_voices") or {})
                    sp_v.update(char_voices)
                    vmap["speaker_voices"] = sp_v
                    self.db.save_series_profile(
                        series_name=prof["series_name"],
                        default_voice_map=vmap,
                        glossary=prof.get("glossary") or [],
                        edits_preset=prof.get("edits_preset") or {},
                        intro_path=prof.get("intro_path") or "",
                        outro_path=prof.get("outro_path") or "",
                    )
        except Exception:
            pass

    def _apply_series_profile_to_current_project(self, profile_id: int, quiet: bool = False):
        prof = self.db.get_series_profile(profile_id)
        if not prof:
            return

        # 1. Merge series glossary terms into DB
        g_list = prof.get("glossary") or []
        if g_list:
            tuples = [
                (
                    str(g.get("src_term") or g.get("zh_term") or "").strip(),
                    str(g.get("kh_term") or "").strip(),
                    str(g.get("category") or "series").strip(),
                )
                for g in g_list
                if (g.get("src_term") or g.get("zh_term")) and g.get("kh_term")
            ]
            if tuples:
                self.db.bulk_upsert_glossary(tuples)

        # 2. Apply default voice map & character voice memory + seed shared Story Bible
        v_map = prof.get("default_voice_map") or {}
        voiced_applied = 0
        if self.project_id:
            self._seed_project_bible_from_series(self.project_id, profile_id)
            voiced_applied = self._apply_series_voice_memory_to_segments(self.project_id, v_map)

        try:
            from config.settings import SubtitleSettings
            cfg_sp = SubtitleSettings.load()
            sp_map = {k: dict(v) for k, v in (cfg_sp.get("speaker_map") or {}).items() if isinstance(v, dict)}
            for ch_name, v_code in (v_map.get("speaker_voices") or {}).items():
                nm = str(ch_name or "").strip()
                if nm:
                    g = self._normalize_gender_voice(v_code)
                    edge_id = "km-KH-PisethNeural" if g == "male" else "km-KH-SreymomNeural"
                    prev_e = sp_map.get(nm, {})
                    sp_map[nm] = {"voice": edge_id, "rate": str(prev_e.get("rate") or "+0%"), "pitch": str(prev_e.get("pitch") or "+0Hz")}
            SubtitleSettings.set("speaker_map", sp_map)
        except Exception:
            pass

        # 3. Apply edits layout + Intro/Outro clips
        edits_preset = dict(prof.get("edits_preset") or {})
        edits_preset["series_profile_id"] = int(profile_id)
        intro_p = str(prof.get("intro_path") or "").strip()
        outro_p = str(prof.get("outro_path") or "").strip()
        if intro_p:
            edits_preset["intro_path"] = intro_p
            edits_preset.setdefault("intro_enabled", 1 if Path(intro_p).exists() else 0)
        if outro_p:
            edits_preset["outro_path"] = outro_p
            edits_preset.setdefault("outro_enabled", 1 if Path(outro_p).exists() else 0)

        if self.project_id:
            self.db.update_project_edits(self.project_id, edits_dict=edits_preset)
            merged_edits = self.db.get_project_edits(self.project_id)
            if hasattr(self, "video_editor"):
                self.video_editor.edits = dict(merged_edits)
                self.video_editor._load_edits_into_controls()
            if hasattr(self, "btn_keep_bgm_only"):
                self.btn_keep_bgm_only.blockSignals(True)
                self.btn_keep_bgm_only.setChecked(bool(merged_edits.get("keep_bgm_only", 0)))
                self.btn_keep_bgm_only.blockSignals(False)
            if hasattr(self, "btn_bottom_blur"):
                self.btn_bottom_blur.setChecked(bool(merged_edits.get("mask_enabled", 0) or merged_edits.get("auto_blur_chinese", 0)))
            if not quiet:
                self._sync_all_views(rebuild_subs=False)
        self._sync_db_to_inspector_and_controls()

        if not quiet and hasattr(self, "status_lbl"):
            self.status_lbl.setText(
                f"📚 បានផ្ទុកសំណុំរឿងភាគ '{prof['series_name']}' (Glossary {len(g_list)} ពាក្យ, Voice Memory {voiced_applied} ជួរ)!"
            )

    def _on_series_profile_selected(self, idx: int):
        if idx < 0 or not hasattr(self, "combo_series_profile"):
            return
        pid = int(self.combo_series_profile.currentData() or 0)
        self.active_series_profile_id = pid
        self.db.set_setting("active_series_profile_id", str(pid))
        if pid > 0:
            self._apply_series_profile_to_current_project(pid, quiet=False)
        elif self.project_id:
            self.db.update_project_edits(self.project_id, series_profile_id=0)
            self.status_lbl.setText("📚 បានបិទការប្រើសំណុំរឿងភាគ (Series Profile: None)")

    def _on_save_series_profile(self):
        cur_name = ""
        if getattr(self, "active_series_profile_id", 0) > 0:
            cur_p = self.db.get_series_profile(self.active_series_profile_id)
            if cur_p:
                cur_name = cur_p["series_name"]
        elif self.video_path:
            cur_name = re.sub(r"[\s_\-]*(ep|episode|part|ភាគ|第)[\s_\-]*\d+.*$", "", Path(self.video_path).stem, flags=re.IGNORECASE).strip()

        name, ok = QInputDialog.getText(
            self,
            "📚 Save Series Profile (រក្សាទុកសំណុំរឿងភាគ)",
            "បញ្ចូលឈ្មោះរឿងភាគ (សម្រាប់ផ្ទុកសំឡេងតួអង្គ, Glossary, Style & Intro/Outro គ្រប់ភាគ ១-៥០):",
            text=cur_name,
        )
        if not ok or not name.strip():
            return
        series_name = name.strip()

        # Sync live UI edits first
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor._sync_ui_to_edits()
            if self.project_id:
                self._on_edits_changed(dict(self.video_editor.edits))

        edits = self.db.get_project_edits(self.project_id) if self.project_id else dict(getattr(self.video_editor, "edits", {}) or {})
        segs = self.db.get_segments(self.project_id) if self.project_id else []

        # Build character voice memory from glossary names + explicit voice overrides
        all_glossary = self.db.get_glossary()
        project_corpus = " ".join(f"{s.get('zh_text') or ''} {s.get('kh_text') or ''}" for s in segs)
        series_glossary = []
        speaker_voices = {}
        for g in all_glossary:
            src = (g.get("src_term") or "").strip()
            kh = (g.get("kh_term") or "").strip()
            cat = (g.get("category") or "general").strip()
            in_proj = bool(src and (src in project_corpus or (kh and kh in project_corpus)))
            if cat in ("series", "custom", "character", "names") or in_proj:
                series_glossary.append({"src_term": src, "kh_term": kh, "category": cat})
                if in_proj and segs:
                    for s in segs:
                        v_ov = (s.get("voice_override") or "").strip()
                        if v_ov and (src in (s.get("zh_text") or "") or (kh and kh in (s.get("kh_text") or ""))):
                            speaker_voices[src] = v_ov
                            if kh:
                                speaker_voices[kh] = v_ov
                            break

        # Also capture explicit speaker prefix patterns like "王总：" or "ឈ្មោះ：" and SpeakerMapper entries
        for s in segs:
            v_ov = (s.get("voice_override") or "").strip()
            if not v_ov:
                continue
            zh = (s.get("zh_text") or "").strip()
            m_sp = re.match(r"^([\u4e00-\u9fff]{2,5})\s*[:：]", zh)
            if m_sp:
                speaker_voices[m_sp.group(1)] = self._normalize_gender_voice(v_ov)
        try:
            from config.settings import SubtitleSettings
            for sp_name, sp_cfg in (SubtitleSettings.load().get("speaker_map") or {}).items():
                if sp_name and isinstance(sp_cfg, dict) and sp_name not in ("NARRATOR", "SPEAKER_00", "SPEAKER_01", "SPEAKER_02"):
                    speaker_voices.setdefault(sp_name, self._normalize_gender_voice(sp_cfg.get("voice", "female")))
        except Exception:
            pass

        voice_map = {
            "default_voice_label": self.db.get_setting("kh_voice_label", "Female (Sreymom)"),
            "tts_speed_mult": float(getattr(self, "tts_speed_mult", 1.0)),
            "speaker_voices": speaker_voices,
        }

        preset_keys = [
            "logo_path", "logo_x", "logo_y", "logo_scale", "logo_opacity",
            "burn_subs", "sub_style", "sub_font_family", "sub_y", "sub_font_size", "sub_color", "sub_bg",
            "brightness", "contrast", "saturation", "lut_preset", "aspect_ratio",
            "mask_enabled", "mask_mode", "mask_x", "mask_y", "mask_w", "mask_h", "mask_strength", "mask_color",
            "masks_json", "auto_blur_chinese", "auto_timed_blur",
            "anti_copyright_enabled", "anti_copyright_level", "anti_copyright_flip", "anti_copyright_border",
            "custom_bgm_path", "custom_bgm_vol", "auto_ducking", "dub_volume", "keep_bgm_only",
            "hook_enabled", "hook_pos", "hook_bg_color", "hook_text_color", "hook_height_pct", "hook_font_size",
            "intro_enabled", "outro_enabled", "hd_upscale_enabled", "hd_upscale_1080p",
        ]
        edits_preset = {k: edits.get(k) for k in preset_keys if k in edits}
        intro_path = str(edits.get("intro_path") or "").strip()
        outro_path = str(edits.get("outro_path") or "").strip()

        try:
            pid = self.db.save_series_profile(
                series_name=series_name,
                default_voice_map=voice_map,
                glossary=series_glossary[:300],
                edits_preset=edits_preset,
                intro_path=intro_path,
                outro_path=outro_path,
            )
            self.active_series_profile_id = pid
            self.db.set_setting("active_series_profile_id", str(pid))
            if self.project_id:
                self.db.update_project_edits(self.project_id, series_profile_id=pid)
                src_bible = Path(f"data/workspace/proj_{self.project_id}/checkpoints/story_bible_v2.json")
                if src_bible.exists():
                    dest_bible = Path(f"data/series_bibles/series_{pid}_bible.json")
                    dest_bible.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_bible, dest_bible)
            self._reload_series_profiles_combo()
            self.status_lbl.setText(
                f"📚 បានរក្សាទុកសំណុំរឿងភាគ '{series_name}' រួចរាល់ (Voices: {len(speaker_voices)}, Glossary: {len(series_glossary)})!"
            )
        except Exception as e:
            QMessageBox.critical(self, "Series Profile Error", f"មិនអាចរក្សាទុកសំណុំរឿងភាគបានទេ:\n{e}")

    def _on_delete_series_profile(self):
        pid = int(self.combo_series_profile.currentData() or 0) if hasattr(self, "combo_series_profile") else 0
        if pid <= 0:
            QMessageBox.information(self, "Series Profile", "សូមជ្រើសរើសសំណុំរឿងភាគដែលចង់លុបជាមុនសិន!")
            return
        prof = self.db.get_series_profile(pid)
        pname = prof["series_name"] if prof else f"#{pid}"
        ret = QMessageBox.question(
            self,
            "Delete Series Profile",
            f"តើអ្នកពិតជាចង់លុបសំណុំរឿងភាគ '{pname}' មែនទេ?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ret == QMessageBox.Yes:
            self.db.delete_series_profile(pid)
            self.active_series_profile_id = 0
            self.db.set_setting("active_series_profile_id", "0")
            self._reload_series_profiles_combo()
            self.status_lbl.setText(f"🗑 បានលុបសំណុំរឿងភាគ '{pname}' រួចរាល់!")

    # =========================================================================
    # FEATURE 2: AI VOCAL REMOVER & KEEP BGM ONLY TOGGLE
    # =========================================================================
    def _on_toggle_keep_bgm_only(self, checked: bool):
        val = 1 if checked else 0
        if checked and self.bgm_slider.value() < 10:
            self.bgm_slider.blockSignals(True)
            self.bgm_slider.setValue(35)
            self.lbl_bgm_val.setText("35%")
            self.db.set_setting("bgm_volume_pct", "35")
            self.bgm_slider.blockSignals(False)
        elif not checked:
            # Turning OFF Keep BGM Only MUST return original audio to 0% (100% muted) so raw Chinese speech never leaks!
            self.bgm_slider.blockSignals(True)
            self.bgm_slider.setValue(0)
            self.lbl_bgm_val.setText("0%")
            self.db.set_setting("bgm_volume_pct", "0")
            self.bgm_slider.blockSignals(False)

        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor.edits["keep_bgm_only"] = val
            self.video_editor.edits["mute_original_audio"] = 0 if checked else 1
            if not checked:
                self.video_editor.edits["orig_volume"] = 0.0
        if self.project_id:
            self.db.update_project_edits(
                self.project_id,
                keep_bgm_only=val,
                mute_original_audio=0 if checked else 1,
                orig_volume=0.35 if checked else 0.0,
            )
            self._rebuild_smooth_preview()
        if hasattr(self, "integrated_inspector") and not getattr(self, "_syncing_settings", False):
            self._syncing_settings = True
            try:
                cur_voc = str(self.integrated_inspector.inspector_tabs.combo_vocal.currentText() or "")
                new_voc = (
                    (cur_voc if (cur_voc and "duck" not in cur_voc.lower()) else "Demucs (htdemucs - True Vocal & BGM/SFX Stem Separation)")
                    if checked else "Duck Original Audio -18dB"
                )
                self.integrated_inspector.sync_from_settings({"vocal_removal_engine": new_voc})
            finally:
                self._syncing_settings = False
        self.status_lbl.setText(
            "🎼 បើក AI Vocal Remover (Keep BGM Only) — បំបាត់សំឡេងនិយាយចិន រក្សាទុកតែភ្លេងដើម!"
            if checked else "🔇 បានបិទ Keep BGM Only!"
        )

    def _restore_main_controls_from_db(self) -> None:
        """Restore Step Bar controls cleanly from SQLite settings on startup."""
        self._syncing_settings = True
        try:
            saved_ext = self.db.get_setting("extract_mode_idx", "")
            if saved_ext.isdigit() and hasattr(self, "extract_mode"):
                idx = int(saved_ext)
                if 0 <= idx < self.extract_mode.count():
                    self.extract_mode.blockSignals(True)
                    self.extract_mode.setCurrentIndex(idx)
                    self.extract_mode.blockSignals(False)
            saved_style = self.db.get_setting("dub_style", "").strip()
            if saved_style and hasattr(self, "combo_trans_style"):
                sidx = self.combo_trans_style.findData(saved_style)
                if sidx >= 0:
                    self.combo_trans_style.blockSignals(True)
                    self.combo_trans_style.setCurrentIndex(sidx)
                    self.combo_trans_style.blockSignals(False)
        finally:
            self._syncing_settings = False

    def _sync_db_to_inspector_and_controls(self) -> None:
        """Push authoritative SQLite + MainWindow state into IntegratedInspectorContainer & SubtitleSettings."""
        if not hasattr(self, "integrated_inspector"):
            return
        self._syncing_settings = True
        try:
            from config.settings import SubtitleSettings
            from core.tts_engine import KhmerTTSEngine

            cur_cfg = SubtitleSettings.load()
            api_url = (self.db.get_setting("api_url", "built-in-smart") or "built-in-smart").strip()
            model = (self.db.get_setting("model", "built-in-smart") or "built-in-smart").strip()
            url_l = api_url.lower()
            mod_l = model.lower()
            if any(ext in url_l for ext in ("googleapis.com", "openai.com", "groq.com", "openrouter.ai")):
                api_url = "built-in-smart"
                model = "built-in-smart"
                url_l = "built-in-smart"
                mod_l = "built-in-smart"

            is_ollama = ("localhost" in url_l) or ("127.0.0.1" in url_l)
            is_mirrors = (url_l == "google-free") or (mod_l == "google-free")
            is_pollinations = ("pollinations" in url_l) or (url_l == "pollinations-free")
            if is_ollama:
                ai_provider = "100% Local Offline (Ollama)"
                default_mdl = "qwen2.5:7b"
            elif is_mirrors:
                ai_provider = "Built-In 7-Mirror Free Translator (0-Key)"
                default_mdl = "google-free"
            elif is_pollinations:
                ai_provider = "Built-In Pollinations Free LLM (0-Key)"
                default_mdl = "openai"
            else:
                ai_provider = "Built-In Free Smart AI (0-Key Auto)"
                default_mdl = "built-in-smart"

            patch: dict = {
                "ai_provider": ai_provider,
                "model_name": model or default_mdl,
            }
            if is_ollama:
                patch["ollama_url"] = re.sub(r"/v1/?$", "", api_url) or "http://localhost:11434"
            else:
                patch["cloud_api_url"] = api_url

            ext_idx = self.extract_mode.currentIndex() if hasattr(self, "extract_mode") else 0
            cur_ext = str(cur_cfg.get("extraction_engine") or "")
            if ext_idx == 1:
                patch["extraction_engine"] = "Hard-Subtitle OCR (PaddleOCR)"
            elif ext_idx == 2:
                patch["extraction_engine"] = "Hybrid (OCR Primary + ASR Check)"
            else:
                if "ocr" in cur_ext.lower() or "hybrid" in cur_ext.lower() or not cur_ext:
                    patch["extraction_engine"] = "Audio ASR (FunASR SenseVoice)"
                else:
                    patch["extraction_engine"] = cur_ext

            dub_style = str(self.combo_trans_style.currentData() or "multi_pass") if hasattr(self, "combo_trans_style") else "multi_pass"
            style_map = {
                "multi_pass": "Multi-Pass Spoken Khmer (Story Bible + Pass1 + Pass2 + Critic>=8)",
                "legacy_multi_pass": "Story Context Mode (Plot + Character Glossary)",
                "literal": "Fast Batch Mode (8 Lines/Batch)",
                "recap": "AI Story Recap (PySceneDetect + Narration)",
            }
            patch["translation_strategy"] = style_map.get(dub_style, style_map["multi_pass"])

            voice_lbl = self.db.get_setting("kh_voice_label", "Female (Sreymom)")
            prof_key = KhmerTTSEngine.normalize_profile_key(DEFAULT_VOICES.get(voice_lbl, voice_lbl))
            patch["default_voice"] = "km-KH-PisethNeural" if prof_key == "male" else "km-KH-SreymomNeural"

            hw_prof = self.db.get_setting("hardware_profile", "")
            if hw_prof in ("low", "high"):
                patch["hardware_profile"] = hw_prof

            if self.project_id:
                edits = self.db.get_project_edits(self.project_id)
                keep_bgm = bool(edits.get("keep_bgm_only", 0))
                cur_voc = str(cur_cfg.get("vocal_removal_engine") or "")
                patch["vocal_removal_engine"] = (
                    (cur_voc if (cur_voc and "duck" not in cur_voc.lower()) else "Demucs (htdemucs - True Vocal & BGM/SFX Stem Separation)")
                    if keep_bgm else "Duck Original Audio -18dB"
                )
                patch["mask_enabled"] = bool(edits.get("mask_enabled", 0))
                patch["bottom_cover_box"] = bool(edits.get("auto_blur_chinese", 0) or edits.get("mask_enabled", 0))
                lut_val = str(edits.get("lut_preset") or "none").strip()
                patch["lut_enabled"] = bool(lut_val and lut_val.lower() != "none")
                if edits.get("sub_font_size"):
                    patch["font_size"] = int(edits["sub_font_size"])
                if edits.get("sub_font_family"):
                    patch["font_family"] = str(edits["sub_font_family"])

            self.integrated_inspector.sync_from_settings(patch)
            self._last_synced_vocal_engine = str(
                patch.get("vocal_removal_engine") or cur_cfg.get("vocal_removal_engine") or ""
            ).strip()
            self._last_synced_ai_tuple = (
                patch["ai_provider"],
                patch["model_name"],
                patch.get("cloud_api_url", str(cur_cfg.get("cloud_api_url") or "")),
                patch.get("ollama_url", str(cur_cfg.get("ollama_url") or "")),
                patch.get("cloud_api_key", str(cur_cfg.get("cloud_api_key") or "")),
            )
        finally:
            self._syncing_settings = False

    def _on_main_controls_changed(self, *_args) -> None:
        """Persist Step Bar Extract Mode & Translation Style and mirror them into InspectorTabs."""
        if getattr(self, "_syncing_settings", False):
            return
        if hasattr(self, "extract_mode"):
            self.db.set_setting("extract_mode_idx", str(self.extract_mode.currentIndex()))
        if hasattr(self, "combo_trans_style"):
            self.db.set_setting("dub_style", str(self.combo_trans_style.currentData() or "multi_pass"))
        self._sync_db_to_inspector_and_controls()

    def _on_integrated_settings_changed(self, cfg: dict) -> None:
        """Mirror InspectorTabs / Performance Profile changes back into SQLite, Step Bar, and MainWindow."""
        if getattr(self, "_syncing_settings", False) or not isinstance(cfg, dict):
            return
        self._syncing_settings = True
        try:
            # 1. Extraction engine -> MainWindow.extract_mode
            if "extraction_engine" in cfg and hasattr(self, "extract_mode"):
                ext_s = str(cfg.get("extraction_engine") or "").lower()
                target_ext_idx = 2 if "hybrid" in ext_s else (1 if "ocr" in ext_s else 0)
                if self.extract_mode.currentIndex() != target_ext_idx:
                    self.extract_mode.blockSignals(True)
                    self.extract_mode.setCurrentIndex(target_ext_idx)
                    self.extract_mode.blockSignals(False)
                self.db.set_setting("extract_mode_idx", str(target_ext_idx))

            # 2. Translation strategy -> MainWindow.combo_trans_style
            if "translation_strategy" in cfg and hasattr(self, "combo_trans_style"):
                st_s = str(cfg.get("translation_strategy") or "").lower()
                if "recap" in st_s:
                    target_style = "recap"
                elif "fast batch" in st_s or "literal" in st_s:
                    target_style = "literal"
                elif "story context" in st_s:
                    target_style = "legacy_multi_pass"
                else:
                    target_style = "multi_pass"
                if self.combo_trans_style.currentData() != target_style:
                    sidx = self.combo_trans_style.findData(target_style)
                    if sidx >= 0:
                        self.combo_trans_style.blockSignals(True)
                        self.combo_trans_style.setCurrentIndex(sidx)
                        self.combo_trans_style.blockSignals(False)
                self.db.set_setting("dub_style", target_style)

            # 3. AI Provider / Model / URL / Key -> SQLite only when changed in Inspector
            ai_tuple = (
                str(cfg.get("ai_provider") or ""),
                str(cfg.get("model_name") or "").strip(),
                str(cfg.get("cloud_api_url") or "").strip(),
                str(cfg.get("ollama_url") or "").strip(),
                str(cfg.get("cloud_api_key") or "").strip(),
            )
            if ai_tuple != getattr(self, "_last_synced_ai_tuple", None):
                self._last_synced_ai_tuple = ai_tuple
                prov_l = ai_tuple[0].lower()
                mdl = ai_tuple[1]
                if "local" in prov_l or "ollama" in prov_l:
                    oll = (ai_tuple[3] or "http://localhost:11434").rstrip("/")
                    if not oll.endswith("/v1"):
                        oll = f"{oll}/v1"
                    self.db.set_setting("api_url", oll)
                    self.db.set_setting("model", mdl or "qwen2.5:7b")
                elif "7-mirror" in prov_l or "google-free" in prov_l or mdl.lower() == "google-free":
                    self.db.set_setting("api_url", "google-free")
                    self.db.set_setting("model", "google-free")
                elif "pollinations" in prov_l:
                    self.db.set_setting("api_url", "https://text.pollinations.ai/openai")
                    self.db.set_setting("model", mdl or "openai")
                else:
                    self.db.set_setting("api_url", "built-in-smart")
                    self.db.set_setting("model", mdl or "built-in-smart")

            # 4. Vocal removal engine -> Keep BGM Only button + project edits (only when vocal choice actually changed!)
            if "vocal_removal_engine" in cfg:
                cur_voc_str = str(cfg.get("vocal_removal_engine") or "").strip()
                prev_voc_str = getattr(self, "_last_synced_vocal_engine", None)
                if cur_voc_str != prev_voc_str:
                    self._last_synced_vocal_engine = cur_voc_str
                    voc_l = cur_voc_str.lower()
                    want_keep_bgm = ("duck" not in voc_l) and bool(voc_l)
                    if hasattr(self, "btn_keep_bgm_only"):
                        self.btn_keep_bgm_only.blockSignals(True)
                        self.btn_keep_bgm_only.setChecked(want_keep_bgm)
                        self.btn_keep_bgm_only.blockSignals(False)
                    if self.project_id:
                        val = 1 if want_keep_bgm else 0
                        self.db.update_project_edits(
                            self.project_id,
                            keep_bgm_only=val,
                            mute_original_audio=0 if want_keep_bgm else 1,
                            orig_volume=0.35 if want_keep_bgm else 0.0,
                        )
                        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
                            self.video_editor.edits["keep_bgm_only"] = val
                            self.video_editor.edits["mute_original_audio"] = 0 if want_keep_bgm else 1
                            if not want_keep_bgm:
                                self.video_editor.edits["orig_volume"] = 0.0

            # 5. Default voice strictly Male / Female -> DB kh_voice_label
            if cfg.get("default_voice"):
                dv = str(cfg["default_voice"]).lower()
                self.db.set_setting(
                    "kh_voice_label",
                    "Male (Piseth)" if ("piseth" in dv or dv == "male") else "Female (Sreymom)",
                )

            if cfg.get("hardware_profile") in ("low", "high"):
                self.db.set_setting("hardware_profile", str(cfg["hardware_profile"]))
        finally:
            self._syncing_settings = False

    def _on_integrated_perf_profile_changed(self, mode: str) -> None:
        self.db.set_setting("hardware_profile", mode)
        self.status_lbl.setText(
            "🟢 បានប្តូរទៅ Low-Spec Safe Profile (ការពារគាំងលើម៉ាស៊ីន RAM តិច)!"
            if mode == "low"
            else "⚡ បានប្តូរទៅ High-Spec PC Profile (ដំណើរការលឿនបំផុត)!"
        )

    # =========================================================================
    # FEATURE 3: ASYNC AI VIRAL HOOK BANNER TITLE GENERATOR
    # =========================================================================
    def _run_generate_viral_hook(self):
        if not self.project_id:
            QMessageBox.warning(self, "AI Hook Banner", "សូមបើកវីដេអូ និងស្កេន/បកប្រែអត្ថបទជាមុនសិន!")
            return
        segs = self.db.get_segments(self.project_id)
        if not segs:
            QMessageBox.warning(self, "AI Hook Banner", "មិនទាន់មានអត្ថបទក្នុងគម្រោងទេ! សូមចុច 'Scan ZH' និង 'Translate KH' ជាមុនសិន។")
            return
        if hasattr(self, "_hook_worker") and self._hook_worker and self._hook_worker.isRunning():
            return

        api_url = self.db.get_setting("api_url", "https://generativelanguage.googleapis.com/v1beta/openai/")
        api_key = self.db.get_setting("api_key", "")
        model = self.db.get_setting("model", "gemini-3.1-flash-lite")
        glossary = self.db.get_glossary()
        ep_title = Path(self.video_path).stem if self.video_path else ""

        self.video_editor.set_hook_generating(True)
        self.status_lbl.setText("✨ AI កំពុងសង្ខេបសាច់រឿងបង្កើត Viral Hook Banner Title...")

        def _task(_emit):
            from core.translator import ZHtoKHTranslator
            tr_engine = ZHtoKHTranslator(api_key=api_key, base_url=api_url, model=model, glossary=glossary)
            return tr_engine.generate_viral_hook(segs, episode_title=ep_title)

        def _on_ok(hook_str: str):
            self.video_editor.set_hook_generating(False)
            if hook_str:
                self.video_editor.set_generated_hook_text(hook_str)
                self.status_lbl.setText(f"✨ បានបង្កើត Viral Hook Title: {hook_str}")

        def _on_err(err_msg: str):
            self.video_editor.set_hook_generating(False)
            self.status_lbl.setText(f"⚠️ មិនអាចបង្កើត Hook Title: {err_msg}")

        self._hook_worker = PipelineWorker(_task)
        self._hook_worker.finished_ok.connect(_on_ok)
        self._hook_worker.failed.connect(_on_err)
        self._hook_worker.start()

    # =========================================================================
    # FEATURE 5: 1-CLICK UNIFIED "MAKE DUBBING" (SCAN -> CLEAN -> TRANSLATE -> VOICE -> PREVIEW)
    # =========================================================================
    def _show_make_dubbing_menu(self, pos):
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu { background: #181B21; color: #F1F5F9; border: 1px solid #2C323C; border-radius: 6px; padding: 4px; }
            QMenu::item { padding: 6px 14px; border-radius: 4px; font-size: 11px; }
            QMenu::item:selected { background: #20242C; color: #3B82F6; }
        """)
        kh = self.lang == "kh"
        act_run = menu.addAction(
            "🎬 Make Dubbing (ដំណើរការទាំងអស់ → ពិនិត្យមុន Export)" if kh
            else "🎬 Make Dubbing (Run All Steps → Review Before Export)"
        )
        act_run.triggered.connect(lambda: self._run_make_dubbing_pipeline(force_rescan=False))

        act_fresh = menu.addAction(
            "🔄 ស្កេន និងធ្វើថ្មីទាំងអស់ពីដើម (Fresh Re-Scan All)" if kh
            else "🔄 Fresh Re-Scan & Make Dubbing All Over"
        )
        act_fresh.triggered.connect(lambda: self._run_make_dubbing_pipeline(force_rescan=True))

        menu.addSeparator()
        act_s1 = menu.addAction("🔍 1. Scan ZH Only" if not kh else "🔍 ១. ស្កេនភាសាចិន (Scan ZH Only)")
        act_s1.triggered.connect(self._run_extract)
        act_s2 = menu.addAction("🧹 2. Clean Noise Only" if not kh else "🧹 ២. សម្អាតសំរាម (Clean Noise)")
        act_s2.triggered.connect(self._run_clean_noise)
        act_s3 = menu.addAction("🌐 3. Translate KH Only" if not kh else "🌐 ៣. បកប្រែជាខ្មែរ (Translate KH)")
        act_s3.triggered.connect(lambda: self._run_translate(force_all=False))
        act_s4 = menu.addAction("🎙️ 4. Generate Voice Only" if not kh else "🎙️ ៤. បង្កើតសំឡេងខ្មែរ (Generate Voice)")
        act_s4.triggered.connect(lambda: self._run_dub_voice(force_all=False))

        menu.addSeparator()
        act_auto_exp = menu.addAction(
            "🚀 1-Click Auto Dub + Export (.mp4)" if not kh
            else "🚀 ដំណើរការទាំងអស់ និង Export ស្វ័យប្រវត្តិ (.mp4)"
        )
        act_auto_exp.triggered.connect(self._run_one_click_auto_pipeline)
        menu.exec(self.btn_make_dubbing.mapToGlobal(pos))

    def _execute_full_pre_export_steps(
        self,
        emit,
        proj_id: int,
        vid_path: str,
        *,
        cfg: dict,
        force_rescan: bool = False,
        apply_series_edits: bool = False,
        ep_prefix: str = "",
        base_pct: int = 0,
        span_pct: int = 100,
    ) -> dict:
        """
        Shared sequential pipeline runner:
          [Step 1/5] Scan ZH (ASR / OCR / Hybrid)
          [Step 2/5] Clean Noise & Fix Overlaps + Apply Series Voice Memory
          [Step 3/5] Translate ZH -> Spoken Khmer + Cleanup residual Chinese
          [Step 4/5] Generate Khmer Voices & Fit Actor Timing + QA Reports
          [Step 5/5] Build Dubbed Preview Video (-c:v copy) ready for Review (stops before Export)
        """
        def _sub_emit(local_pct: int, text: str):
            g_pct = min(99, base_pct + int((max(0, min(100, local_pct)) / 100.0) * span_pct))
            emit(g_pct, f"{ep_prefix}{text}")

        extract_mode = cfg["extract_mode"]
        asr_mode = cfg["asr_mode"]
        api_url = cfg["api_url"]
        api_key = cfg["api_key"]
        model = cfg["model"]
        dub_style = cfg["dub_style"]
        crop_y = cfg["crop_y"]
        crop_h = cfg["crop_h"]
        default_voice = cfg["default_voice"]
        tts_speed_mult = cfg["tts_speed_mult"]
        bgm_slider_vol = cfg["bgm_slider_vol"]
        active_sp_id = cfg["active_sp_id"]

        work_dir = Path(f"data/workspace/proj_{proj_id}")
        work_dir.mkdir(parents=True, exist_ok=True)

        if force_rescan:
            with self.db.conn:
                self.db.conn.execute("DELETE FROM segments WHERE project_id=?", (proj_id,))
            clip_dir_old = work_dir / "tts"
            if clip_dir_old.exists():
                for wav_f in clip_dir_old.glob("*.wav"):
                    try:
                        wav_f.unlink(missing_ok=True)
                    except Exception:
                        pass
            for prev_f in work_dir.glob("preview_stream_*.mp4"):
                try:
                    prev_f.unlink(missing_ok=True)
                except Exception:
                    pass
            (work_dir / "_tmp_preview.mp4").unlink(missing_ok=True)
            (work_dir / "preview_muxed.mp4").unlink(missing_ok=True)

        edits = self.db.get_project_edits(proj_id)

        # Apply Series Profile glossary/edits/voice memory if active
        prof = self.db.get_series_profile(active_sp_id) if active_sp_id > 0 else None
        if prof:
            g_list = prof.get("glossary") or []
            if g_list:
                tuples = [
                    (str(g.get("src_term") or "").strip(), str(g.get("kh_term") or "").strip(), str(g.get("category") or "series"))
                    for g in g_list if g.get("src_term") and g.get("kh_term")
                ]
                if tuples:
                    self.db.bulk_upsert_glossary(tuples)
            ep_preset = dict(prof.get("edits_preset") or {})
            if prof.get("intro_path") and Path(prof["intro_path"]).exists():
                ep_preset["intro_path"] = prof["intro_path"]
                ep_preset.setdefault("intro_enabled", 1)
            if prof.get("outro_path") and Path(prof["outro_path"]).exists():
                ep_preset["outro_path"] = prof["outro_path"]
                ep_preset.setdefault("outro_enabled", 1)
            if ep_preset and apply_series_edits:
                self.db.update_project_edits(proj_id, edits_dict=ep_preset)
                edits = self.db.get_project_edits(proj_id)

        # --- [Step 1/5] UnifiedAIRelayHub Team 1: 5 Audio-Scan Listeners -> Unload + CPU Rest -> Blackboard ---
        from core.ai_relay_orchestrator import AudioScanListeningCouncil, UnifiedAIRelayHub
        auto_vid_dur_s = (MediaEngine.get_duration_ms(vid_path) / 1000.0) if (vid_path and Path(vid_path).exists()) else 0.0
        hub = UnifiedAIRelayHub.for_project(work_dir, video_path=vid_path, duration_sec=auto_vid_dur_s)
        relay = hub.relay
        if self._cancel_event.is_set():
            raise InterruptedError("⏹ បានបញ្ឈប់នៅ Step 1/5។")
        existing = self.db.get_segments(proj_id)
        if not existing:
            whisper_model = str(cfg.get("whisper_model") or ("small" if asr_mode == 1 else ("tiny" if asr_mode == 2 else "base")))
            items, _scan_handoff = hub.run_scan_stage(
                video_path=vid_path,
                extract_mode=extract_mode,
                whisper_model=whisper_model,
                api_url=api_url,
                crop_y=crop_y,
                crop_h=crop_h,
                progress_cb=lambda p, m: _sub_emit(5 + int(p * 0.22), f"[Step 1/5] {m}"),
                stop_event=self._cancel_event,
            )
            self.db.insert_segments(proj_id, items)
        else:
            ho_skip = relay.rest_and_handoff(
                "scan_team",
                to_stage="story_team",
                payload={"line_count": len(existing), "reused_existing": True},
                unload_callbacks=[AudioScanListeningCouncil.unload_scan_models],
                emit_cb=lambda m: _sub_emit(24, f"[Step 1/5] {m}"),
                cancel_event=self._cancel_event,
            )
            hub.ctx.record_handoff(ho_skip)
            hub.ctx.save()

        # --- [Step 2/5] Clean Noise + UnifiedAIRelayHub Team 2: 5 Movie Story Descriptors -> CPU Rest -> Blackboard ---
        if self._cancel_event.is_set():
            raise InterruptedError("⏹ បានបញ្ឈប់នៅ Step 2/5។")
        _sub_emit(27, "[Step 2/5] កំពុងសម្អាតជួរសំរាម & Watermark (Clean Noise)...")
        removed = self.db.clean_noise_segments(proj_id)
        self.db.fix_all_overlaps(proj_id)
        if prof and prof.get("default_voice_map"):
            self._apply_series_voice_memory_to_segments(proj_id, prof["default_voice_map"])

        story_analysis = {}
        try:
            if active_sp_id > 0:
                self._seed_project_bible_from_series(proj_id, active_sp_id)
            story_analysis, _story_handoff = hub.run_story_stage(
                self.db.get_segments(proj_id),
                db_glossary=self.db.get_glossary(),
                api_url=api_url,
                model=model,
                progress_cb=lambda p, m: _sub_emit(28 + int(p * 0.05), f"[Step 2/5] {m}"),
                stop_event=self._cancel_event,
            )
            self._sync_story_bible_to_project_and_speakers(proj_id, overwrite_segments=False)
        except Exception as _ana_err:
            print(f"[StoryDescriptor AutoPipeline Info] {_ana_err}")

        _sub_emit(33, f"[Step 2/5] ក្រុមពណ៌នាសាច់រឿង ៥ រូប ផ្គុំ {len(story_analysis.get('scene_arcs') or [])} ឈុតរួច (លុប {removed} សំរាម)!")

        # --- [Step 3/5] UnifiedAIRelayHub Team 3: 5 ZH->KH Translation Experts -> CPU Rest -> Blackboard ---
        if self._cancel_event.is_set():
            raise InterruptedError("⏹ បានបញ្ឈប់នៅ Step 3/5។")
        segs = self.db.get_segments(proj_id)
        pending_tr = [s for s in segs if (s.get("zh_text") or "").strip() and not re.search(r"[\u1780-\u17ff]", s.get("kh_text") or "")]
        from core.translator import ZHtoKHTranslator, strip_chinese_from_khmer
        is_mp_oneclick = dub_style in ("multi_pass", "legacy_multi_pass")
        if pending_tr:
            if active_sp_id > 0:
                self._seed_project_bible_from_series(proj_id, active_sp_id)

            def _save_chunk(chunk_map: dict):
                for sid, kht in chunk_map.items():
                    ck = strip_chinese_from_khmer(kht) if kht else ""
                    if ck and re.search(r"[\u1780-\u17ff]", ck):
                        self.db.update_segment(sid, kh_text=ck, status="Ready", tts_audio_path="")

            tr_res_data, tr_res_stats, _tr_ho = hub.run_translate_stage(
                pending_tr,
                db_glossary=self.db.get_glossary(),
                dub_style=dub_style,
                api_url=api_url,
                model=model,
                progress_cb=lambda p, m="": _sub_emit(34 + int(p * 0.27), f"[Step 3/5] {m or f'Translating... {p}%'}"),
                batch_done_cb=_save_chunk,
                stop_event=self._cancel_event,
            )
            if is_mp_oneclick:
                for row in (tr_res_data or []):
                    sid = int(row.get("id") or 0)
                    ck = strip_chinese_from_khmer(row.get("kh_text") or "")
                    if sid and ck and re.search(r"[\u1780-\u17ff]", ck):
                        rev_st = "NEEDS REVIEW" if row.get("needs_review") else str(row.get("review_status") or "OK")
                        notes = str(row.get("critic_notes") or "").strip()
                        if not notes and (row.get("intent_en") or row.get("qa_flags")):
                            parts = []
                            if row.get("intent_en"):
                                parts.append(f"Intent: {row['intent_en']}")
                            if row.get("qa_flags"):
                                parts.append(f"Flags: {', '.join(row['qa_flags'])}")
                            notes = " | ".join(parts)
                        self.db.update_segment(
                            sid,
                            kh_text=ck,
                            literal_kh_text=str(row.get("literal_kh_text") or row.get("intent_en") or ""),
                            critic_score=float(row.get("critic_score") or 8.0),
                            critic_notes=notes,
                            review_status=rev_st,
                            status="Ready",
                            tts_audio_path="",
                        )
            elif isinstance(tr_res_data, dict):
                _save_chunk(tr_res_data)
            if not self._cancel_event.is_set():
                segs_chk = self.db.get_segments(proj_id)
                if not any(bool((s.get("kh_text") or "").strip()) and re.search(r"[\u1780-\u17ff]", s.get("kh_text") or "") for s in segs_chk):
                    err_tr = str(tr_res_stats.get("last_error") or "Built-In AI ឬអ៊ីនធឺណិតមានបញ្ហា")
                    raise RuntimeError(f"ការបកប្រែនៅ Step 3/5 មិនមានអក្សរខ្មែរទេ ({err_tr})")
        else:
            ho_tr_skip = relay.rest_and_handoff(
                "translate_team",
                to_stage="voice_team",
                payload={"translated_count": 0, "reused_existing": True},
                emit_cb=lambda m: _sub_emit(61, f"[Step 3/5] {m}"),
                cancel_event=self._cancel_event,
            )
            hub.ctx.record_handoff(ho_tr_skip)
            hub.ctx.save()

        # អ្នកត្រួតពិនិត្យ ១ & ២ / ៥៖ ពិនិត្យគ្រប់ជួរ ០% រំលង + សម្អាតអក្សរចិន/ខ្មែរ មុនចូល Step 4 សំឡេង
        if not self._cancel_event.is_set():
            hub.run_qa_translation_stage(
                self.db.get_segments(proj_id),
                db_glossary=self.db.get_glossary(),
                api_url=api_url,
                model=model,
                on_row_fixed=lambda sid, ck: self.db.update_segment(sid, kh_text=ck, status="Ready", tts_audio_path=""),
                progress_cb=lambda p, m: _sub_emit(58 + int(p * 0.03), f"[Step 3/5] {m}"),
                stop_event=self._cancel_event,
            )

        self._sync_story_bible_to_project_and_speakers(proj_id, overwrite_segments=False)
        self.db.recompute_segment_timing_gaps(proj_id)

        # --- [Step 4/5] UnifiedAIRelayHub Team 4: 5 Khmer Voice AI (Male/Female Only + Story Emotion Pacing) ---
        if self._cancel_event.is_set():
            raise InterruptedError("⏹ បានបញ្ឈប់នៅ Step 4/5។")
        from core.tts_engine import KhmerTTSEngine
        from core.khmer_text_prep import KhmerTextPreparator
        from core.dubbing_fitter import DubbingFitter, STTVerifier
        from core.translators.multi_pass_translator import MultiPassKhmerTranslator
        from core.dubbing_reports import DubbingReporter
        tts = KhmerTTSEngine()
        fitter = DubbingFitter(
            tts_engine=tts,
            verifier=STTVerifier(backend="auto", api_key=""),
            translator_helper=MultiPassKhmerTranslator(
                legacy_translator=ZHtoKHTranslator(
                    api_key="",
                    base_url=api_url,
                    model=model,
                    glossary=self.db.get_glossary(),
                    story_analysis=hub.ctx.story_analysis,
                ),
                glossary=self.db.get_glossary(),
            ),
        )
        clip_dir = work_dir / "tts"
        clip_dir.mkdir(parents=True, exist_ok=True)
        segs = self.db.get_segments(proj_id)
        total_s = max(1, len(segs))
        done_cnt = [0]
        auto_tasks = []
        for seg in segs:
            if self._cancel_event.is_set():
                raise InterruptedError("⏹ បានបញ្ឈប់នៅ Step 4/5 — ទិន្នន័យត្រូវបានរក្សាទុក។")
            clip_path = str(clip_dir / f"seg_{seg['id']}.wav")
            dur_ms = max(250, int(seg["end_ms"]) - int(seg["start_ms"]))
            kh_text = KhmerTextPreparator.clean_unicode(seg.get("kh_text") or "")
            spoken_txt = kh_text or (seg.get("kh_text") or "").strip() or (seg.get("zh_text") or "").strip()
            existing_wav = seg.get("tts_audio_path") or ""
            needs_tts = (
                seg.get("status") != "Voiced"
                or not existing_wav
                or not Path(existing_wav).exists()
                or Path(existing_wav).stat().st_size <= 512
                or (bool(spoken_txt) and not DubbingFitter.is_audible_wav(existing_wav))
            )
            if needs_tts:
                if not spoken_txt:
                    tts.generate_fallback_clip(dur_ms, clip_path)
                    self.db.update_segment(seg["id"], tts_audio_path=clip_path, status="Voiced")
                    done_cnt[0] += 1
                else:
                    chosen_v = seg.get("voice_override") or ""
                    seg_auto = dict(seg)
                    if not (seg_auto.get("kh_text") or "").strip():
                        seg_auto["kh_text"] = spoken_txt
                    auto_tasks.append({
                        "seg": seg_auto,
                        "voice_key": chosen_v,
                        "out_wav": clip_path,
                        "db": self.db,
                        "speed_mult": tts_speed_mult,
                        "dur_ms": dur_ms,
                    })
            else:
                done_cnt[0] += 1

        import threading as _th
        auto_db_lock = _th.Lock()
        auto_vid_dur_s = (MediaEngine.get_duration_ms(vid_path) / 1000.0) if (vid_path and Path(vid_path).exists()) else 0.0

        def _on_auto_dub_done(task_info, fit_res, _d, _t):
            seg = task_info["seg"]
            clip_path = str((fit_res or {}).get("out_wav") or task_info["out_wav"])
            dur_ms = task_info["dur_ms"]
            if not Path(clip_path).exists() or Path(clip_path).stat().st_size <= 512:
                tts.generate_fallback_clip(dur_ms, clip_path)
            rev_st = fit_res.get("status", "OK")
            upd_kw = dict(
                tts_audio_path=clip_path,
                status="Voiced",
                review_status=rev_st,
                stt_similarity=float(fit_res.get("stt_similarity", 1.0)),
                fit_strategy=str(fit_res.get("strategy", "a_fit_as_is")),
                stretch_ratio=float(fit_res.get("stretch_ratio", 1.0)),
                final_start_ms=int(fit_res.get("final_start_ms", seg["start_ms"])),
                final_end_ms=int(fit_res.get("final_end_ms", seg["end_ms"])),
            )
            if fit_res.get("rewritten_text"):
                upd_kw["kh_text"] = fit_res["rewritten_text"]
            with auto_db_lock:
                self.db.update_segment(seg["id"], **upd_kw)
                done_cnt[0] += 1
                cur_s = done_cnt[0]
            _sub_emit(62 + int((cur_s / total_s) * 26), f"[Step 4/5] 🎙️ 5 Voice AI (ប្រុស/ស្រី) {cur_s}/{total_s}...")

        hub.run_voice_stage(
            auto_tasks,
            fitter=fitter,
            tts_engine=tts,
            default_voice=default_voice,
            cancel_event=self._cancel_event,
            on_item_done=_on_auto_dub_done,
            emit_cb=lambda m: _sub_emit(88, f"[Step 4/5] {m}"),
        )

        # អ្នកត្រួតពិនិត្យ ៣-៥ / ៥៖ ពិនិត្យសំឡេងគ្រប់ជួរ & ផ្ទៀងផ្ទាត់ម៉ោងសំឡេងដើមធៀបសំឡេងបកប្រែ មុន Preview!
        if not self._cancel_event.is_set():
            hub.run_qa_voice_sync_stage(
                self.db.get_segments(proj_id),
                video_path=vid_path,
                clip_dir=clip_dir,
                fitter=fitter,
                tts_engine=tts,
                default_voice=default_voice,
                db=self.db,
                speed_mult=tts_speed_mult,
                on_row_updated=lambda sid, upd: self.db.update_segment(sid, **upd),
                emit_cb=lambda m: _sub_emit(90, f"[Step 4/5] {m}"),
                cancel_event=self._cancel_event,
            )

        try:
            DubbingReporter.write_reports(
                segments=self.db.get_segments(proj_id),
                out_dir=str(work_dir / "reports"),
                original_video=vid_path,
            )
        except Exception:
            pass

        # --- [Preview] UnifiedAIRelayHub Team 5: Fast Preview Build -> Final CPU Rest (Stops Before Export) ---
        if self._cancel_event.is_set():
            raise InterruptedError("⏹ បានបញ្ឈប់នៅដំណាក់កាល Preview។")
        segs = self.db.get_segments(proj_id)
        sfx_list = self.db.get_sfx_events(proj_id)
        edits = self.db.get_project_edits(proj_id)
        keep_bgm_only = bool(edits.get("keep_bgm_only", 0))
        eff_bgm_vol = (max(0.20, bgm_slider_vol) if keep_bgm_only else 0.0)
        if not keep_bgm_only:
            edits["mute_original_audio"] = 1
            edits["orig_volume"] = 0.0
            self.db.update_project_edits(proj_id, orig_volume=0.0, mute_original_audio=1)

        try:
            _sub_emit(92, "[Preview] កំពុងរៀបចំសំឡេងខ្មែរចូល Preview ដើម្បីត្រៀមពិនិត្យ...")
            hub.run_preview_stage(
                video_path=vid_path,
                segments=segs,
                out_preview_mp4=str(work_dir / "_tmp_preview.mp4"),
                bgm_volume=eff_bgm_vol,
                voice_gain=2.2,
                edits=edits,
                sfx_events=sfx_list,
                emit_cb=lambda m: _sub_emit(98, f"[Preview] {m}"),
                cancel_event=self._cancel_event,
            )
        except Exception:
            pass
        self._last_relay_handoffs = list(hub.relay.handoffs)

        return {
            "segs": self.db.get_segments(proj_id),
            "edits": edits,
            "sfx_list": sfx_list,
            "eff_bgm_vol": eff_bgm_vol,
            "keep_bgm_only": keep_bgm_only,
            "relay_handoffs": list(relay.handoffs),
        }

    def _collect_auto_pipeline_cfg(self) -> dict:
        from config.settings import SubtitleSettings
        from core.tts_engine import KhmerTTSEngine
        ext_idx = self.extract_mode.currentIndex()
        extract_mode = "hybrid" if ext_idx == 2 else ("ocr" if ext_idx == 1 else "voice")
        asr_mode = int(self.db.get_setting("asr_mode", "0"))
        whisper_model = "small" if asr_mode == 1 else ("tiny" if asr_mode == 2 else "base")
        api_url = (self.db.get_setting("api_url", "built-in-smart") or "built-in-smart").strip()
        api_key = ""
        model = (self.db.get_setting("model", "built-in-smart") or "built-in-smart").strip()
        if any(ext in api_url.lower() for ext in ("googleapis.com", "openai.com", "groq.com", "openrouter.ai")):
            api_url = "built-in-smart"
            model = "built-in-smart"
        dub_style = self.combo_trans_style.currentData() if hasattr(self, "combo_trans_style") else "multi_pass"
        crop_y = int(self.db.get_setting("ocr_y_pct", "72")) / 100.0
        crop_h = int(self.db.get_setting("ocr_h_pct", "28")) / 100.0
        voice_label = self.db.get_setting("kh_voice_label", "Female (Sreymom)")
        default_voice = KhmerTTSEngine.normalize_profile_key(DEFAULT_VOICES.get(voice_label, voice_label))
        sub_cfg = SubtitleSettings.load()
        return {
            "extract_mode": extract_mode,
            "asr_mode": asr_mode,
            "whisper_model": whisper_model,
            "api_url": api_url,
            "api_key": api_key,
            "model": model,
            "dub_style": dub_style,
            "crop_y": crop_y,
            "crop_h": crop_h,
            "default_voice": default_voice,
            "tts_speed_mult": float(getattr(self, "tts_speed_mult", 1.0)),
            "bgm_slider_vol": round(self.bgm_slider.value() / 100.0, 2),
            "active_sp_id": int(getattr(self, "active_series_profile_id", 0) or 0),
            "vocal_removal_engine": str(sub_cfg.get("vocal_removal_engine") or "FFmpeg Vocal Suppression"),
            "auto_rate_sync": bool(sub_cfg.get("auto_rate_sync", True)),
            "speaker_map": dict(sub_cfg.get("speaker_map") or {}),
            "hardware_profile": str(sub_cfg.get("hardware_profile") or self.db.get_setting("hardware_profile", "high")),
            "tts_engine": str(sub_cfg.get("tts_engine") or "Edge-TTS (Fast Online/Fallback)"),
        }

    def _run_make_dubbing_pipeline(self, force_rescan: bool = False):
        """
        1-Click Unified Pipeline ("Make Dubbing"):
        Runs Scan ZH -> Clean Noise -> Translate KH -> Generate Voice & Fit -> Build Preview,
        then STOPS cleanly so the user can review/edit and click Export Video afterwards.
        """
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "Ai Summarai", "កំពុងដំណើរការកិច្ចការមួយផ្សេងទៀត! សូមរង់ចាំ ឬចុច 'Stop' ជាមុនសិន។")
            return

        if self.project_id and self.video_path and not Path(self.video_path).exists():
            if not self._ensure_source_video_available():
                return
        if not self.video_path or not Path(self.video_path).exists():
            self._browse_video()
            if not self.video_path or not Path(self.video_path).exists() or not self.project_id:
                return

        self._release_preview_audio_lock()
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor._sync_ui_to_edits()
            if self.project_id:
                self._on_edits_changed(dict(self.video_editor.edits))

        cfg = self._collect_auto_pipeline_cfg()
        clip_markers = list(getattr(self, "_clip_markers", []) or [])
        summary = {"count": 0, "keep_bgm_only": False}

        def task(emit):
            res = self._execute_full_pre_export_steps(
                emit,
                self.project_id,
                self.video_path,
                cfg=cfg,
                force_rescan=force_rescan,
                ep_prefix="",
                base_pct=0,
                span_pct=100,
            )
            summary["count"] = len(res["segs"])
            summary["keep_bgm_only"] = res["keep_bgm_only"]
            emit(100, f"✅ Make Dubbing រួចរាល់ ({summary['count']} ជួរ)! សូមពិនិត្យ រួចចុច Export។")
            return (
                f"✅ Make Dubbing បានបញ្ចប់គ្រប់ដំណាក់កាល ({summary['count']} ជួរ)! "
                "សូមពិនិត្យ និងចុច Export Video តាមក្រោយ។"
            )

        def on_make_dub_done():
            if not summary["keep_bgm_only"] and hasattr(self, "bgm_slider"):
                self.bgm_slider.blockSignals(True)
                self.bgm_slider.setValue(0)
                self.bgm_slider.blockSignals(False)
                self.lbl_bgm_val.setText("0%")
                self.db.set_setting("bgm_volume_pct", "0")
                if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
                    self.video_editor.edits["orig_volume"] = 0.0
                    self.video_editor.edits["mute_original_audio"] = 1
                    self.video_editor.edits["dubbed_no_orig_audio"] = 1
                    self.video_editor.set_original_volume(0)
            self._apply_tmp_preview_to_player()
            self._refresh_table()
            segs = self.db.get_segments(self.project_id) if self.project_id else []
            dur = MediaEngine.get_duration_ms(self.video_path) if (self.video_path and Path(self.video_path).exists()) else 60000
            if segs:
                dur = max(dur, int(segs[-1].get("end_ms") or 0) + 1000)
            self.timeline_tracks.set_data(dur, segs, clip_markers=clip_markers)
            if hasattr(self, "video_editor"):
                self.video_editor.set_segments(segs)
            self._update_button_states()
            self._sync_workflow_snapshot()

            kh = self.lang == "kh"
            msg_title = "🎬 Make Dubbing Complete — Ready for Review"
            msg_body = (
                f"🎉 ដំណើរការ Make Dubbing ចប់គ្រប់ជំហានដោយជោគជ័យ ({len(segs)} ជួរ)!\n"
                "ឥឡូវនេះអ្នកអាចពិនិត្យមើល និងស្តាប់ Preview កែពាក្យ/សំឡេង រួចចុច 'Export Video' ដើម្បីនាំចេញវីដេអូ។"
                if kh else
                f"🎉 Make Dubbing completed all steps ({len(segs)} lines)!\n"
                "You can now review the script & preview player, then click 'Export Video' when ready."
            )
            QMessageBox.information(self, msg_title, msg_body)

        self._run_worker(task, on_make_dub_done, stage_key="dub")

    def _run_one_click_auto_pipeline(self):
        """
        Hands-free chained 5-stage pipeline + auto Export:
        [Step 1/5 -> 4/5] Make Dubbing pre-export steps -> [Step 5/5] Render & Export final .mp4 automatically.
        """
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "Ai Summarai", "កំពុងដំណើរការកិច្ចការមួយផ្សេងទៀត! សូមរង់ចាំ ឬចុច 'Stop' ជាមុនសិន។")
            return

        batch_files = []
        if not self.video_path or not Path(self.video_path).exists():
            picked, _ = QFileDialog.getOpenFileNames(
                self,
                "🚀 ជ្រើសរើសវីដេអូ ១ ឬច្រើនភាគសម្រាប់ 1-Click Auto Dub & Export",
                "",
                "Videos (*.mp4 *.mkv *.mov *.avi *.flv)",
            )
            if not picked:
                return
            if len(picked) == 1:
                self._load_video(picked[0])
            else:
                batch_files = list(picked[:50])

        is_split_mode = bool(len(getattr(self, "_clip_markers", []) or []) > 1)
        out_target_file = ""
        out_target_dir = ""

        if batch_files or is_split_mode:
            out_target_dir = QFileDialog.getExistingDirectory(
                self,
                "📁 ជ្រើសរើសថតរក្សាទុកវីដេអូ Export ស្វ័យប្រវត្តិ (Output Folder)",
                str(Path.home() / "Videos"),
            )
            if not out_target_dir:
                return
        else:
            default_dir = Path.home() / "Videos"
            if not default_dir.exists():
                default_dir = Path(self.video_path).parent
            stem = "".join(c for c in Path(self.video_path).stem if c.isalnum() or c in ("-", "_", " ")).strip() or "video"
            out_target_file, _ = QFileDialog.getSaveFileName(
                self,
                "📁 ជ្រើសរើសទីតាំងរក្សាទុកវីដេអូ Export (.mp4)",
                str(default_dir / f"{stem}_KhmerDub_Auto.mp4"),
                "MP4 Video (*.mp4)",
            )
            if not out_target_file:
                return
            if not out_target_file.lower().endswith(".mp4"):
                out_target_file += ".mp4"

        self._release_preview_audio_lock()
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor._sync_ui_to_edits()
            if self.project_id:
                self._on_edits_changed(dict(self.video_editor.edits))

        cfg = self._collect_auto_pipeline_cfg()
        extract_mode = cfg["extract_mode"]
        clip_markers = list(getattr(self, "_clip_markers", []) or [])
        result_holder = {"outputs": [], "last_proj_id": self.project_id, "last_video": self.video_path}

        def _process_single_project(emit, proj_id: int, vid_path: str, dest_mp4: str, ep_prefix: str = "", base_pct: int = 0, span_pct: int = 100):
            pre_res = self._execute_full_pre_export_steps(
                emit,
                proj_id,
                vid_path,
                cfg=cfg,
                force_rescan=False,
                apply_series_edits=bool(batch_files),
                ep_prefix=ep_prefix,
                base_pct=base_pct,
                span_pct=int(span_pct * 0.80),
            )
            if self._cancel_event.is_set():
                raise InterruptedError("⏹ បានបញ្ឈប់នៅ Step 5/5។")

            def _sub_emit(local_pct: int, text: str):
                g_pct = min(99, base_pct + int((max(0, min(100, local_pct)) / 100.0) * span_pct))
                emit(g_pct, f"{ep_prefix}{text}")

            segs = pre_res["segs"]
            sfx_list = pre_res["sfx_list"]
            edits = pre_res["edits"]
            eff_bgm_vol = pre_res["eff_bgm_vol"]

            _sub_emit(80, "[Step 5/5] កំពុង Render និង Export វីដេអូសម្រេច (.mp4)...")
            if is_split_mode and not batch_files and out_target_dir:
                exported = MediaEngine.export_split_episodes(
                    video_path=vid_path,
                    segments=segs,
                    clip_markers=clip_markers,
                    output_dir=out_target_dir,
                    edits=edits,
                    bgm_volume=eff_bgm_vol,
                    sfx_events=sfx_list,
                    cancel_event=self._cancel_event,
                    progress_cb=lambda p, m: _sub_emit(80 + int(p * 0.19), f"[Step 5/5] {m}"),
                )
                result_holder["outputs"].extend(exported)
            else:
                MediaEngine.render_final_video(
                    video_path=vid_path,
                    segments=segs,
                    output_mp4=dest_mp4,
                    bgm_volume=eff_bgm_vol,
                    edits=edits,
                    sfx_events=sfx_list,
                    cancel_event=self._cancel_event,
                    progress_cb=lambda p, m: _sub_emit(80 + int(p * 0.19), f"[Step 5/5] {m}"),
                )
                result_holder["outputs"].append(dest_mp4)

        def task(emit):
            if batch_files:
                n_files = len(batch_files)
                span = max(1, int(100 / n_files))
                for idx_f, vf in enumerate(batch_files, start=1):
                    if self._cancel_event.is_set():
                        raise InterruptedError("⏹ បានបញ្ឈប់ដំណើរការ 1-Click Batch!")
                    pid = self.db.create_project(Path(vf).stem, vf, extract_mode)
                    result_holder["last_proj_id"] = pid
                    result_holder["last_video"] = vf
                    safe_stem = "".join(c for c in Path(vf).stem if c.isalnum() or c in ("-", "_", " ")).strip()
                    safe_stem = " ".join(safe_stem.split())[:80].strip() or f"ep_{idx_f:02d}"
                    dest = str(Path(out_target_dir) / f"{idx_f:02d}_{safe_stem}_KhmerDub.mp4")
                    _process_single_project(
                        emit, pid, vf, dest,
                        ep_prefix=f"[EP {idx_f}/{n_files}] ",
                        base_pct=(idx_f - 1) * span,
                        span_pct=span,
                    )
            else:
                _process_single_project(emit, self.project_id, self.video_path, out_target_file, ep_prefix="", base_pct=0, span_pct=100)

            emit(100, "🎉 1-Click Auto Dub & Export បានបញ្ចប់ដោយជោគជ័យ ១០០%!")
            return f"🎉 1-Click Auto Dub & Export ជោគជ័យ ({len(result_holder['outputs'])} ឯកសារ)!"

        def on_auto_done():
            if batch_files and result_holder["last_proj_id"]:
                self.project_id = result_holder["last_proj_id"]
                self.video_path = result_holder["last_video"]
                self._set_short_filename(Path(self.video_path).name)
                self.stack.setCurrentIndex(1)
            self._apply_tmp_preview_to_player()
            self._refresh_table()
            segs = self.db.get_segments(self.project_id) if self.project_id else []
            dur = MediaEngine.get_duration_ms(self.video_path) if (self.video_path and Path(self.video_path).exists()) else 60000
            if segs:
                dur = max(dur, int(segs[-1].get("end_ms") or 0) + 1000)
            self.timeline_tracks.set_data(dur, segs, clip_markers=clip_markers)
            if hasattr(self, "video_editor"):
                self.video_editor.set_segments(segs)
            self._update_button_states()
            self._sync_workflow_snapshot()

            outs = result_holder["outputs"]
            if outs:
                first_out = outs[0]
                dest_label = out_target_dir if (batch_files or is_split_mode) else first_out
                reply = QMessageBox.information(
                    self,
                    "🚀 1-Click Auto Dub & Export Complete",
                    f"🎉 ដំណើរការស្វ័យប្រវត្តិទាំង ៥ ជំហានបានជោគជ័យ ({len(outs)} វីដេអូ)!\nទីតាំង៖ {dest_label}",
                    QMessageBox.Open | QMessageBox.Ok,
                )
                if reply == QMessageBox.Open:
                    import os
                    open_target = out_target_dir if (batch_files or is_split_mode) else str(Path(first_out).parent)
                    os.startfile(open_target)

        self._run_worker(task, on_auto_done, stage_key="scan")

    # =========================================================================
    # BATCH 2 FEATURE 1: AI VIRAL SHORTS CLIPPER (9:16 AUTO-CUT 10-20 CLIPS)
    # =========================================================================
    def _run_auto_cut_viral_shorts(self, video_path: str = "", max_clips: int = 12, min_sec: int = 45, max_sec: int = 90):
        target_vid = video_path or self.video_path
        if not target_vid or not Path(target_vid).exists():
            QMessageBox.warning(self, "Auto-Cut Viral Shorts", "សូមបើកវីដេអូរឿងវែងជាមុនសិន មុននឹងកាត់ឈុតខ្លីៗស្វ័យប្រវត្តិ!")
            return
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "Ai Summarai", "កំពុងដំណើរការកិច្ចការមួយផ្សេងទៀត! សូមរង់ចាំ ឬចុច Stop។")
            return

        out_dir = QFileDialog.getExistingDirectory(
            self,
            "⚡ ជ្រើសរើសថតរក្សាទុក Viral Shorts 9:16 (Short_01_HookTitle.mp4...)",
            str(Path.home() / "Videos"),
        )
        if not out_dir:
            return

        self._release_preview_audio_lock()
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor._sync_ui_to_edits()
            if self.project_id:
                self._on_edits_changed(dict(self.video_editor.edits))

        edits = self.db.get_project_edits(self.project_id) if self.project_id else {}
        segments = self.db.get_segments(self.project_id) if self.project_id else []
        sfx_events = self.db.get_sfx_events(self.project_id) if self.project_id else []
        api_url = self.db.get_setting("api_url", "https://generativelanguage.googleapis.com/v1beta/openai/")
        api_key = self.db.get_setting("api_key", "")
        model = self.db.get_setting("model", "gemini-3.1-flash-lite")
        glossary = self.db.get_glossary()
        keep_bgm_only = bool(edits.get("keep_bgm_only", 0))
        bgm_vol = round(max(0.20, self.bgm_slider.value() / 100.0), 2) if keep_bgm_only else 0.0
        holder = {"files": []}

        def task(emit):
            from core.translator import ZHtoKHTranslator
            tr_ai = ZHtoKHTranslator(api_key=api_key, base_url=api_url, model=model, glossary=glossary)
            files = LongVideoStreamEngine.cut_viral_shorts(
                video_path=target_vid,
                segments=segments,
                output_dir=out_dir,
                edits=edits,
                translator=tr_ai,
                max_clips=max_clips,
                min_sec=min_sec,
                max_sec=max_sec,
                bgm_volume=bgm_vol,
                sfx_events=sfx_events,
                cancel_event=self._cancel_event,
                progress_cb=emit,
            )
            holder["files"] = files
            return f"⚡ កាត់ឈុតខ្លីៗ Viral Shorts (9:16) បានជោគជ័យចំនួន {len(files)} ឈុត!"

        def on_done():
            files = holder["files"]
            reply = QMessageBox.information(
                self,
                "⚡ AI Viral Shorts Clipper Complete",
                f"🎉 បានកាត់ឈុតខ្លីៗ 9:16 ចំនួន {len(files)} ឈុត (TikTok / Reels Ready) ដោយជោគជ័យ!\nទីតាំង៖ {out_dir}",
                QMessageBox.Open | QMessageBox.Ok,
            )
            if reply == QMessageBox.Open:
                import os
                os.startfile(out_dir)

        self._run_worker(task, on_done, stage_key="export")

    # =========================================================================
    # BATCH 2 FEATURE 2: AI EMOTION SFX & BGM AUTO-MATCHER
    # =========================================================================
    def _run_auto_place_emotion_sfx(self):
        if not self.project_id:
            QMessageBox.warning(self, "Auto-Place Emotion SFX", "សូមបើកវីដេអូ និងស្កេន/បកប្រែអត្ថបទជាមុនសិន!")
            return
        segs = self.db.get_segments(self.project_id)
        if not segs:
            QMessageBox.warning(self, "Auto-Place Emotion SFX", "មិនទាន់មានជួរអត្ថបទសម្រាប់វិភាគអារម្មណ៍ទេ!")
            return
        if self.worker and self.worker.isRunning():
            return

        api_url = self.db.get_setting("api_url", "https://generativelanguage.googleapis.com/v1beta/openai/")
        api_key = self.db.get_setting("api_key", "")
        model = self.db.get_setting("model", "gemini-3.1-flash-lite")
        glossary = self.db.get_glossary()
        holder = {"count": 0}

        def task(emit):
            from core.sfx_engine import SFXEngine
            from core.translator import ZHtoKHTranslator
            tr_ai = ZHtoKHTranslator(api_key=api_key, base_url=api_url, model=model, glossary=glossary)
            placed = SFXEngine.auto_match_emotion_sfx(
                segments=segs,
                db=self.db,
                project_id=self.project_id,
                translator=tr_ai,
                min_gap_ms=3500,
                replace_auto=True,
                progress_cb=emit,
            )
            holder["count"] = len(placed)
            return f"🎵 បានដាក់ Emotion SFX ស្វ័យប្រវត្តិចំនួន {len(placed)} ចំណុចលើ Timeline ជាមួយ Smart Ducking!"

        def on_done():
            sfx_all = self.db.get_sfx_events(self.project_id)
            self.timeline_tracks.set_sfx_events(sfx_all)
            if hasattr(self, "video_editor") and hasattr(self.video_editor, "chk_ducking"):
                self.video_editor.chk_ducking.setChecked(True)
            if holder["count"] > 0:
                self._rebuild_smooth_preview()

        self._run_worker(task, on_done)

    # =========================================================================
    # BATCH 2 FEATURE 5: SOCIAL MEDIA EXPORT BUNDLE & CAPTION PACK
    # =========================================================================
    def _run_export_social_pack(self):
        if not self.project_id:
            QMessageBox.warning(self, "Export Social Pack", "សូមបើកគម្រោង និងស្កេន/បកប្រែអត្ថបទជាមុនសិន!")
            return
        segs = self.db.get_segments(self.project_id)
        if not segs:
            QMessageBox.warning(self, "Export Social Pack", "មិនទាន់មានអត្ថបទសម្រាប់បង្កើត Social Pack ទេ!")
            return

        default_dir = Path(self.video_path).parent if (self.video_path and Path(self.video_path).exists()) else (Path.home() / "Videos")
        stem = Path(self.video_path).stem if self.video_path else f"project_{self.project_id}"
        clean_stem = "".join(c for c in stem if c.isalnum() or c in ("-", "_", " ")).strip() or "episode"
        chosen_txt, _ = QFileDialog.getSaveFileName(
            self,
            "📲 រក្សាទុក Social Media Export Pack (.txt + .json)",
            str(default_dir / f"{clean_stem}_SocialPack.txt"),
            "Text Files (*.txt)",
        )
        if not chosen_txt:
            return
        # Normalize base path so save_social_pack_files writes <base>_SocialPack.txt & .json
        base_out = re.sub(r"_SocialPack$", "", Path(chosen_txt).stem)
        base_path = str(Path(chosen_txt).parent / f"{base_out}.mp4")

        api_url = (self.db.get_setting("api_url", "built-in-smart") or "built-in-smart").strip()
        model = (self.db.get_setting("model", "built-in-smart") or "built-in-smart").strip()
        glossary = self.db.get_glossary()
        holder = {"txt_path": "", "json_path": "", "preview": ""}

        def task(emit):
            emit(25, "📲 [Team 5 + Team 2 Story] កំពុងរៀបចំ Social Pack (3 Viral Titles + Movie Recap + Hashtags)...")
            from core.ai_relay_orchestrator import PreviewExportCouncil
            from core.translator import ZHtoKHTranslator
            pack = PreviewExportCouncil.generate_story_aware_social_pack(
                segs,
                video_name=clean_stem,
                work_dir=f"data/workspace/proj_{self.project_id}",
                db_glossary=glossary,
                api_url=api_url,
                model=model,
            )
            tr_ai = ZHtoKHTranslator(api_key="", base_url="built-in-smart", model="built-in-smart", glossary=glossary)
            txt_p, json_p = tr_ai.save_social_pack_files(pack, base_path)
            holder["txt_path"] = txt_p
            holder["json_path"] = json_p
            holder["preview"] = tr_ai.format_social_pack_txt(pack)
            emit(100, f"📲 រក្សាទុក Social Pack រួចរាល់: {Path(txt_p).name} & {Path(json_p).name}")
            return f"📲 បានរក្សាទុក Social Pack (.txt & .json) ទៅ {Path(txt_p).parent}!"

        def on_done():
            preview_body = (
                f"📁 Saved Files:\n• {holder['txt_path']}\n• {holder['json_path']}\n\n"
                + holder["preview"]
            )
            dlg = AICaptionDialog(preview_body, self.lang, self)
            dlg.setWindowTitle("📲 Social Media Export Pack (TikTok / Reels / Shorts)")
            dlg.exec()

        self._run_worker(task, on_done)

    def _run_export_video(self):
        """Step 5: Open Video Export Studio Dialog with live preview and 2K/1080p/720p resolution options."""
        if not self.project_id or not self._ensure_source_video_available():
            QMessageBox.warning(self, "Ai Summarai", "សូមបើកវីដេអូជាមុនសិន!")
            return

        # 1. ផ្អាក video player ធំដើម្បីកុំឲ្យជាន់សំឡេងគ្នា
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            self.video_editor.pause()

        # 2. ធ្វើសមកាលកម្ម Edits ផ្ទាល់ពី Video Preview Controls មុនពេល Export ដើម្បីធានាថា Mask / Logo / Subs ជាប់ជានិច្ច
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor._sync_ui_to_edits()
            live_edits = dict(self.video_editor.edits)
            self._on_edits_changed(live_edits)

        # 3. រកមើលឯកសារ preview video ដែលមានសំឡេងខ្មែរស្រាប់ (Prefer dubbed stream if already built)
        preview_path = ""
        work_dir = Path(f"data/workspace/proj_{self.project_id}")
        if (work_dir / "_tmp_preview.mp4").exists() and (work_dir / "_tmp_preview.mp4").stat().st_size > 1000:
            preview_path = str(work_dir / "_tmp_preview.mp4")
        else:
            stream_files = sorted(work_dir.glob("preview_stream_*.mp4"), key=lambda f: f.stat().st_mtime, reverse=True)
            if stream_files and stream_files[0].exists() and stream_files[0].stat().st_size > 1000:
                preview_path = str(stream_files[0])
        if not preview_path and hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            src_url = self.video_editor.player.source()
            if src_url.isValid() and src_url.isLocalFile():
                candidate = src_url.toLocalFile()
                if Path(candidate).exists() and Path(candidate).stat().st_size > 1000:
                    preview_path = candidate
        if not preview_path or not Path(preview_path).exists():
            preview_path = self.video_path

        dlg = ExportVideoDialog(
            parent=self,
            project_id=self.project_id,
            video_path=self.video_path,
            preview_video_path=preview_path,
            db=self.db,
            lang=self.lang,
        )
        dlg.workflow_progress.connect(
            lambda p, m: (
                self._set_footer_progress(p, m, "running"),
                self._workflow_dialog.on_stage_progress(p, m, "export")
                if getattr(self, "_workflow_dialog", None) else None,
            )
        )
        dlg.workflow_finished.connect(
            lambda m: (
                self._set_footer_progress(100, m, "done"),
                self._workflow_dialog.on_stage_finished(m, "export")
                if getattr(self, "_workflow_dialog", None) else None,
                self._sync_workflow_snapshot(exported_name=m),
            )
        )
        dlg.workflow_failed.connect(
            lambda e: (
                self._set_footer_progress(0, e, "error"),
                self._workflow_dialog.on_stage_failed(e)
                if getattr(self, "_workflow_dialog", None) else None,
            )
        )
        try:
            dlg.exec()
            should_close = getattr(dlg, "close_project_requested", False)
        finally:
            dlg.deleteLater()
        if should_close:
            self.close_current_project(confirm=False)

    def _run_export_split_episodes(self):
        """Step 5B: Export split episodes by chapter markers into a folder."""
        if not self.project_id or not self._ensure_source_video_available():
            QMessageBox.warning(self, "Ai Summarai", "សូមបើកវីដេអូជាមុនសិន!")
            return

        out_dir = QFileDialog.getExistingDirectory(
            self,
            "ជ្រើសរើសថតរក្សាទុកវីដេអូជាភាគៗ (Select Folder to Export Split Episodes)",
            str(Path.home() / "Videos"),
        )
        if not out_dir:
            return

        if hasattr(self, "video_editor") and hasattr(self.video_editor, "player"):
            self.video_editor.pause()

        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor._sync_ui_to_edits()
            live_edits = dict(self.video_editor.edits)
            self._on_edits_changed(live_edits)

        edits = self.db.get_project_edits(self.project_id) if self.db else {}
        keep_bgm_only = bool(edits.get("keep_bgm_only", 0))
        if keep_bgm_only:
            edits["mute_original_audio"] = 0
            bgm_vol = round(max(0.20, self.bgm_slider.value() / 100.0), 2)
        else:
            edits["mute_original_audio"] = 1
            bgm_vol = 0.0
        edits["anti_copyright_enabled"] = int(edits.get("anti_copyright_enabled", 1))
        edits["auto_blur_chinese"] = int(edits.get("auto_blur_chinese", 1))
        segments = self.db.get_segments(self.project_id) if self.db else []
        clip_markers = list(getattr(self, "_clip_markers", []) or [])

        def task(emit):
            emit(10, "កំពុងចាប់ផ្តើមបែងចែកវីដេអូ និង Render ជាភាគៗ...")
            exported = MediaEngine.export_split_episodes(
                video_path=self.video_path,
                segments=segments,
                clip_markers=clip_markers,
                output_dir=out_dir,
                edits=edits,
                bgm_volume=bgm_vol,
                cancel_event=self._cancel_event,
                progress_cb=emit,
            )
            return exported

        def on_done(exported):
            count = len(exported) if isinstance(exported, list) else 0
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("Ai Summarai")
            msg_box.setText(f"🎉 បាន Render វីដេអូចំនួន {count} ភាគដោយជោគជ័យ!\nទីតាំង: {out_dir}")
            btn_open_dir = msg_box.addButton("📂 បើកថតផ្ទុក", QMessageBox.ActionRole)
            btn_close_proj = msg_box.addButton("🔒 បិទ Project (ទុកក្នុង Old Projects)", QMessageBox.ActionRole)
            msg_box.addButton("យល់ព្រម", QMessageBox.AcceptRole)
            msg_box.exec()
            clicked_btn = msg_box.clickedButton()
            if clicked_btn == btn_open_dir:
                import os
                os.startfile(out_dir)
            elif clicked_btn == btn_close_proj:
                self.close_current_project(confirm=False)

        self._run_worker(task, on_done, stage_key="export")

    def _open_export_with_anti_copyright(self):
        """Enable Anti-Copyright and open Export Video Dialog."""
        if not self.project_id or not self._ensure_source_video_available():
            QMessageBox.warning(self, "Ai Summarai", "សូមបើកវីដេអូជាមុនសិន!")
            return
        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor.edits["anti_copyright_enabled"] = 1
            self.video_editor.edits["auto_blur_chinese"] = 1
            if "auto_timed_blur" not in self.video_editor.edits or self.video_editor.edits.get("auto_timed_blur") is None:
                self.video_editor.edits["auto_timed_blur"] = 1
            if not self.video_editor.edits.get("mask_enabled", 0):
                self.video_editor.toggle_bottom_blur_mask()
            if hasattr(self, "btn_bottom_blur"):
                self.btn_bottom_blur.setChecked(True)
        if self.db and self.project_id:
            self.db.update_project_edits(self.project_id, anti_copyright_enabled=1, auto_blur_chinese=1, auto_timed_blur=1)
        self._run_export_video()

    def _apply_anti_copyright_preset(self, level: str):
        """Applies chosen AI anti-copyright preset and prompts to preview immediately."""
        if not self.project_id or not self._ensure_source_video_available():
            QMessageBox.warning(self, "Ai Summarai", "សូមបើកវីដេអូជាមុនសិន!")
            return

        level = str(level or "medium").lower()
        mirror = (level == "strong")

        if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
            self.video_editor.edits["anti_copyright_enabled"] = 1
            self.video_editor.edits["anti_copyright_level"] = level
            self.video_editor.edits["anti_copyright_flip"] = 1 if mirror else 0
            self.video_editor.edits["auto_blur_chinese"] = 1
            if not self.video_editor.edits.get("mask_enabled", 0):
                self.video_editor.toggle_bottom_blur_mask()
            if hasattr(self, "btn_bottom_blur"):
                self.btn_bottom_blur.setChecked(True)
        if self.db and self.project_id:
            self.db.update_project_edits(
                self.project_id,
                anti_copyright_enabled=1,
                anti_copyright_level=level,
                anti_copyright_flip=1 if mirror else 0,
                auto_blur_chinese=1,
            )

        level_kh = "កម្រិតស្រាល (Light)" if level == "light" else ("កម្រិតខ្លាំង (Strong)" if level == "strong" else "កម្រិតមធ្យម (Medium)")
        reply = QMessageBox.question(
            self,
            "Ai Summarai — AI Anti-Copyright",
            f"🛡️ បានកំណត់ AI Anti-Copyright {level_kh} រួចរាល់!\n\n"
            "តើអ្នកចង់អនុវត្តលើ Video Preview ឥឡូវនេះ ដើម្បីចាក់ស្តាប់ និងផ្ទៀងផ្ទាត់មើលភ្លាមៗឬទេ?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self._render_anti_copyright_preview(level, mirror)
        else:
            self.status_lbl.setText(f"🛡️ បានបើក AI Anti-Copyright: {level_kh} (នឹងដំណើរការពេល Export)")

    def _render_anti_copyright_preview(self, level: str, mirror: bool = False, border: bool = False):
        """Renders AI Anti-Copyright directly on preview video and updates player."""
        work_dir = Path(f"data/workspace/proj_{self.project_id}")
        work_dir.mkdir(parents=True, exist_ok=True)

        in_video = ""
        tmp_p = work_dir / "_tmp_preview.mp4"
        if tmp_p.exists() and tmp_p.stat().st_size > 1000:
            in_video = str(tmp_p)
        else:
            stream_files = sorted(work_dir.glob("preview_stream_*.mp4"), key=lambda f: f.stat().st_mtime, reverse=True)
            if stream_files and stream_files[0].exists() and stream_files[0].stat().st_size > 1000:
                in_video = str(stream_files[0])
            else:
                in_video = self.video_path

        out_ac = str(work_dir / "_tmp_preview_anticopyright.mp4")

        def task(emit):
            emit(15, f"🛡️ កំពុងអនុវត្ត AI Anti-Copyright ({level.upper()}) លើ Video Preview...")
            edits = self.db.get_project_edits(self.project_id) if self.db else {}
            auto_blur = bool(edits.get("auto_blur_chinese", 1))
            auto_timed = bool(edits.get("auto_timed_blur", 1))
            lut_preset = str(edits.get("lut_preset", "none") or "none")
            segments = self.db.get_segments(self.project_id) if self.db else []
            MediaEngine.apply_anti_copyright(
                video_path=in_video,
                output_mp4=out_ac,
                level=level,
                mirror_flip=mirror,
                add_frame_border=border,
                auto_blur_chinese=auto_blur,
                auto_timed_blur=auto_timed,
                lut_preset=lut_preset,
                segments=segments,
                cancel_event=self._cancel_event,
                progress_cb=emit,
            )
            return out_ac

        def on_done(res_path):
            if hasattr(self, "video_editor") and Path(res_path).exists():
                self.video_editor.set_dubbed_video_preview(res_path)
                self.status_lbl.setText("🛡️ បានអនុវត្ត AI Anti-Copyright លើ Video Preview រួចរាល់! អាចចាក់មើលបានភ្លាម។")
                QMessageBox.information(
                    self,
                    "Ai Summarai",
                    "🎉 បានកាត់ផ្តាច់ Copyright លើ Video Preview ជោគជ័យ!\n"
                    "អ្នកអាចចាក់មើលលើ Player ដើម្បីស្តាប់សំឡេង និងពិនិត្យរូបភាពបាន។",
                )

        self._run_worker(task, on_done)

    def _open_anti_copyright_dialog(self):
        """Dialog to customize Anti-Copyright settings and apply to preview or export."""
        if not self.project_id:
            QMessageBox.warning(self, "Ai Summarai", "សូមបើកវីដេអូជាមុនសិន!")
            return

        edits = self.db.get_project_edits(self.project_id) if self.db else {}
        dlg = QDialog(self)
        dlg.setWindowTitle("🛡️ AI Anti-Copyright Studio (កាត់ផ្តាច់ Copyright)")
        dlg.setFixedSize(520, 420)
        dlg.setStyleSheet("background-color: #0B0D10; color: #F4F6FB;")

        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        lbl_title = QLabel("🛡️ កំណត់កម្រិត AI Anti-Copyright (Content ID Bypass)")
        lbl_title.setStyleSheet("font-size: 13.5px; font-weight: 800; color: #3B82F6;")
        lay.addWidget(lbl_title)

        lbl_desc = QLabel(
            "ផ្លាស់ប្តូរ Digital Fingerprint ទាំងរូបភាព (Dynamic Sin/Cos Zoom & Pan, Color Matrix, Grain)\n"
            "និងរលកសំឡេង (Pitch Shift, EQ, Pink Noise) ដោយរក្សាសំឡេងនិយាយខ្មែរឲ្យនៅច្បាស់ល្អ។"
        )
        lbl_desc.setStyleSheet("font-size: 11px; color: #94A3B8; line-height: 1.4;")
        lay.addWidget(lbl_desc)

        lbl_lvl = QLabel("ជ្រើសរើសកម្រិតការពារ (Protection Level):")
        lbl_lvl.setStyleSheet("font-size: 11px; font-weight: 600; color: #F4F6FB;")
        lay.addWidget(lbl_lvl)

        cb_level = QComboBox()
        cb_level.setFixedHeight(32)
        cb_level.setStyleSheet(
            "QComboBox { background: #181C24; border: 1px solid #343B4C; border-radius: 6px; padding: 4px 10px; font-size: 11.5px; color: #F4F6FB; }"
        )
        cb_level.addItem("🟢 កម្រិតស្រាល (Natural Safe - Zoom 1.04x / Subtle Shift)", "light")
        cb_level.addItem("🟡 កម្រិតមធ្យម (Standard Bypass - Zoom 1.07x / Recom.)", "medium")
        cb_level.addItem("🔴 កម្រិតខ្លាំង (Max Fingerprint Break - Mirror + Grain)", "strong")

        cur_l = edits.get("anti_copyright_level", "medium")
        idx = cb_level.findData(cur_l)
        cb_level.setCurrentIndex(idx if idx >= 0 else 1)
        lay.addWidget(cb_level)

        from PySide6.QtWidgets import QCheckBox
        chk_flip = QCheckBox("🪞 ត្រឡប់ឆ្វេងស្តាំ (Horizontal Mirror Flip)")
        chk_flip.setStyleSheet("font-size: 11.5px; color: #F4F6FB;")
        chk_flip.setChecked(bool(edits.get("anti_copyright_flip", 0)))
        lay.addWidget(chk_flip)

        chk_border = QCheckBox("🖼️ ស៊ុមព្រិលព័ទ្ធជុំវិញ (Gaussian-Blurred Frame Border)")
        chk_border.setStyleSheet("font-size: 11.5px; color: #F4F6FB;")
        chk_border.setChecked(bool(edits.get("anti_copyright_border", 0)))
        lay.addWidget(chk_border)

        chk_auto_blur = QCheckBox("🌫️ Auto-Blur បាំងអក្សរចិនក្នុងវីដេអូស្វ័យប្រវត្តិ (Auto-Blur Chinese Subtitles)")
        chk_auto_blur.setStyleSheet("font-size: 11.5px; color: #38BDF8; font-weight: 600;")
        chk_auto_blur.setChecked(bool(edits.get("auto_blur_chinese", 1)))
        lay.addWidget(chk_auto_blur)

        chk_preview_now = QCheckBox("🎬 អនុវត្តលើ Live Preview Player ឥឡូវនេះ (ដើម្បីចាក់មើលភ្លាមៗ)")
        chk_preview_now.setStyleSheet("font-size: 11.5px; font-weight: 700; color: #3B82F6;")
        chk_preview_now.setChecked(True)
        lay.addWidget(chk_preview_now)

        lay.addStretch()

        btn_box = QHBoxLayout()
        btn_save = QPushButton("💾 រក្សាទុក & អនុវត្ត (Save & Apply)")
        btn_save.setObjectName("BtnCyan")
        btn_save.setFixedHeight(34)

        btn_cancel = QPushButton("បោះបង់ (Cancel)")
        btn_cancel.setObjectName("BtnGlass")
        btn_cancel.setFixedHeight(34)
        btn_cancel.clicked.connect(dlg.reject)

        def on_save_clicked():
            sel_l = cb_level.currentData()
            sel_flip = 1 if chk_flip.isChecked() else 0
            sel_border = 1 if chk_border.isChecked() else 0
            sel_blur = 1 if chk_auto_blur.isChecked() else 0
            do_preview = chk_preview_now.isChecked()

            if hasattr(self, "video_editor") and hasattr(self.video_editor, "edits"):
                self.video_editor.edits["anti_copyright_enabled"] = 1
                self.video_editor.edits["anti_copyright_level"] = sel_l
                self.video_editor.edits["anti_copyright_flip"] = sel_flip
                self.video_editor.edits["anti_copyright_border"] = sel_border
                self.video_editor.edits["auto_blur_chinese"] = sel_blur
                if sel_blur and not self.video_editor.edits.get("mask_enabled", 0):
                    self.video_editor.toggle_bottom_blur_mask()
                if hasattr(self, "btn_bottom_blur"):
                    self.btn_bottom_blur.setChecked(bool(sel_blur))

            if self.db and self.project_id:
                self.db.update_project_edits(
                    self.project_id,
                    anti_copyright_enabled=1,
                    anti_copyright_level=sel_l,
                    anti_copyright_flip=sel_flip,
                    anti_copyright_border=sel_border,
                    auto_blur_chinese=sel_blur,
                )

            dlg.accept()
            if do_preview:
                self._render_anti_copyright_preview(sel_l, bool(sel_flip), bool(sel_border))
            else:
                self.status_lbl.setText("🛡️ បានរក្សាទុកការកំណត់ AI Anti-Copyright រួចរាល់!")

        btn_save.clicked.connect(on_save_clicked)
        btn_box.addStretch()
        btn_box.addWidget(btn_cancel)
        btn_box.addWidget(btn_save)
        lay.addLayout(btn_box)

        dlg.exec()

    def _on_bulk_voice_selected(self, idx: int):
        val = self.combo_bulk_voice.currentData()
        if not val or not self.project_id:
            return

        self.combo_bulk_voice.blockSignals(True)
        self.combo_bulk_voice.setCurrentIndex(0)
        self.combo_bulk_voice.blockSignals(False)

        if val in ("all_female", "all_male"):
            target_voice = "female" if val == "all_female" else "male"
            reply = QMessageBox.question(
                self,
                "Ai Summarai",
                f"តើអ្នកពិតជាចង់ប្តូរសំឡេងគ្រប់ជួរទាំងអស់ក្នុងវីដេអូទៅជា '{target_voice.upper()}' ឬទេ?\n(សំឡេងចាស់នឹងត្រូវកំណត់ឡើងវិញ)",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

            with self.db.conn:
                self.db.conn.execute(
                    "UPDATE segments SET voice_override=?, tts_audio_path='', status='Edited' WHERE project_id=?",
                    (target_voice, self.project_id),
                )
        else:
            selected_indexes = self.table.selectionModel().selectedRows()
            selected_rows = set(idx.row() for idx in selected_indexes)
            if not selected_rows:
                for it in self.table.selectedItems():
                    selected_rows.add(it.row())

            if not selected_rows:
                QMessageBox.information(self, "Ai Summarai", "សូមជ្រើសរើសជួរក្នុងតារាងជាមុនសិន (Please select rows in the table first)!")
                return

            with self.db.conn:
                for r in selected_rows:
                    id_it = self.table.item(r, 0)
                    if id_it:
                        seg_id = int(id_it.text())
                        self.db.conn.execute(
                            "UPDATE segments SET voice_override=?, tts_audio_path='', status='Edited' WHERE id=?",
                            (val, seg_id),
                        )

        self._refresh_table()
        self._update_timeline()
        self.status_lbl.setText("🎙️ បានប្តូរសំឡេងរួចរាល់! អាចចុច '4. Generate Voice' ដើម្បីបង្កើតសំឡេងឡើងវិញ។")

    def _on_tts_speed_changed(self, idx: int):
        speed = float(self.combo_tts_speed.currentData() or 1.0)
        self.tts_speed_mult = speed
        self.status_lbl.setText(f"⚡ បានកំណត់ល្បឿនអានសំឡេងខ្មែរ: {speed:.2f}x")

    def _toggle_bottom_blur(self):
        if not hasattr(self, "video_editor"):
            return
        is_active = self.video_editor.toggle_bottom_blur_mask()
        self.btn_bottom_blur.setChecked(is_active)
        if hasattr(self.video_editor, "edits"):
            self.video_editor.edits["auto_blur_chinese"] = 1 if is_active else 0
        if self.project_id:
            self.db.update_project_edits(self.project_id, auto_blur_chinese=1 if is_active else 0)
            self.db.save_project_edits(self.project_id, self.video_editor.edits)
        self._sync_db_to_inspector_and_controls()
        self._sync_workflow_snapshot()
        state_txt = "បើក (ON)" if is_active else "បិទ (OFF)"
        self.status_lbl.setText(f"🌫 Auto Blur Chinese: {state_txt}")

    def _clean_chinese_from_khmer_script(self):
        """
        1-Click Auto Delete Chinese Text in Khmer Dub Script:
        Scans all segments in the active project in SQLite.
        Strips residual Chinese characters, bracketed notes, and Chinese punctuation
        from 'kh_text', updates SQLite, syncs the table, and reloads video player subtitles.
        """
        if not self.project_id:
            QMessageBox.warning(self, "Ai Summarai", "សូមបើកវីដេអូ ឬគម្រោងជាមុនសិន!")
            return

        from core.translator import strip_chinese_from_khmer
        segments = self.db.get_segments(self.project_id)
        if not segments:
            QMessageBox.information(self, "Ai Summarai", "មិនមានជួរអត្ថបទក្នុងគម្រោងនេះទេ!")
            return

        cleaned_count = 0
        zh_pattern = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3000-\u303f\uff00-\uffef]")

        for s in segments:
            sid = s["id"]
            raw_kh = s.get("kh_text") or ""
            if zh_pattern.search(raw_kh):
                clean_kh = strip_chinese_from_khmer(raw_kh)
                if clean_kh != raw_kh:
                    self.db.update_segment(sid, kh_text=clean_kh, tts_audio_path="")
                    cleaned_count += 1

        self._sync_all_views()

        if cleaned_count > 0:
            QMessageBox.information(
                self,
                "Ai Summarai",
                f"🧹 បានសម្អាត និងលុបអក្សរចិនចេញពីតារាងខ្មែរចំនួន {cleaned_count} ជួរដោយជោគជ័យ!\n"
                "ពេលនេះអត្ថបទទាំងអស់ជាភាសាខ្មែរសុទ្ធ ១០០% គ្មានអក្សរចិនសេសសល់ឡើយ។",
            )
            self.status_lbl.setText(f"🧹 បានសម្អាតអក្សរចិនចេញពី {cleaned_count} ជួរ")
        else:
            QMessageBox.information(
                self,
                "Ai Summarai",
                "✨ តារាងភាសាខ្មែរគ្មានអក្សរចិនជ្រុះសេសសល់ទេ! អត្ថបទទាំងអស់ស្អាត ១០០% រួចរាល់។",
            )
            self.status_lbl.setText("✨ អត្ថបទខ្មែរស្អាតល្អ ១០០% គ្មានអក្សរចិនឡើយ")

    def _apply_table_filter(self):
        f_val = self.combo_table_filter.currentData() if hasattr(self, "combo_table_filter") else "all"
        kh_regex = re.compile(r"[\u1780-\u17FF]")

        self.table.setUpdatesEnabled(False)
        try:
            total_rows = self.table.rowCount()
            for r in range(total_rows):
                if f_val == "all":
                    self.table.setRowHidden(r, False)
                    continue

                kh_it = self.table.item(r, 3)
                kh_text = kh_it.text().strip() if kh_it else ""
                state_it = self.table.item(r, 6)
                state_text = state_it.text() if state_it else ""

                voice_cb = self.table.cellWidget(r, 4)
                v_key = voice_cb.currentData() if (voice_cb and isinstance(voice_cb, QComboBox)) else ""

                hide = False
                if f_val == "untranslated":
                    hide = bool(kh_regex.search(kh_text))
                elif f_val == "unvoiced":
                    hide = ("Voiced" in state_text)
                elif f_val == "female":
                    hide = (v_key != "female")
                elif f_val == "male":
                    hide = (v_key != "male")

                self.table.setRowHidden(r, hide)
        finally:
            self.table.setUpdatesEnabled(True)

    @staticmethod
    def _style_state_item(item: QTableWidgetItem, status: str):
        st = (status or "").strip().lower()
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        item.setTextAlignment(Qt.AlignCenter)
        if st == "voiced":
            item.setForeground(QBrush(QColor("#3B82F6")))
            item.setText("● Voiced")
        else:
            item.setForeground(QBrush(QColor("#F1F5F9")))
            item.setText("● Ready")

    def _populate_voice_combo(self, combo: QComboBox, selected_key: str = ""):
        combo.clear()
        label_field = "label_kh" if self.lang == "kh" else "label_en"
        default_lbl = "លំនាំដើម" if self.lang == "kh" else "Default"
        combo.addItem(default_lbl, "")

        all_profiles = getattr(self, "_cached_voice_profiles", None)
        if not all_profiles:
            from core.tts_engine import KhmerTTSEngine
            all_profiles = KhmerTTSEngine.get_all_voice_profiles(self.db)
            self._cached_voice_profiles = all_profiles

        for key, info in all_profiles.items():
            k_lower = key.lower()
            dot = "🌸 " if ("female" in k_lower or "girl" in k_lower or "sreymom" in k_lower) else (
                "🔵 " if ("male" in k_lower or "boy" in k_lower or "piseth" in k_lower) else "🎙️ "
            )
            combo.addItem(f"{dot}{info.get(label_field, key)}", key)

        # គាំទ្រទិន្នន័យចាស់ៗក្នុង Database ដោយប្តូរទៅ Female ឬ Male តែប៉ុណ្ណោះ (រក្សា '' ជា Default)
        if selected_key:
            from core.tts_engine import KhmerTTSEngine as _TTSNorm
            selected_key = _TTSNorm.normalize_profile_key(selected_key)

        idx = combo.findData(selected_key)
        combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _refresh_table(self):
        if not self.project_id:
            return
        self.table.blockSignals(True)
        from core.tts_engine import KhmerTTSEngine
        self._cached_voice_profiles = KhmerTTSEngine.get_all_voice_profiles(self.db)
        segments = self.db.get_segments(self.project_id)
        current_rows = self.table.rowCount()
        new_count = len(segments)

        def _fmt_ts(ms: int) -> str:
            s = max(0, int(ms or 0)) / 1000.0
            m = int(s // 60)
            sec = s % 60
            return f"{m:02d}:{sec:04.1f}"

        font_mono = QFont("JetBrains Mono", 8, QFont.Bold)
        font_mono.setFamilies(["JetBrains Mono", "Consolas", "Courier New"])

        font_kh = QFont("Kantumruy Pro", 9)
        font_kh.setFamilies(["Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", "Segoe UI"])

        font_zh = QFont("Microsoft YaHei", 9)
        font_zh.setFamilies(["Microsoft YaHei", "PingFang SC", "Segoe UI"])

        if current_rows != new_count:
            self.table.setRowCount(new_count)

        for row, seg in enumerate(segments):
            seg_id = int(seg.get("id") or 0)
            start_ms = int(seg.get("start_ms") or 0)
            end_ms = int(seg.get("end_ms") or 0)
            zh_text = str(seg.get("zh_text") or "")
            kh_text = str(seg.get("kh_text") or "")
            status_text = str(seg.get("status") or "Ready")
            voice_val = str(seg.get("voice_override") or "")
            tts_path = str(seg.get("tts_audio_path") or "")

            t_str = f"{_fmt_ts(start_ms)}\n{_fmt_ts(end_ms)}"

            # 0. ID (Hidden)
            id_item = self.table.item(row, 0)
            if not id_item:
                id_item = QTableWidgetItem(str(seg_id))
                self.table.setItem(row, 0, id_item)
            else:
                id_item.setText(str(seg_id))

            # 1. Timecode
            time_item = self.table.item(row, 1)
            if not time_item:
                time_item = QTableWidgetItem(t_str)
                time_item.setTextAlignment(Qt.AlignCenter)
                time_item.setFont(font_mono)
                time_item.setFlags(time_item.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(row, 1, time_item)
            elif time_item.text() != t_str:
                time_item.setText(t_str)

            # 2. Chinese Text
            zh_item = self.table.item(row, 2)
            if not zh_item:
                zh_item = QTableWidgetItem(zh_text)
                zh_item.setFont(font_zh)
                self.table.setItem(row, 2, zh_item)
            elif zh_item.text() != zh_text:
                zh_item.setText(zh_text)

            # 3. Khmer Translated Dub Script
            kh_item = self.table.item(row, 3)
            if not kh_item:
                kh_item = QTableWidgetItem(kh_text)
                kh_item.setFont(font_kh)
                self.table.setItem(row, 3, kh_item)
            elif kh_item.text() != kh_text:
                kh_item.setText(kh_text)

            # 4. Voice Character Preset
            voice_box = self.table.cellWidget(row, 4)
            if not voice_box or not isinstance(voice_box, QComboBox) or getattr(voice_box, "_bound_seg_id", None) != seg_id:
                voice_box = QComboBox()
                voice_box._bound_seg_id = seg_id
                voice_box.setFixedHeight(28)
                voice_box.setStyleSheet(
                    "background: #181C24; border: 1px solid #252A36; border-radius: 6px; "
                    "padding: 2px 6px; font-size: 11px;"
                )
                self._populate_voice_combo(voice_box, voice_val)
                voice_box.currentIndexChanged.connect(
                    lambda _, sid=seg_id, cb=voice_box: self._on_voice_changed(sid, cb.currentData())
                )
                self.table.setCellWidget(row, 4, voice_box)
            else:
                cur_idx = voice_box.findData(voice_val)
                if cur_idx >= 0 and voice_box.currentIndex() != cur_idx:
                    voice_box.blockSignals(True)
                    voice_box.setCurrentIndex(cur_idx)
                    voice_box.blockSignals(False)

            # 5. Play Voice Button
            btn_play = self.table.cellWidget(row, 5)
            has_clip = bool(tts_path and Path(tts_path).exists() and Path(tts_path).stat().st_size > 512)
            can_play = has_clip or bool(kh_text.strip())
            if not btn_play or not isinstance(btn_play, QPushButton) or getattr(btn_play, "_bound_seg_id", None) != seg_id:
                btn_play = QPushButton("▶")
                btn_play._bound_seg_id = seg_id
                btn_play.setObjectName("RowPlayBtn")
                btn_play.setFixedSize(26, 26)
                btn_play.setStyleSheet("border-radius: 13px; font-size: 10px; font-weight: 800;")
                btn_play.setToolTip("Play Khmer voice clip for this row")
                btn_play.clicked.connect(lambda _, sid=seg_id: self._play_single_line(sid))
                self.table.setCellWidget(row, 5, btn_play)
            btn_play.setEnabled(can_play)

            # 6. Status Badge (Strictly ONLY 'Ready' and 'Voiced')
            display_status = (
                "Voiced"
                if (
                    status_text.strip().lower() == "voiced"
                    or (has_clip and status_text.strip().lower() in ("needs review", "timing review", "rewritten", "ok"))
                )
                else "Ready"
            )
            expected_badge = "● Voiced" if display_status == "Voiced" else "● Ready"
            state_item = self.table.item(row, 6)
            if not state_item:
                state_item = QTableWidgetItem(expected_badge)
                self._style_state_item(state_item, display_status)
                self.table.setItem(row, 6, state_item)
            elif state_item.text() != expected_badge:
                self._style_state_item(state_item, display_status)

        self.table.blockSignals(False)
        if hasattr(self, "table_empty_state"):
            if new_count == 0:
                self.table_empty_state.show()
                self.table.clearSelection()
                self.table.setCurrentItem(None)
            else:
                self.table_empty_state.hide()

        self._apply_table_filter()

        if hasattr(self, "video_editor"):
            self.video_editor.set_segments(segments)
        if hasattr(self, "timeline_tracks"):
            dur = max(1000, self.video_editor.player.duration())
            if segments:
                max_end = max((int(s.get("end_ms") or 0) for s in segments), default=0)
                dur = max(dur, max_end + 1000)
            self.timeline_tracks.set_data(dur, segments)
            self.timeline_tracks.set_sfx_events(self.db.get_sfx_events(self.project_id))
        self._update_button_states()

    def _open_sfx_menu(self):
        if not self.project_id:
            return
        menu = QMenu(self)
        kh = self.lang == "kh"
        label_key = "label_kh" if kh else "label_en"

        from core.sfx_engine import SFXEngine
        for key, info in SFXEngine.PRESETS.items():
            act = menu.addAction(info[label_key])
            act.triggered.connect(lambda _, k=key, lbl=info[label_key]: self._insert_sfx_at_playhead(k, lbl))

        menu.addSeparator()
        act_custom = menu.addAction("📂 ជ្រើសរើសឯកសារ SFX (.mp3/.wav)..." if kh else "📂 Custom SFX File...")
        act_custom.triggered.connect(self._insert_custom_sfx)

        sfx_list = self.db.get_sfx_events(self.project_id)
        if sfx_list:
            menu.addSeparator()
            del_menu = menu.addMenu("🗑 លុប SFX ដែលបានដាក់" if kh else "🗑 Remove Added SFX")
            for item in sfx_list:
                sec = item["start_ms"] / 1000.0
                a_del = del_menu.addAction(f"{item['name']} ({sec:.1f}s)")
                a_del.triggered.connect(lambda _, sid=item["id"]: self._remove_sfx(sid))

        menu.exec(self.btn_sfx.mapToGlobal(self.btn_sfx.rect().bottomLeft()))

    def _insert_sfx_at_playhead(self, key: str, label: str):
        cur_ms = self.video_editor.player.position()
        from core.sfx_engine import SFXEngine
        wav_path = SFXEngine.get_preset_wav(key)
        self.db.add_sfx_event(self.project_id, label, cur_ms, wav_path, volume=0.90)
        self.timeline_tracks.set_sfx_events(self.db.get_sfx_events(self.project_id))
        # ចាក់សំឡេង Effect ភ្លាមៗឲ្យអ្នកប្រើឮសាកល្បង
        if Path(wav_path).exists():
            self.row_player.stop()
            self.row_player.setSource(QUrl())
            self.row_audio_out.setMuted(False)
            self.row_audio_out.setVolume(0.95)
            self.row_player.setSource(QUrl.fromLocalFile(str(Path(wav_path).resolve())))
            self.row_player.play()
        self._rebuild_smooth_preview()
        self.status_lbl.setText(f"បានបន្ថែមសំឡេង {label} នៅវិនាទីទី {cur_ms / 1000.0:.1f}s!")

    def _insert_custom_sfx(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select SFX", "", "Audio (*.mp3 *.wav *.m4a)")
        if path:
            cur_ms = self.video_editor.player.position()
            self.db.add_sfx_event(self.project_id, Path(path).stem[:14], cur_ms, path, volume=0.90)
            self.timeline_tracks.set_sfx_events(self.db.get_sfx_events(self.project_id))
            self._rebuild_smooth_preview()

    def _remove_sfx(self, sfx_id: int):
        self.db.delete_sfx_event(sfx_id)
        self.timeline_tracks.set_sfx_events(self.db.get_sfx_events(self.project_id))
        self._rebuild_smooth_preview()

    def _on_timeline_segment_clicked(self, row: int):
        if 0 <= row < self.table.rowCount():
            self.table.selectRow(row)
            self.table.scrollToItem(self.table.item(row, 1))

    def _play_single_line(self, seg_id: int):
        """ចុចប៊ូតុង ▶ លើជួរណាមួយ ដើម្បីស្តាប់សំឡេងខ្មែរជួរនោះភ្លាមៗ"""
        if not self.project_id:
            return
        segs = self.db.get_segments(self.project_id)
        target = next((s for s in segs if s["id"] == seg_id), None)
        if not target:
            return

        # ផ្អាកវីដេអូសិន ហើយលោតទៅត្រង់ម៉ោងនៃជួរនោះ
        self.video_editor.pause()
        self.video_editor.seek_to_ms(target["start_ms"])

        clip_path = target.get("tts_audio_path") or ""
        if clip_path and Path(clip_path).exists():
            self.row_player.stop()
            self.row_player.setSource(QUrl())
            self.row_audio_out.setMuted(False)
            self.row_audio_out.setVolume(1.0)
            self.row_player.setSource(QUrl.fromLocalFile(str(Path(clip_path).resolve())))
            self.row_player.play()
        else:
            # បើមិនទាន់មានសំឡេងទេ បង្កើតភ្លាមៗរួចចាក់ស្តាប់តែម្តង
            self._regenerate_single_line(seg_id, auto_play=True)

    def _regenerate_single_line(self, seg_id: int, auto_play: bool = False):
        """បង្កើតសំឡេងខ្មែរឡើងវិញតែ ១ ជួរដែលបានកែ ក្នុង ~0.3s ដោយមិនធ្វើឲ្យគាំង Player"""
        if self.worker and self.worker.isRunning():
            return

        voice_label = self.db.get_setting("kh_voice_label", "Female (Sreymom)")
        default_voice = DEFAULT_VOICES.get(voice_label, "km-KH-SreymomNeural")

        def task(emit):
            segs = self.db.get_segments(self.project_id)
            seg = next((s for s in segs if s["id"] == seg_id), None)
            if not seg or not (seg.get("kh_text") or "").strip():
                return "Empty line"

            from core.translator import normalize_dub_khmer_text
            raw_kh = (seg.get("kh_text") or "").strip()
            clean_kh = normalize_dub_khmer_text(raw_kh)
            if not clean_kh:
                return "Empty line"
            if clean_kh != raw_kh:
                self.db.update_segment(seg_id, kh_text=clean_kh)

            emit(30, f"កំពុងបង្កើតសំឡេងជួរ #{seg['seq_index']} ឡើងវិញ (Complete Uncut + Sync)...")
            from core.tts_engine import KhmerTTSEngine
            from core.dubbing_fitter import DubbingFitter, STTVerifier
            tts = KhmerTTSEngine()
            fitter = DubbingFitter(tts_engine=tts, verifier=STTVerifier(backend="auto"))
            clip_dir = Path(f"data/workspace/proj_{self.project_id}/tts")
            clip_dir.mkdir(parents=True, exist_ok=True)
            clip_path = str(clip_dir / f"seg_{seg_id}.wav")

            chosen_voice = seg.get("voice_override") or default_voice
            work_seg = dict(seg)
            work_seg["kh_text"] = clean_kh
            fit_res = fitter.synthesize_and_fit_segment(
                seg=work_seg,
                voice_key=chosen_voice,
                raw_out_wav=clip_path,
                db=self.db,
                speed_mult=getattr(self, "tts_speed_mult", 1.0),
            )
            rev_st = fit_res.get("status", "OK")
            self.db.update_segment(
                seg_id,
                tts_audio_path=clip_path,
                status="Voiced",
                review_status=rev_st,
                final_start_ms=int(fit_res.get("final_start_ms", seg["start_ms"])),
                final_end_ms=int(fit_res.get("final_end_ms", seg["end_ms"])),
                stretch_ratio=float(fit_res.get("stretch_ratio", 1.0)),
                fit_strategy=str(fit_res.get("strategy", "a_fit_as_is")),
                stt_similarity=float(fit_res.get("stt_similarity", 1.0)),
            )
            if self.video_path and Path(self.video_path).exists():
                try:
                    emit(88, "កំពុងអាប់ដេតសំឡេងខ្មែរថ្មីចូល Video Preview...")
                    ed_now = self.db.get_project_edits(self.project_id)
                    keep_bgm_row = bool(ed_now.get("keep_bgm_only", 0))
                    if keep_bgm_row:
                        bgm_v = max(0.35, round(self.bgm_slider.value() / 100.0, 2)) if hasattr(self, "bgm_slider") else 0.35
                    else:
                        bgm_v = 0.0
                        ed_now["mute_original_audio"] = 1
                        ed_now["orig_volume"] = 0.0
                    MediaEngine.build_fast_preview_video(
                        self.video_path,
                        self.db.get_segments(self.project_id),
                        str(Path(f"data/workspace/proj_{self.project_id}") / "_tmp_preview.mp4"),
                        bgm_volume=bgm_v,
                        voice_gain=2.2,
                        edits=ed_now,
                        sfx_events=self.db.get_sfx_events(self.project_id),
                    )
                except Exception as prev_e:
                    print(f"[Single Re-Dub Preview Warning] {prev_e}")
            return f"បានបង្កើតសំឡេងជួរ #{seg['seq_index']} រួចរាល់ (Voiced)!"

        def after_replace():
            self._apply_tmp_preview_to_player()
            self._sync_all_views()
            if auto_play:
                self._play_single_line(seg_id)

        self._run_worker(task, after_replace)

    def _show_table_context_menu(self, pos):
        """Right-click menu to bulk-assign voices, merge lines, or delete selected rows."""
        if not self.project_id or self.table.rowCount() == 0:
            return
        selected_rows = sorted(set(idx.row() for idx in self.table.selectedIndexes()))
        if not selected_rows:
            return

        menu = QMenu(self)
        kh = self.lang == "kh"

        # 1. ម៉ឺនុយរងសម្រាប់ប្តូរសំឡេងតួអង្គទាំងអស់ម្តង (Submenu + Direct Items)
        voice_menu = menu.addMenu("🎙 ប្តូរសំឡេងជួរដែលបានរើសទាំងអស់" if kh else "🎙 Set Voice for Selected Rows")
        act_default = voice_menu.addAction(tr(self.lang, "ctx_set_default"))
        act_default.triggered.connect(lambda _, rows=selected_rows: self._bulk_set_voice(rows, ""))
        voice_menu.addSeparator()

        label_field = "label_kh" if kh else "label_en"
        from core.tts_engine import KhmerTTSEngine
        all_profiles = KhmerTTSEngine.get_all_voice_profiles(self.db)

        # Basic voices (Male / Female only)
        for key in ("female", "male"):
            if key in all_profiles:
                act = voice_menu.addAction(all_profiles[key][label_field])
                act.triggered.connect(lambda _, k=key, rows=selected_rows: self._bulk_set_voice(rows, k))

        menu.addSeparator()

        selected_seg_ids = [int(self.table.item(r, 0).text()) for r in selected_rows if self.table.item(r, 0)]
        if selected_seg_ids:
            act_redub_sel = menu.addAction(
                f"🎙️ បង្កើតសំឡេងឡើងវិញ ({len(selected_seg_ids)} ជួរ)" if kh else f"🎙️ Redub Selected ({len(selected_seg_ids)} Rows)"
            )
            act_redub_sel.triggered.connect(lambda: self._run_dub_voice(force_all=True, target_segment_ids=selected_seg_ids))

            act_retrans_sel = menu.addAction(
                f"🌐 បកប្រែឡើងវិញ ({len(selected_seg_ids)} ជួរ)" if kh else f"🌐 Retranslate Selected ({len(selected_seg_ids)} Rows)"
            )
            act_retrans_sel.triggered.connect(lambda: self._run_translate(force_all=True, target_segment_ids=selected_seg_ids))

            menu.addSeparator()

        # 2. បញ្ចូលជួរដែលបានរើសចូលគ្នា (Merge Lines)
        if len(selected_rows) >= 2:
            act_merge = menu.addAction("🔗 បញ្ចូលជួរទាំងនេះជាប្រយោគតែមួយ" if kh else "🔗 Merge Selected Lines")
            act_merge.triggered.connect(lambda: self._merge_selected_rows(selected_rows))

        # 2b. កាត់បំបែកជួរត្រង់ Playhead (Split Line at Current Playhead)
        if len(selected_rows) == 1 and self.table.item(selected_rows[0], 0):
            sid = int(self.table.item(selected_rows[0], 0).text())
            act_split = menu.addAction(
                "✂ កាត់បំបែកជួរត្រង់ម៉ោងវីដេអូបច្ចុប្បន្ន (Split)" if kh
                else "✂ Split Line at Current Playhead"
            )
            act_split.triggered.connect(lambda _, s=sid: self._split_row_at_playhead(s))

        # 2c. តម្រៀបម៉ោងគ្រប់ជួរកុំឲ្យជាន់គ្នា (Fix All Overlapping Timecodes)
        act_fix_ov = menu.addAction(
            "⚡ តម្រៀបម៉ោងគ្រប់ជួរកុំឲ្យជាន់គ្នា (Fix Overlaps)" if kh
            else "⚡ Fix All Overlapping Timecodes"
        )
        act_fix_ov.triggered.connect(self._run_fix_overlaps)

        # 2d. កាត់ប្រយោគវែងៗទាំងអស់ឲ្យនៅខ្លីៗ (Auto-Split All Long Sentences)
        act_auto_split = menu.addAction(
            "✂️ កាត់ប្រយោគវែងៗទាំងអស់ឲ្យនៅខ្លីៗ (Auto-Split Long Sentences)" if kh
            else "✂️ Auto-Split All Long Sentences"
        )
        act_auto_split.triggered.connect(self._run_auto_split_long)

        menu.addSeparator()

        # 3. លុបជួរដែលបានរើស (Delete Rows)
        act_del = menu.addAction("🗑 លុបជួរដែលបានរើស" if kh else "🗑 Delete Selected Rows")
        act_del.triggered.connect(lambda: self._delete_selected_rows(selected_rows))

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _split_row_at_playhead(self, seg_id: int):
        cur_ms = self.video_editor.player.position()
        ok = self.db.split_segment_at_ms(seg_id, cur_ms)
        if ok:
            self._refresh_table()
            segs = self.db.get_segments(self.project_id)
            total_ms = self.video_editor.player.duration() or 60000
            if segs:
                total_ms = max(total_ms, segs[-1]["end_ms"] + 1000)
            self.timeline_tracks.set_data(total_ms, segs)
            self.status_lbl.setText(f"✂ បានកាត់បំបែកជួរត្រង់វិនាទី {cur_ms / 1000.0:.2f}s រួចរាល់!")
        else:
            self.status_lbl.setText("⚠️ សូមរំកិល Playhead វីដេអូឲ្យស្ថិតនៅចន្លោះកណ្តាលនៃជួរនេះជាមុនសិន!")

    def _run_fix_overlaps(self):
        if not self.project_id:
            return
        fixed = self.db.fix_all_overlaps(self.project_id)
        self._refresh_table()
        segs = self.db.get_segments(self.project_id)
        total_ms = self.video_editor.player.duration() or 60000
        if segs:
            total_ms = max(total_ms, segs[-1]["end_ms"] + 1000)
        self.timeline_tracks.set_data(total_ms, segs)
        self.status_lbl.setText(f"⚡ បានតម្រៀបម៉ោងជួរដែលជាន់គ្នាចំនួន {fixed} កន្លែងរួចរាល់!")

    def _run_auto_split_long(self):
        if not self.project_id:
            return
        extra = self.db.auto_split_long_segments(self.project_id, max_chars=12, max_duration_ms=3800)
        self._sync_all_views()
        if extra > 0:
            msg = f"✂️ បានកាត់បំបែកប្រយោគវែងៗបង្កើតបានចំនួន {extra} ជួរខ្លីៗបន្ថែមរួចរាល់!" if self.lang == "kh" else f"✂️ Split long sentences into {extra} additional short lines!"
        else:
            msg = "✅ រាល់ប្រយោគទាំងអស់មានប្រវែងខ្លីល្មមរួចរាល់ហើយ មិនបាច់កាត់បន្ថែមទេ!" if self.lang == "kh" else "✅ All sentences are already short and optimal!"
        self.status_lbl.setText(msg)

    def _bulk_set_voice(self, rows: list, voice_key: str):
        seg_ids = [int(self.table.item(r, 0).text()) for r in rows if self.table.item(r, 0)]
        if not seg_ids:
            return
        with self.db.conn:
            for sid in seg_ids:
                self.db.conn.execute(
                    "UPDATE segments SET voice_override=?, tts_audio_path='', status='Ready' WHERE id=?",
                    (voice_key, sid),
                )
        self._sync_all_views()
        self.status_lbl.setText(
            f"បានប្តូរសំឡេងចំនួន {len(seg_ids)} ជួររួចរាល់! ចុច '៤. បង្កើតសំឡេងខ្មែរ' ដើម្បីផលិតសំឡេងថ្មី។"
        )

    def _merge_selected_rows(self, rows: list):
        seg_ids = [int(self.table.item(r, 0).text()) for r in rows if self.table.item(r, 0)]
        if len(seg_ids) < 2:
            return
        merged_id = self.db.merge_segments(seg_ids)
        self._refresh_table()
        if merged_id:
            self._regenerate_single_line(merged_id, auto_play=False)

    def _delete_selected_rows(self, rows: list):
        seg_ids = [int(self.table.item(r, 0).text()) for r in rows if self.table.item(r, 0)]
        if not seg_ids:
            return
        self.db.delete_segments(seg_ids)
        self._sync_all_views()

    def _on_row_clicked(self, row: int, _col: int):
        if not self.project_id:
            return
        segments = self.db.get_segments(self.project_id)
        if 0 <= row < len(segments):
            start_ms = int(segments[row].get("start_ms") or 0)
            self.video_editor.seek_to_ms(start_ms)
            if hasattr(self, "timeline_tracks"):
                self.timeline_tracks.selected_idx = row
                self.timeline_tracks.set_position(start_ms)

    def _on_voice_changed(self, seg_id: int, voice_code: str):
        self.db.update_segment(seg_id, voice_override=voice_code, status="Ready")
        self._regenerate_single_line(seg_id, auto_play=True)

    def _on_cell_edited(self, item: QTableWidgetItem):
        row = item.row()
        seg_id = int(self.table.item(row, 0).text())
        if item.column() == 1:
            # អនុញ្ញាតឲ្យកែ Timecode ផ្ទាល់ក្នុងតារាង (ឧទាហរណ៍៖ "1.2s - 4.5s" ឬ "1.2s – 4.5s")
            try:
                raw_t = item.text().lower().replace("s", "").replace("–", "-")
                parts = raw_t.split("-")
                new_start = int(float(parts[0].strip()) * 1000)
                new_end = int(float(parts[1].strip()) * 1000)
                if new_end > new_start >= 0:
                    self.db.update_segment(seg_id, start_ms=new_start, end_ms=new_end, status="Ready", tts_audio_path="")
                    state_item = self.table.item(row, 6)
                    if state_item:
                        self.table.blockSignals(True)
                        self._style_state_item(state_item, "Ready")
                        self.table.blockSignals(False)
                    self._sync_timeline_and_preview_only()
            except Exception:
                pass
        elif item.column() == 2:
            self.db.update_segment(seg_id, zh_text=item.text())
            self._sync_timeline_and_preview_only()
        elif item.column() == 3:
            raw_kh = item.text().strip()
            from core.translator import strip_chinese_from_khmer
            new_kh = strip_chinese_from_khmer(raw_kh)
            if new_kh != raw_kh:
                self.table.blockSignals(True)
                item.setText(new_kh)
                self.table.blockSignals(False)
            self.db.update_segment(seg_id, kh_text=new_kh, status="Ready", tts_audio_path="", review_status="OK")
            # Save human-edited natural Khmer into Translation Memory so future runs improve!
            try:
                zh_it = self.table.item(row, 2)
                zh_src = zh_it.text().strip() if zh_it else ""
                vb = self.table.cellWidget(row, 4)
                sp_role = vb.currentText() if isinstance(vb, QComboBox) else ""
                if zh_src and new_kh:
                    from core.translation_memory import TranslationMemory
                    TranslationMemory().save_human_edit(src_text=zh_src, natural_kh=new_kh, speaker_role=sp_role)
            except Exception:
                pass
            state_item = self.table.item(row, 6)
            if state_item:
                self.table.blockSignals(True)
                self._style_state_item(state_item, "Ready")
                self.table.blockSignals(False)
            self._sync_timeline_and_preview_only()
            btn_play = self.table.cellWidget(row, 5)
            if btn_play:
                btn_play.setEnabled(bool(new_kh))

    def _sync_timeline_and_preview_only(self) -> None:
        """Refresh Timeline, VideoPreviewEditor subtitles, buttons & Workflow snapshot without rebuilding Table widgets mid-edit."""
        if not self.project_id:
            return
        segs = self.db.get_segments(self.project_id)
        total_ms = self.video_editor.player.duration() or 60000
        if segs:
            total_ms = max(total_ms, int(segs[-1].get("end_ms") or 0) + 1000)
        if hasattr(self, "timeline_tracks"):
            self.timeline_tracks.set_data(total_ms, segs, clip_markers=getattr(self, "_clip_markers", []))
        if hasattr(self, "video_editor"):
            self.video_editor.set_segments(segs)
        self._update_button_states()
        self._sync_workflow_snapshot()

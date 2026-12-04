import re
from PySide6.QtCore import Qt, QThread, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QMessageBox,
    QFrame,
    QComboBox,
    QLineEdit,
)

from core.api_pool import APIKeyPoolManager
from core.database import Database
from core.free_ai_providers import FREE_AI_PROVIDERS, FreeAIRouter, detect_provider_for_key, get_free_provider


class KeyTestWorker(QThread):
    finished = Signal(bool, str)

    def __init__(self, key: str, base_url: str, provider_id: str = ""):
        super().__init__()
        self.key = key
        self.base_url = base_url
        self.provider_id = provider_id

    def run(self):
        try:
            pid = self.provider_id or detect_provider_for_key(self.key, self.base_url).get("id", "")
            ok, msg = FreeAIRouter.check_provider_health(pid, api_key=self.key, base_url=self.base_url)
            self.finished.emit(ok, msg)
        except Exception as e:
            self.finished.emit(False, f"❌ Connection error: {str(e)[:120]}")


class APIKeyPoolDialog(QDialog):
    """
    Multi-API Key Pool + Built-in Free AI Provider Selector (Pollinations 0-Key / Gemini / Groq / OpenRouter :free / Ollama).
    Includes clickable Get-Free-Key links and automatic 429 rate-limit rotation.
    """

    keys_saved = Signal(str)

    def __init__(self, db: Database, parent=None, lang: str = "kh"):
        super().__init__(parent)
        self.db = db
        self.lang = lang
        self._init_ui()
        self._load_keys()

    def _init_ui(self):
        kh = self.lang == "kh"
        self.setWindowTitle("🔑 Free AI & API Keys Pool (Auto-Rotate)" if kh else "🔑 Free AI & API Keys Pool")
        self.resize(690, 560)
        self.setStyleSheet("""
            QDialog {
                background-color: #0F172A;
                color: #F8FAFC;
                font-family: 'Poppins', 'Khmer OS Battambang', 'Segoe UI';
            }
            QLabel { color: #E2E8F0; font-size: 12px; }
            QComboBox, QLineEdit {
                background: #1E293B;
                border: 1px solid #475569;
                border-radius: 6px;
                padding: 6px 10px;
                color: #F8FAFC;
                font-size: 12px;
            }
            QComboBox QAbstractItemView {
                background: #1E293B;
                color: #F8FAFC;
                selection-background-color: #0284C7;
            }
            QPlainTextEdit {
                background: #1E293B;
                border: 1px solid #475569;
                border-radius: 8px;
                padding: 10px;
                color: #F8FAFC;
                font-family: 'Consolas', 'Courier New', monospace;
                font-size: 13px;
                line-height: 1.5;
            }
            QPlainTextEdit:focus, QComboBox:focus, QLineEdit:focus { border: 1px solid #38BDF8; }
            QPushButton {
                background: #1E293B;
                border: 1px solid #475569;
                border-radius: 6px;
                padding: 7px 14px;
                color: #F8FAFC;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover { background: #334155; border-color: #64748B; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        # Header Frame + 1-Click Zero-Key Free AI CTA
        hdr_frame = QFrame()
        hdr_frame.setStyleSheet("background: #1E293B; border: 1px solid #334155; border-radius: 8px; padding: 10px;")
        hdr_layout = QVBoxLayout(hdr_frame)
        hdr_layout.setContentsMargins(4, 4, 4, 4)
        hdr_layout.setSpacing(6)

        hdr_top = QHBoxLayout()
        lbl_title = QLabel(
            "🔑 Free AI API & Multi-Key Auto-Rotate" if not kh
            else "🔑 ប្រព័ន្ធ Free AI API & API Keys Pool (ប្រើបានគ្រប់មុខងារឥតគិតថ្លៃ)"
        )
        lbl_title.setStyleSheet("font-size: 14.5px; font-weight: 800; color: #38BDF8;")
        hdr_top.addWidget(lbl_title, 1)

        self.btn_zero_key_free = QPushButton("🌸 Use 0-Key Free AI Now" if not kh else "🌸 ប្រើ Free AI ឥតគិតថ្លៃភ្លាម (0-Key)")
        self.btn_zero_key_free.setStyleSheet("background: #7C3AED; color: #FFFFFF; border-color: #A78BFA; font-weight: 700;")
        self.btn_zero_key_free.setToolTip("Activates Pollinations Free AI across Translate, Multi-Pass, Recap & Social Captions with ZERO API key!")
        self.btn_zero_key_free.clicked.connect(self._activate_zero_key_free_ai)
        hdr_top.addWidget(self.btn_zero_key_free)
        hdr_layout.addLayout(hdr_top)

        lbl_desc = QLabel(
            "អ្នកអាចប្រើ Pollinations Free AI (មិនបាច់មាន Key) ឬបញ្ចូល Free API Keys ពី Gemini / Groq / OpenRouter :free / Cerebras។ "
            "ចុចប៊ូតុង 'Get Free Key' ខាងក្រោមដើម្បីបើកតំណភ្ជាប់យក Key ឥតគិតថ្លៃ។"
            if kh else
            "Use Pollinations Zero-Key Free AI out of the box, or paste Free/Pro keys (Gemini, Groq, OpenRouter :free, Cerebras) for auto-failover."
        )
        lbl_desc.setWordWrap(True)
        lbl_desc.setStyleSheet("font-size: 11px; color: #94A3B8;")
        hdr_layout.addWidget(lbl_desc)
        layout.addWidget(hdr_frame)

        # Provider Preset + Model + Direct Clickable Link Row
        prov_frame = QFrame()
        prov_frame.setStyleSheet("background: #131C2E; border: 1px solid #2A3852; border-radius: 8px; padding: 8px;")
        pv_lay = QVBoxLayout(prov_frame)
        pv_lay.setContentsMargins(6, 4, 6, 4)
        pv_lay.setSpacing(6)

        row_p = QHBoxLayout()
        row_p.addWidget(QLabel("Provider:"))
        self.combo_provider = QComboBox()
        for p in FREE_AI_PROVIDERS:
            self.combo_provider.addItem(p["name"], p["id"])
        self.combo_provider.currentIndexChanged.connect(self._on_provider_selected)
        row_p.addWidget(self.combo_provider, 2)

        row_p.addWidget(QLabel("Model:"))
        self.combo_model = QComboBox()
        self.combo_model.setEditable(True)
        row_p.addWidget(self.combo_model, 1)
        pv_lay.addLayout(row_p)

        row_u = QHBoxLayout()
        row_u.addWidget(QLabel("Base URL:"))
        self.edit_base_url = QLineEdit()
        self.edit_base_url.setPlaceholderText("https://text.pollinations.ai/openai or https://generativelanguage.googleapis.com/v1beta/openai/")
        row_u.addWidget(self.edit_base_url, 1)

        self.btn_get_key_link = QPushButton("🔗 Get Free Key / Docs")
        self.btn_get_key_link.setStyleSheet("background: #0F2E4D; color: #38BDF8; border-color: #0284C7;")
        self.btn_get_key_link.clicked.connect(self._open_provider_signup_link)
        row_u.addWidget(self.btn_get_key_link)
        pv_lay.addLayout(row_u)

        self.lbl_provider_link = QLabel("")
        self.lbl_provider_link.setOpenExternalLinks(True)
        self.lbl_provider_link.setStyleSheet("font-size: 11px; color: #7DD3FC;")
        pv_lay.addWidget(self.lbl_provider_link)
        layout.addWidget(prov_frame)

        # Text Area for Keys
        lbl_box = QLabel("API Keys Pool (១ បន្ទាត់ = ១ Key • ទុកទទេសម្រាប់ 0-Key Free AI)៖" if kh else "API Keys List (1 key per line, optional for Zero-Key Free AI):")
        lbl_box.setStyleSheet("font-weight: 700; color: #F1F5F9;")
        layout.addWidget(lbl_box)

        self.txt_keys = QPlainTextEdit()
        self.txt_keys.setPlaceholderText(
            "AIzaSy... (Google Gemini Free)\ngsk_... (Groq Free)\nsk-or-v1-... (OpenRouter :free)\n(Or leave empty for 0-Key Pollinations Free AI)"
        )
        self.txt_keys.textChanged.connect(self._update_counter)
        layout.addWidget(self.txt_keys, 1)

        self.lbl_stats = QLabel("")
        self.lbl_stats.setStyleSheet("color: #10B981; font-weight: 600; font-size: 12px;")
        layout.addWidget(self.lbl_stats)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_test = QPushButton("⚡ សាកល្បង / Test Provider" if kh else "⚡ Test Provider / Key")
        self.btn_test.clicked.connect(self._test_first_key)
        btn_row.addWidget(self.btn_test)
        btn_row.addStretch()

        btn_cancel = QPushButton("បោះបង់ (Cancel)" if kh else "Cancel")
        btn_cancel.clicked.connect(self.reject)

        btn_save = QPushButton("💾 រក្សាទុក & អនុវត្ត (Save)" if kh else "💾 Save & Apply")
        btn_save.setStyleSheet("background-color: #059669; color: white; font-weight: 700;")
        btn_save.clicked.connect(self._save_keys)

        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

    def _on_provider_selected(self, *_args):
        pid = self.combo_provider.currentData()
        p = get_free_provider(str(pid or ""))
        if not p:
            return
        self.edit_base_url.setText(p["base_url"])
        self.combo_model.clear()
        self.combo_model.addItems(p["models"])
        self.combo_model.setCurrentText(p["default_model"])
        link = p.get("signup_url") or p.get("docs_url") or ""
        desc = p.get("description", "")
        if link:
            self.lbl_provider_link.setText(f"{desc} — <a style='color:#38BDF8;' href='{link}'>{link}</a>")
        else:
            self.lbl_provider_link.setText(desc)
        self._update_counter()

    def _open_provider_signup_link(self):
        pid = self.combo_provider.currentData()
        p = get_free_provider(str(pid or ""))
        url = (p or {}).get("signup_url") or (p or {}).get("docs_url") or "https://aistudio.google.com/apikey"
        QDesktopServices.openUrl(QUrl(url))

    def _activate_zero_key_free_ai(self):
        idx = self.combo_provider.findData("pollinations-free")
        if idx >= 0:
            self.combo_provider.setCurrentIndex(idx)
        self.edit_base_url.setText("https://text.pollinations.ai/openai")
        self.combo_model.setCurrentText("openai")
        self.txt_keys.clear()
        self.db.set_setting("api_url", "https://text.pollinations.ai/openai")
        self.db.set_setting("model", "openai")
        self.db.set_setting("api_key", "")
        self.keys_saved.emit("")
        self.lbl_stats.setText("✅ Pollinations Zero-Key Free AI Activated! Works across ALL functions without any API key.")
        self.lbl_stats.setStyleSheet("color: #A78BFA; font-weight: 700;")

    def _load_keys(self):
        saved_key = self.db.get_setting("api_key", "").strip()
        saved_url = self.db.get_setting("api_url", "").strip()
        saved_model = self.db.get_setting("model", "").strip()

        if saved_key:
            tokens = re.split(r"[\r\n,;]+", saved_key)
            clean_lines = [t.strip() for t in tokens if t.strip()]
            self.txt_keys.setPlainText("\n".join(clean_lines))

        det = detect_provider_for_key(saved_key, saved_url, saved_model)
        idx = self.combo_provider.findData(det.get("id"))
        self.combo_provider.blockSignals(True)
        if idx >= 0:
            self.combo_provider.setCurrentIndex(idx)
        self.combo_provider.blockSignals(False)
        self._on_provider_selected()
        if saved_url:
            self.edit_base_url.setText(saved_url)
        if saved_model:
            self.combo_model.setCurrentText(saved_model)
        self._update_counter()

    def _update_counter(self):
        kh = self.lang == "kh"
        text = self.txt_keys.toPlainText().strip()
        pool = APIKeyPoolManager(text)
        count = pool.total_count
        pid = str(self.combo_provider.currentData() or "")
        p = get_free_provider(pid)
        if count == 0:
            if p and not p.get("requires_key", True):
                self.lbl_stats.setText(f"✅ {p['short_name']} មិនត្រូវការ API Key ទេ (Zero-Key Ready!)" if kh else f"✅ {p['short_name']} ready with 0 keys!")
                self.lbl_stats.setStyleSheet("color: #10B981; font-weight: 700;")
            else:
                self.lbl_stats.setText("⚠️ មិនទាន់មាន Key ទេ — អាចប្រើ 0-Key Free AI ឬបិទភ្ជាប់ Key ឥតគិតថ្លៃខាងលើ" if kh else "⚠️ No keys entered (Zero-Key Free AI still works)")
                self.lbl_stats.setStyleSheet("color: #F59E0B;")
        elif count == 1:
            self.lbl_stats.setText("🔑 មាន 1 API Key សកម្ម (អាចថែម Key ច្រើនដើម្បី Rotate ពេលអស់ Quota)" if kh else "🔑 1 active API Key")
            self.lbl_stats.setStyleSheet("color: #38BDF8;")
        else:
            self.lbl_stats.setText(f"🎉 មាន {count} API Keys ក្នុង Pool! (Auto-Failover Ready)" if kh else f"🎉 {count} API Keys in Pool (Auto-Failover Ready)")
            self.lbl_stats.setStyleSheet("color: #10B981; font-weight: 700;")

    def _test_first_key(self):
        kh = self.lang == "kh"
        text = self.txt_keys.toPlainText().strip()
        pool = APIKeyPoolManager(text)
        first_key = pool.get_active_key()
        pid = str(self.combo_provider.currentData() or "")
        p = get_free_provider(pid)
        if not first_key and (p and p.get("requires_key", True)):
            QMessageBox.warning(self, "Test Key", "សូមបញ្ចូល API Key យ៉ាងហោចណាស់មួយ ឬជ្រើស Pollinations Free AI!" if kh else "Please enter a key or select Zero-Key Free AI!")
            return

        base_url = self.edit_base_url.text().strip() or self.db.get_setting("api_url", "https://text.pollinations.ai/openai")
        self.btn_test.setEnabled(False)
        self.lbl_stats.setText("⏳ កំពុងតេស្តសាកល្បង..." if kh else "⏳ Testing provider...")
        self.lbl_stats.setStyleSheet("color: #F59E0B;")

        self._tester = KeyTestWorker(first_key, base_url, provider_id=pid)
        self._tester.finished.connect(self._on_test_finished)
        self._tester.start()

    def _on_test_finished(self, ok: bool, msg: str):
        self.btn_test.setEnabled(True)
        self.lbl_stats.setText(msg)
        self.lbl_stats.setStyleSheet("color: #10B981; font-weight: 700;" if ok else "color: #EF4444; font-weight: 700;")

    def _save_keys(self):
        kh = self.lang == "kh"
        text = self.txt_keys.toPlainText().strip()
        pool = APIKeyPoolManager(text)
        all_keys = pool.get_all_keys()
        saved_str = "\n".join(all_keys)
        base_url = self.edit_base_url.text().strip()
        model = self.combo_model.currentText().strip()

        self.db.set_setting("api_key", saved_str)
        if base_url:
            self.db.set_setting("api_url", base_url)
        if model:
            self.db.set_setting("model", model)
        self.keys_saved.emit(saved_str)

        count = len(all_keys)
        QMessageBox.information(
            self,
            "Saved" if not kh else "ជោគជ័យ",
            (
                f"បានរក្សាទុក Provider ({model or 'free-ai'}) និង {count} API Keys ជោគជ័យ!"
                if kh else
                f"Saved provider ({model or 'free-ai'}) and {count} API keys successfully!"
            ),
        )
        self.accept()

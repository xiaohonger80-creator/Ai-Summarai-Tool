from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QLineEdit, QComboBox, QDoubleSpinBox,
    QDialogButtonBox, QVBoxLayout, QHBoxLayout, QPushButton, QLabel
)
from core.database import Database
from core.tts_engine import KhmerTTSEngine
from core.free_ai_providers import FREE_AI_PROVIDERS, get_free_provider, detect_provider_for_key


class SettingsDialog(QDialog):
    """Advanced settings dialog for Free AI Providers, API keys, Local Ollama URL, Voice & OCR crop box config."""

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Studio Configuration — 100% Free Built-In AI")
        self.resize(560, 320)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        saved_api_url = self.db.get_setting("api_url", "built-in-smart")
        saved_key = ""
        saved_model = self.db.get_setting("model", "built-in-smart")
        if not saved_model or not saved_model.strip():
            saved_model = "google-free" if saved_api_url.lower() == "google-free" else "built-in-smart"

        built_in_only = [p for p in FREE_AI_PROVIDERS if not p.get("requires_key", True)]
        self.provider_combo = QComboBox()
        for p in built_in_only:
            self.provider_combo.addItem(p["name"], p["id"])
        det = detect_provider_for_key("", saved_api_url, saved_model)
        p_idx = self.provider_combo.findData(det.get("id"))
        self.provider_combo.setCurrentIndex(p_idx if p_idx >= 0 else 0)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)

        self.btn_get_key = QPushButton("🔗 Docs")
        self.btn_get_key.setVisible(False)
        prov_row = QHBoxLayout()
        prov_row.addWidget(self.provider_combo, 1)
        form.addRow("Built-In Free AI:", prov_row)

        self.api_url_input = QLineEdit(saved_api_url)
        self.api_url_input.setVisible(False)
        self.api_key_input = QLineEdit(saved_key)
        self.api_key_input.setVisible(False)

        self.model_input = QComboBox()
        self.model_input.setEditable(True)
        self.model_input.setInsertPolicy(QComboBox.NoInsert)
        self.model_input.setStyleSheet("""
            QComboBox {
                background: #161920;
                border: 1.5px solid #343B4C;
                border-radius: 6px;
                padding: 3px 28px 3px 10px;
                color: #F4F6FB;
                font-size: 11.5px;
                font-weight: 600;
            }
            QComboBox:focus, QComboBox:hover { border-color: #00E5FF; }
            QComboBox QAbstractItemView {
                background: #161920;
                color: #F4F6FB;
                selection-background-color: #00E5FF;
                selection-color: #0B0D10;
                border: 1px solid #343B4C;
                outline: none;
                padding: 4px;
            }
        """)

        models = [
            ("✨ built-in-smart (Built-In Smart AI — Auto Ollama + Pollinations + 7 Mirrors + 5 Experts)", "built-in-smart"),
            ("🌸 openai (Built-In Pollinations 0-Key Free AI — Works for ALL Functions)", "openai"),
            ("🌐 google-free (Built-In 7-Mirror Free Translator — No Key Needed)", "google-free"),
            ("🦙 qwen2.5:7b (Built-In Local Ollama Offline ZH->KH)", "qwen2.5:7b"),
            ("🦙 qwen2.5:3b (Lightweight Local Ollama)", "qwen2.5:3b"),
            ("🦙 qwen2.5:14b (High Accuracy Local Ollama)", "qwen2.5:14b"),
            ("💎 gemma2:9b (Google Local Ollama)", "gemma2:9b"),
        ]
        for label, mid in models:
            self.model_input.addItem(label, mid)

        matched_idx = -1
        for i in range(self.model_input.count()):
            if self.model_input.itemData(i) == saved_model:
                matched_idx = i
                break
        if matched_idx >= 0:
            self.model_input.setCurrentIndex(matched_idx)
        else:
            self.model_input.insertItem(0, f"⚙️ {saved_model} (Custom / Saved)", saved_model)
            self.model_input.setCurrentIndex(0)

        self.voice_combo = QComboBox()
        self.voice_combo.addItems(list(KhmerTTSEngine.VOICES.keys()))
        saved_voice = self.db.get_setting("default_voice", "Female (Sreymom)")
        idx = self.voice_combo.findText(saved_voice)
        if idx >= 0:
            self.voice_combo.setCurrentIndex(idx)

        self.crop_spin = QDoubleSpinBox()
        self.crop_spin.setRange(0.10, 0.50)
        self.crop_spin.setSingleStep(0.02)
        self.crop_spin.setValue(float(self.db.get_setting("ocr_crop_ratio", "0.22")))

        self.bgm_spin = QDoubleSpinBox()
        self.bgm_spin.setRange(0.0, 1.0)
        self.bgm_spin.setSingleStep(0.05)
        self.bgm_spin.setValue(float(self.db.get_setting("bgm_volume", "0.25")))

        self.lbl_free_link_hint = QLabel("")
        self.lbl_free_link_hint.setOpenExternalLinks(True)
        self.lbl_free_link_hint.setStyleSheet("font-size: 11px; color: #38BDF8;")
        self._refresh_link_hint()

        form.addRow("Built-In Model:", self.model_input)
        form.addRow("Engine Info:", self.lbl_free_link_hint)
        form.addRow("Default Khmer Voice:", self.voice_combo)
        form.addRow("OCR Bottom Crop Ratio:", self.crop_spin)
        form.addRow("Original BGM Duck Volume:", self.bgm_spin)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_provider_changed(self, *_args):
        p = get_free_provider(str(self.provider_combo.currentData() or ""))
        if not p:
            return
        self.api_url_input.setText(p["base_url"])
        dm = p["default_model"]
        found = False
        for i in range(self.model_input.count()):
            if self.model_input.itemData(i) == dm:
                self.model_input.setCurrentIndex(i)
                found = True
                break
        if not found:
            self.model_input.setCurrentText(dm)
        self._refresh_link_hint()

    def _refresh_link_hint(self):
        p = get_free_provider(str(self.provider_combo.currentData() or ""))
        url = (p or {}).get("signup_url") or ""
        desc = (p or {}).get("description") or ""
        if url:
            self.lbl_free_link_hint.setText(f"<a style='color:#38BDF8;' href='{url}'>{url}</a> — {desc[:75]}")
        else:
            self.lbl_free_link_hint.setText(desc)

    def _open_signup_link(self):
        p = get_free_provider(str(self.provider_combo.currentData() or ""))
        url = (p or {}).get("signup_url") or "https://pollinations.ai/"
        QDesktopServices.openUrl(QUrl(url))

    def _save(self):
        self.db.set_setting("api_url", self.api_url_input.text().strip())
        self.db.set_setting("api_key", self.api_key_input.text().strip())
        cur_txt = self.model_input.currentText().strip()
        cur_idx = self.model_input.currentIndex()
        mid = None
        if cur_idx >= 0 and cur_txt == self.model_input.itemText(cur_idx):
            mid = self.model_input.itemData(cur_idx)
        if not mid:
            mid = cur_txt.split()[0].strip() if cur_txt else ("google-free" if self.api_url_input.text().strip().lower() == "google-free" else "openai")
        self.db.set_setting("model", str(mid))
        self.db.set_setting("default_voice", self.voice_combo.currentText())
        self.db.set_setting("ocr_crop_ratio", f"{self.crop_spin.value():.2f}")
        self.db.set_setting("bgm_volume", f"{self.bgm_spin.value():.2f}")
        self.accept()

# -*- coding: utf-8 -*-
"""
ui/dialogs/deep_diagnostic_dialog.py
Built-In End-to-End Deep Scan-to-Export Self-Test & Check/Edit Alert Studio.

Lets the user run an automated start-to-export diagnostic directly inside the tool:
  - Tests Startup Hardware/FFmpeg/DB -> Free AI -> Video Scan (ASR+OCR+VAD)
    -> Multi-Pass Translate -> Parallel Dub -> Subtitle Over Mask + Loop Watermark
    -> Export MP4 Pixel Proof & QA Reports
  - Pops up explicit SUCCESS or ERROR alert dialog
  - Provides 1-click "🔧 Check & Edit" buttons per stage to jump directly to fixes
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox,
    QProgressBar, QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox,
    QFrame
)

from core.deep_diagnostic import DeepToolDiagnostic


class _DeepDiagWorker(QThread):
    stage_update = Signal(int, dict)
    finished_report = Signal(dict)

    def __init__(self, db: Any = None, test_live_network: bool = False):
        super().__init__()
        self.db = db
        self.test_live_network = test_live_network
        self.cancel_event = threading.Event()

    def run(self):
        report = DeepToolDiagnostic.run_full_scan_to_export(
            db=self.db,
            progress_cb=lambda pct, rec: self.stage_update.emit(int(pct), dict(rec)),
            cancel_event=self.cancel_event,
            keep_temp=False,
            test_live_network=self.test_live_network,
        )
        self.finished_report.emit(report)


class DeepDiagnosticDialog(QDialog):
    """
    Interactive Start-to-Export Self-Test Dialog giving Success/Error Alerts and 1-Click Check & Edit actions.
    """

    edit_action_requested = Signal(str)

    def __init__(
        self,
        db: Any = None,
        action_handler: Optional[Callable[[str], None]] = None,
        auto_start: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.action_handler = action_handler
        self._worker: Optional[_DeepDiagWorker] = None
        self._last_report: Optional[Dict[str, Any]] = None

        self.setWindowTitle("🧪 Deep End-to-End Tool Diagnostic (Start -> Scan -> Dub -> Export)")
        self.resize(960, 560)
        self.setStyleSheet("""
            QDialog { background-color: #0B0E14; color: #F1F5F9; font-family: 'Segoe UI', 'Kantumruy Pro', sans-serif; }
            QTableWidget { background: #111622; alternate-background-color: #161C2C; gridline-color: #242D42; color: #F8FAFC; border: 1px solid #263148; border-radius: 6px; font-size: 11.5px; }
            QHeaderView::section { background: #161E2E; color: #94A3B8; padding: 6px; border: none; border-bottom: 1px solid #2A344D; font-weight: 700; }
            QPushButton { background: #1E293B; color: #F1F5F9; border: 1px solid #475569; border-radius: 6px; padding: 5px 12px; font-weight: 700; font-size: 11.5px; }
            QPushButton:hover { background: #334155; border-color: #38BDF8; }
            QProgressBar { background: #141B29; border: 1px solid #2A344D; border-radius: 6px; text-align: center; color: #FFFFFF; font-weight: 700; height: 20px; }
            QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #06B6D4, stop:1 #10B981); border-radius: 5px; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        hdr = QFrame()
        hdr.setStyleSheet("background: #131926; border: 1px solid #26324B; border-radius: 8px; padding: 8px;")
        hv = QVBoxLayout(hdr)
        hv.setContentsMargins(8, 6, 8, 6)
        lbl_t = QLabel("🧪 Deep Start-to-Export Diagnostic Scanner & Alert Center")
        lbl_t.setStyleSheet("font-size: 15px; font-weight: 800; color: #38BDF8; border: none;")
        lbl_d = QLabel(
            "Tests every step end-to-end (Hardware/FFmpeg -> Free AI -> Scan ASR/OCR/VAD -> Translate -> Parallel Dub -> Subtitle Over Mask + L-R/T-B Watermark -> MP4 Export). "
            "Gives clear Success/Error alerts and 1-click Check & Edit links."
        )
        lbl_d.setWordWrap(True)
        lbl_d.setStyleSheet("font-size: 11px; color: #94A3B8; border: none;")
        hv.addWidget(lbl_t)
        hv.addWidget(lbl_d)
        layout.addWidget(hdr)

        ctrl_row = QHBoxLayout()
        self.chk_live_net = QCheckBox("Also test live Free AI internet connectivity (Pollinations)")
        self.chk_live_net.setChecked(True)
        self.chk_live_net.setStyleSheet("color: #CBD5E1; font-size: 11.5px;")
        ctrl_row.addWidget(self.chk_live_net, 1)

        self.btn_start = QPushButton("▶ Run Full Scan-to-Export Test")
        self.btn_start.setStyleSheet("background: #059669; color: #FFFFFF; border-color: #34D399; padding: 6px 16px;")
        self.btn_start.clicked.connect(self.start_diagnostic)
        ctrl_row.addWidget(self.btn_start)

        self.btn_stop = QPushButton("⏹ Stop")
        self.btn_stop.setEnabled(False)
        self.btn_stop.setStyleSheet("background: #7F1D1D; color: #FFFFFF; border-color: #EF4444;")
        self.btn_stop.clicked.connect(self._stop_diagnostic)
        ctrl_row.addWidget(self.btn_stop)
        layout.addLayout(ctrl_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        layout.addWidget(self.progress)

        self.lbl_banner = QLabel("Ready — Click 'Run Full Scan-to-Export Test' to verify all modules.")
        self.lbl_banner.setWordWrap(True)
        self.lbl_banner.setStyleSheet("background: #141A26; border: 1px solid #2A344D; border-radius: 6px; padding: 8px; color: #CBD5E1; font-weight: 600;")
        layout.addWidget(self.lbl_banner)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Status", "Pipeline Stage", "Diagnostic Output", "Check / Edit"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        layout.addWidget(self.table, 1)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.close)
        foot.addWidget(btn_close)
        layout.addLayout(foot)

        if auto_start:
            self.start_diagnostic()

    def start_diagnostic(self):
        if self._worker and self._worker.isRunning():
            return
        self.table.setRowCount(0)
        self.progress.setValue(4)
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.lbl_banner.setText("⏳ Running end-to-end Scan -> Translate -> Dub -> Layer/Watermark -> Export check...")
        self.lbl_banner.setStyleSheet("background: #0F2936; border: 1px solid #0284C7; border-radius: 6px; padding: 8px; color: #38BDF8; font-weight: 700;")

        self._worker = _DeepDiagWorker(db=self.db, test_live_network=self.chk_live_net.isChecked())
        self._worker.stage_update.connect(self._on_stage_update)
        self._worker.finished_report.connect(self._on_finished)
        self._worker.start()

    def _stop_diagnostic(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel_event.set()
            self.btn_stop.setEnabled(False)
            self.lbl_banner.setText("⏹ Stopping diagnostic safely...")

    def _trigger_edit_action(self, action_key: str):
        self.edit_action_requested.emit(action_key)
        if self.action_handler:
            self.action_handler(action_key)

    def _on_stage_update(self, pct: int, rec: Dict[str, Any]):
        self.progress.setValue(max(0, min(100, int(pct))))
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setRowHeight(r, 38)

        st = rec.get("status", "PASS")
        if st == "PASS":
            st_lbl, st_col = "✅ PASS", "#10B981"
        elif st == "WARN":
            st_lbl, st_col = "⚠️ WARN", "#F59E0B"
        else:
            st_lbl, st_col = "❌ ERROR", "#EF4444"

        it_st = QTableWidgetItem(st_lbl)
        it_st.setForeground(QColor(st_col))
        it_name = QTableWidgetItem(str(rec.get("name", "")))
        it_msg = QTableWidgetItem(str(rec.get("message", "")))

        self.table.setItem(r, 0, it_st)
        self.table.setItem(r, 1, it_name)
        self.table.setItem(r, 2, it_msg)

        act = str(rec.get("edit_action") or "").strip()
        if act:
            labels = {
                "open_setup": "🔧 Check Setup",
                "open_api_keys": "🔧 Edit Free AI / Keys",
                "open_settings": "🔧 Edit Scan Settings",
                "open_logo_watermark": "🔧 Edit Mask & Watermark",
                "open_export": "🔧 Open Export Studio",
            }
            btn = QPushButton(labels.get(act, "🔧 Check & Edit"))
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _=False, k=act: self._trigger_edit_action(k))
            self.table.setCellWidget(r, 3, btn)
        else:
            self.table.setItem(r, 3, QTableWidgetItem("—"))

    def _on_finished(self, report: Dict[str, Any]):
        self._last_report = report
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.progress.setValue(100)

        ok = bool(report.get("overall_ok"))
        title = report.get("alert_title", "Diagnostic Result")
        msg = report.get("alert_message", "")
        self.lbl_banner.setText(f"{title}\n{msg}")
        if ok:
            self.lbl_banner.setStyleSheet("background: #0D2D22; border: 1px solid #10B981; border-radius: 6px; padding: 8px; color: #34D399; font-weight: 700;")
            QMessageBox.information(self, title, msg)
        else:
            self.lbl_banner.setStyleSheet("background: #331419; border: 1px solid #EF4444; border-radius: 6px; padding: 8px; color: #FCA5A5; font-weight: 700;")
            QMessageBox.critical(self, title, msg)

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            self._worker.cancel_event.set()
            self._worker.wait(1500)
        super().closeEvent(event)

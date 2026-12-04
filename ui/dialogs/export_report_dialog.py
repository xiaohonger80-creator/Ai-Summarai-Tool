# -*- coding: utf-8 -*-
"""
ui/dialogs/export_report_dialog.py
Clean 3-color PySide6 dialog showing Export telemetry, hardware/encoder used,
ffprobe metadata, and automatic Preview-vs-Export SSIM/audio parity verification results.
"""

from __future__ import annotations

from typing import Any, Dict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
)


class ExportReportDialog(QDialog):
    """Displays encoder, elapsed time, ffprobe info, and SSIM parity checks."""

    def __init__(self, export_info: Dict[str, Any], parity_report: Dict[str, Any] = None, parent=None):
        super().__init__(parent)
        self.export_info = dict(export_info or {})
        self.parity_report = dict(parity_report or {})
        self.setWindowTitle("📊 Export & Parity Verification Report")
        self.resize(760, 520)
        # Strict 3-color Studio palette (#0F1117 base, #161922 cards, #2563EB accent)
        self.setStyleSheet(
            "QDialog { background:#0F1117; color:#F1F5F9; }"
            "QLabel { color:#F1F5F9; }"
            "QTableWidget, QPlainTextEdit { background:#161922; color:#F1F5F9; border:1px solid #2A3142; border-radius:6px; }"
            "QHeaderView::section { background:#161922; color:#94A3B8; padding:6px; font-weight:700; border:1px solid #2A3142; }"
            "QPushButton { background:#161922; color:#F1F5F9; border:1px solid #2A3142; border-radius:6px; padding:6px 14px; font-weight:600; }"
            "QPushButton:hover { border-color:#2563EB; }"
        )
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        enc = self.export_info.get("encoder", "unknown")
        prof = self.export_info.get("profile", "auto")
        elapsed = self.export_info.get("elapsed_sec", 0.0)
        chunks = self.export_info.get("chunks", 1)

        head = QLabel(f"✅ Encoder: {enc}   |   Profile: {prof}   |   Chunks: {chunks}   |   Time: {elapsed:.2f}s")
        head.setStyleSheet("font-size:13px; font-weight:700; color:#F1F5F9; background:#161922; padding:8px; border-radius:6px; border:1px solid #2A3142;")
        lay.addWidget(head)

        if self.parity_report:
            ok = bool(self.parity_report.get("ok", False))
            status_lbl = QLabel(
                f"{'🟢 PARITY PASS' if ok else '⚠️ PARITY ALERT'}  —  "
                f"Min SSIM: {self.parity_report.get('min_ssim', 0.0):.4f} (Target >= {self.parity_report.get('ssim_threshold', 0.98):.2f})  |  "
                f"Res: {self.parity_report.get('resolution', '?')}  |  "
                f"FPS: {self.parity_report.get('fps', 0)}  |  "
                f"Audio: {self.parity_report.get('audio_sample_rate', 0)} Hz  |  "
                f"Dur Δ: {self.parity_report.get('duration_diff_ms', 0)} ms"
            )
            status_lbl.setStyleSheet(
                f"font-size:12px; font-weight:700; padding:8px; border-radius:6px; "
                f"background:#161922; color:{'#3B82F6' if ok else '#F87171'}; border:1px solid #2A3142;"
            )
            lay.addWidget(status_lbl)

            checks = self.parity_report.get("frame_checks", []) or []
            tbl = QTableWidget(len(checks), 4)
            tbl.setHorizontalHeaderLabels(["Timestamp (ms)", "Subtitle Region SSIM", "Subtitle PSNR (dB)", "Full-Frame SSIM"])
            tbl.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            for idx, row in enumerate(checks):
                tbl.setItem(idx, 0, QTableWidgetItem(str(row.get("timestamp_ms", 0))))
                tbl.setItem(idx, 1, QTableWidgetItem(f"{row.get('sub_ssim', 0.0):.5f}"))
                tbl.setItem(idx, 2, QTableWidgetItem(f"{row.get('sub_psnr', 0.0):.2f}"))
                tbl.setItem(idx, 3, QTableWidgetItem(f"{row.get('full_ssim', 0.0):.5f}"))
            lay.addWidget(tbl, 1)

        cmd_txt = str(self.export_info.get("command") or "")
        if cmd_txt:
            lay.addWidget(QLabel("Sanitized FFmpeg Command:"))
            box = QPlainTextEdit(cmd_txt)
            box.setReadOnly(True)
            box.setMaximumHeight(95)
            lay.addWidget(box)

        bot = QHBoxLayout()
        bot.addStretch()
        btn_ok = QPushButton("OK")
        btn_ok.setStyleSheet("background:#2563EB; color:#FFFFFF; border:none; padding:7px 20px; border-radius:6px; font-weight:700;")
        btn_ok.clicked.connect(self.accept)
        bot.addWidget(btn_ok)
        lay.addLayout(bot)

# -*- coding: utf-8 -*-
"""
ui/dialogs/review_dialog.py
Flowchart 2 Step 8 & Flowchart 3 Phase 3 Step 12:
Quick Native-Speaker Human Review, Inline Edit -> Translation Memory Capture,
Selective Re-Dub of Edited/Flagged Lines, & Export (JSON / CSV / HTML Preview / UTF-8 SRT).
"""

from __future__ import annotations

import os
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QBrush, QFont
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QComboBox,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QMessageBox, QFileDialog
)

from core.dubbing_reports import DubbingReporter
from core.translation_memory import TranslationMemory
from core.srt_handler import SRTHandler


class DubbingReviewDialog(QDialog):
    """
    Side-by-side Human Review Studio highlighting low critic score (< 8),
    `NEEDS REVIEW` (STT verification mismatch), and `TIMING REVIEW` lines.
    Edits save immediately into Translation Memory so future runs improve automatically.
    """

    def __init__(
        self,
        db: Any,
        project_id: int,
        video_path: str = "",
        reports_dir: str = "",
        redub_segments_cb: Optional[Callable[[List[int]], None]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.project_id = int(project_id)
        self.video_path = video_path
        self.reports_dir = Path(reports_dir or f"data/workspace/proj_{self.project_id}/reports")
        self.redub_segments_cb = redub_segments_cb
        self.tm = TranslationMemory()
        self._edited_ids: set[int] = set()
        self._loading = False
        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_out)

        self.setWindowTitle("Ai Summarai — Human Review, Translation Memory & Dubbing QA Reports")
        self.resize(1220, 720)
        self.setStyleSheet(
            "QDialog { background:#0F1117; color:#F1F5F9; }"
            "QTableWidget { background:#141821; color:#F1F5F9; gridline-color:#262C3A; }"
            "QHeaderView::section { background:#1B202C; color:#CBD5E1; padding:6px; font-weight:700; border:1px solid #262C3A; }"
            "QPushButton { background:#1E2430; color:#F1F5F9; border:1px solid #334155; border-radius:6px; padding:6px 12px; font-weight:600; }"
            "QPushButton:hover { border-color:#38BDF8; color:#38BDF8; }"
            "QComboBox { background:#181C24; color:#F1F5F9; border:1px solid #334155; border-radius:6px; padding:4px 8px; }"
        )

        self._build_ui()
        self._load_rows()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.lbl_summary = QLabel("Loading QA metrics...")
        self.lbl_summary.setStyleSheet("font-size:12.5px; font-weight:700; color:#E2E8F0;")
        top.addWidget(self.lbl_summary, 1)

        top.addWidget(QLabel("Filter:"))
        self.combo_filter = QComboBox()
        self.combo_filter.addItem("All Lines", "all")
        self.combo_filter.addItem("⚠️ Flagged Only (Review / Timing / Score < 8)", "flagged")
        self.combo_filter.addItem("🔴 Needs Review (STT)", "needs_review")
        self.combo_filter.addItem("🟡 Timing Review", "timing_review")
        self.combo_filter.currentIndexChanged.connect(self._apply_filter)
        top.addWidget(self.combo_filter)
        lay.addLayout(top)

        cols = ["ID", "Slot", "Speaker", "Original (ZH)", "Spoken Khmer (Click to Edit)", "Critic", "STT %", "Fit", "Status", "▶"]
        self.table = QTableWidget(0, len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        hdr = self.table.horizontalHeader()
        self.table.setColumnWidth(0, 44)
        self.table.setColumnWidth(1, 110)
        self.table.setColumnWidth(2, 95)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setColumnWidth(5, 58)
        self.table.setColumnWidth(6, 58)
        self.table.setColumnWidth(7, 115)
        self.table.setColumnWidth(8, 115)
        self.table.setColumnWidth(9, 44)
        self.table.itemChanged.connect(self._on_item_changed)
        lay.addWidget(self.table, 1)

        bot = QHBoxLayout()
        self.btn_redub_changed = QPushButton("🎙️ Re-Dub Only Edited / Flagged Lines")
        self.btn_redub_changed.setStyleSheet("background:#2563EB; color:#FFF; border:none; padding:7px 14px; border-radius:6px; font-weight:700;")
        self.btn_redub_changed.clicked.connect(self._on_redub_clicked)
        bot.addWidget(self.btn_redub_changed)

        self.btn_open_html = QPushButton("🌐 Open HTML Preview")
        self.btn_open_html.clicked.connect(self._on_open_html)
        bot.addWidget(self.btn_open_html)

        self.btn_export_reports = QPushButton("📊 Export Reports (JSON/CSV) + SRT")
        self.btn_export_reports.clicked.connect(self._on_export_all)
        bot.addWidget(self.btn_export_reports)

        bot.addStretch()
        btn_close = QPushButton("💾 Done & Sync Timeline")
        btn_close.clicked.connect(self.accept)
        bot.addWidget(btn_close)
        lay.addLayout(bot)

    def _load_rows(self) -> None:
        self._loading = True
        try:
            segs = self.db.get_segments(self.project_id) if self.db else []
            rows = DubbingReporter.build_report_rows(segs)
            self.table.setRowCount(len(rows))
            font_kh = QFont("Noto Sans Khmer", 10)
            font_kh.setFamilies(["Noto Sans Khmer", "Kantumruy Pro", "Khmer OS Battambang", "Segoe UI"])

            flagged_c = 0
            timing_c = 0
            needs_c = 0
            for r_idx, r in enumerate(rows):
                st = r["status"]
                sc = r["critic_score"]
                is_flagged = (st in ("NEEDS REVIEW", "TIMING REVIEW")) or (0 < sc < 8.0)
                if st == "NEEDS REVIEW":
                    needs_c += 1
                if st == "TIMING REVIEW":
                    timing_c += 1
                if is_flagged:
                    flagged_c += 1

                it_id = QTableWidgetItem(str(r["id"]))
                it_id.setFlags(it_id.flags() & ~Qt.ItemIsEditable)
                it_id.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(r_idx, 0, it_id)

                slot_txt = f"{r['target_start_ms']/1000:.2f}s - {r['final_end_ms']/1000:.2f}s"
                it_slot = QTableWidgetItem(slot_txt)
                it_slot.setFlags(it_slot.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r_idx, 1, it_slot)

                it_spk = QTableWidgetItem(r["speaker"])
                it_spk.setFlags(it_spk.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r_idx, 2, it_spk)

                it_zh = QTableWidgetItem(r["zh_text"])
                it_zh.setFlags(it_zh.flags() & ~Qt.ItemIsEditable)
                it_zh.setToolTip(r.get("critic_notes") or r["zh_text"])
                self.table.setItem(r_idx, 3, it_zh)

                it_kh = QTableWidgetItem(r["kh_text"])
                it_kh.setFont(font_kh)
                self.table.setItem(r_idx, 4, it_kh)

                it_sc = QTableWidgetItem(f"{sc:.1f}" if sc > 0 else "—")
                it_sc.setFlags(it_sc.flags() & ~Qt.ItemIsEditable)
                it_sc.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(r_idx, 5, it_sc)

                it_stt = QTableWidgetItem(f"{r['stt_similarity']*100:.0f}%")
                it_stt.setFlags(it_stt.flags() & ~Qt.ItemIsEditable)
                it_stt.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(r_idx, 6, it_stt)

                it_fit = QTableWidgetItem(f"{r['stretch_ratio']:.2f}x ({r['fit_strategy']})")
                it_fit.setFlags(it_fit.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r_idx, 7, it_fit)

                it_st = QTableWidgetItem(st)
                it_st.setFlags(it_st.flags() & ~Qt.ItemIsEditable)
                it_st.setTextAlignment(Qt.AlignCenter)
                if st == "NEEDS REVIEW":
                    it_st.setForeground(QBrush(QColor("#F87171")))
                elif st == "TIMING REVIEW":
                    it_st.setForeground(QBrush(QColor("#FBBF24")))
                elif st == "REWRITTEN":
                    it_st.setForeground(QBrush(QColor("#60A5FA")))
                else:
                    it_st.setForeground(QBrush(QColor("#34D399")))
                self.table.setItem(r_idx, 8, it_st)

                btn = QPushButton("▶")
                btn.setFixedSize(28, 26)
                wav_p = r.get("dub_audio", "")
                btn.setEnabled(bool(wav_p and Path(wav_p).exists()))
                btn.clicked.connect(lambda _c=False, p=wav_p: self._play_wav(p))
                self.table.setCellWidget(r_idx, 9, btn)

                if is_flagged:
                    tint = QColor(127, 29, 29, 55) if st == "NEEDS REVIEW" else QColor(120, 53, 15, 55)
                    for c_i in range(9):
                        item = self.table.item(r_idx, c_i)
                        if item:
                            item.setBackground(QBrush(tint))

            self.lbl_summary.setText(
                f"Total: {len(rows)} lines  |  ⚠️ Flagged: {flagged_c}  (🔴 Needs Review: {needs_c}, 🟡 Timing Review: {timing_c})  |  TM Entries: {len(self.tm.get_all_entries())}"
            )
            self._apply_filter()
        finally:
            self._loading = False

    def _apply_filter(self) -> None:
        mode = self.combo_filter.currentData()
        for r in range(self.table.rowCount()):
            st = (self.table.item(r, 8).text() if self.table.item(r, 8) else "")
            sc_txt = (self.table.item(r, 5).text() if self.table.item(r, 5) else "0")
            try:
                sc_val = float(sc_txt) if sc_txt != "—" else 9.0
            except Exception:
                sc_val = 9.0
            hide = False
            if mode == "flagged":
                hide = not (st in ("NEEDS REVIEW", "TIMING REVIEW") or sc_val < 8.0)
            elif mode == "needs_review":
                hide = (st != "NEEDS REVIEW")
            elif mode == "timing_review":
                hide = (st != "TIMING REVIEW")
            self.table.setRowHidden(r, hide)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != 4:
            return
        row = item.row()
        seg_id = int(self.table.item(row, 0).text())
        zh_text = self.table.item(row, 3).text().strip() if self.table.item(row, 3) else ""
        speaker = self.table.item(row, 2).text().strip() if self.table.item(row, 2) else ""
        intent_hint = self.table.item(row, 3).toolTip() if self.table.item(row, 3) else ""
        new_kh = item.text().strip()
        if self.db:
            self.db.update_segment(seg_id, kh_text=new_kh, status="Edited", tts_audio_path="", review_status="OK")
        if zh_text and new_kh:
            self.tm.save_human_edit(
                src_text=zh_text,
                natural_kh=new_kh,
                intent_en=intent_hint[:180],
                speaker_role=speaker,
            )
        self._edited_ids.add(seg_id)
        if self.table.item(row, 8):
            self.table.item(row, 8).setText("Edited (TM Saved)")

    def _play_wav(self, wav_path: str) -> None:
        if wav_path and Path(wav_path).exists():
            self._player.stop()
            self._player.setSource(QUrl.fromLocalFile(str(Path(wav_path).resolve())))
            self._player.play()

    def _on_redub_clicked(self) -> None:
        target_ids = list(self._edited_ids)
        if not target_ids:
            # Fall back to all flagged rows
            for r in range(self.table.rowCount()):
                st = self.table.item(r, 8).text() if self.table.item(r, 8) else ""
                if st in ("NEEDS REVIEW", "TIMING REVIEW"):
                    target_ids.append(int(self.table.item(r, 0).text()))
        if not target_ids:
            QMessageBox.information(self, "Review", "No edited or flagged lines need re-dubbing!")
            return
        if self.redub_segments_cb:
            self.accept()
            self.redub_segments_cb(target_ids)

    def _on_open_html(self) -> None:
        segs = self.db.get_segments(self.project_id) if self.db else []
        out = DubbingReporter.write_reports(segs, str(self.reports_dir), original_video=self.video_path)
        webbrowser.open(Path(out["html"]).as_uri())

    def _on_export_all(self) -> None:
        segs = self.db.get_segments(self.project_id) if self.db else []
        out = DubbingReporter.write_reports(segs, str(self.reports_dir), original_video=self.video_path)
        srt_kh = str(self.reports_dir / "subtitles_km.srt")
        srt_zh = str(self.reports_dir / "subtitles_zh.srt")
        SRTHandler.export_srt(segs, srt_kh, mode="kh")
        SRTHandler.export_srt(segs, srt_zh, mode="zh")
        QMessageBox.information(
            self,
            "Reports & Subtitles Exported",
            f"Exported successfully to:\n{self.reports_dir}\n\n"
            f"• {Path(out['json']).name}\n• {Path(out['csv']).name}\n• {Path(out['html']).name}\n• subtitles_km.srt / subtitles_zh.srt",
        )
        if os.name == "nt":
            os.startfile(str(self.reports_dir))

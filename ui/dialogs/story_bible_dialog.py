# -*- coding: utf-8 -*-
"""
ui/dialogs/story_bible_dialog.py
Clean 3-color PySide6 dialog allowing users to inspect, edit, and lock the
Stage 1 Story Bible (characters, relationships/registers, honorifics, glossary)
before or after translation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QComboBox,
    QPlainTextEdit,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QPushButton,
    QMessageBox,
    QWidget,
)

from core.translators.five_experts import BUILT_IN_STORY_ANALYST, FIVE_ZH_KH_EXPERTS, StoryAnalystEngine
from core.translators.story_bible import load_story_bible, save_story_bible
from core.translators.v2_schemas import (
    BibleCharacter,
    GlossaryEntry,
    HonorificRule,
    RelationshipRule,
    StoryBible,
)


class StoryBibleDialog(QDialog):
    """Interactive Story Bible editor for characters, directional registers, honorifics, and glossary."""

    def __init__(
        self,
        bible_path: str | Path,
        parent=None,
        *,
        segments=None,
        db_glossary=None,
        api_url: str = "",
        model: str = "",
    ):
        super().__init__(parent)
        self.bible_path = Path(bible_path)
        self.analysis_path = self.bible_path.parent / "story_analysis_v2.json"
        self._segments = list(segments or [])
        self._db_glossary = list(db_glossary or [])
        self._api_url = api_url or "built-in-smart"
        self._model = model or "built-in-smart"
        self.bible: StoryBible = load_story_bible(self.bible_path) or StoryBible()
        self.story_analysis = self._load_analysis_safe()
        self.setWindowTitle("📖 Story Analyst, Plot Arc & Bible — អ្នកវិភាគសាច់រឿង និងអ្នកជំនាញទាំង ៥")
        self.resize(1020, 660)
        # Clean 3-color Studio aesthetic (#0F1117 base, #161922 surface, #2563EB accent)
        self.setStyleSheet(
            "QDialog { background:#0F1117; color:#F1F5F9; }"
            "QLineEdit, QComboBox, QTableWidget { background:#161922; color:#F1F5F9; border:1px solid #2A3142; border-radius:6px; }"
            "QHeaderView::section { background:#161922; color:#94A3B8; padding:6px; font-weight:700; border:1px solid #2A3142; }"
            "QTabWidget::pane { border:1px solid #2A3142; background:#161922; border-radius:6px; }"
            "QTabBar::tab { background:#161922; color:#94A3B8; padding:7px 14px; border:1px solid #2A3142; border-bottom:none; }"
            "QTabBar::tab:selected { background:#2563EB; color:#FFFFFF; font-weight:700; }"
            "QPushButton { background:#161922; color:#F1F5F9; border:1px solid #2A3142; border-radius:6px; padding:6px 12px; font-weight:600; }"
            "QPushButton:hover { border-color:#2563EB; color:#FFFFFF; }"
        )
        self._kh_font = QFont("Kantumruy Pro", 10)
        self._kh_font.setFamilies(["Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", "Segoe UI"])
        self._build_ui()
        self._populate()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        meta = QHBoxLayout()
        meta.addWidget(QLabel("Genre:"))
        self.ed_genre = QLineEdit()
        meta.addWidget(self.ed_genre, 1)
        meta.addWidget(QLabel("Era:"))
        self.cb_era = QComboBox()
        self.cb_era.addItems(["modern", "historical", "fantasy", "republic"])
        meta.addWidget(self.cb_era)
        meta.addWidget(QLabel("Setting:"))
        self.ed_setting = QLineEdit()
        meta.addWidget(self.ed_setting, 2)
        lay.addLayout(meta)

        self.tabs = QTabWidget()

        # Tab 0: Story Analyst & Plot Arc + 5 Built-In ZH->KH Experts
        w_arc = QWidget()
        v_arc = QVBoxLayout(w_arc)
        v_arc.setSpacing(8)
        arc_top = QHBoxLayout()
        lbl_analyst = QLabel("🎬 ក្រុមពណ៌នាសាច់រឿងភាពយន្ត ៥ រូប (5 Movie Story Descriptors) — សាច់រឿងរួម 00:00→ចប់:")
        lbl_analyst.setStyleSheet("font-weight:700; color:#93C5FD;")
        arc_top.addWidget(lbl_analyst, 1)
        self.btn_reanalyze_story = QPushButton("🎬 ពណ៌នា & ផ្គុំសាច់រឿងឡើងវិញ (5 Descriptors)")
        self.btn_reanalyze_story.setStyleSheet("background:#2563EB; color:#FFFFFF; border:none; border-radius:6px; padding:5px 12px; font-weight:700;")
        self.btn_reanalyze_story.clicked.connect(self._on_reanalyze_story)
        self.btn_reanalyze_story.setEnabled(bool(self._segments))
        arc_top.addWidget(self.btn_reanalyze_story)
        v_arc.addLayout(arc_top)

        self.ed_story_arc_kh = QPlainTextEdit()
        self.ed_story_arc_kh.setMaximumHeight(92)
        self.ed_story_arc_kh.setFont(self._kh_font)
        self.ed_story_arc_kh.setStyleSheet("background:#0F1117; color:#F1F5F9; border:1px solid #2A3142; border-radius:6px; padding:6px;")
        self.ed_story_arc_kh.setPlaceholderText("សាច់រឿងសង្ខេបរួម (ដើម្បីកុំឲ្យការបកប្រែចាកប្រធាន)...")
        v_arc.addWidget(self.ed_story_arc_kh)

        self.tbl_scenes = QTableWidget(0, 4)
        self.tbl_scenes.setHorizontalHeaderLabels(["ឈុត (Scene)", "ម៉ោង (Time)", "ប្រធានបទ (Topic)", "ការផ្គុំសាច់រឿង (Continuity Summary)"])
        self.tbl_scenes.setColumnWidth(0, 82)
        self.tbl_scenes.setColumnWidth(1, 115)
        self.tbl_scenes.setColumnWidth(2, 200)
        self.tbl_scenes.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        v_arc.addWidget(self.tbl_scenes, 1)

        from core.ai_relay_orchestrator import FIVE_MOVIE_STORY_DESCRIPTORS
        experts_lbl = QLabel(
            "🎬 អ្នកពណ៌នារឿង ៥ រូប៖ "
            + " • ".join(e["role_kh"] for e in FIVE_MOVIE_STORY_DESCRIPTORS)
            + "\n🗣️ អ្នកបកប្រែចិន-ខ្មែរ ៥ រូប៖ "
            + " • ".join(e["role_kh"] for e in FIVE_ZH_KH_EXPERTS)
        )
        experts_lbl.setWordWrap(True)
        experts_lbl.setStyleSheet("color:#94A3B8; font-size:10.5px; padding:4px; background:#0F1117; border-radius:5px;")
        v_arc.addWidget(experts_lbl)
        self.tabs.addTab(w_arc, "🧠 Story Analyst & Plot Arc")

        # Tab 1: Characters
        self.tbl_chars = QTableWidget(0, 5)
        self.tbl_chars.setHorizontalHeaderLabels(["Name / Label", "Gender", "Age Group", "Role", "Default Register"])
        self.tbl_chars.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tabs.addTab(self.tbl_chars, "Characters")

        # Tab 2: Relationships & Directional Pronouns
        self.tbl_rels = QTableWidget(0, 5)
        self.tbl_rels.setHorizontalHeaderLabels(["Speaker A", "Speaker B", "Relation Type", "A -> B Pronouns", "B -> A Pronouns"])
        self.tbl_rels.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.tbl_rels.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.tabs.addTab(self.tbl_rels, "Relationships & Pronouns")

        # Tab 3: Honorifics
        self.tbl_hon = QTableWidget(0, 3)
        self.tbl_hon.setHorizontalHeaderLabels(["Source Honorific", "Spoken Khmer Rendering", "Note"])
        self.tbl_hon.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.tabs.addTab(self.tbl_hon, "Honorifics")

        # Tab 4: Locked Glossary
        w_gloss = QWidget()
        v_gl = QVBoxLayout(w_gloss)
        self.tbl_gloss = QTableWidget(0, 2)
        self.tbl_gloss.setHorizontalHeaderLabels(["Source Term / Name", "Khmer Rendering"])
        self.tbl_gloss.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tbl_gloss.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        v_gl.addWidget(self.tbl_gloss, 1)
        btn_add_g = QPushButton("+ Add Glossary Row")
        btn_add_g.clicked.connect(lambda: self._append_glossary_row("", ""))
        v_gl.addWidget(btn_add_g, 0, Qt.AlignLeft)
        self.tabs.addTab(w_gloss, "Locked Glossary")

        lay.addWidget(self.tabs, 1)

        bot = QHBoxLayout()
        info = QLabel(f"File: {self.bible_path}")
        info.setStyleSheet("color:#94A3B8; font-size:11px;")
        bot.addWidget(info, 1)

        btn_save = QPushButton("💾 Save & Lock Story Bible")
        btn_save.setStyleSheet("background:#2563EB; color:#FFFFFF; border:none; padding:7px 16px; border-radius:6px; font-weight:700;")
        btn_save.clicked.connect(self._on_save)
        bot.addWidget(btn_save)

        btn_cancel = QPushButton("Close")
        btn_cancel.clicked.connect(self.reject)
        bot.addWidget(btn_cancel)
        lay.addLayout(bot)

    def _append_glossary_row(self, src: str, dst: str) -> None:
        r = self.tbl_gloss.rowCount()
        self.tbl_gloss.insertRow(r)
        self.tbl_gloss.setItem(r, 0, QTableWidgetItem(src))
        it = QTableWidgetItem(dst)
        it.setFont(self._kh_font)
        self.tbl_gloss.setItem(r, 1, it)

    def _populate(self) -> None:
        self.ed_genre.setText(self.bible.genre)
        idx = self.cb_era.findText(self.bible.era)
        if idx >= 0:
            self.cb_era.setCurrentIndex(idx)
        self.ed_setting.setText(self.bible.setting)

        self.tbl_chars.setRowCount(len(self.bible.characters))
        for r, c in enumerate(self.bible.characters):
            self.tbl_chars.setItem(r, 0, QTableWidgetItem(c.name))
            self.tbl_chars.setItem(r, 1, QTableWidgetItem(c.gender))
            self.tbl_chars.setItem(r, 2, QTableWidgetItem(c.age_group))
            self.tbl_chars.setItem(r, 3, QTableWidgetItem(f"{c.role} ({c.personality})".strip()))
            self.tbl_chars.setItem(r, 4, QTableWidgetItem(c.default_register))

        self.tbl_rels.setRowCount(len(self.bible.relationships))
        for r, rel in enumerate(self.bible.relationships):
            self.tbl_rels.setItem(r, 0, QTableWidgetItem(rel.speaker_a))
            self.tbl_rels.setItem(r, 1, QTableWidgetItem(rel.speaker_b))
            self.tbl_rels.setItem(r, 2, QTableWidgetItem(rel.relation_type))
            it_ab = QTableWidgetItem(rel.pronouns_a_to_b)
            it_ab.setFont(self._kh_font)
            it_ba = QTableWidgetItem(rel.pronouns_b_to_a)
            it_ba.setFont(self._kh_font)
            self.tbl_rels.setItem(r, 3, it_ab)
            self.tbl_rels.setItem(r, 4, it_ba)

        self.tbl_hon.setRowCount(len(self.bible.honorifics))
        for r, h in enumerate(self.bible.honorifics):
            self.tbl_hon.setItem(r, 0, QTableWidgetItem(h.source_term))
            it_h = QTableWidgetItem(h.khmer_rendering)
            it_h.setFont(self._kh_font)
            self.tbl_hon.setItem(r, 1, it_h)
            self.tbl_hon.setItem(r, 2, QTableWidgetItem(h.context_note))

        self.tbl_gloss.setRowCount(0)
        for g in self.bible.glossary:
            self._append_glossary_row(g.source, g.target)

        arc_txt = str(self.story_analysis.get("story_arc_kh") or self.bible.setting or "").strip()
        self.ed_story_arc_kh.setPlainText(arc_txt)
        scenes = self.story_analysis.get("scene_arcs") or []
        self.tbl_scenes.setRowCount(len(scenes))
        for r, sc in enumerate(scenes):
            self.tbl_scenes.setItem(r, 0, QTableWidgetItem(f"Scene {sc.get('scene_id', r + 1)}"))
            self.tbl_scenes.setItem(r, 1, QTableWidgetItem(str(sc.get("time_range") or "")))
            it_tp = QTableWidgetItem(str(sc.get("topic") or ""))
            it_tp.setFont(self._kh_font)
            it_sm = QTableWidgetItem(str(sc.get("plot_summary_kh") or ""))
            it_sm.setFont(self._kh_font)
            self.tbl_scenes.setItem(r, 2, it_tp)
            self.tbl_scenes.setItem(r, 3, it_sm)

    def _load_analysis_safe(self) -> dict:
        if self.analysis_path.exists():
            try:
                data = json.loads(self.analysis_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _on_reanalyze_story(self) -> None:
        if not self._segments:
            return
        from core.ai_relay_orchestrator import MovieStoryDescriptorCouncil
        self.story_analysis, _ho = MovieStoryDescriptorCouncil.describe_movie_from_scan(
            self._segments,
            db_glossary=self._db_glossary,
            bible_path=self.bible_path,
            analysis_path=self.analysis_path,
            api_url=self._api_url,
            model=self._model,
            force_rebuild=True,
        )
        self.bible = load_story_bible(self.bible_path) or self.bible
        self._populate()
        QMessageBox.information(self, "Movie Story Descriptors (5 AI)", "🎬 ក្រុមពណ៌នាសាច់រឿង ៥ រូប បានវិភាគ និងផ្គុំសាច់រឿងពីដើមដល់ចប់រួចរាល់!")

    def _on_save(self) -> None:
        self.bible.genre = self.ed_genre.text().strip() or "drama"
        self.bible.era = self.cb_era.currentText()  # type: ignore[assignment]
        self.bible.setting = self.ed_setting.text().strip()

        chars = []
        for r in range(self.tbl_chars.rowCount()):
            nm = (self.tbl_chars.item(r, 0).text() if self.tbl_chars.item(r, 0) else "").strip()
            if not nm:
                continue
            gd = (self.tbl_chars.item(r, 1).text() if self.tbl_chars.item(r, 1) else "unknown").strip()
            if gd not in ("male", "female", "unknown"):
                gd = "unknown"
            ag = (self.tbl_chars.item(r, 2).text() if self.tbl_chars.item(r, 2) else "young_adult").strip()
            if ag not in ("child", "young_adult", "middle_aged", "elder"):
                ag = "young_adult"
            role = (self.tbl_chars.item(r, 3).text() if self.tbl_chars.item(r, 3) else "").strip()
            reg = (self.tbl_chars.item(r, 4).text() if self.tbl_chars.item(r, 4) else "casual").strip()
            if reg not in ("intimate", "casual", "warm", "formal", "cold", "aggressive"):
                reg = "casual"
            chars.append(BibleCharacter(name=nm, gender=gd, age_group=ag, role=role, default_register=reg))
        self.bible.characters = chars

        rels = []
        for r in range(self.tbl_rels.rowCount()):
            a = (self.tbl_rels.item(r, 0).text() if self.tbl_rels.item(r, 0) else "").strip()
            b = (self.tbl_rels.item(r, 1).text() if self.tbl_rels.item(r, 1) else "").strip()
            if not a or not b:
                continue
            rt = (self.tbl_rels.item(r, 2).text() if self.tbl_rels.item(r, 2) else "friends_peers").strip()
            p_ab = (self.tbl_rels.item(r, 3).text() if self.tbl_rels.item(r, 3) else "").strip()
            p_ba = (self.tbl_rels.item(r, 4).text() if self.tbl_rels.item(r, 4) else "").strip()
            valid_rt = rt if rt in {
                "romance_couple", "friends_peers", "family_parent_child", "siblings",
                "boss_subordinate", "hostile_stranger_rivals", "period_royalty", "inner_thought"
            } else "friends_peers"
            rels.append(RelationshipRule(speaker_a=a, speaker_b=b, relation_type=valid_rt, pronouns_a_to_b=p_ab, pronouns_b_to_a=p_ba))
        self.bible.relationships = rels

        hons = []
        for r in range(self.tbl_hon.rowCount()):
            st = (self.tbl_hon.item(r, 0).text() if self.tbl_hon.item(r, 0) else "").strip()
            kh = (self.tbl_hon.item(r, 1).text() if self.tbl_hon.item(r, 1) else "").strip()
            nt = (self.tbl_hon.item(r, 2).text() if self.tbl_hon.item(r, 2) else "").strip()
            if st and kh:
                hons.append(HonorificRule(source_term=st, khmer_rendering=kh, context_note=nt))
        self.bible.honorifics = hons

        gloss = []
        for r in range(self.tbl_gloss.rowCount()):
            s_t = (self.tbl_gloss.item(r, 0).text() if self.tbl_gloss.item(r, 0) else "").strip()
            d_t = (self.tbl_gloss.item(r, 1).text() if self.tbl_gloss.item(r, 1) else "").strip()
            if s_t and d_t:
                gloss.append(GlossaryEntry(source=s_t, target=d_t))
        self.bible.glossary = gloss

        save_story_bible(self.bible, self.bible_path)
        try:
            arc_edited = self.ed_story_arc_kh.toPlainText().strip()
            if arc_edited:
                self.story_analysis["story_arc_kh"] = arc_edited
            self.analysis_path.parent.mkdir(parents=True, exist_ok=True)
            self.analysis_path.write_text(json.dumps(self.story_analysis, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        QMessageBox.information(self, "Story Bible Saved", "បានរក្សាទុក Story Analyst, Plot Arc, Bible & Glossary រួចរាល់!")
        self.accept()

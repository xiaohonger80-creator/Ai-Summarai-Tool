# -*- coding: utf-8 -*-
"""
core/translation_memory.py
Local Translation Memory (SQLite + JSON backup) with fast CPU similarity search:
  - Stores human-reviewed & Critic-approved translations, slang overrides, and glossary fixes.
  - Retrieves top-K similar past dialogue lines offline using character bigrams/trigrams + SequenceMatcher
    so Context Analyzer, Pass 1, and Pass 2 automatically improve on every run.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional


class TranslationMemory:
    """Persistent Chinese -> Natural Spoken Khmer Translation Memory."""

    DEFAULT_DB_PATH = Path("data/dub_studio.db")
    DEFAULT_JSON_PATH = Path("data/translation_memory.json")

    def __init__(self, db_path: Optional[Path] = None, json_path: Optional[Path] = None):
        self.db_path = Path(db_path or self.DEFAULT_DB_PATH)
        self.json_path = Path(json_path or self.DEFAULT_JSON_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS translation_memory (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        src_text TEXT NOT NULL,
                        src_norm TEXT NOT NULL,
                        literal_text TEXT DEFAULT '',
                        natural_kh TEXT NOT NULL,
                        speaker_role TEXT DEFAULT '',
                        notes TEXT DEFAULT '',
                        source TEXT DEFAULT 'human_edit',
                        category TEXT DEFAULT 'example',
                        lang TEXT DEFAULT 'auto',
                        usage_count INTEGER DEFAULT 1,
                        updated_at REAL DEFAULT 0
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_tm_src_norm ON translation_memory(src_norm);
                    """
                )
                # Safe online migration for existing DB files created before `category`/`lang`
                cols = {r[1] for r in conn.execute("PRAGMA table_info(translation_memory)").fetchall()}
                if "category" not in cols:
                    conn.execute("ALTER TABLE translation_memory ADD COLUMN category TEXT DEFAULT 'example'")
                if "lang" not in cols:
                    conn.execute("ALTER TABLE translation_memory ADD COLUMN lang TEXT DEFAULT 'auto'")
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _normalize_src(text: str) -> str:
        t = re.sub(r"[，,。！？!?；;:\"'«»\s]+", "", str(text or "")).strip().lower()
        return t

    @staticmethod
    def _bigrams(text: str) -> set[str]:
        if len(text) <= 1:
            return {text} if text else set()
        return {text[i : i + 2] for i in range(len(text) - 1)}

    def save_correction(
        self,
        src_text: str,
        natural_kh: str,
        literal_text: str = "",
        speaker_role: str = "",
        notes: str = "",
        source: str = "human_edit",
        category: str = "example",
        lang: str = "auto",
    ) -> bool:
        """Upserts a verified or human-edited translation into local Translation Memory."""
        src = str(src_text or "").strip()
        kh = str(natural_kh or "").strip()
        src_norm = self._normalize_src(src)
        if not src_norm or not kh:
            return False
        cat = str(category or "example").strip().lower()
        if cat not in ("example", "slang", "glossary"):
            cat = "example"
        detected_lang = str(lang or "auto").strip().lower()
        if detected_lang == "auto":
            detected_lang = "zh" if re.search(r"[\u4e00-\u9fff]", src) else ("en" if re.search(r"[A-Za-z]", src) else "auto")

        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO translation_memory
                        (src_text, src_norm, literal_text, natural_kh, speaker_role, notes, source, category, lang, usage_count, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(src_norm) DO UPDATE SET
                        src_text=excluded.src_text,
                        literal_text=CASE WHEN excluded.literal_text != '' THEN excluded.literal_text ELSE translation_memory.literal_text END,
                        natural_kh=excluded.natural_kh,
                        speaker_role=CASE WHEN excluded.speaker_role != '' THEN excluded.speaker_role ELSE translation_memory.speaker_role END,
                        notes=CASE WHEN excluded.notes != '' THEN excluded.notes ELSE translation_memory.notes END,
                        source=excluded.source,
                        category=excluded.category,
                        lang=excluded.lang,
                        usage_count=translation_memory.usage_count + 1,
                        updated_at=excluded.updated_at
                    """,
                    (src, src_norm, str(literal_text or ""), kh, str(speaker_role or ""), str(notes or ""), source, cat, detected_lang, now),
                )
                conn.commit()
            finally:
                conn.close()
        self.export_json()
        return True

    def save_human_edit(
        self,
        src_text: str,
        natural_kh: str,
        *,
        previous_kh: str = "",
        intent_en: str = "",
        speaker_role: str = "",
        category: str = "example",
    ) -> bool:
        """Immediately record a native Khmer speaker's UI edit for future TM retrieval."""
        note_parts = []
        if intent_en:
            note_parts.append(f"Intent: {intent_en}")
        if previous_kh and previous_kh.strip() != natural_kh.strip():
            note_parts.append(f"Replaced: {previous_kh.strip()}")
        return self.save_correction(
            src_text=src_text,
            natural_kh=natural_kh,
            literal_text=previous_kh,
            speaker_role=speaker_role,
            notes=" | ".join(note_parts),
            source="human_edit",
            category=category,
        )

    def get_by_category(self, category: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM translation_memory WHERE category=? ORDER BY updated_at DESC LIMIT ?",
                    (str(category), int(limit)),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def get_all_entries(self, limit: int = 500) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM translation_memory ORDER BY updated_at DESC, usage_count DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def search_similar(self, query_text: str, top_k: int = 5, min_score: float = 0.28) -> List[Dict[str, Any]]:
        """
        Fast CPU similarity search over stored translations using bigram Jaccard + SequenceMatcher.
        """
        q_norm = self._normalize_src(query_text)
        if not q_norm:
            return []
        q_bg = self._bigrams(q_norm)
        entries = self.get_all_entries(limit=1000)
        scored: List[tuple[float, Dict[str, Any]]] = []

        for entry in entries:
            e_norm = entry.get("src_norm") or self._normalize_src(entry.get("src_text", ""))
            if not e_norm:
                continue
            if e_norm == q_norm:
                sim = 1.0
            else:
                e_bg = self._bigrams(e_norm)
                union = q_bg | e_bg
                jac = (len(q_bg & e_bg) / float(len(union))) if union else 0.0
                seq = SequenceMatcher(None, q_norm, e_norm).ratio()
                sim = 0.55 * seq + 0.45 * jac
                if entry.get("source") == "human_edit":
                    sim += 0.04  # Slightly prioritize human-verified fixes
            if sim >= min_score:
                item = dict(entry)
                item["similarity"] = round(min(1.0, sim), 4)
                scored.append((sim, item))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [x[1] for x in scored[: max(1, int(top_k))]]

    def exact_lookup(self, src_text: str) -> Optional[Dict[str, Any]]:
        src_norm = self._normalize_src(src_text)
        if not src_norm:
            return None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM translation_memory WHERE src_norm=?",
                    (src_norm,),
                ).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def retrieve_for_batch(self, texts: List[str], top_k: int = 5) -> List[Dict[str, Any]]:
        """Retrieves deduplicated most-relevant TM examples across a batch of dialogue lines."""
        seen_ids: set[int] = set()
        candidates: List[Dict[str, Any]] = []
        for t in texts[:20]:
            for match in self.search_similar(t, top_k=2, min_score=0.35):
                mid = int(match.get("id") or 0)
                if mid not in seen_ids:
                    seen_ids.add(mid)
                    candidates.append(match)
        candidates.sort(key=lambda x: float(x.get("similarity", 0.0)), reverse=True)
        return candidates[:top_k]

    def export_json(self) -> str:
        try:
            entries = self.get_all_entries(limit=2000)
            self.json_path.parent.mkdir(parents=True, exist_ok=True)
            self.json_path.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        return str(self.json_path)

    def import_json(self, json_file: Optional[str] = None) -> int:
        p = Path(json_file) if json_file else self.json_path
        if not p.exists():
            return 0
        try:
            items = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return 0
        count = 0
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("src_text") and it.get("natural_kh"):
                    if self.save_correction(
                        src_text=it["src_text"],
                        natural_kh=it["natural_kh"],
                        literal_text=it.get("literal_text", ""),
                        speaker_role=it.get("speaker_role", ""),
                        notes=it.get("notes", ""),
                        source=it.get("source", "imported"),
                    ):
                        count += 1
        return count

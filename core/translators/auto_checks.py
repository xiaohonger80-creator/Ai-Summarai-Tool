# -*- coding: utf-8 -*-
"""
core/translators/auto_checks.py
Stage 4 — Pure Python deterministic validation BEFORE invoking Critic LLM:
  - Khmer grapheme cluster counter (`regex` `\\X` when installed, plus exact Khmer cluster fallback)
  - Leftover Chinese/CJK & Latin/EN detection
  - Foreign script lookalikes (Thai/Lao)
  - Broken Khmer Unicode (dangling coeng U+17D2, dotted circle U+25CC, orphaned vowels, ZWSP)
  - Formal / written-only Khmer style detection
  - Empty lines, neighbor duplicates, and duration/grapheme bounds check
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import regex as _regex_mod  # Supports true Unicode \X grapheme clusters
except ImportError:
    _regex_mod = None

from core.translators.v2_schemas import AutoCheckFlag

# Fallback Khmer Unicode cluster pattern:
# A base Khmer char (\u1780-\u17b3 or letter/digit) + optional stacked coeng+consonant(s) + dependent vowels/signs
_KH_CLUSTER_RE = re.compile(
    r"(?:[\u1780-\u17b3](?:\u17d2[\u1780-\u17b3])*[\u17b6-\u17d3\u17dd]*"
    r"|[\u1780-\u17ff\w\u00C0-\u024F\u4e00-\u9fff]|[^\s])",
    re.UNICODE,
)

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_CJK_PUNCT_RE = re.compile(r"[，。！？；：「」『』【】、]")
_LATIN_WORD_RE = re.compile(r"\b[A-Za-z]{2,}\b")
_THAI_LAO_RE = re.compile(r"[\u0e00-\u0eff]")
_KHMER_CHAR_RE = re.compile(r"[\u1780-\u17ff]")
_DOTTED_CIRCLE_RE = re.compile(r"\u25cc")
_DANGLING_COENG_RE = re.compile(r"\u17d2(?![\u1780-\u17b3])")
_DOUBLE_COENG_RE = re.compile(r"\u17d2\u17d2")
_ORPHAN_VOWEL_RE = re.compile(r"(?:^|\s)[\u17b6-\u17cf\u17dd]")
_ZW_JUNK_RE = re.compile(r"[\u200b\u200c\u200d\u200e\u200f\ufeff]")
_KH_WORD_PREFIX_OR_EXACT = (
    "តើ",
    "យ៉ាងដូចម្តេច",
    "ដូច្នេះហើយ",
    "ដូច្នេះ",
    "ប្រសិនបើ",
    "សូមអភ័យទោស",
    "ខ្ញុំយល់ឃើញថា",
    "មែនឬទេ",
)


def count_khmer_graphemes(text: str, strip_whitespace: bool = True) -> int:
    """
    Count Khmer Unicode grapheme clusters (`\\X`) cleanly.
    Khmer syllable clusters like `ខ្ញុំ` or `ប្រាំ` count by visual/spoken glyph clusters,
    not raw UTF-16/codepoint `len()`.
    """
    if not text:
        return 0
    cleaned = re.sub(r"\s+", "", text) if strip_whitespace else text
    if not cleaned:
        return 0
    if _regex_mod is not None:
        return len(_regex_mod.findall(r"\X", cleaned))
    return len(_KH_CLUSTER_RE.findall(cleaned))


def sanitize_khmer_unicode(text: str) -> str:
    """Safe NFC normalization & zero-width char removal without deleting real letters."""
    if not text:
        return ""
    t = unicodedata.normalize("NFC", str(text))
    t = _ZW_JUNK_RE.sub("", t)
    t = re.sub(r"\u17d2{2,}", "\u17d2", t)
    t = _DOTTED_CIRCLE_RE.sub("", t)
    t = re.sub(r"[ \t]+", " ", t).strip()
    return t


def _load_written_style_banlist() -> List[str]:
    terms: Set[str] = set(_KH_WORD_PREFIX_OR_EXACT)
    for rel_path in ("config/pronoun_rules.json", "config/khmer_slang_dictionary.json"):
        p = Path(rel_path)
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                for item in data.get("avoid_written_style", []) or []:
                    s = str(item).strip()
                    if s:
                        terms.add(s)
            except Exception:
                pass
    return sorted(terms, key=len, reverse=True)


_DEFAULT_WRITTEN_BANLIST = _load_written_style_banlist()


def run_auto_checks_on_line(
    *,
    kh_text: str,
    source_text: str = "",
    dur_s: float = 2.0,
    target_cps: float = 8.5,
    tolerance_pct: float = 25.0,
    prev_kh_text: str = "",
    prev_source_text: str = "",
    glossary: Optional[Dict[str, str]] = None,
    allowed_latin_tokens: Optional[Set[str]] = None,
    written_banlist: Optional[List[str]] = None,
) -> List[AutoCheckFlag]:
    """
    Execute all Stage 4 code-only checks on a single rewritten Khmer line.
    Returns a list of `AutoCheckFlag` items; any flag queues the line for Stage 5 Critic LLM.
    """
    flags: List[AutoCheckFlag] = []
    txt = str(kh_text or "").strip()

    if not txt or not _KHMER_CHAR_RE.search(txt):
        flags.append(AutoCheckFlag(code="EMPTY_OR_NO_KHMER", severity="error", message="Line is empty or lacks Khmer text."))
        return flags

    if _CJK_CHAR_RE.search(txt) or _CJK_PUNCT_RE.search(txt):
        flags.append(AutoCheckFlag(code="LEFTOVER_CJK", severity="error", message="Leftover Chinese characters or CJK punctuation found."))

    allow_set = {a.lower() for a in (allowed_latin_tokens or {"tv", "ok", "vip", "ai"})}
    if glossary:
        for val in glossary.values():
            for w in _LATIN_WORD_RE.findall(str(val)):
                allow_set.add(w.lower())
    bad_latin = [w for w in _LATIN_WORD_RE.findall(txt) if w.lower() not in allow_set]
    if bad_latin:
        flags.append(
            AutoCheckFlag(
                code="LEFTOVER_LATIN",
                severity="error",
                message=f"Untranslated English/Latin word(s): {', '.join(bad_latin[:4])}",
            )
        )

    if _THAI_LAO_RE.search(txt):
        flags.append(AutoCheckFlag(code="FOREIGN_SCRIPT", severity="error", message="Thai/Lao characters leaked into Khmer text."))

    if _DOTTED_CIRCLE_RE.search(txt) or _DANGLING_COENG_RE.search(txt) or _DOUBLE_COENG_RE.search(txt) or _ORPHAN_VOWEL_RE.search(txt):
        flags.append(AutoCheckFlag(code="BROKEN_KHMER_UNICODE", severity="error", message="Broken Khmer Unicode coeng/vowel cluster detected."))

    banlist = written_banlist if written_banlist is not None else _DEFAULT_WRITTEN_BANLIST
    matched_stiff: List[str] = []
    for bw in banlist:
        if bw == "តើ":
            if txt.startswith("តើ"):
                matched_stiff.append("តើ")
        elif bw in txt:
            matched_stiff.append(bw)
    if matched_stiff:
        flags.append(
            AutoCheckFlag(
                code="WRITTEN_STYLE",
                severity="warn",
                message=f"Formal/written Khmer token(s): {', '.join(matched_stiff[:3])}",
            )
        )

    if prev_kh_text and prev_source_text:
        if txt == prev_kh_text.strip() and source_text.strip() != prev_source_text.strip():
            flags.append(AutoCheckFlag(code="DUPLICATE_NEIGHBOR", severity="error", message="Repeated identical Khmer output for distinct source line."))

    # Length / grapheme-cluster duration bounds check
    safe_dur = max(0.5, float(dur_s or 2.0))
    target_g = max(4.0, safe_dur * float(target_cps or 13.5))
    tol = max(0.10, float(tolerance_pct or 25.0) / 100.0)
    g_count = count_khmer_graphemes(txt)
    if g_count > max(10, target_g * (1.0 + tol)):
        flags.append(
            AutoCheckFlag(
                code="TOO_LONG",
                severity="warn",
                message=f"Graphemes={g_count} exceeds budget ~{int(round(target_g))} for {safe_dur:.2f}s",
            )
        )
    elif g_count < max(2, int(target_g * 0.25)) and safe_dur >= 2.2 and len(source_text.strip()) >= 8:
        flags.append(
            AutoCheckFlag(
                code="TOO_SHORT",
                severity="warn",
                message=f"Graphemes={g_count} is unusually short for {safe_dur:.2f}s source line",
            )
        )

    # Locked glossary check
    if glossary and source_text:
        for src_term, dst_term in glossary.items():
            if src_term and dst_term and src_term in source_text and dst_term not in txt:
                flags.append(
                    AutoCheckFlag(
                        code="GLOSSARY_MISMATCH",
                        severity="warn",
                        message=f"Glossary term '{src_term}' expects '{dst_term}'",
                    )
                )
                break

    return flags

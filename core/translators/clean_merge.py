# -*- coding: utf-8 -*-
"""
core/translators/clean_merge.py
Stage 0 — Code-only (no LLM) segment normalization, language detection (ZH / EN / mixed),
OCR/ASR noise removal, and incomplete-sentence merging.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from core.segment_cleaner import SegmentCleaner
from core.translators.v2_schemas import CleanSegment

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_NOISE_TAG_RE = re.compile(
    r"^(?:\[(?:music|applause|laughter|sigh|noise|sfx|silence|បទភ្លេង|សំឡេង)\]"
    r"|\((?:music|applause|laughter|sigh|noise)\)"
    r"|[♪♫•·\-_=*~.\s]+)$",
    re.IGNORECASE,
)
_EN_TERMINAL_RE = re.compile(r"[.!?\"'\u201d\u2026]$")
_ZH_TERMINAL_RE = re.compile(r"[。！？!?…]+$")


def detect_source_language(text: str, hint: str = "auto") -> str:
    """Detect whether a segment is `'zh'`, `'en'`, or `'mixed'` using code only."""
    h = (hint or "auto").strip().lower()
    if h in ("zh", "en"):
        return h
    if not text:
        return "zh"
    cjk = len(_CJK_RE.findall(text))
    lat = len(_LATIN_RE.findall(text))
    if cjk > 0 and lat > 0:
        if cjk >= lat:
            return "zh" if lat <= 3 else "mixed"
        return "en" if cjk <= 1 else "mixed"
    if lat > 0:
        return "en"
    return "zh"


def _clean_english_text(text: str) -> str:
    if not text:
        return ""
    t = str(text).replace("\r\n", "\n").replace("\r", "\n")
    # Rejoin hyphenated line breaks like "wonder-\nful"
    t = re.sub(r"([A-Za-z])-\s*\n\s*([A-Za-z])", r"\1\2", t)
    t = t.replace("\n", " ")
    # Remove stray OCR pipe/caret/box noise and collapse spacing
    t = re.sub(r"[|_~^`]{2,}", " ", t)
    t = re.sub(r"\s*([,.!?;:])\s*", r"\1 ", t)
    t = re.sub(r"\s+'(s|t|re|ve|ll|d|m)\b", r"'\1", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def clean_source_text(text: str, source_lang: str = "auto") -> tuple[str, str]:
    """Return `(cleaned_text, detected_lang)` without mutating valid dialogue punctuation."""
    raw = str(text or "").strip()
    if not raw or _NOISE_TAG_RE.match(raw):
        return "", "zh"
    lang = detect_source_language(raw, hint=source_lang)
    if lang == "zh":
        cleaned = SegmentCleaner.fix_ocr_text(raw, strip_trailing_comma=False)
        if not cleaned or SegmentCleaner.is_hallucination({"zh_text": cleaned}):
            return "", lang
        return cleaned, lang
    cleaned = _clean_english_text(raw)
    if not cleaned or _NOISE_TAG_RE.match(cleaned):
        return "", lang
    return cleaned, lang


def _is_incomplete_clause(text: str, lang: str) -> bool:
    t = text.strip()
    if not t:
        return False
    if lang == "zh":
        return not bool(_ZH_TERMINAL_RE.search(t))
    return not bool(_EN_TERMINAL_RE.search(t))


def _norm_speaker(seg: Dict[str, Any]) -> str:
    raw = str(seg.get("speaker") or seg.get("voice_override") or "SPEAKER_01").strip()
    return raw if raw else "SPEAKER_01"


def clean_and_merge_segments(
    segments: List[Dict[str, Any]],
    *,
    source_lang: str = "auto",
    merge_gap_ms: int = 450,
    min_duration_ms: int = 750,
    max_duration_ms: int = 5500,
    max_chars_zh: int = 28,
    max_chars_en: int = 95,
    preserve_row_ids: bool = False,
) -> List[CleanSegment]:
    """
    Stage 0 entrypoint:
      1. Drop noise/empty lines and auto-detect `zh` / `en` / `mixed`.
      2. Repair OCR/ASR broken spacing/hyphenation.
      3. Merge incomplete consecutive same-speaker fragments cleanly.
      4. Enforce monotonic timing without altering valid timestamps unnecessarily.
    """
    if not segments:
        return []

    prepped: List[Dict[str, Any]] = []
    for idx, seg in enumerate(segments, start=1):
        raw_txt = seg.get("text") if seg.get("text") is not None else seg.get("zh_text", "")
        cleaned, lang = clean_source_text(str(raw_txt or ""), source_lang=source_lang)
        if not cleaned:
            continue
        s_ms = int(seg.get("start_ms", 0) or 0)
        e_ms = int(seg.get("end_ms", 0) or 0)
        if e_ms <= s_ms:
            e_ms = s_ms + max(600, min(3500, len(cleaned) * (130 if lang == "zh" else 65)))
        sid_val = int(seg.get("id") or idx)
        prepped.append({
            "id": sid_val,
            "start_ms": s_ms,
            "end_ms": e_ms,
            "text": cleaned,
            "lang": lang,
            "speaker": _norm_speaker(seg),
            "voice_override": str(seg.get("voice_override") or "female").strip(),
            "bbox_json": str(seg.get("bbox_json") or ""),
            "words": list(seg.get("words") or []),
            "source_ids": [sid_val],
        })

    if not prepped:
        return []

    if preserve_row_ids:
        out_preserved: List[CleanSegment] = []
        for item in prepped:
            item["end_ms"] = max(int(item["start_ms"]) + 300, int(item["end_ms"]))
            out_preserved.append(CleanSegment.model_validate(item))
        return out_preserved

    prepped.sort(key=lambda x: (int(x["start_ms"]), int(x["id"])))

    merged: List[Dict[str, Any]] = []
    for cur in prepped:
        if not merged:
            merged.append(cur)
            continue
        prev = merged[-1]
        gap = int(cur["start_ms"]) - int(prev["end_ms"])
        comb_dur = max(int(cur["end_ms"]), int(prev["end_ms"])) - int(prev["start_ms"])
        same_speaker = prev["speaker"] == cur["speaker"]

        # Drop near-identical OCR echo frames while remembering absorbed source IDs
        if gap <= 800 and prev["text"] == cur["text"]:
            prev["end_ms"] = max(int(prev["end_ms"]), int(cur["end_ms"]))
            prev["source_ids"].extend(cur["source_ids"])
            continue

        prev_dur = int(prev["end_ms"]) - int(prev["start_ms"])
        cur_dur = int(cur["end_ms"]) - int(cur["start_ms"])
        prev_lang = prev["lang"]
        char_cap = max_chars_zh if prev_lang == "zh" else max_chars_en
        comb_len = len(prev["text"]) + len(cur["text"]) + (0 if prev_lang == "zh" else 1)

        should_merge = (
            same_speaker
            and gap <= merge_gap_ms
            and comb_dur <= max_duration_ms
            and comb_len <= char_cap
            and (
                _is_incomplete_clause(prev["text"], prev_lang)
                or prev_dur < min_duration_ms
                or cur_dur < min_duration_ms
            )
        )
        if should_merge:
            joiner = "" if (prev["lang"] == "zh" and cur["lang"] == "zh") else " "
            prev["text"] = f"{prev['text']}{joiner}{cur['text']}".strip()
            prev["end_ms"] = max(int(prev["end_ms"]), int(cur["end_ms"]))
            prev["source_ids"].extend(cur["source_ids"])
            if not prev["bbox_json"] and cur["bbox_json"]:
                prev["bbox_json"] = cur["bbox_json"]
            if cur["words"]:
                prev["words"].extend(cur["words"])
        else:
            merged.append(cur)

    # Guarantee monotonic order cleanly without overlapping start times
    out: List[CleanSegment] = []
    for item in merged:
        s_ms = int(item["start_ms"])
        e_ms = max(s_ms + 300, int(item["end_ms"]))
        if out and s_ms < out[-1].end_ms:
            # Tiny overlap adjustment only if overlap is < 150ms
            if out[-1].end_ms - s_ms < 150:
                s_ms = out[-1].end_ms + 20
                e_ms = max(s_ms + 300, e_ms)
        item["start_ms"] = s_ms
        item["end_ms"] = e_ms
        out.append(CleanSegment.model_validate(item))
    return out

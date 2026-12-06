# -*- coding: utf-8 -*-
"""
core/segment_cleaner.py
Unified ASR & OCR Segment Cleaning, Deduplication, Sentence Merging & Hallucination Filter:
  - Filters hallucinated lines (avg_logprob < -1.0, no_speech_prob > 0.6, known promo/junk phrases,
    repeated identical lines)
  - Fixes OCR artifacts & stray spacing inside CJK strings
  - Merges consecutive broken/short fragments (< 0.8s or incomplete clause without terminal punct)
    that belong to the same spoken sentence when gap < 0.5s
  - Splits overly long multi-sentence segments cleanly at sentence punctuation or word-timestamp gaps
  - Enforces monotonic non-overlapping timecodes (`seg.start >= prev.end`) and default speaker IDs
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional

from core.sentence_splitter import (
    clean_chinese_text,
    is_junk_text,
    split_segment_with_words,
    split_segment_proportional,
)

_TERMINAL_ZH_PUNCT = ("。", "！", "？", "!", "?", "；", ";")
_HALLUCINATION_PHRASES = (
    "字幕由", "字幕提供", "请订阅", "請訂閱", "感谢收看", "感謝收看",
    "谢谢观看", "謝謝觀看", "欢迎订阅", "歡迎訂閱", "点赞关注", "點贊關注",
    "amara.org", "subtitle by", "transcribed by",
)


class SegmentCleaner:
    """
    Normalizes, cleans, merges, splits, and deduplicates raw ASR/OCR segments
    across both legacy MainWindow SQLite format (`start_ms`, `end_ms`, `zh_text`)
    and unified Studio schema (`start`, `end`, `text`).
    """

    @staticmethod
    def fix_ocr_text(text: str, strip_trailing_comma: bool = True) -> str:
        """Cleans common RapidOCR / PaddleOCR typos and stray CJK spaces."""
        t = str(text or "").strip()
        if not t:
            return ""
        t = re.sub(r"(?<=[一-鿿])\s+(?=[一-鿿])", "", t)
        t = re.sub(r"\s+", " ", t)
        t = re.sub(r"^[，,。！？!?；;、…·•\-=_|\s]+", "", t)
        t = re.sub(r"[·•\-=_|\s]+$", "", t)
        t = re.sub(r"([，,。！？!?])\1+", r"\1", t)
        t = t.replace(" | ", "").replace("|", "").strip()
        if strip_trailing_comma:
            return clean_chinese_text(t)
        return t

    @staticmethod
    def is_hallucination(seg: Dict[str, Any]) -> bool:
        """Detects Whisper/OCR hallucinations by confidence metrics and known junk patterns."""
        txt = clean_chinese_text(str(seg.get("zh_text") or seg.get("text") or ""))
        if not txt or is_junk_text(txt):
            return True
        low = txt.lower()
        if any(p in low for p in _HALLUCINATION_PHRASES):
            return True

        avg_lp = seg.get("avg_logprob")
        if avg_lp is not None:
            try:
                if float(avg_lp) < -1.45:
                    return True
            except (TypeError, ValueError):
                pass

        no_sp = seg.get("no_speech_prob")
        if no_sp is not None:
            try:
                if float(no_sp) > 0.78:
                    return True
            except (TypeError, ValueError):
                pass

        # Pure non-lexical repetition e.g. "嗯嗯嗯嗯嗯" or single symbol
        stripped = re.sub(r"[，,。！？!?.\s]", "", txt)
        if not stripped:
            return True
        if len(stripped) >= 4 and len(set(stripped)) == 1:
            return True
        return False

    @staticmethod
    def _extract_ms(seg: Dict[str, Any]) -> tuple[int, int]:
        if "start_ms" in seg and "end_ms" in seg:
            s_ms = int(seg.get("start_ms") or 0)
            e_ms = int(seg.get("end_ms") or (s_ms + 800))
        else:
            s_ms = int(round(float(seg.get("start", 0.0)) * 1000))
            e_ms = int(round(float(seg.get("end", float(seg.get("start", 0.0)) + 0.8)) * 1000))
        return max(0, s_ms), max(s_ms + 250, e_ms)

    @staticmethod
    def _similar_zh(a: str, b: str) -> bool:
        ca = re.sub(r"[^\w\u4e00-\u9fff]", "", a or "")
        cb = re.sub(r"[^\w\u4e00-\u9fff]", "", b or "")
        if not ca or not cb:
            return False
        if ca == cb:
            return True
        return SequenceMatcher(None, ca, cb).ratio() >= 0.85

    @classmethod
    def clean_segments(
        cls,
        segments: List[Dict[str, Any]],
        min_duration_ms: int = 800,
        max_duration_ms: int = 7000,
        max_chars: int = 36,
        merge_gap_ms: int = 500,
        min_gap_between_ms: int = 20,
    ) -> List[Dict[str, Any]]:
        """
        Full clean & normalize pipeline preserving both legacy keys (`start_ms`, `end_ms`, `zh_text`, ...)
        and optional unified keys (`speaker`, `words`).
        """
        if not segments:
            return []

        # 1. Clean text + filter hallucinations
        cleaned: List[Dict[str, Any]] = []
        for idx, raw in enumerate(segments):
            s = dict(raw)
            txt = cls.fix_ocr_text(str(s.get("zh_text") or s.get("text") or ""), strip_trailing_comma=False)
            s["zh_text"] = txt
            if "text" in s or not s.get("zh_text"):
                s["text"] = txt
            if cls.is_hallucination(s):
                continue

            s_ms, e_ms = cls._extract_ms(s)
            s["start_ms"] = s_ms
            s["end_ms"] = e_ms
            if not s.get("speaker"):
                s["speaker"] = s.get("voice_override") or "SPEAKER_01"
            cleaned.append(s)

        if not cleaned:
            return []

        cleaned.sort(key=lambda x: int(x["start_ms"]))

        # 2. Split overly long multi-sentence segments FIRST (at punctuation or word timestamps)
        split_list: List[Dict[str, Any]] = []
        for seg in cleaned:
            txt = seg["zh_text"]
            dur = int(seg["end_ms"]) - int(seg["start_ms"])
            if len(txt) > max_chars or dur > max_duration_ms:
                if seg.get("words"):
                    pieces = split_segment_with_words(seg, max_chars=max_chars, max_duration_ms=max_duration_ms)
                else:
                    pieces = split_segment_proportional(seg, max_chars=max_chars, max_duration_ms=max_duration_ms)
                for p in pieces:
                    p.setdefault("speaker", seg.get("speaker", "SPEAKER_01"))
                    split_list.append(p)
            else:
                split_list.append(seg)

        # 3. Merge broken consecutive lines (< min_duration_ms or incomplete clause) + deduplicate repeats
        merged: List[Dict[str, Any]] = []
        for seg in split_list:
            txt = cls.fix_ocr_text(seg.get("zh_text", ""), strip_trailing_comma=False)
            if not txt or cls.is_hallucination({"zh_text": txt}):
                continue
            seg["zh_text"] = txt

            if not merged:
                merged.append(seg)
                continue

            prev = merged[-1]
            prev_txt = prev["zh_text"]
            gap = int(seg["start_ms"]) - int(prev["end_ms"])
            combined_dur = max(int(seg["end_ms"]), int(prev["end_ms"])) - int(prev["start_ms"])

            # Drop immediate duplicate hallucination / static OCR echo
            if gap <= 800 and cls._similar_zh(prev_txt, txt):
                prev["end_ms"] = max(int(prev["end_ms"]), int(seg["end_ms"]))
                if len(txt) > len(prev_txt):
                    prev["zh_text"] = txt
                continue

            prev_dur = int(prev["end_ms"]) - int(prev["start_ms"])
            cur_dur = int(seg["end_ms"]) - int(seg["start_ms"])
            same_speaker = (
                not seg.get("voice_override")
                or not prev.get("voice_override")
                or seg.get("voice_override") == prev.get("voice_override")
            )
            incomplete_prev = not prev_txt.endswith(_TERMINAL_ZH_PUNCT)
            short_fragment = (prev_dur < min_duration_ms or cur_dur < min_duration_ms)

            # Merge if previous clause wasn't finished OR either side is tiny (<0.8s) and close (<0.5s gap)
            if (
                same_speaker
                and gap <= merge_gap_ms
                and combined_dur <= max_duration_ms
                and (len(prev_txt) + len(txt) <= max_chars)
                and (short_fragment or (incomplete_prev and gap <= 280))
            ):
                prev["zh_text"] = f"{prev_txt}{txt}" if _is_cjk_joinable(prev_txt[-1]) and _is_cjk_joinable(txt[0]) else f"{prev_txt} {txt}"
                prev["end_ms"] = max(int(prev["end_ms"]), int(seg["end_ms"]))
                if not prev.get("bbox_json") and seg.get("bbox_json"):
                    prev["bbox_json"] = seg["bbox_json"]
            else:
                merged.append(seg)

        # 4. Enforce monotonic timing + clean output schema fields
        final_segs: List[Dict[str, Any]] = []
        for idx, s in enumerate(merged, start=1):
            s_ms = int(s["start_ms"])
            e_ms = max(s_ms + 300, int(s["end_ms"]))
            if final_segs:
                prev_end = int(final_segs[-1]["end_ms"])
                if s_ms < prev_end + min_gap_between_ms:
                    s_ms = prev_end + min_gap_between_ms
                    e_ms = max(s_ms + 300, e_ms)

            item = dict(s)
            item["id"] = int(s.get("id") or idx)
            item["start_ms"] = s_ms
            item["end_ms"] = e_ms
            item["start"] = round(s_ms / 1000.0, 2)
            item["end"] = round(e_ms / 1000.0, 2)
            zh_final = clean_chinese_text(s["zh_text"])
            item["zh_text"] = zh_final
            item["text"] = zh_final
            item.setdefault("voice_override", "")
            item.setdefault("speaker", item["voice_override"] or "SPEAKER_01")
            item.pop("words", None)
            final_segs.append(item)

        return final_segs


def _is_cjk(ch: str) -> bool:
    return bool(ch and ("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf"))


def _is_cjk_joinable(ch: str) -> bool:
    return _is_cjk(ch) or ch in "，。！？、：；…「」『』（）"

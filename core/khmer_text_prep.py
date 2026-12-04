# -*- coding: utf-8 -*-
"""
core/khmer_text_prep.py
Phase 2 Khmer Text Preparation & Subtitle Word-Wrapping Engine:
  1. Unicode NFC normalization & removal of zero-width spaces / stray junk chars.
  2. Numbers, decimals, currencies ($, KHR, CNY), percentages, dates, times,
     and common English abbreviations/words -> natural speakable Khmer words.
  3. Natural pause chunking (។ ៖ , ? ! ;) guaranteeing the FINAL clause/word is NEVER dropped.
  4. Subtitle word-boundary wrapping (max 2 lines, ~32 chars/line) using `khmernltk`
     when installed or built-in Khmer orthographic cluster segmentation + optional ZWSP.
  5. Normalized Khmer similarity & ending-word verification for the Phase 2 STT Verify loop.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Dict, List, Tuple

from core.somleng_engine import SomlengKhmerNormalizer
from core.translator import strip_chinese_from_khmer

# Khmer Unicode block check
_KHMER_RE = re.compile(r"[\u1780-\u17FF]")

# Common English words / acronyms appearing in Khmer movie/drama subtitles -> speakable Khmer
_ENGLISH_SPOKEN_MAP: Dict[str, str] = {
    "ceo": "អគ្គនាយក",
    "vip": "វីអាយភី",
    "ok": "អូខេ",
    "okay": "អូខេ",
    "hello": "ហេឡូ",
    "hi": "ហាយ",
    "bye": "បាយ",
    "sorry": "សុំទោស",
    "boss": "មេ",
    "app": "អ៊ែប",
    "sms": "សារអេសអឹមអេស",
    "wifi": "វ៉ាយហ្វាយ",
    "wi-fi": "វ៉ាយហ្វាយ",
    "gps": "ជីភីអេស",
    "dna": "ឌីអិនអេ",
    "ai": "អេអាយ",
    "tv": "ទូរទស្សន៍",
    "id": "អត្តសញ្ញាណ",
    "qr": "ឃ្យូអរ",
    "pc": "កុំព្យូទ័រ",
    "video": "វីដេអូ",
    "live": "ឡាយ",
    "online": "អនឡាញ",
    "offline": "អហ្វឡាញ",
    "km": "គីឡូម៉ែត្រ",
    "kg": "គីឡូក្រាម",
    "cm": "សង់ទីម៉ែត្រ",
    "mm": "មីលីម៉ែត្រ",
    "mg": "មីលីក្រាម",
    "ml": "មីលីលីត្រ",
}

_KHMER_MONTHS: Dict[int, str] = {
    1: "មករា", 2: "កុម្ភៈ", 3: "មីនា", 4: "មេសា",
    5: "ឧសភា", 6: "មិថុនា", 7: "កក្កដា", 8: "សីហា",
    9: "កញ្ញា", 10: "តុលា", 11: "វិច្ឆិកា", 12: "ធ្នូ",
}

_KH_TO_ARABIC = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")


class KhmerTextPreparator:
    """Normalizes, expands, chunks, wraps, and scores Khmer text for TTS & subtitles."""

    @staticmethod
    def clean_unicode(text: str) -> str:
        """NFC-normalizes Unicode and removes stray control / zero-width chars / Chinese leaks."""
        if not text:
            return ""
        t = unicodedata.normalize("NFC", str(text))
        t = strip_chinese_from_khmer(t)
        # Strip zero-width spaces, joiners, BOM, bidi controls that break TTS prosody
        t = re.sub(r"[\u200b\u200c\u200d\u200e\u200f\ufeff\u00ad]", "", t)
        # Strip markdown artifacts that confuse TTS engines
        t = re.sub(r"[`*_~#<>\|\^\\]", " ", t)
        # Replace Khmeros/deprecated ligatures or doubled Khmer signs cleanly
        t = re.sub(r"\s+", " ", t).strip()
        return t

    @classmethod
    def _num_to_words(cls, n: int) -> str:
        if n > 999_999_999:
            return " ".join(SomlengKhmerNormalizer.DIGITS_MAP.get(ch, ch) for ch in str(n))
        return SomlengKhmerNormalizer.int_to_khmer_words(n)

    @classmethod
    def _decimal_to_words(cls, num_str: str) -> str:
        clean = num_str.translate(_KH_TO_ARABIC).strip()
        if "." not in clean:
            return cls._num_to_words(int(clean))
        whole_s, frac_s = clean.split(".", 1)
        whole_w = cls._num_to_words(int(whole_s or "0"))
        frac_w = " ".join(SomlengKhmerNormalizer.DIGITS_MAP.get(ch, ch) for ch in frac_s if ch.isdigit())
        return f"{whole_w} ចុច {frac_w}".strip()

    @classmethod
    def prepare_for_tts(cls, text: str) -> str:
        """
        Converts raw translated Khmer text into 100% clean, speakable Khmer:
        - NFC + invisible/stray char removal
        - Dates (YYYY-MM-DD / DD/MM/YYYY) -> spoken Khmer
        - Times (HH:MM) -> spoken Khmer
        - Currency & percentages & decimals & integers -> spoken Khmer words
        - Common English acronyms/words -> speakable Khmer phonetics
        """
        t = cls.clean_unicode(text)
        if not t:
            return ""

        # Convert Khmer numerals temporarily to Arabic so regexes handle dates/times/decimals uniformly
        t = t.translate(_KH_TO_ARABIC)

        # 1. Titles before names (Dr. / Mr. / Ms.)
        t = re.sub(r"\bDr\.\s*", "វេជ្ជបណ្ឌិត ", t, flags=re.IGNORECASE)
        t = re.sub(r"\bMr\.\s*", "លោក ", t, flags=re.IGNORECASE)
        t = re.sub(r"\b(?:Ms|Mrs)\.\s*", "អ្នកនាង ", t, flags=re.IGNORECASE)

        # 2. ISO Dates: 2026-12-04 or 2026/12/04
        def _repl_iso_date(m: re.Match) -> str:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                m_word = _KHMER_MONTHS.get(mo, cls._num_to_words(mo))
                return f"ថ្ងៃទី{cls._num_to_words(d)} ខែ{m_word} ឆ្នាំ{cls._num_to_words(y)}"
            return m.group(0)

        t = re.sub(r"\b(19\d{2}|20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", _repl_iso_date, t)

        # 3. DD/MM/YYYY dates
        def _repl_dmy_date(m: re.Match) -> str:
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                m_word = _KHMER_MONTHS.get(mo, cls._num_to_words(mo))
                return f"ថ្ងៃទី{cls._num_to_words(d)} ខែ{m_word} ឆ្នាំ{cls._num_to_words(y)}"
            return m.group(0)

        t = re.sub(r"\b(\d{1,2})[-/](\d{1,2})[-/](19\d{2}|20\d{2})\b", _repl_dmy_date, t)

        # 4. Times: 10:30 or 08:05
        def _repl_time(m: re.Match) -> str:
            prefix = m.group(1) or ""
            hr, mn = int(m.group(2)), int(m.group(3))
            if 0 <= hr <= 24 and 0 <= mn <= 59:
                hr_w = cls._num_to_words(hr)
                mn_w = "គត់" if mn == 0 else f"{cls._num_to_words(mn)}នាទី"
                base = hr_w if prefix else f"ម៉ោង{hr_w}"
                return f"{base} {mn_w}".strip()
            return m.group(0)

        t = re.sub(r"(ម៉ោង\s*)?\b(\d{1,2}):(\d{2})\b", _repl_time, t)

        # 5. Currencies with optional decimals ($12.50, ¥500, 100 USD, 5000៛)
        t = re.sub(
            r"\$(\d+(?:\.\d+)?)",
            lambda m: cls._decimal_to_words(m.group(1)) + "ដុល្លារ",
            t,
        )
        t = re.sub(
            r"(\d+(?:\.\d+)?)\s*(?:USD|usd|ដុល្លារ)",
            lambda m: cls._decimal_to_words(m.group(1)) + "ដុល្លារ",
            t,
        )
        t = re.sub(
            r"(\d+(?:\.\d+)?)\s*(?:៛|KHR|khr|រៀល)",
            lambda m: cls._decimal_to_words(m.group(1)) + "រៀល",
            t,
        )
        t = re.sub(
            r"[¥￥](\d+(?:\.\d+)?)",
            lambda m: cls._decimal_to_words(m.group(1)) + "យន់",
            t,
        )
        t = re.sub(
            r"(\d+(?:\.\d+)?)\s*(?:%|ភាគរយ)",
            lambda m: cls._decimal_to_words(m.group(1)) + "ភាគរយ",
            t,
        )

        # 6. Decimals & remaining comma-formatted numbers (e.g. 1,500 or 3.5)
        t = re.sub(r"\b(\d{1,3}(?:,\d{3})+)\b", lambda m: m.group(1).replace(",", ""), t)
        t = re.sub(r"\b(\d+\.\d+)\b", lambda m: cls._decimal_to_words(m.group(1)), t)

        # 7. English common tokens & measurements before final integer pass
        def _repl_eng(m: re.Match) -> str:
            tok = m.group(0)
            low = tok.lower()
            if low in _ENGLISH_SPOKEN_MAP:
                return _ENGLISH_SPOKEN_MAP[low]
            return tok

        t = re.sub(r"\b[A-Za-z][A-Za-z\-]{1,12}\b", _repl_eng, t)

        # 8. Standalone integers via SomlengKhmerNormalizer
        t = SomlengKhmerNormalizer.normalize_text(t)

        # Final clean spacing without stripping punctuation needed by TTS prosody
        t = re.sub(r"\s+", " ", t).strip()
        return t

    @classmethod
    def split_at_natural_pauses(cls, text: str, max_chunk_chars: int = 75) -> List[str]:
        """
        Splits long Khmer text ONLY at natural pause boundaries (`។`, `៖`, `!`, `?`, `,`, `;`, whitespace)
        so each chunk <= `max_chunk_chars` when possible.
        Guarantees the FINAL clause/words are NEVER dropped or left behind!
        """
        clean = cls.clean_unicode(text)
        if not clean:
            return []
        limit = max(20, int(max_chunk_chars or 75))
        if len(clean) <= limit:
            return [clean]

        # Break into clause-preserving tokens retaining trailing delimiters
        pieces = [p.strip() for p in re.split(r"(?<=[។៕!?;៖,])\s*", clean) if p.strip()]
        chunks: List[str] = []
        buf = ""

        def _flush_buf(text_buf: str):
            text_buf = text_buf.strip()
            if not text_buf:
                return
            if len(text_buf) <= limit:
                chunks.append(text_buf)
                return
            # Sub-split overly long single clause at spaces, or cluster boundaries as last resort
            words = [w for w in text_buf.split(" ") if w]
            if len(words) > 1:
                cur = ""
                for w in words:
                    cand = f"{cur} {w}".strip() if cur else w
                    if len(cand) <= limit:
                        cur = cand
                    else:
                        if cur:
                            chunks.append(cur)
                        if len(w) > limit:
                            chunks.extend(cls._split_khmer_clusters_to_limit(w, limit))
                            cur = ""
                        else:
                            cur = w
                if cur:
                    chunks.append(cur)
            else:
                chunks.extend(cls._split_khmer_clusters_to_limit(text_buf, limit))

        for piece in pieces:
            if not buf:
                buf = piece
            elif len(buf) + 1 + len(piece) <= limit:
                buf = f"{buf} {piece}"
            else:
                _flush_buf(buf)
                buf = piece

        if buf:
            _flush_buf(buf)

        # Merge tiny trailing fragments (< 6 non-space chars) ONLY if total stays reasonable, else keep complete!
        if len(chunks) >= 2 and len(re.sub(r"\s+", "", chunks[-1])) < 6:
            if len(chunks[-2]) + 1 + len(chunks[-1]) <= limit + 18:
                tail = chunks.pop()
                chunks[-1] = f"{chunks[-1]} {tail}".strip()

        return chunks or [clean]

    @staticmethod
    def _split_khmer_clusters(word: str) -> List[str]:
        """Splits Khmer string strictly at orthographic syllable boundaries (base consonant + coeng + vowels)."""
        if not word:
            return []
        clusters: List[str] = []
        i = 0
        n = len(word)
        while i < n:
            j = i + 1
            while j < n:
                ch = word[j]
                code = ord(ch)
                if ch == "\u17d2":  # Coeng subscript joiner consumes following consonant
                    j += 2 if (j + 1) < n else 1
                    continue
                if 0x17B6 <= code <= 0x17D1 or code == 0x17D3 or code == 0x17DD:
                    j += 1
                    continue
                break
            clusters.append(word[i:j])
            i = j
        return clusters

    @classmethod
    def _split_khmer_clusters_to_limit(cls, text: str, limit: int) -> List[str]:
        clusters = cls._split_khmer_clusters(text)
        out: List[str] = []
        cur = ""
        for cl in clusters:
            if cur and len(cur) + len(cl) > limit:
                out.append(cur)
                cur = cl
            else:
                cur += cl
        if cur:
            out.append(cur)
        return out or [text]

    @classmethod
    def segment_khmer_words(cls, text: str) -> List[str]:
        """
        Segments Khmer text into word tokens using `khmernltk` if installed,
        or orthographic space/cluster fallback. Never breaks inside a syllable cluster!
        """
        clean = unicodedata.normalize("NFC", str(text or "")).strip()
        if not clean:
            return []
        try:
            from khmernltk import word_tokenize  # type: ignore
            tokens = [t for t in word_tokenize(clean, return_tokens=True) if t]
            if tokens:
                return tokens
        except Exception:
            pass
        # Fallback: preserve existing spaces, split only whitespace/punctuation boundaries cleanly
        return [tok for tok in re.split(r"(\s+)", clean) if tok]

    @classmethod
    def wrap_khmer_subtitle_lines(
        cls,
        text: str,
        max_chars_per_line: int = 32,
        max_lines: int = 2,
        insert_zwsp: bool = False,
    ) -> List[str]:
        """
        Wraps Khmer subtitles into <= `max_lines` balanced lines of <= `max_chars_per_line`
        at valid word / syllable boundaries, with optional U+200B ZWSP word separators for libass/SRT.
        """
        clean = cls.clean_unicode(text)
        if not clean:
            return []

        tokens = cls.segment_khmer_words(clean)
        lines: List[str] = []
        cur = ""
        max_c = max(14, int(max_chars_per_line or 32))

        for tok in tokens:
            if tok.isspace():
                if cur and not cur.endswith(" "):
                    cur += " "
                continue
            sep = ""
            if cur and not cur.endswith(" ") and insert_zwsp and _KHMER_RE.search(cur[-1]) and _KHMER_RE.search(tok[0]):
                sep = "\u200b"
            cand = f"{cur}{sep}{tok}"
            if len(cand.replace("\u200b", "")) <= max_c:
                cur = cand
            else:
                if cur.strip():
                    lines.append(cur.strip())
                if len(tok) > max_c:
                    sub_chunks = cls._split_khmer_clusters_to_limit(tok, max_c)
                    lines.extend(sub_chunks[:-1])
                    cur = sub_chunks[-1]
                else:
                    cur = tok

        if cur.strip():
            lines.append(cur.strip())

        if max_lines > 0 and len(lines) > max_lines:
            merged_tail = " ".join(lines[max_lines - 1 :])
            lines = lines[: max_lines - 1] + [merged_tail]
        return lines or [clean]

    @classmethod
    def khmer_similarity(cls, intended: str, recognized: str) -> Tuple[float, bool]:
        """
        Computes normalized Khmer similarity (0.0..1.0) and whether the final phrase/ending word
        of `intended` is intact inside `recognized`.
        """
        def _norm(s: str) -> str:
            t = cls.prepare_for_tts(s or "")
            t = re.sub(r"[។៕!?.,;:'\"«»()\[\]\-\s]+", "", t)
            return t

        a = _norm(intended)
        b = _norm(recognized)
        if not a and not b:
            return 1.0, True
        if not a or not b:
            return 0.0, False

        seq_ratio = difflib.SequenceMatcher(None, a, b).ratio()

        # Check ending integrity using final ~4..8 chars (trailing 1-2 syllables)
        tail_len = min(len(a), max(3, min(8, len(a) // 3 or len(a))))
        a_tail = a[-tail_len:]
        ending_intact = (a_tail in b[-max(len(a_tail) + 6, int(len(b) * 0.45)) :]) or (
            difflib.SequenceMatcher(None, a_tail, b[-tail_len:]).ratio() >= 0.72
        )

        # Combined score penalizes missing endings explicitly
        score = seq_ratio if ending_intact else min(seq_ratio, 0.78)
        return round(float(score), 4), bool(ending_intact)

    @staticmethod
    def count_graphemes(text: str, strip_whitespace: bool = True) -> int:
        """Count Khmer Unicode grapheme clusters (`\\X`) accurately instead of raw `len()`."""
        from core.translators.auto_checks import count_khmer_graphemes
        return count_khmer_graphemes(text, strip_whitespace=strip_whitespace)

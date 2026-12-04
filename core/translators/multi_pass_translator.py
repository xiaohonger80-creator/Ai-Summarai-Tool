# -*- coding: utf-8 -*-
"""
core/translators/multi_pass_translator.py
Multi-Pass Context-Aware Translation Pipeline (Flowcharts 2 & 3, Phase 1):
  1. Context Analyzer -> JSON Story Bible (genre, setting, era, characters, relationships, tone, glossary)
  2. Pass 1: Meaning & Intent Translation (batches 10-20, sliding window: 5 prev + 3 next + Story Bible + TM)
  3. Pass 2: Colloquial Spoken Khmer Localization (pronoun_rules.json, khmer_slang_dictionary.json,
             20 BAD-vs-GOOD examples, TM few-shots, "Would a Cambodian say this out loud?" check)
  4. Critic / Reviewer (separate LLM call scoring 1-10; score < 8 loops back to Pass 2 up to 3 times)
  5. Timing Rewrite helper (`rewrite_shorter_for_timing`) for Phase 3 Strategy (d)
  6. Checkpoint & resume support + Free/Offline intelligent fallback using Slang + Pronoun + TM rules.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from config.settings import SubtitleSettings
from core.khmer_text_prep import KhmerTextPreparator
from core.translation_memory import TranslationMemory
from core.translator import ZHtoKHTranslator, strip_chinese_from_khmer
from core.translators.base import BaseTranslator
from core.translators.providers import UnifiedLLMClient


def _load_json_safe(path: str, default: Any) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _load_prompt_template(path: str, fallback: str = "") -> str:
    p = Path(path)
    if p.exists():
        try:
            return p.read_text(encoding="utf-8")
        except Exception:
            pass
    return fallback


def _render_template(tpl: str, mapping: Dict[str, Any]) -> str:
    """Safely substitutes ONLY known `{key}` placeholders without breaking JSON `{...}` blocks."""
    def _repl(m: re.Match) -> str:
        k = m.group(1)
        if k in mapping:
            return str(mapping[k])
        return m.group(0)
    return re.sub(r"\{([a-zA-Z0-9_]+)\}", _repl, tpl)


class MultiPassKhmerTranslator(BaseTranslator):
    """
    Replaces literal 1-pass translation with Story Bible + Pass 1 + Pass 2 + Critic Loop (>= 8/10)
    backed by external `/prompts/*.md` templates, editable dictionaries, and Translation Memory.
    """

    def __init__(
        self,
        llm_client: Optional[UnifiedLLMClient] = None,
        legacy_translator: Optional[ZHtoKHTranslator] = None,
        glossary: Optional[List[Dict[str, Any]]] = None,
        translation_memory: Optional[TranslationMemory] = None,
        pipeline_cfg: Optional[Dict[str, Any]] = None,
        checkpoint_dir: Optional[str] = None,
    ):
        self.cfg = dict(SubtitleSettings.load_pipeline_config())
        if pipeline_cfg:
            self.cfg.update(pipeline_cfg)
        self.llm_client = llm_client
        self.legacy_translator = legacy_translator
        self.glossary = list(glossary or [])
        self.tm = translation_memory or TranslationMemory()
        self.checkpoint_dir = Path(checkpoint_dir) if checkpoint_dir else None

        self.slang_data = _load_json_safe("config/khmer_slang_dictionary.json", {"entries": []})
        self.pronoun_rules = _load_json_safe("config/pronoun_rules.json", {"relationships": {}, "stiff_to_spoken_replacements": []})
        self.few_shots = _load_json_safe("config/few_shot_dubbing_examples.json", {"examples": []})

        self.story_bible: Dict[str, Any] = {}

    @classmethod
    def parse_json_payload(cls, raw_text: str) -> Any:
        """Robust JSON parser stripping markdown code fences and extracting the first JSON object/array."""
        if not raw_text:
            return None
        cleaned = str(raw_text).strip()
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()
        try:
            return json.loads(cleaned)
        except Exception:
            pass
        # Extract JSON block substring as fallback
        for opener, closer in (("{", "}"), ("[", "]")):
            i0 = cleaned.find(opener)
            i1 = cleaned.rfind(closer)
            if i0 >= 0 and i1 > i0:
                try:
                    return json.loads(cleaned[i0 : i1 + 1])
                except Exception:
                    continue
        return None

    def _has_real_llm(self) -> bool:
        if self.legacy_translator is not None:
            m = (self.legacy_translator.model or "").lower()
            b = (self.legacy_translator.base_url or "").lower()
            is_local = "localhost" in b or "127.0.0.1" in b
            is_free_llm = "pollinations" in b or "pollinations" in m or m == "free-ai"
            if is_free_llm:
                return True
            if m != "google-free" and b != "google-free" and (self.legacy_translator.api_key or is_local):
                return True
        if self.llm_client is not None:
            if self.llm_client.provider in ("ollama", "free"):
                return True
            if self.llm_client.cloud_api_key and "free" not in (self.llm_client.model_name or "").lower():
                return True
            if ":free" in (self.llm_client.model_name or "").lower() and self.llm_client.cloud_api_key:
                return True
        return False

    def _call_llm_structured(self, prompt_text: str, temperature: float = 0.25, max_tokens: int = 2400) -> Any:
        """Calls configured LLM (Gemini Pool / OpenAI / Ollama) with JSON schema retry (max 3)."""
        for attempt in range(3):
            parsed = None
            if self.legacy_translator is not None and self._has_real_llm():
                parsed = self.legacy_translator._call_llm_json(prompt_text, temperature=temperature, max_tokens=max_tokens)
            elif self.llm_client is not None and self._has_real_llm():
                parsed = self.llm_client.generate_json(prompt_text, system_prompt="", timeout=35)
            if isinstance(parsed, (dict, list)) and parsed:
                return parsed
            time.sleep(0.35 * (attempt + 1))
        return None

    def _glossary_text_block(self, story_glossary: Optional[Dict[str, str]] = None) -> str:
        lines: List[str] = []
        seen: set[str] = set()
        for g in self.glossary:
            src = str(g.get("zh_term") or g.get("src_term") or "").strip()
            dst = str(g.get("kh_term") or "").strip()
            if src and dst and src not in seen:
                seen.add(src)
                lines.append(f"- {src} => {dst}")
        if isinstance(story_glossary, dict):
            for k, v in story_glossary.items():
                sk, sv = str(k).strip(), str(v).strip()
                if sk and sv and sk not in seen:
                    seen.add(sk)
                    lines.append(f"- {sk} => {sv}")
        return "\n".join(lines[:120]) or "(No custom glossary overrides)"

    def _tm_text_block(self, batch_texts: List[str]) -> str:
        top_k = int(self.cfg.get("translation_memory_top_k", 5))
        matches = self.tm.retrieve_for_batch(batch_texts, top_k=top_k)
        if not matches:
            return "(No prior Translation Memory entries yet)"
        rows = []
        for m in matches:
            lit = f" [avoid literal: {m['literal_text']}]" if m.get("literal_text") else ""
            rows.append(f"- SRC: {m['src_text']} => SPOKEN KH: {m['natural_kh']}{lit}")
        return "\n".join(rows)

    def _slang_text_block(self) -> str:
        entries = self.slang_data.get("entries") or []
        return "\n".join(
            f"- {e['zh']} (NOT literal '{e.get('literal_bad', '')}') => '{e['natural_kh']}' ({e.get('note', '')})"
            for e in entries[:25]
            if e.get("zh") and e.get("natural_kh")
        )

    def _pronoun_text_block(self) -> str:
        rels = self.pronoun_rules.get("relationships") or {}
        parts = []
        for rel_name, info in rels.items():
            parts.append(
                f"- {rel_name}: self={info.get('speaker_self')}, you={info.get('listener_you')}, "
                f"particles={info.get('particles')} ({info.get('tone_note', '')})"
            )
        return "\n".join(parts)

    def _few_shot_block(self) -> str:
        exs = self.few_shots.get("examples") or []
        return "\n".join(
            f"[{e.get('category', 'general')}] ZH: {e['zh']} | BAD literal: {e['bad_literal']} | GOOD spoken: {e['good_spoken']}"
            for e in exs[:18]
            if e.get("zh") and e.get("good_spoken")
        )

    def _load_checkpoint(self, name: str) -> Any:
        if not self.checkpoint_dir:
            return None
        p = self.checkpoint_dir / name
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    def _save_checkpoint(self, name: str, data: Any) -> None:
        if not self.checkpoint_dir:
            return
        try:
            self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
            (self.checkpoint_dir / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def build_story_bible(self, segments: List[Dict[str, Any]], target_lang: str) -> Dict[str, Any]:
        """Step 3 / Stage 2: Runs Context Analyzer LLM once per video (resumes from checkpoint if present)."""
        cached = self._load_checkpoint("story_bible.json")
        if isinstance(cached, dict) and cached.get("genre"):
            self.story_bible = cached
            return cached

        # Sample evenly across whole script so intro, middle, and ending characters appear
        n = len(segments)
        if n <= 120:
            sample = segments
        else:
            step = max(1, n // 120)
            sample = [segments[i] for i in range(0, n, step)][:120]

        sample_lines = []
        for idx, s in enumerate(sample):
            sid = s.get("id", idx + 1)
            spk = s.get("speaker") or s.get("voice_override") or "SPEAKER"
            txt = (s.get("zh_text") or s.get("text") or "").strip()
            if txt:
                sample_lines.append(f"{sid} [{spk}]: {txt}")

        if not self._has_real_llm() or not sample_lines:
            default_bible = {
                "genre": "Chinese Drama",
                "setting": "Dialogue narrative",
                "era": "modern",
                "characters": [],
                "relationships": [],
                "scene_tones": [],
                "glossary": {},
            }
            self.story_bible = default_bible
            return default_bible

        tpl = _load_prompt_template(
            "prompts/context_analyzer.md",
            "Analyze transcript for {target_language}:\n{transcript_sample}\nReturn JSON story_bible.",
        )
        tm_block = self._tm_text_block([s.get("zh_text") or s.get("text") or "" for s in sample[:20]])
        prompt = _render_template(
            tpl,
            {
                "target_language": target_lang,
                "translation_memory_block": tm_block,
                "glossary_block": self._glossary_text_block(),
                "transcript_sample": "\n".join(sample_lines),
            },
        )
        res = self._call_llm_structured(prompt, temperature=0.25, max_tokens=2000)
        if isinstance(res, dict) and res:
            self.story_bible = res
            self._save_checkpoint("story_bible.json", res)
            return res

        return {
            "genre": "Chinese Drama",
            "setting": "Dialogue narrative",
            "era": "modern",
            "characters": [],
            "relationships": [],
            "scene_tones": [],
            "glossary": {},
        }

    def _run_pass1_batch(
        self,
        all_segs: List[Dict[str, Any]],
        start_idx: int,
        end_idx: int,
        story_bible: Dict[str, Any],
        target_lang: str,
    ) -> Dict[int, str]:
        """Pass 1: Meaning & Intent Translation with sliding window (5 prev + 3 next lines)."""
        win_prev = int(self.cfg.get("context_window_prev", 5))
        win_next = int(self.cfg.get("context_window_next", 3))
        batch = all_segs[start_idx:end_idx]

        prev_ctx = [
            {
                "id": int(s.get("id") or (i + 1)),
                "speaker": s.get("speaker") or s.get("voice_override") or "SPEAKER",
                "zh": (s.get("zh_text") or s.get("text") or "").strip(),
            }
            for i, s in enumerate(all_segs[max(0, start_idx - win_prev) : start_idx])
        ]
        next_ctx = [
            {
                "id": int(s.get("id") or (i + 1)),
                "speaker": s.get("speaker") or s.get("voice_override") or "SPEAKER",
                "zh": (s.get("zh_text") or s.get("text") or "").strip(),
            }
            for i, s in enumerate(all_segs[end_idx : min(len(all_segs), end_idx + win_next)])
        ]

        payload = []
        batch_texts = []
        for idx, s in enumerate(batch):
            sid = int(s.get("id") or (start_idx + idx + 1))
            zh = (s.get("zh_text") or s.get("text") or "").strip()
            batch_texts.append(zh)
            s_ms = int(s.get("start_ms") or round(float(s.get("start", 0.0)) * 1000))
            e_ms = int(s.get("end_ms") or round(float(s.get("end", 2.0)) * 1000))
            dur_s = round(max(0.4, (e_ms - s_ms) / 1000.0), 2)
            payload.append({
                "id": sid,
                "speaker": s.get("speaker") or s.get("voice_override") or "SPEAKER",
                "dur_s": dur_s,
                "zh": zh,
            })

        tpl = _load_prompt_template("prompts/pass1_meaning_translation.md", "")
        prompt = _render_template(
            tpl,
            {
                "target_language": target_lang,
                "story_bible_json": json.dumps(story_bible, ensure_ascii=False),
                "glossary_block": self._glossary_text_block(story_bible.get("glossary")),
                "translation_memory_block": self._tm_text_block(batch_texts),
                "prev_context_json": json.dumps(prev_ctx, ensure_ascii=False),
                "next_context_json": json.dumps(next_ctx, ensure_ascii=False),
                "batch_count": len(payload),
                "batch_lines_json": json.dumps(payload, ensure_ascii=False),
            },
        )

        out_map: Dict[int, str] = {}
        data = self._call_llm_structured(prompt, temperature=0.30, max_tokens=2400)
        items = data.get("translations") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and "id" in it:
                    val = str(it.get("meaning_translation") or it.get("translated") or it.get("kh") or "").strip()
                    if val:
                        try:
                            out_map[int(it["id"])] = val
                        except (TypeError, ValueError):
                            pass
        return out_map

    def _run_pass2_localize(
        self,
        batch: List[Dict[str, Any]],
        pass1_map: Dict[int, str],
        story_bible: Dict[str, Any],
        target_lang: str,
        critic_feedback: Optional[Dict[int, Dict[str, Any]]] = None,
    ) -> Dict[int, str]:
        """Pass 2: Localize Pass 1 into natural spoken daily Khmer / target language."""
        lines_payload = []
        batch_texts = []
        for idx, s in enumerate(batch):
            sid = int(s.get("id") or (idx + 1))
            zh = (s.get("zh_text") or s.get("text") or "").strip()
            batch_texts.append(zh)
            s_ms = int(s.get("start_ms") or round(float(s.get("start", 0.0)) * 1000))
            e_ms = int(s.get("end_ms") or round(float(s.get("end", 2.0)) * 1000))
            dur_s = round(max(0.4, (e_ms - s_ms) / 1000.0), 2)
            lines_payload.append({
                "id": sid,
                "speaker": s.get("speaker") or s.get("voice_override") or "SPEAKER",
                "dur_s": dur_s,
                "max_chars_hint": max(14, int(round(dur_s * 14.5))),
                "zh": zh,
                "pass1_meaning": pass1_map.get(sid, ""),
            })

        fb_block = "(Initial localization pass)"
        if critic_feedback:
            fb_lines = []
            for sid, info in critic_feedback.items():
                fb_lines.append(
                    f"- ID {sid} (score={info.get('score')}): {info.get('problems', '')} | Fix: {info.get('suggested_fix', '')}"
                )
            fb_block = "\n".join(fb_lines)

        tpl = _load_prompt_template("prompts/pass2_khmer_localization.md", "")
        prompt = _render_template(
            tpl,
            {
                "target_language": target_lang,
                "story_bible_json": json.dumps(story_bible, ensure_ascii=False),
                "pronoun_rules_block": self._pronoun_text_block(),
                "slang_dictionary_block": self._slang_text_block(),
                "few_shot_examples_block": self._few_shot_block(),
                "translation_memory_block": self._tm_text_block(batch_texts),
                "critic_feedback_block": fb_block,
                "lines_payload_json": json.dumps(lines_payload, ensure_ascii=False),
            },
        )

        out_map: Dict[int, str] = {}
        data = self._call_llm_structured(prompt, temperature=0.35, max_tokens=2600)
        items = data.get("localized") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and "id" in it:
                    val = str(it.get("spoken_translation") or it.get("translated") or it.get("kh") or "").strip()
                    if val:
                        try:
                            out_map[int(it["id"])] = val
                        except (TypeError, ValueError):
                            pass
        return out_map

    def _run_critic_review(
        self,
        batch: List[Dict[str, Any]],
        candidate_map: Dict[int, str],
        story_bible: Dict[str, Any],
        target_lang: str,
    ) -> Dict[int, Dict[str, Any]]:
        """Separate Critic / Reviewer LLM call scoring 1-10."""
        payload = [
            {
                "id": int(s.get("id") or (idx + 1)),
                "speaker": s.get("speaker") or s.get("voice_override") or "SPEAKER",
                "zh": (s.get("zh_text") or s.get("text") or "").strip(),
                "translation": candidate_map.get(int(s.get("id") or (idx + 1)), ""),
            }
            for idx, s in enumerate(batch)
        ]

        tpl = _load_prompt_template("prompts/critic_reviewer.md", "")
        prompt = _render_template(
            tpl,
            {
                "target_language": target_lang,
                "story_bible_json": json.dumps(story_bible, ensure_ascii=False),
                "glossary_block": self._glossary_text_block(story_bible.get("glossary")),
                "review_payload_json": json.dumps(payload, ensure_ascii=False),
            },
        )

        reviews: Dict[int, Dict[str, Any]] = {}
        data = self._call_llm_structured(prompt, temperature=0.15, max_tokens=2200)
        items = data.get("reviews") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and "id" in it:
                    try:
                        sid = int(it["id"])
                        score = float(it.get("score", 8.0))
                        reviews[sid] = {
                            "score": round(max(1.0, min(10.0, score)), 2),
                            "problems": str(it.get("problems") or "").strip(),
                            "suggested_fix": str(it.get("suggested_fix") or "").strip(),
                        }
                    except (TypeError, ValueError):
                        pass
        return reviews

    def _heuristic_colloquial_polish(
        self,
        zh_text: str,
        kh_text: str,
        target_lang: str,
        apply_legacy_regex: bool = True,
    ) -> Tuple[str, float, str]:
        """
        Applies Slang Dictionary, Pronoun Rules stiff-to-spoken rewrites, glossary enforcement,
        and heuristic naturalness score. When `apply_legacy_regex=False` (real LLM Critic mode),
        preserves nuanced phrasing (such as នៅទីនេះ) while still enforcing glossary & clean Unicode.
        """
        t = str(kh_text or "").strip()
        is_km = "khmer" in target_lang.lower() or "ខ្មែរ" in target_lang or not target_lang

        if not is_km:
            return t, (8.5 if t else 4.0), ""

        if apply_legacy_regex:
            # Apply slang dictionary direct match when Google Translate produced literal phrasing
            for entry in self.slang_data.get("entries") or []:
                zh_k = str(entry.get("zh") or "").strip()
                nat = str(entry.get("natural_kh") or "").strip()
                lit = str(entry.get("literal_bad") or "").strip()
                if zh_k and nat and zh_k in (zh_text or "") and len(zh_text.strip()) <= len(zh_k) + 4:
                    t = nat
                    break
                if lit and nat and lit in t:
                    nat_mid = nat.rstrip("!！？?។ ")
                    t = re.sub(re.escape(lit) + r"(?:ណាស់|ពេក)?", nat_mid if not t.strip().endswith(lit) else nat, t)
                    if not t.endswith(("!", "?", "។")) and nat.endswith(("!", "?")):
                        t = t.rstrip() + " "

        for rule in self.pronoun_rules.get("stiff_to_spoken_replacements") or []:
            bad = rule.get("bad", "")
            good = rule.get("good", "")
            if bad and good and bad in t:
                t = t.replace(bad, good)

        if apply_legacy_regex:
            t = ZHtoKHTranslator._polish_conversational_khmer(t)
        if self.legacy_translator is not None:
            t = self.legacy_translator._apply_glossary_replacements(t)
        t = KhmerTextPreparator.clean_unicode(t)

        # Heuristic naturalness score
        score = 8.4
        notes = []
        if not t or not re.search(r"[\u1780-\u17FF]", t):
            return t, 3.0, "Missing Khmer output"
        if re.search(r"[\u4e00-\u9fff]", t):
            score -= 4.0
            notes.append("Contains residual Chinese characters")
        if t.startswith("តើ"):
            score -= 1.0
            notes.append("Starts with stiff literary 'តើ'")
        if "សូមអភ័យទោស" in t:
            score -= 0.8
            notes.append("Stiff apology phrasing")
        return t, round(max(1.0, min(10.0, score)), 2), "; ".join(notes)

    def translate(
        self,
        segments: List[Dict[str, Any]],
        target_lang: str = "Khmer (ភាសាខ្មែរ)",
        progress_cb: Optional[Callable[[int, str], None]] = None,
        cancel_event=None,
        batch_done_cb: Optional[Callable[[Dict[int, str]], None]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Runs the complete Multi-Pass Translation Pipeline over `segments` and annotates each item with:
        - `translated` / `kh_text`
        - `literal_kh_text` (Pass 1 reference)
        - `critic_score` (1-10)
        - `critic_notes`
        - `review_status` (`"OK"` or `"NEEDS REVIEW"`)
        """
        if not segments:
            return []

        results = [dict(s) for s in segments]
        total = len(results)
        batch_size = max(5, min(20, int(self.cfg.get("translate_batch_size", 15))))
        score_thresh = float(self.cfg.get("critic_score_threshold", 8.0))
        max_loops = max(1, min(3, int(self.cfg.get("max_critic_loops", 3))))
        is_khmer_target = ("khmer" in target_lang.lower()) or ("ខ្មែរ" in target_lang)

        # Resume checkpoint if available
        ckpt: Dict[str, Any] = self._load_checkpoint("translation_checkpoint.json") or {}

        # Step 1: Story Bible Context Analyzer
        if progress_cb:
            progress_cb(5, "Multi-Pass Step 1/4: Building Story Bible & Relationship Map...")
        story_bible = self.build_story_bible(results, target_lang)

        has_llm = self._has_real_llm()

        # Process in batches of 10-20 with sliding window (5 prev + 3 next)
        for b_start in range(0, total, batch_size):
            if cancel_event and cancel_event.is_set():
                break
            b_end = min(total, b_start + batch_size)
            batch = results[b_start:b_end]

            # Filter out segments already completed in checkpoint
            pending_batch: List[Dict[str, Any]] = []
            for idx_b, s in enumerate(batch):
                sid = int(s.get("id") or (b_start + idx_b + 1))
                saved_entry = ckpt.get(str(sid))
                if isinstance(saved_entry, dict) and saved_entry.get("translated") and float(saved_entry.get("critic_score", 0)) >= score_thresh:
                    s["translated"] = saved_entry["translated"]
                    s["kh_text"] = saved_entry["translated"]
                    s["literal_kh_text"] = saved_entry.get("literal_kh_text", "")
                    s["critic_score"] = saved_entry.get("critic_score", 8.5)
                    s["critic_notes"] = saved_entry.get("critic_notes", "")
                    s["review_status"] = saved_entry.get("review_status", "OK")
                else:
                    pending_batch.append(s)

            if not pending_batch:
                continue

            # Pre-check Translation Memory exact hits first!
            tm_exact_map: Dict[int, str] = {}
            llm_need_batch: List[Dict[str, Any]] = []
            for idx_b, s in enumerate(pending_batch):
                sid = int(s.get("id") or (b_start + idx_b + 1))
                src_t = (s.get("zh_text") or s.get("text") or "").strip()
                exact = self.tm.exact_lookup(src_t)
                if exact and exact.get("natural_kh") and is_khmer_target:
                    tm_exact_map[sid] = exact["natural_kh"]
                    s["translated"] = exact["natural_kh"]
                    s["kh_text"] = exact["natural_kh"]
                    s["critic_score"] = 9.5
                    s["critic_notes"] = "Exact Translation Memory Match"
                    s["review_status"] = "OK"
                else:
                    llm_need_batch.append(s)

            if not llm_need_batch:
                continue

            batch_num = (b_start // batch_size) + 1
            total_batches = max(1, (total + batch_size - 1) // batch_size)
            base_pct = 15 + int((b_start / float(total)) * 80)

            if has_llm:
                # Pass 1: Meaning Translation (with 5 prev + 3 next window)
                if progress_cb:
                    progress_cb(base_pct, f"Pass 1/3 Meaning Translation (Batch {batch_num}/{total_batches})...")
                pass1_map = self._run_pass1_batch(results, b_start, b_end, story_bible, target_lang)

                # Fill missing Pass 1 IDs cleanly
                for s in llm_need_batch:
                    sid = int(s.get("id") or 0)
                    zh = (s.get("zh_text") or s.get("text") or "").strip()
                    if sid not in pass1_map or not pass1_map[sid]:
                        if self.legacy_translator is not None:
                            pass1_map[sid] = self.legacy_translator._free_google_translate_single(zh) or zh
                        elif self.llm_client is not None:
                            pass1_map[sid] = self.llm_client.fallback_translate_single(zh, target_lang) or zh

                # Pass 2: Localization to Spoken Khmer
                if progress_cb:
                    progress_cb(base_pct + 3, f"Pass 2/3 Natural Spoken {target_lang} (Batch {batch_num}/{total_batches})...")
                localized_map = self._run_pass2_localize(llm_need_batch, pass1_map, story_bible, target_lang)
                for sid, p1 in pass1_map.items():
                    localized_map.setdefault(sid, p1)

                # Critic / Reviewer Loop (Score < 8 -> retry Pass 2 up to max_loops=3)
                reviews: Dict[int, Dict[str, Any]] = {}
                for loop_idx in range(max_loops):
                    if cancel_event and cancel_event.is_set():
                        break
                    if progress_cb:
                        progress_cb(base_pct + 5 + loop_idx, f"Critic QA Review Loop {loop_idx + 1}/{max_loops} (Batch {batch_num}/{total_batches})...")
                    reviews = self._run_critic_review(llm_need_batch, localized_map, story_bible, target_lang)
                    if not reviews:
                        break
                    low_ids = {
                        sid: info
                        for sid, info in reviews.items()
                        if float(info.get("score", 8.0)) < score_thresh
                    }
                    if not low_ids:
                        break
                    if loop_idx < max_loops - 1:
                        redo_batch = [s for s in llm_need_batch if int(s.get("id") or 0) in low_ids]
                        if redo_batch:
                            reloc = self._run_pass2_localize(redo_batch, pass1_map, story_bible, target_lang, critic_feedback=low_ids)
                            for sid, new_val in reloc.items():
                                if new_val:
                                    localized_map[sid] = new_val
            else:
                # Offline / Google-Free fallback enhanced with Slang Dictionary + Pronoun Rules + Polish
                if progress_cb:
                    progress_cb(base_pct, f"Translating & Localizing to Spoken {target_lang} (Batch {batch_num}/{total_batches})...")
                pass1_map = {}
                localized_map = {}
                reviews = {}
                for idx_b, s in enumerate(llm_need_batch):
                    if cancel_event and cancel_event.is_set():
                        break
                    sid = int(s.get("id") or (b_start + idx_b + 1))
                    zh = (s.get("zh_text") or s.get("text") or "").strip()
                    if self.legacy_translator is not None and is_khmer_target:
                        raw_tr = self.legacy_translator._free_google_translate_single(zh)
                    elif self.llm_client is not None:
                        raw_tr = self.llm_client.fallback_translate_single(zh, target_lang)
                    else:
                        raw_tr = ZHtoKHTranslator._free_google_translate_single(zh)
                    pass1_map[sid] = raw_tr
                    localized_map[sid] = raw_tr

            # Finalize batch items, enforce Unicode/glossary polish, emit batch callback, checkpoint
            chunk_done_map: Dict[int, str] = dict(tm_exact_map)
            for idx_b, s in enumerate(llm_need_batch):
                sid = int(s.get("id") or (b_start + idx_b + 1))
                zh = (s.get("zh_text") or s.get("text") or "").strip()
                raw_out = localized_map.get(sid) or pass1_map.get(sid) or ""
                polished, heur_score, heur_notes = self._heuristic_colloquial_polish(
                    zh,
                    raw_out,
                    target_lang,
                    apply_legacy_regex=(not has_llm),
                )

                rev = reviews.get(sid, {})
                c_score = float(rev.get("score") or heur_score)
                if not polished:
                    c_score = min(c_score, 3.0)
                notes = rev.get("problems") or heur_notes

                s["literal_kh_text"] = pass1_map.get(sid, "")
                s["translated"] = polished
                s["kh_text"] = polished
                s["critic_score"] = round(c_score, 2)
                s["critic_notes"] = notes
                s["review_status"] = "OK" if c_score >= score_thresh else "NEEDS REVIEW"

                chunk_done_map[sid] = polished
                ckpt[str(sid)] = {
                    "translated": polished,
                    "literal_kh_text": s["literal_kh_text"],
                    "critic_score": s["critic_score"],
                    "critic_notes": notes,
                    "review_status": s["review_status"],
                }

            self._save_checkpoint("translation_checkpoint.json", ckpt)
            if batch_done_cb and chunk_done_map:
                batch_done_cb(chunk_done_map)

        if progress_cb and not (cancel_event and cancel_event.is_set()):
            progress_cb(100, f"Multi-Pass Spoken {target_lang} Translation Complete ({len(results)} lines).")
        return results

    def rewrite_shorter_for_timing(
        self,
        zh_text: str,
        current_translation: str,
        actual_duration_s: float,
        target_duration_s: float,
        target_lang: str = "Khmer (ភាសាខ្មែរ)",
    ) -> str:
        """
        Phase 3 Strategy (d): Uses LLM (`prompts/shorten_dub_fit.md`) to condense a sentence
        so the dubbed voice fits the actor's true speaking slot while keeping full meaning and natural tone.
        """
        if not current_translation:
            return ""
        target_chars = max(10, int(round(max(0.5, target_duration_s) * 13.5)))

        if self._has_real_llm():
            tpl = _load_prompt_template("prompts/shorten_dub_fit.md", "")
            prompt = _render_template(
                tpl,
                {
                    "target_language": target_lang,
                    "target_chars": target_chars,
                    "target_duration_s": round(target_duration_s, 2),
                    "actual_duration_s": round(actual_duration_s, 2),
                    "zh_text": zh_text,
                    "current_translation": current_translation,
                },
            )
            data = self._call_llm_structured(prompt, temperature=0.25, max_tokens=400)
            if isinstance(data, dict):
                cand = str(data.get("rewritten") or "").strip()
                if cand:
                    cand = KhmerTextPreparator.clean_unicode(cand)
                    if len(cand) < len(current_translation):
                        return cand

        # Deterministic safe filler-reduction fallback (never truncates end words!)
        short = current_translation
        for filler in ("ពិតជា", "ខ្លាំងណាស់", "មែនទែន", "ទៅណា", "ចុះណា"):
            cand = re.sub(rf"\s*{re.escape(filler)}\s*", "", short).strip()
            if cand and len(cand) >= 6:
                short = cand
            if len(short) <= target_chars:
                break
        return short

# -*- coding: utf-8 -*-
"""
core/translators/translation_v2_adapter.py
Compatibility bridge connecting `KhmerDubbingPipelineV2` into:
  - `EngineFactory.create_translator(...)` (`BaseTranslator` interface)
  - `ZHtoKHTranslator.translate_segments_multipass(...)` (`engine: legacy | v2`)
  - CLI / test A/B comparison helper (`compare_legacy_vs_v2`)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.translation_memory import TranslationMemory
from core.translators.base import BaseTranslator
from core.translators.gemini_structured import (
    StructuredLLMRunner,
    load_v2_config,
)
from core.translators.v2_pipeline import KhmerDubbingPipelineV2
from core.translators.v2_schemas import DubbedSegmentV2, StoryBible


def resolve_translation_engine(
    override: Optional[str] = None,
    settings: Optional[Dict[str, Any]] = None,
    config_path: str = "config.yaml",
) -> str:
    """Resolve active engine mode `'legacy'` or `'v2'` cleanly from override -> settings -> config.yaml."""
    if override and str(override).strip().lower() in ("legacy", "v2"):
        return str(override).strip().lower()
    if isinstance(settings, dict):
        s_eng = str(settings.get("translation_engine", "") or "").strip().lower()
        if s_eng in ("legacy", "v2"):
            return s_eng
    cfg = load_v2_config(config_path)
    c_eng = str(cfg.get("translation", {}).get("engine", "v2") or "v2").strip().lower()
    return "legacy" if c_eng == "legacy" else "v2"


class V2TranslationStrategy(BaseTranslator):
    """
    Drop-in BaseTranslator + MultiPass bridge executing the v2 pipeline
    (Stages 0-6) and annotating segments cleanly for UI, DB, Review Dialog, and TTS.
    """

    def __init__(
        self,
        *,
        api_key: str = "",
        base_url: str = "",
        model_name: str = "",
        fallback_client: Any = None,
        legacy_translator: Any = None,
        glossary: Optional[List[Dict[str, str]]] = None,
        checkpoint_dir: Optional[str] = None,
        config_path: str = "config.yaml",
        mock_caller: Any = None,
    ):
        self.cfg = load_v2_config(config_path)
        if model_name and model_name.lower() not in ("", "default", "google-free", "openai"):
            self.cfg["translation"]["model_translate"] = model_name
            if "gemini" in model_name.lower():
                self.cfg["translation"]["model_bible"] = model_name

        self.runner = StructuredLLMRunner(
            api_key=api_key,
            base_url=base_url,
            config=self.cfg,
            fallback_client=fallback_client,
            mock_caller=mock_caller,
        )
        self.legacy_translator = legacy_translator
        self.glossary = list(glossary or [])
        self.checkpoint_dir = checkpoint_dir
        self.tm = TranslationMemory()
        self.story_bible: Optional[StoryBible] = None
        self.v2_results: List[DubbedSegmentV2] = []
        self.last_error: str = ""

    def _glossary_as_dict(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for g in self.glossary:
            if not isinstance(g, dict):
                continue
            src = (g.get("zh_term") or g.get("src_term") or g.get("source") or "").strip()
            dst = (g.get("kh_term") or g.get("target") or "").strip()
            if src and dst:
                out[src] = dst
        return out

    def translate(
        self,
        segments: List[Dict[str, Any]],
        target_lang: str = "Khmer",
        progress_cb: Optional[Callable[[int, str], None]] = None,
        cancel_event: Any = None,
        batch_done_cb: Optional[Callable[[Dict[int, str]], None]] = None,
        story_bible: Optional[StoryBible] = None,
        force_rebuild_bible: bool = False,
        export_dir: Optional[str | Path] = None,
    ) -> List[Dict[str, Any]]:
        if not segments:
            return []

        pipeline = KhmerDubbingPipelineV2(
            runner=self.runner,
            config=self.cfg,
            tm=self.tm,
            checkpoint_dir=self.checkpoint_dir,
        )
        v2_rows = pipeline.run(
            segments=segments,
            user_glossary=self._glossary_as_dict(),
            story_bible=story_bible,
            force_rebuild_bible=force_rebuild_bible,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            export_dir=export_dir,
            batch_done_cb=batch_done_cb,
            preserve_row_ids=True,
        )
        self.story_bible = pipeline.story_bible
        self.v2_results = v2_rows
        self.last_error = str(getattr(self.runner, "fatal_error", "") or "")

        v2_by_id: Dict[int, DubbedSegmentV2] = {r.id: r for r in v2_rows}
        # Map any merged secondary source_ids back to their parent v2 result without index shifting
        for cs in getattr(pipeline, "clean_segments", []) or []:
            parent = v2_by_id.get(cs.id)
            if parent is not None:
                for src_id in (cs.source_ids or []):
                    v2_by_id.setdefault(int(src_id), parent)

        out_segments: List[Dict[str, Any]] = []
        done_map: Dict[int, str] = {}
        missing_rows: List[Dict[str, Any]] = []

        import re as _re
        from core.translator import strip_chinese_from_khmer

        for idx, orig in enumerate(segments, start=1):
            row = dict(orig)
            sid = int(orig.get("id") or idx)
            r = v2_by_id.get(sid)
            raw_kh = (r.kh_dub or r.kh_text or "").strip() if r is not None else ""
            kh_val = strip_chinese_from_khmer(raw_kh) if raw_kh else ""
            has_real_khmer = bool(kh_val and _re.search(r"[\u1780-\u17d3]", kh_val))
            if r is not None:
                row["intent_en"] = r.intent_en
                row["figurative_note"] = r.figurative_note
                row["emotion"] = r.emotion
                row["speaker"] = r.speaker
                row["addressee"] = r.addressee
                row["critic_score"] = r.score
                row["qa_flags"] = list(r.flags)
                row["graphemes"] = r.graphemes
                row["target_graphemes"] = r.target_graphemes
                row["cps"] = r.cps
                row["needs_review"] = r.needs_review
            row["kh_text"] = kh_val if has_real_khmer else ""
            row["translated"] = kh_val if has_real_khmer else ""
            if has_real_khmer:
                done_map[sid] = kh_val
            elif str(row.get("zh_text") or row.get("text") or "").strip():
                missing_rows.append(row)
            out_segments.append(row)

        # Fast batch fallback for any untranslated/LLM-failed/non-Khmer lines (5-Expert Council + 7 Mirrors, preserves timing!)
        if (
            missing_rows
            and self.legacy_translator is not None
            and not (cancel_event is not None and cancel_event.is_set())
        ):
            if getattr(pipeline, "story_analysis", None):
                self.legacy_translator.story_analysis = dict(pipeline.story_analysis)
            elif self.story_bible is not None:
                self.legacy_translator.story_analysis = {
                    "genre": self.story_bible.genre,
                    "era": self.story_bible.era,
                    "setting": self.story_bible.setting,
                    "glossary": self.story_bible.glossary_dict(),
                }
            if self.last_error and getattr(self.legacy_translator, "is_gemini", False):
                self.legacy_translator._gemini_disabled = True
            if progress_cb:
                progress_cb(
                    92,
                    f"5-Expert Council translating {len(missing_rows)} line(s) with Story Context & Glossary...",
                )

            def _fb_progress(p: int) -> None:
                if progress_cb:
                    scaled = 92 + int((max(0, min(100, int(p))) / 100.0) * 6)
                    progress_cb(scaled, f"Fast batch translation fallback... {p}%")

            batch_inputs = [
                {
                    "id": int(m.get("id") or i),
                    "start_ms": int(m.get("start_ms") or 0),
                    "end_ms": int(m.get("end_ms") or 1500),
                    "zh_text": str(m.get("zh_text") or m.get("text") or ""),
                    "kh_text": "",
                }
                for i, m in enumerate(missing_rows, start=1)
            ]
            fb_res = self.legacy_translator.translate_segments(
                batch_inputs,
                progress_cb=_fb_progress,
                batch_done_cb=batch_done_cb,
                stop_event=cancel_event,
            )
            fb_by_id = {int(k): str(v or "").strip() for k, v in (fb_res or {}).items()}
            for idx, row in enumerate(out_segments, start=1):
                sid = int(row.get("id") or idx)
                if not row.get("kh_text") and fb_by_id.get(sid):
                    row["kh_text"] = fb_by_id[sid]
                    row["translated"] = fb_by_id[sid]
                    done_map[sid] = fb_by_id[sid]

        if batch_done_cb and done_map:
            batch_done_cb(done_map)
        if progress_cb:
            progress_cb(98, f"v2 Translation ready ({len(done_map)}/{len(segments)} lines)...")
        return out_segments

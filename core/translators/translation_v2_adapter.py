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
        )
        self.story_bible = pipeline.story_bible
        self.v2_results = v2_rows

        v2_by_id = {r.id: r for r in v2_rows}
        out_segments: List[Dict[str, Any]] = []
        done_map: Dict[int, str] = {}

        for idx, orig in enumerate(segments, start=1):
            row = dict(orig)
            sid = int(orig.get("id") or idx)
            r = v2_by_id.get(sid)
            if r is None and idx <= len(v2_rows):
                r = v2_rows[idx - 1]
            if r is not None:
                kh_val = (r.kh_dub or r.kh_text or "").strip()
                if not kh_val and self.legacy_translator is not None:
                    kh_val = self.legacy_translator._translate_single_fallback(str(row.get("zh_text") or row.get("text") or ""))
                row["kh_text"] = kh_val
                row["translated"] = kh_val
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
                done_map[sid] = kh_val
            out_segments.append(row)

        if batch_done_cb and done_map:
            batch_done_cb(done_map)
        return out_segments

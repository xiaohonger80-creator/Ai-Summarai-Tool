# -*- coding: utf-8 -*-
"""
core/translators/v2_pipeline.py
End-to-end orchestrator for the Chinese/English -> Natural Spoken Khmer Dubbing Pipeline (v2):
  Stage 0: Clean & merge (code only, ZH/EN/mixed)
  Stage 1: Whole-script Story Bible (single LLM call + disk lock)
  Stage 2: Understand Intent in plain English (+ TM retrieval)
  Stage 3: Spoken Khmer Rewrite (creativity temp, rules, slang, few-shots)
  Stage 4: Code Auto Checks (Unicode, leftovers, written style, grapheme bounds)
  Stage 5: Critic on flagged lines only (max 2 loops -> Stage 3)
  Stage 6: Dubbing Fit (grapheme cluster CPS + pauses/emphasis)
  Stage 8: Export clean SRT + full metadata JSON
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.translators.auto_checks import count_khmer_graphemes, sanitize_khmer_unicode
from core.translators.clean_merge import clean_and_merge_segments
from core.translators.critic import review_and_refine_flagged_lines
from core.translators.dub_fit import fit_dubbing_timing
from core.translators.gemini_structured import StructuredLLMRunner, load_v2_config
from core.translators.rewrite import rewrite_to_spoken_khmer
from core.translators.story_bible import (
    build_story_bible,
    load_story_bible,
    resolve_line_speaker_addressee,
    save_story_bible,
)
from core.translators.understand import understand_segments_intent
from core.translators.v2_schemas import DubbedSegmentV2, StoryBible


def _ms_to_srt_ts(ms: int) -> str:
    ms = max(0, int(ms))
    hr, rem = divmod(ms, 3600000)
    mn, rem = divmod(rem, 60000)
    sec, msec = divmod(rem, 1000)
    return f"{hr:02d}:{mn:02d}:{sec:02d},{msec:03d}"


def export_v2_outputs(
    results: List[DubbedSegmentV2],
    out_dir: str | Path,
    stem: str = "dubbed_v2",
) -> Dict[str, str]:
    """Stage 8 — Export clean Khmer SRT (preserving timings) + full metadata JSON for UI/TTS."""
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    srt_path = dest / f"{stem}.km.srt"
    json_path = dest / f"{stem}.km.json"

    srt_lines: List[str] = []
    for idx, item in enumerate(results, start=1):
        txt = (item.kh_dub or item.kh_text or "").strip()
        srt_lines.append(f"{idx}\n{_ms_to_srt_ts(item.start_ms)} --> {_ms_to_srt_ts(item.end_ms)}\n{txt}\n")
    srt_path.write_text("\n".join(srt_lines), encoding="utf-8")

    json_payload = {
        "schema_version": "2.0.0",
        "count": len(results),
        "segments": [r.model_dump() for r in results],
    }
    json_path.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"srt": str(srt_path), "json": str(json_path)}


class KhmerDubbingPipelineV2:
    """Thread-safe, resumable, cancelable v2 Khmer Dubbing Pipeline."""

    def __init__(
        self,
        runner: Optional[StructuredLLMRunner] = None,
        config: Optional[Dict[str, Any]] = None,
        tm: Any = None,
        checkpoint_dir: Optional[str | Path] = None,
    ):
        self.config = config or load_v2_config()
        self.runner = runner or StructuredLLMRunner(config=self.config)
        self.tm = tm
        self.checkpoint_dir = Path(checkpoint_dir) if checkpoint_dir else Path(
            self.config.get("translation", {}).get("cache_dir", "data/cache/translation_v2")
        )
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        self.story_bible: Optional[StoryBible] = None
        self.story_analysis: Dict[str, Any] = {}
        self.clean_segments: List[Any] = []

    def run(
        self,
        segments: List[Dict[str, Any]],
        *,
        user_glossary: Optional[Dict[str, str]] = None,
        story_bible: Optional[StoryBible] = None,
        story_bible_path: Optional[str | Path] = None,
        force_rebuild_bible: bool = False,
        progress_cb: Optional[Callable[[int, str], None]] = None,
        cancel_event: Any = None,
        export_dir: Optional[str | Path] = None,
        export_stem: str = "dubbed_v2",
        batch_done_cb: Optional[Callable[[Dict[int, str]], None]] = None,
        preserve_row_ids: bool = False,
    ) -> List[DubbedSegmentV2]:
        if not segments:
            return []

        source_lang = str(self.config.get("translation", {}).get("source_lang", "auto"))

        # Stage 0: Code-only clean & merge
        if progress_cb:
            progress_cb(5, "Stage 0 Cleaning & merging OCR/ASR segments (ZH/EN)...")
        clean_segs = clean_and_merge_segments(
            segments,
            source_lang=source_lang,
            preserve_row_ids=preserve_row_ids,
        )
        self.clean_segments = clean_segs
        if not clean_segs or (cancel_event is not None and cancel_event.is_set()):
            return []

        # Stage 1: Whole-script Story Bible
        bible_file = Path(story_bible_path) if story_bible_path else (self.checkpoint_dir / "story_bible_v2.json")
        if story_bible is not None:
            self.story_bible = story_bible
            save_story_bible(story_bible, bible_file)
        else:
            if progress_cb:
                progress_cb(12, "Stage 1 Building whole-script Story Bible...")
            tm_hints = ""
            if self.tm is not None and hasattr(self.tm, "retrieve_for_batch"):
                hits = self.tm.retrieve_for_batch([s.text for s in clean_segs[:30]], top_k=5)
                if hits:
                    tm_hints = "\n".join(f"- {h.get('src_text', '')} => {h.get('natural_kh', '')}" for h in hits)
            self.story_bible = build_story_bible(
                clean_segs,
                self.runner,
                config=self.config,
                user_glossary=user_glossary,
                tm_hints=tm_hints,
                bible_path=bible_file,
                force_rebuild=force_rebuild_bible,
            )

        if cancel_event is not None and cancel_event.is_set():
            return []

        # Built-In Story Analyst: Assemble Whole-Story Plot + Scene Continuity before translating
        self.story_analysis = {}
        if getattr(self.runner, "mock_caller", None) is None:
            try:
                from core.translators.five_experts import StoryAnalystEngine
                glossary_rows = [
                    {"src_term": k, "kh_term": v}
                    for k, v in (user_glossary or {}).items()
                    if k and v
                ]
                self.story_analysis = StoryAnalystEngine.analyze_full_story(
                    segments,
                    db_glossary=glossary_rows,
                    bible_path=bible_file,
                    analysis_path=self.checkpoint_dir / "story_analysis_v2.json",
                    api_url=getattr(self.runner, "base_url", ""),
                    api_key=getattr(self.runner, "api_key", ""),
                    model=str(self.config.get("translation", {}).get("model_bible", "built-in-smart")),
                    force_rebuild=force_rebuild_bible,
                )
                reloaded_b = load_story_bible(bible_file)
                if reloaded_b is not None:
                    self.story_bible = reloaded_b
            except Exception:
                self.story_analysis = {}

        speaker_map = resolve_line_speaker_addressee(clean_segs, self.story_bible)

        # Stage 2: Plain English Intent extraction (with Whole-Story Plot & Scene Context)
        understood = understand_segments_intent(
            segments=clean_segs,
            bible=self.story_bible,
            speaker_map=speaker_map,
            runner=self.runner,
            tm=self.tm,
            config=self.config,
            story_analysis=self.story_analysis,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        if cancel_event is not None and cancel_event.is_set():
            return []

        # Stage 3: Spoken Khmer Rewrite (Guided by Story Analyst + 5 Built-In Translation Experts)
        def _on_rewrite_batch(batch_map: Dict[int, str]) -> None:
            if not batch_done_cb or not batch_map:
                return
            by_clean_id = {s.id: s for s in clean_segs}
            db_map: Dict[int, str] = {}
            for cid, txt in batch_map.items():
                cs = by_clean_id.get(int(cid))
                target_sid = int(cs.source_ids[0]) if (cs and cs.source_ids) else int(cid)
                db_map[target_sid] = txt
            if db_map:
                batch_done_cb(db_map)

        rewritten = rewrite_to_spoken_khmer(
            segments=clean_segs,
            understood=understood,
            bible=self.story_bible,
            speaker_map=speaker_map,
            runner=self.runner,
            tm=self.tm,
            config=self.config,
            story_analysis=self.story_analysis,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            batch_done_cb=_on_rewrite_batch if batch_done_cb else None,
        )
        if cancel_event is not None and cancel_event.is_set():
            return []

        # Stage 4 + Stage 5: Auto Checks -> Flagged-only Critic -> Up to 2 rewrite loops
        rewritten, scores, flag_codes = review_and_refine_flagged_lines(
            segments=clean_segs,
            understood=understood,
            rewritten=rewritten,
            bible=self.story_bible,
            speaker_map=speaker_map,
            runner=self.runner,
            tm=self.tm,
            config=self.config,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        if cancel_event is not None and cancel_event.is_set():
            return []

        # Stage 6: Dubbing Fit (Khmer grapheme clusters + pauses/emphasis)
        fit_map = fit_dubbing_timing(
            segments=clean_segs,
            understood=understood,
            rewritten=rewritten,
            runner=self.runner,
            config=self.config,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )

        # Assemble final Stage 6/7/8 records
        threshold = float(self.config.get("critic", {}).get("score_threshold", 8))
        out: List[DubbedSegmentV2] = []
        for s in clean_segs:
            u = understood.get(s.id)
            rw = rewritten.get(s.id)
            ft = fit_map.get(s.id, {})
            sp, addr = speaker_map.get(s.id, (s.speaker, "LISTENER"))
            kh_raw = sanitize_khmer_unicode(rw.kh_spoken if rw else "")
            kh_dub = sanitize_khmer_unicode(str(ft.get("kh_dub") or kh_raw))
            dur_s = round(max(0.5, (s.end_ms - s.start_ms) / 1000.0), 2)
            sc = float(scores.get(s.id, 9.0))
            fl = list(flag_codes.get(s.id, []))
            if ft.get("timing_warn") and "TIMING_FIT_WARN" not in fl:
                fl.append("TIMING_FIT_WARN")
            g_cnt = int(ft.get("graphemes") or count_khmer_graphemes(kh_dub))
            tgt_g = int(ft.get("target_graphemes") or max(3, int(round(dur_s * 8.5))))
            cps = float(ft.get("cps") or round(g_cnt / dur_s, 2))

            out.append(
                DubbedSegmentV2(
                    id=s.id,
                    start_ms=s.start_ms,
                    end_ms=s.end_ms,
                    dur_s=dur_s,
                    lang=s.lang,
                    source_text=s.text,
                    speaker=u.speaker if u else sp,
                    addressee=u.addressee if u else addr,
                    intent_en=u.intent_en if u else "",
                    figurative_note=u.figurative_note if u else "",
                    emotion=u.emotion if u else "neutral",
                    register_tone=u.speech_register if u else "casual",
                    kh_text=kh_raw or kh_dub,
                    kh_dub=kh_dub or kh_raw,
                    graphemes=g_cnt,
                    target_graphemes=tgt_g,
                    cps=cps,
                    score=sc,
                    flags=fl,
                    edited_by_human=False,
                    needs_review=(sc < threshold or bool(fl)),
                    voice_override=s.voice_override or "female",
                    bbox_json=s.bbox_json,
                )
            )

        if export_dir is not None:
            export_v2_outputs(out, export_dir, stem=export_stem)

        kh_ok = sum(1 for r in out if (r.kh_dub or r.kh_text or "").strip())
        if progress_cb:
            progress_cb(90, f"v2 Translation stage complete ({kh_ok}/{len(out)} lines)...")
        return out

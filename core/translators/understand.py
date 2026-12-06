# -*- coding: utf-8 -*-
"""
core/translators/understand.py
Stage 2 — Source (ZH/EN) -> Plain English Intent + Figurative/Emotion/Register unpacking.
Uses sliding context window (prev 5 / next 3) and Translation Memory examples.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.translators.gemini_structured import (
    StructuredLLMRunner,
    load_prompt_template,
    load_v2_config,
)
from core.translators.story_bible import format_bible_summary
from core.translators.v2_schemas import (
    CleanSegment,
    StoryBible,
    UnderstandBatchOutput,
    UnderstoodLine,
)


def _format_window_lines(
    segments: List[CleanSegment],
    speaker_map: Dict[int, Tuple[str, str]],
) -> str:
    if not segments:
        return "(none)"
    return "\n".join(
        f"[{s.id}] ({speaker_map.get(s.id, (s.speaker, 'LISTENER'))[0]} -> "
        f"{speaker_map.get(s.id, (s.speaker, 'LISTENER'))[1]}) [{s.lang}]: {s.text}"
        for s in segments
    )


def understand_segments_intent(
    segments: List[CleanSegment],
    bible: StoryBible,
    speaker_map: Dict[int, Tuple[str, str]],
    runner: StructuredLLMRunner,
    *,
    tm: Any = None,
    config: Optional[Dict[str, Any]] = None,
    story_analysis: Optional[Dict[str, Any]] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_event: Any = None,
) -> Dict[int, UnderstoodLine]:
    """
    Stage 2 entrypoint: Extract plain-English intent (`intent_en`), figurative/idiom unpack,
    emotion, and register for every line in batches with prev-5 / next-3 context.
    """
    cfg = config or load_v2_config()
    trans_cfg = cfg.get("translation", {})
    batch_size = max(1, min(20, int(trans_cfg.get("batch_size", 10))))
    prev_win = max(0, int(trans_cfg.get("context_window_prev", 5)))
    next_win = max(0, int(trans_cfg.get("context_window_next", 3)))
    model_name = str(trans_cfg.get("model_translate", "gemini-2.5-flash"))
    temperature = float(trans_cfg.get("temperature_understand", 0.20))

    p_ver, p_tmpl = load_prompt_template("understand_v2.md")
    bible_summary = format_bible_summary(bible)

    understood: Dict[int, UnderstoodLine] = {}
    total = len(segments)

    for start in range(0, total, batch_size):
        if cancel_event is not None and cancel_event.is_set():
            break

        batch = segments[start : start + batch_size]
        prev_slice = segments[max(0, start - prev_win) : start]
        next_slice = segments[start + batch_size : start + batch_size + next_win]

        tm_lines: List[str] = []
        if tm is not None and hasattr(tm, "retrieve_for_batch"):
            hits = tm.retrieve_for_batch([s.text for s in batch], top_k=int(cfg.get("memory", {}).get("top_k", 4)))
            for h in hits:
                tm_lines.append(
                    f"- Source: {h.get('src_text', '')} => Intent/Note: {h.get('notes', '')} => Spoken KH: {h.get('natural_kh', '')}"
                )
        tm_block = "\n".join(tm_lines) if tm_lines else "(no matching TM hits for this batch)"

        payload_items = [
            {
                "id": s.id,
                "lang": s.lang,
                "speaker": speaker_map.get(s.id, (s.speaker, "LISTENER"))[0],
                "addressee": speaker_map.get(s.id, (s.speaker, "LISTENER"))[1],
                "text": s.text,
            }
            for s in batch
        ]

        def _build_prompt(sub_items: List[Dict[str, Any]], _prev=prev_slice, _next=next_slice, _tm=tm_block) -> str:
            sub_ids = [it["id"] for it in sub_items]
            scene_brief = ""
            if story_analysis:
                try:
                    from core.translators.five_experts import StoryAnalystEngine
                    scene_brief = StoryAnalystEngine.build_scene_context_brief(story_analysis, sub_ids)
                except Exception:
                    scene_brief = ""
            full_bible_ctx = f"{bible_summary}\n\n{scene_brief}".strip() if scene_brief else bible_summary
            return p_tmpl.format(
                story_bible_summary=full_bible_ctx,
                tm_hints=_tm,
                prev_lines=_format_window_lines(_prev, speaker_map),
                next_lines=_format_window_lines(_next, speaker_map),
                batch_lines=json.dumps(sub_items, ensure_ascii=False, indent=2),
                batch_ids=sub_ids,
            )

        rows: List[UnderstoodLine] = []
        try:
            rows = runner.generate_batch_with_split(
                stage="understand",
                items=payload_items,
                build_prompt_fn=_build_prompt,
                schema_cls=UnderstandBatchOutput,
                list_field="items",
                model_name=model_name,
                prompt_version=p_ver,
                temperature=temperature,
                system_instruction="Analyze true dialogue meaning and subtext in plain English. Output strict JSON only.",
            )
        except Exception:
            rows = []

        for r in rows:
            understood[int(r.id)] = r

        # Guarantee zero dropped lines even if single-item fallback fails
        for s in batch:
            if s.id not in understood:
                sp, addr = speaker_map.get(s.id, (s.speaker, "LISTENER"))
                understood[s.id] = UnderstoodLine(
                    id=s.id,
                    speaker=sp,
                    addressee=addr,
                    intent_en=s.text,
                    figurative_note="fallback_direct",
                    emotion="neutral",
                    speech_register="casual",
                    is_question=s.text.strip().endswith(("?", "？")),
                    needs_pause_after=s.text.strip().endswith(("...", "…")),
                )

        if progress_cb:
            done_cnt = min(total, start + len(batch))
            pct = 15 + int((done_cnt / max(1, total)) * 25)
            progress_cb(pct, f"Stage 2 Understanding intent ({done_cnt}/{total})...")

        if getattr(runner, "fatal_error", ""):
            for rem in segments[start + len(batch) :]:
                if rem.id not in understood:
                    sp, addr = speaker_map.get(rem.id, (rem.speaker, "LISTENER"))
                    understood[rem.id] = UnderstoodLine(
                        id=rem.id,
                        speaker=sp,
                        addressee=addr,
                        intent_en=rem.text,
                        figurative_note="fallback_direct",
                        emotion="neutral",
                        speech_register="casual",
                        is_question=rem.text.strip().endswith(("?", "？")),
                        needs_pause_after=rem.text.strip().endswith(("...", "…")),
                    )
            break

    return understood

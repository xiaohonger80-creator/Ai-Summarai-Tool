# -*- coding: utf-8 -*-
"""
core/ai_relay_orchestrator.py
Built-In AI Specialist Relay Orchestrator (15 Built-In Specialists + Strict Handoff + CPU Rest):

  Stage 1 — 5 Audio-Scan Listening Specialists (listen & transcribe 00:00 -> End from movie audio)
      └─▶ [HANDOFF + REST / UNLOAD Whisper & OCR Models + GC + CPU Cooldown]
  Stage 2 — 5 Movie Story-Descriptor Specialists (read whole script, describe plot/emotions/chars, lock DB Glossary)
      └─▶ [HANDOFF + REST / Release Story Buffers + GC + CPU Cooldown]
  Stage 3 — 5 Chinese-to-Khmer Translation Experts (translate scene-by-scene using Movie Description + Glossary)
      └─▶ [HANDOFF + REST / Flush Cache + GC + CPU Cooldown]
  Stage 4 — Khmer Voice Dubbing & Timing Fit Specialists (concurrent Edge-TTS + SmartTTSCache + pitch-safe fit)
      └─▶ [HANDOFF + REST / Release Audio Buffers + GC + CPU Cooldown]
  Stage 5 — Fast Preview & Export Engine (parallel chunk audio mix + stream-copy preview / HW GPU export)
      └─▶ [FINAL REST & CLEANUP]

Only ONE heavy AI team works at a time; once finished, it hands its structured payload to the next specialist
team and rests/unloads memory so CPU stays cool and responsive while throughput scales up to 10x.
"""

from __future__ import annotations

import ctypes
import gc
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.system_monitor import get_hardware_profile, get_system_cpu_times, get_system_ram_info
from core.translators.five_experts import (
    BUILT_IN_STORY_ANALYST,
    FIVE_ZH_KH_EXPERTS,
    StoryAnalystEngine,
)

# ---------------------------------------------------------------------------
# TEAM 1: 5 Audio-Scan Listening Specialists (Extract & Listen 00:00 -> End)
# ---------------------------------------------------------------------------
FIVE_AUDIO_SCAN_LISTENERS: List[Dict[str, str]] = [
    {
        "id": "audio_listener_1_extractor",
        "num": "1",
        "team": "scan_team",
        "role_kh": "1. អ្នកទាញ & បំភ្លឺសំឡេងភាពយន្ត (Audio Extractor & Clarity Engineer)",
        "role_en": "Movie Audio Extractor & Vocal Clarity Engineer",
        "focus": "Fast pre-seek -vn/-sn/-dn 16kHz mono extraction + dynaudnorm vocal boost through BGM/SFX.",
    },
    {
        "id": "audio_listener_2_vad",
        "num": "2",
        "team": "scan_team",
        "role_kh": "2. អ្នកស្តាប់ចាប់សំឡេងនិយាយ & ខ្សឹប (Speech & Whisper VAD Listener)",
        "role_en": "Voice Activity & Soft-Whisper Detector",
        "focus": "Detects every spoken region from 00:00 to End including quiet whispers and BGM-backed lines.",
    },
    {
        "id": "audio_listener_3_asr",
        "num": "3",
        "team": "scan_team",
        "role_kh": "3. អ្នកស្តាប់សរសេរអត្ថបទចិនស្នូល (Mandarin Core ASR Listener)",
        "role_en": "Mandarin Core ASR Transcriber (faster-whisper int8)",
        "focus": "High-speed int8 Whisper transcription tuned to CPU/GPU cores, unloaded right after completion.",
    },
    {
        "id": "audio_listener_4_gap_rescuer",
        "num": "4",
        "team": "scan_team",
        "role_kh": "4. អ្នកស្តាប់សង្គ្រោះឃ្លាដែលរំលង (Missed-Speech Gap Rescuer)",
        "role_en": "Missed-Speech Gap & Onset Rescuer",
        "focus": "Finds uncovered acoustic speech islands >= 550ms, boosts peak gain, and recovers missed lines.",
    },
    {
        "id": "audio_listener_5_gender_aligner",
        "num": "5",
        "team": "scan_team",
        "role_kh": "5. អ្នកស្តាប់ញែកភេទ & តម្រៀបម៉ោង (Noise Cleaner, Gender Listener & Aligner)",
        "role_en": "Hallucination Cleaner, Female/Male Voice Listener & Slot Aligner",
        "focus": "Drops ASR junk, classifies Female/Male speakers by pitch, and locks monotonic non-overlapping slots.",
    },
]

# ---------------------------------------------------------------------------
# TEAM 2: 5 Movie Story-Descriptor Specialists (Describe Movie BEFORE Translate)
# ---------------------------------------------------------------------------
FIVE_MOVIE_STORY_DESCRIPTORS: List[Dict[str, str]] = [
    {
        "id": "story_desc_1_world",
        "num": "1",
        "team": "story_team",
        "role_kh": "1. អ្នកវិភាគប្រភេទ & បរិបទភាពយន្ត (Genre, Era & World Describer)",
        "role_en": "Movie Genre, Era & World-Building Describer",
        "focus": "Identifies movie genre, historical/modern era, setting, and narrative atmosphere.",
    },
    {
        "id": "story_desc_2_characters",
        "num": "2",
        "team": "story_team",
        "role_kh": "2. អ្នករៀបចំតួអង្គ & សព្វនាមខ្មែរ (Character Roster & Pronoun Mapper)",
        "role_en": "Character Roster, Gender & Social Pronoun Mapper",
        "focus": "Locks each character's Female/Male voice role and Khmer social pronouns (បង/អូន/លោក/ឯង).",
    },
    {
        "id": "story_desc_3_plot",
        "num": "3",
        "team": "story_team",
        "role_kh": "3. អ្នកពណ៌នាសាច់រឿងតាមឈុត (Scene-by-Scene Movie Plot Describer)",
        "role_en": "Scene-by-Scene Movie Describer & Plot Stitcher",
        "focus": "Describes what happens across every scene 00:00->End and stitches prev->cur->next continuity.",
    },
    {
        "id": "story_desc_4_emotion",
        "num": "4",
        "team": "story_team",
        "role_kh": "4. អ្នកដឹកនាំអារម្មណ៍ & ឈុតក្តៅគគុក (Emotion, Conflict & Climax Director)",
        "role_en": "Emotion Arc, Central Conflict & Pacing Director",
        "focus": "Detects emotional beats (shock, romance, anger, sorrow, tension) to guide tone and pacing.",
    },
    {
        "id": "story_desc_5_glossary",
        "num": "5",
        "team": "story_team",
        "role_kh": "5. អ្នកចាក់សោ Glossary & ប្រធានបទរឿង (Glossary & Movie Summary Guardian)",
        "role_en": "Glossary Lock & On-Topic Movie Summary Guardian",
        "focus": "Merges 100% of SQLite Glossary + movie terms into Story Bible & produces full Movie Description.",
    },
]

BUILTIN_AI_RELAY_STAGES: List[Dict[str, Any]] = [
    {
        "stage_id": "scan_team",
        "order": 1,
        "name_kh": "ក្រុម AI ស្កេនសំឡេង (៥ នាក់)",
        "name_en": "Audio Scan Listening Team (5 Specialists)",
        "specialists": FIVE_AUDIO_SCAN_LISTENERS,
        "next_stage": "story_team",
    },
    {
        "stage_id": "story_team",
        "order": 2,
        "name_kh": "ក្រុម AI ពណ៌នាសាច់រឿងភាពយន្ត (៥ នាក់)",
        "name_en": "Movie Story-Descriptor Team (5 Specialists)",
        "specialists": FIVE_MOVIE_STORY_DESCRIPTORS,
        "next_stage": "translate_team",
    },
    {
        "stage_id": "translate_team",
        "order": 3,
        "name_kh": "ក្រុម AI អ្នកជំនាញបកប្រែចិន→ខ្មែរ (៥ នាក់)",
        "name_en": "ZH->KH Translation Experts Council (5 Specialists)",
        "specialists": FIVE_ZH_KH_EXPERTS,
        "next_stage": "voice_team",
    },
    {
        "stage_id": "voice_team",
        "order": 4,
        "name_kh": "ក្រុម AI បញ្ចូលសំឡេងខ្មែរ & តម្រូវមាត់",
        "name_en": "Khmer Voice Dubbing & Timing Fit Team",
        "specialists": [],
        "next_stage": "render_team",
    },
    {
        "stage_id": "render_team",
        "order": 5,
        "name_kh": "ក្រុម AI រៀបចំ Preview ល្បឿនលឿន",
        "name_en": "Fast Preview & Render Prep Team",
        "specialists": [],
        "next_stage": "done",
    },
]

ALL_BUILTIN_AI_SPECIALISTS: List[Dict[str, str]] = (
    list(FIVE_AUDIO_SCAN_LISTENERS)
    + list(FIVE_MOVIE_STORY_DESCRIPTORS)
    + list(FIVE_ZH_KH_EXPERTS)
)


@dataclass
class RelayHandoff:
    """Structured packet passed from one finished AI team to the next team after CPU rest."""
    from_stage: str
    to_stage: str
    elapsed_sec: float = 0.0
    rest_ms: int = 0
    summary_kh: str = ""
    summary_en: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)


def _sample_cpu_busy_pct(window_sec: float = 0.08) -> float:
    """Lightweight non-blocking Win32 CPU utilization sample (0..100%)."""
    try:
        i1, k1, u1 = get_system_cpu_times()
        if (k1 + u1) <= 0:
            return 0.0
        time.sleep(max(0.02, min(0.15, window_sec)))
        i2, k2, u2 = get_system_cpu_times()
        tot = (k2 - k1) + (u2 - u1)
        idle = i2 - i1
        if tot <= 0:
            return 0.0
        return round(max(0.0, min(100.0, (1.0 - (idle / float(tot))) * 100.0)), 1)
    except Exception:
        return 0.0


def _trim_windows_working_set() -> None:
    """Best-effort ask Windows to reclaim unused heap pages back to OS after unloading AI models."""
    if os.name != "nt":
        return
    try:
        h_proc = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.kernel32.SetProcessWorkingSetSize(h_proc, ctypes.c_size_t(-1), ctypes.c_size_t(-1))
    except Exception:
        pass


class BuiltInAIRelay:
    """
    Coordinates sequential handoffs across Built-In AI teams with mandatory
    Work -> Handoff -> Rest/Unload (CPU Cooldown) -> Next AI Team transitions.
    """

    def __init__(
        self,
        cooldown_ms: Optional[int] = None,
        cpu_high_threshold: float = 82.0,
        max_wait_ms: int = 1200,
    ):
        hw = get_hardware_profile()
        tier = str(hw.get("tier") or "mid")
        if cooldown_ms is None:
            # Short, crisp cooldown that releases CPU peaks without slowing down 10x turbo flow
            self.cooldown_ms = 260 if tier == "low" else (160 if tier == "mid" else 100)
        else:
            self.cooldown_ms = max(0, int(cooldown_ms))
        self.cpu_high_threshold = float(cpu_high_threshold)
        self.max_wait_ms = max(self.cooldown_ms, int(max_wait_ms))
        self.stage_states: Dict[str, str] = {s["stage_id"]: "idle" for s in BUILTIN_AI_RELAY_STAGES}
        self.handoffs: List[RelayHandoff] = []

    def mark_working(self, stage_id: str, emit_cb: Optional[Callable[[str], None]] = None) -> float:
        self.stage_states[stage_id] = "working"
        if emit_cb:
            meta = self._stage_meta(stage_id)
            emit_cb(f"⚡ [{meta['name_kh']}] កំពុងចាប់ផ្តើមបំពេញការងារជំនាញ...")
        return time.monotonic()

    @staticmethod
    def _stage_meta(stage_id: str) -> Dict[str, Any]:
        for s in BUILTIN_AI_RELAY_STAGES:
            if s["stage_id"] == stage_id:
                return s
        return {"stage_id": stage_id, "name_kh": stage_id, "name_en": stage_id, "next_stage": "done"}

    def rest_and_handoff(
        self,
        from_stage: str,
        *,
        to_stage: Optional[str] = None,
        started_at: Optional[float] = None,
        payload: Optional[Dict[str, Any]] = None,
        unload_callbacks: Optional[List[Callable[[], Any]]] = None,
        summary_kh: str = "",
        summary_en: str = "",
        emit_cb: Optional[Callable[[str], None]] = None,
        cancel_event: Any = None,
    ) -> RelayHandoff:
        """
        Finish `from_stage`, unload its heavy AI models/RAM, let CPU rest briefly so it never spikes,
        mark `from_stage` as `resting`, and emit a structured handoff packet for `to_stage`.
        """
        meta_from = self._stage_meta(from_stage)
        next_stage = to_stage or str(meta_from.get("next_stage") or "done")
        meta_to = self._stage_meta(next_stage)
        elapsed_sec = round(max(0.0, time.monotonic() - started_at), 3) if started_at else 0.0

        # 1. Explicitly unload stage AI models (Whisper, RapidOCR, audio buffers, etc.)
        for cb in (unload_callbacks or []):
            try:
                cb()
            except Exception:
                pass

        # 2. Reclaim Python + C++ heap buffers cleanly
        gc.collect()
        _trim_windows_working_set()

        # 3. Adaptive CPU rest/cooldown so previous AI team fully settles before waking next AI team
        self.stage_states[from_stage] = "resting"
        if emit_cb:
            if next_stage != "done":
                emit_cb(
                    f"😴 [{meta_from['name_kh']}] បញ្ចប់ & សម្រាកបន្ធូរ CPU → 📤 បោះបន្តទៅ [{meta_to['name_kh']}]..."
                )
            else:
                emit_cb(f"😴 [{meta_from['name_kh']}] បញ្ចប់ការងារ & សម្រាកបន្ធូរ CPU រួចរាល់!")

        rest_start = time.monotonic()
        if self.cooldown_ms > 0 and not (cancel_event and cancel_event.is_set()):
            target_s = self.cooldown_ms / 1000.0
            slept = 0.0
            while slept < target_s:
                if cancel_event and cancel_event.is_set():
                    break
                step = min(0.05, target_s - slept)
                time.sleep(step)
                slept += step

            # If CPU is still hot (> cpu_high_threshold), let it cool briefly up to max_wait_ms
            max_s = self.max_wait_ms / 1000.0
            while (time.monotonic() - rest_start) < max_s:
                if cancel_event and cancel_event.is_set():
                    break
                cpu_pct = _sample_cpu_busy_pct(0.05)
                if cpu_pct <= self.cpu_high_threshold:
                    break
                time.sleep(0.06)

        rest_ms = int(round((time.monotonic() - rest_start) * 1000.0))
        handoff = RelayHandoff(
            from_stage=from_stage,
            to_stage=next_stage,
            elapsed_sec=elapsed_sec,
            rest_ms=rest_ms,
            summary_kh=summary_kh or f"{meta_from['name_kh']} រួចរាល់ ({elapsed_sec:.1f}s, សម្រាក {rest_ms}ms)",
            summary_en=summary_en or f"{meta_from['name_en']} complete ({elapsed_sec:.1f}s, rest {rest_ms}ms)",
            payload=dict(payload or {}),
        )
        self.handoffs.append(handoff)
        return handoff


class AudioScanListeningCouncil:
    """
    Runs the 5 Audio-Scan Listening Specialists in a clean, fast pass (00:00 -> End),
    then unloads Whisper/OCR models so CPU & RAM immediately drop before Movie Story Description starts.
    """

    @staticmethod
    def unload_scan_models() -> None:
        try:
            from core.transcriber import SpeechTranscriber
            SpeechTranscriber.unload_model()
        except Exception:
            pass
        try:
            from core.ocr_scanner import SubtitleOCRScanner
            SubtitleOCRScanner.unload_all()
        except Exception:
            pass
        gc.collect()

    @classmethod
    def run_complete_scan(
        cls,
        *,
        video_path: str,
        work_dir: str,
        extract_mode: str = "voice",
        whisper_model: str = "base",
        api_url: str = "built-in-smart",
        crop_y: float = 0.72,
        crop_h: float = 0.28,
        progress_cb: Optional[Callable[[int, str], None]] = None,
        stop_event: Any = None,
        relay: Optional[BuiltInAIRelay] = None,
    ) -> Tuple[List[Dict[str, Any]], RelayHandoff]:
        from core.long_video_engine import LongVideoStreamEngine
        from core.transcriber import SpeechTranscriber

        active_relay = relay or BuiltInAIRelay()
        t0 = active_relay.mark_working(
            "scan_team",
            emit_cb=(lambda m: progress_cb(2, m)) if progress_cb else None,
        )

        def _emit(p: int, m: str):
            if progress_cb:
                progress_cb(max(1, min(99, int(p))), m)

        _emit(
            4,
            "🎧 [ក្រុមស្តាប់សំឡេង ៥ រូប] 1.ទាញ&បំភ្លឺសំឡេង → 2.VADខ្សឹប → 3.Whisper → 4.សង្គ្រោះឃ្លា → 5.ញែកភេទ&ម៉ោង...",
        )

        items: List[Dict[str, Any]] = []
        scanner_ref = None
        try:
            if extract_mode == "hybrid":
                from core.ocr_scanner import SubtitleOCRScanner
                scanner_ref = SubtitleOCRScanner()
                items = LongVideoStreamEngine.stream_hybrid_long_video(
                    video_path=video_path,
                    work_dir=work_dir,
                    scanner=scanner_ref,
                    transcriber=SpeechTranscriber(),
                    mode="local",
                    api_cfg={"api_key": "", "base_url": api_url, "whisper_model": whisper_model},
                    fps=2,
                    crop_ratio=crop_h,
                    crop_y_offset=crop_y,
                    progress_cb=lambda p, m: _emit(5 + int(p * 0.90), f"🎧 [Scan 5-AI] {m}"),
                    stop_event=stop_event,
                )
            elif extract_mode == "ocr":
                from core.ocr_scanner import SubtitleOCRScanner
                scanner_ref = SubtitleOCRScanner()
                items = LongVideoStreamEngine.stream_ocr_long_video(
                    video_path=video_path,
                    work_dir=work_dir,
                    scanner=scanner_ref,
                    fps=2,
                    crop_ratio=crop_h,
                    crop_y_offset=crop_y,
                    progress_cb=lambda p, m: _emit(5 + int(p * 0.90), f"🎧 [OCR-Scan] {m}"),
                    stop_event=stop_event,
                )
            else:
                items = LongVideoStreamEngine.stream_voice_long_video(
                    video_path=video_path,
                    work_dir=work_dir,
                    transcriber=SpeechTranscriber(),
                    mode="local",
                    api_cfg={"api_key": "", "base_url": api_url, "whisper_model": whisper_model},
                    progress_cb=lambda p, m: _emit(5 + int(p * 0.90), f"🎧 [Audio 5-AI] {m}"),
                    stop_event=stop_event,
                )
        finally:
            if scanner_ref is not None:
                try:
                    scanner_ref.unload()
                except Exception:
                    pass

        handoff = active_relay.rest_and_handoff(
            "scan_team",
            to_stage="story_team",
            started_at=t0,
            payload={
                "line_count": len(items),
                "extract_mode": extract_mode,
                "whisper_model": whisper_model,
                "specialists_used": [s["id"] for s in FIVE_AUDIO_SCAN_LISTENERS],
            },
            unload_callbacks=[cls.unload_scan_models],
            summary_kh=f"ក្រុមស្តាប់សំឡេង ៥ រូប ស្រង់បាន {len(items)} ជួរ (00:00→End) រួចសម្រាកបន្ធូរ CPU",
            summary_en=f"5 Audio Scan Listeners extracted {len(items)} lines (00:00->End) and released Whisper RAM",
            emit_cb=(lambda m: _emit(98, m)) if progress_cb else None,
            cancel_event=stop_event,
        )
        return items, handoff


class MovieStoryDescriptorCouncil:
    """
    Runs the 5 Experienced Movie Story-Descriptor Specialists on the scanned movie transcript:
      1. Genre/Era/World  2. Characters/Pronouns  3. Scene-by-Scene Plot  4. Emotion/Climax  5. Glossary Lock
    Produces `story_analysis_v2.json` + `story_bible_v2.json`, then rests & hands off to the 5 Translation Experts.
    """

    @classmethod
    def describe_movie_from_scan(
        cls,
        segments: List[Dict[str, Any]],
        *,
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        bible_path: Optional[str | Path] = None,
        analysis_path: Optional[str | Path] = None,
        api_url: str = "built-in-smart",
        api_key: str = "",
        model: str = "built-in-smart",
        force_rebuild: bool = False,
        tm_hints: str = "",
        progress_cb: Optional[Callable[[int, str], None]] = None,
        stop_event: Any = None,
        relay: Optional[BuiltInAIRelay] = None,
    ) -> Tuple[Dict[str, Any], RelayHandoff]:
        active_relay = relay or BuiltInAIRelay()
        t0 = active_relay.mark_working(
            "story_team",
            emit_cb=(lambda m: progress_cb(10, m)) if progress_cb else None,
        )

        if progress_cb:
            progress_cb(
                35,
                "🎬 [ក្រុមពណ៌នាសាច់រឿង ៥ រូប] 1.ប្រភេទរឿង → 2.តួអង្គ&សព្វនាម → 3.ផ្គុំឈុតរឿង → 4.អារម្មណ៍ → 5.ចាក់សោ Glossary...",
            )

        analysis = StoryAnalystEngine.analyze_full_story(
            segments,
            db_glossary=db_glossary,
            bible_path=bible_path,
            analysis_path=analysis_path,
            api_url=api_url,
            api_key=api_key,
            model=model,
            force_rebuild=force_rebuild,
            tm_hints=tm_hints,
        )
        # Enrich with explicit 5-Descriptor team metadata & full movie description fields
        analysis["descriptor_team"] = [s["id"] for s in FIVE_MOVIE_STORY_DESCRIPTORS]
        analysis["movie_description_kh"] = str(
            analysis.get("movie_description_kh") or analysis.get("story_arc_kh") or ""
        ).strip()
        analysis["movie_description_en"] = str(
            analysis.get("movie_description_en") or analysis.get("story_arc_en") or ""
        ).strip()

        if analysis_path:
            try:
                p = Path(analysis_path)
                p.parent.mkdir(parents=True, exist_ok=True)
                import json
                p.write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass

        scene_cnt = len(analysis.get("scene_arcs") or [])
        char_cnt = len(analysis.get("characters") or [])
        gl_cnt = len(analysis.get("glossary") or {})

        handoff = active_relay.rest_and_handoff(
            "story_team",
            to_stage="translate_team",
            started_at=t0,
            payload={
                "scene_count": scene_cnt,
                "character_count": char_cnt,
                "glossary_count": gl_cnt,
                "genre": analysis.get("genre", ""),
                "era": analysis.get("era", ""),
                "specialists_used": [s["id"] for s in FIVE_MOVIE_STORY_DESCRIPTORS],
            },
            summary_kh=f"ក្រុមពណ៌នាសាច់រឿង ៥ រូប ផ្គុំបាន {scene_cnt} ឈុត, {char_cnt} តួអង្គ, ចាក់សោ {gl_cnt} ពាក្យ Glossary",
            summary_en=f"5 Movie Story Descriptors assembled {scene_cnt} scenes, {char_cnt} chars, {gl_cnt} locked glossary terms",
            emit_cb=(lambda m: progress_cb(95, m)) if progress_cb else None,
            cancel_event=stop_event,
        )
        return analysis, handoff

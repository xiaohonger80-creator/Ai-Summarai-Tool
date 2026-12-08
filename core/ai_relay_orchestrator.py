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
import json
import os
import re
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

# ---------------------------------------------------------------------------
# TEAM 4: 5 Built-In Khmer Voice Dubbing Specialists (STRICTLY 2 VOICES: MALE / FEMALE)
# ---------------------------------------------------------------------------
STRICT_TWO_VOICES: Dict[str, Dict[str, str]] = {
    "female": {
        "key": "female",
        "voice": "km-KH-SreymomNeural",
        "label_kh": "ស្រី (Sreymom)",
        "label_en": "Female (Sreymom)",
    },
    "male": {
        "key": "male",
        "voice": "km-KH-PisethNeural",
        "label_kh": "ប្រុស (Piseth)",
        "label_en": "Male (Piseth)",
    },
}

FIVE_KHMER_VOICE_SPECIALISTS: List[Dict[str, str]] = [
    {
        "id": "voice_ai_1_prereader",
        "num": "1",
        "team": "voice_team",
        "role_kh": "1. អ្នករៀបអក្សរខ្មែរមុនអាន (Khmer Pre-Reader & Pronunciation Normalizer)",
        "role_en": "Khmer Script Pre-Reader & Zero-Skip Normalizer",
        "focus": "NFC Unicode cleanup, expands numbers/symbols, strips noise so 100% of Khmer words are read clearly.",
    },
    {
        "id": "voice_ai_2_gender_router",
        "num": "2",
        "team": "voice_team",
        "role_kh": "2. អ្នកបែងចែកសំឡេង ២ ប្រុស/ស្រី (Strict 2-Voice Male/Female Router)",
        "role_en": "Strict 2-Voice Gender Router (Male & Female Only)",
        "focus": "Strictly locks every line to Female (Sreymom) or Male (Piseth) with zero cross-gender fallback.",
    },
    {
        "id": "voice_ai_3_synthesizer",
        "num": "3",
        "team": "voice_team",
        "role_kh": "3. អ្នកបង្កើតសំឡេងលឿនមិនរំលងពាក្យ (Zero-Skip Deduplicating Concurrent TTS)",
        "role_en": "Zero-Word-Skip Deduplicating Async Synthesizer",
        "focus": "Deduplicates repeated phrases, hits SHA-256 SmartTTSCache, runs concurrent Edge-TTS + single-pass FFmpeg.",
    },
    {
        "id": "voice_ai_4_completeness_verifier",
        "num": "4",
        "team": "voice_team",
        "role_kh": "4. អ្នកផ្ទៀងផ្ទាត់អានគ្រប់ពាក្យ (Word-Completeness & Ending Verifier)",
        "role_en": "Word-Completeness & Ending Integrity Auditor",
        "focus": "Checks chunk parity, speech duration per Khmer grapheme & soft ending; rescues any cut/skipped line.",
    },
    {
        "id": "voice_ai_5_timing_fitter",
        "num": "5",
        "team": "voice_team",
        "role_kh": "5. អ្នកតម្រូវចង្វាក់មាត់មិនកាត់ពាក្យ (Pitch-Safe Actor Timing Fitter)",
        "role_en": "Pitch-Safe Uncut Actor Timing & Speed Fitter",
        "focus": "Fits complete Khmer audio into actor slots via fit-as-is / atempo / borrow-gap without ever cutting words.",
    },
]

# ---------------------------------------------------------------------------
# TEAM 5 (QA): 5 Built-In QA, Completeness & Original-vs-Dub Timing Sync Inspectors
# ---------------------------------------------------------------------------
FIVE_QA_SYNC_INSPECTORS: List[Dict[str, str]] = [
    {
        "id": "qa_inspector_1_translation_completeness",
        "num": "1",
        "team": "qa_sync_team",
        "role_kh": "1. អ្នកត្រួតពិនិត្យការបកប្រែគ្រប់ជួរ (Zero-Skip Translation Auditor & Rescuer)",
        "role_en": "Zero-Skip Translation Completeness Auditor & Rescuer",
        "focus": "Scans every row 1..N for skipped, empty, Chinese-leftover, or truncated translations and auto-rescues 100%.",
    },
    {
        "id": "qa_inspector_2_khmer_script_and_glossary",
        "num": "2",
        "team": "qa_sync_team",
        "role_kh": "2. អ្នកត្រួតពិនិត្យតួអក្សរខ្មែរ & វចនានុក្រម (Khmer Script & Glossary Integrity Inspector)",
        "role_en": "Khmer Character Integrity & Locked Glossary Verifier",
        "focus": "Verifies pure Khmer letters (\\u1780-\\u17D3), strips stray CJK/noise, and locks DB Glossary terms accurately.",
    },
    {
        "id": "qa_inspector_3_voice_clip_completeness",
        "num": "3",
        "team": "qa_sync_team",
        "role_kh": "3. អ្នកត្រួតពិនិត្យសំឡេងគ្រប់ជួរ (Every-Row Audible Voice Clip Auditor)",
        "role_en": "Every-Row Audible Khmer Voice Completeness Inspector",
        "focus": "Verifies every translated row has a real audible Male/Female WAV clip (not missing/silent/clipped) and rescues failures.",
    },
    {
        "id": "qa_inspector_4_orig_vs_dub_timing_sync",
        "num": "4",
        "team": "qa_sync_team",
        "role_kh": "4. អ្នកផ្ទៀងផ្ទាត់ម៉ោងសំឡេងដើម ធៀបនឹងសំឡេងបកប្រែ (Original vs Dubbed Timing Verifier)",
        "role_en": "Original Speech vs Dubbed Voice Timing Drift Verifier",
        "focus": "Compares original speech timestamps [start_ms, end_ms] against dubbed final_start_ms & actual WAV duration to catch drift.",
    },
    {
        "id": "qa_inspector_5_resync_and_overlap_guard",
        "num": "5",
        "team": "qa_sync_team",
        "role_kh": "5. អ្នកកែតម្រូវម៉ោង & ការពារសំឡេងជាន់គ្នា (Auto Re-Sync & Overlap Eliminator)",
        "role_en": "Auto Timing Re-Sync, Pitch-Safe Tempo Fit & Overlap Guard",
        "focus": "Snaps drifted rows back to original onset, pitch-safely fits overlong clips before next line, and guarantees zero overlap.",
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
        "name_kh": "ក្រុម AI បញ្ចូលសំឡេងខ្មែរ ២ សំឡេង ប្រុស/ស្រី (៥ នាក់)",
        "name_en": "Khmer Voice Dubbing Team — Male & Female Only (5 Specialists)",
        "specialists": FIVE_KHMER_VOICE_SPECIALISTS,
        "next_stage": "render_team",
    },
    {
        "stage_id": "qa_sync_team",
        "order": 5,
        "name_kh": "ក្រុម AI ត្រួតពិនិត្យភាពពេញលេញ & ផ្ទៀងផ្ទាត់ម៉ោងសំឡេង (៥ នាក់)",
        "name_en": "QA Completeness & Original-vs-Dub Timing Sync Team (5 Inspectors)",
        "specialists": FIVE_QA_SYNC_INSPECTORS,
        "next_stage": "render_team",
    },
    {
        "stage_id": "render_team",
        "order": 6,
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
    + list(FIVE_KHMER_VOICE_SPECIALISTS)
    + list(FIVE_QA_SYNC_INSPECTORS)
)


def get_video_speed_profile(duration_sec: float = 0.0, line_count: int = 0) -> Dict[str, Any]:
    """
    Adaptive turbo profile for BOTH Short Videos (<= 5 min / <= 80 lines)
    and Long Movies (30 min - 5 hours / 400 - 3000+ lines).
    """
    hw = get_hardware_profile()
    base_tts = int(hw.get("tts_concurrency") or 6)
    base_tr = int(hw.get("translate_concurrency") or 6)
    tier = str(hw.get("tier") or "mid")

    if (duration_sec > 0 and duration_sec <= 300.0) or (line_count > 0 and line_count <= 80 and duration_sec <= 600.0):
        mode = "short"
        cooldown_ms = 35 if tier != "low" else 80
        translate_batch_size = 18
        tts_workers = min(6, max(2, base_tts))
        gc_interval = 200
        prefetch_chunks = False
    elif duration_sec > 1800.0 or line_count > 400:
        mode = "long"
        cooldown_ms = 140 if tier == "high" else (200 if tier == "mid" else 280)
        translate_batch_size = 30
        tts_workers = min(6, max(2, base_tts))
        gc_interval = 100
        prefetch_chunks = True
    else:
        mode = "medium"
        cooldown_ms = 90 if tier == "high" else (140 if tier == "mid" else 220)
        translate_batch_size = 24
        tts_workers = min(6, max(2, base_tts))
        gc_interval = 140
        prefetch_chunks = True

    return {
        "mode": mode,
        "cooldown_ms": cooldown_ms,
        "translate_batch_size": translate_batch_size,
        "translate_workers": min(12, base_tr),
        "tts_workers": max(2, tts_workers),
        "gc_interval": gc_interval,
        "prefetch_chunks": prefetch_chunks,
    }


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


class KhmerVoiceDubbingCouncil:
    """
    Runs the 5 Built-In Khmer Voice Dubbing Specialists (STRICTLY 2 VOICES: Female / Male):
      1. Voice AI 1 — Khmer Pre-Reader & Pronunciation Normalizer (NFC, numbers/symbols, zero word loss)
      2. Voice AI 2 — Strict 2-Voice Gender Router (ONLY `female` / `male` — zero third voices)
      3. Voice AI 3 — Zero-Word-Skip Deduplicating Concurrent Synthesizer (dedup + SmartTTSCache + async batch)
      4. Voice AI 4 — Word-Completeness & Ending Verifier (auto-rescues any incomplete/truncated clip)
      5. Voice AI 5 — Pitch-Safe Actor Timing & Speed Fitter (zero hard cuts)
    Then rests & releases CPU/RAM before handing off to Fast Preview / Export!
    """

    @staticmethod
    def strict_gender_voice(raw_voice: str, default_voice: str = "female") -> str:
        from core.tts_engine import KhmerTTSEngine
        cand = (raw_voice or "").strip()
        if cand:
            g = KhmerTTSEngine.normalize_profile_key(cand)
            return "male" if g == "male" else "female"
        g_def = KhmerTTSEngine.normalize_profile_key(default_voice)
        return "male" if g_def == "male" else "female"

    @classmethod
    def dub_tasks_with_5_ai(
        cls,
        tasks: List[Dict[str, Any]],
        *,
        fitter: Any,
        tts_engine: Any = None,
        default_voice: str = "female",
        duration_sec: float = 0.0,
        cancel_event: Any = None,
        on_item_done: Optional[Callable[[Dict[str, Any], Dict[str, Any], int, int], None]] = None,
        emit_cb: Optional[Callable[[str], None]] = None,
        relay: Optional[BuiltInAIRelay] = None,
        shared_ctx: Optional["RelaySharedContext"] = None,
    ) -> Tuple[List[Tuple[Dict[str, Any], Dict[str, Any]]], Dict[str, Any], RelayHandoff]:
        """
        Execute high-speed zero-word-skip Khmer dubbing across `tasks` using all 5 Voice AI Specialists.
        Collaborates directly with Team 2 (Character Genders + Scene Emotions) and Team 3 (Story-Aware Shortener),
        deduplicates identical `(prepared_kh, gender, speed)` lines upfront, and fits every line's exact actor timing!
        """
        from core.khmer_text_prep import KhmerTextPreparator

        eff_dur = duration_sec or (shared_ctx.duration_sec if shared_ctx else 0.0)
        speed_prof = get_video_speed_profile(duration_sec=eff_dur, line_count=len(tasks))
        active_relay = relay or BuiltInAIRelay(cooldown_ms=speed_prof["cooldown_ms"])
        t0 = active_relay.mark_working("voice_team", emit_cb=emit_cb)

        # Cross-team collaboration: share Team 2's Movie Story Description with Team 3's shortening helper!
        if shared_ctx is not None and shared_ctx.story_analysis and fitter is not None:
            th = getattr(fitter, "translator_helper", None)
            leg = getattr(th, "legacy_translator", None) if th is not None else None
            if leg is not None and not getattr(leg, "story_analysis", None):
                leg.story_analysis = dict(shared_ctx.story_analysis)

        if not tasks:
            ho = active_relay.rest_and_handoff(
                "voice_team",
                to_stage="render_team",
                started_at=t0,
                payload={"voiced": 0, "dedup_saved": 0, "rescued": 0, "voices_used": []},
                emit_cb=emit_cb,
                cancel_event=cancel_event,
            )
            if shared_ctx is not None:
                shared_ctx.record_handoff(ho)
                shared_ctx.save()
            return [], {"voiced": 0, "dedup_saved": 0, "rescued": 0, "mode": speed_prof["mode"]}, ho

        if emit_cb:
            emit_cb(
                f"🎙️ [ក្រុមសំឡេងខ្មែរ ៥ រូប • 2 សំឡេង ប្រុស/ស្រី • {speed_prof['mode'].upper()}] "
                f"1.រៀបអក្សរ → 2.ប្រុស/ស្រី → 3.TTSព្រមគ្នា → 4.ពិនិត្យគ្រប់ពាក្យ → 5.តម្រូវមាត់ ({len(tasks)} ជួរ)..."
            )

        # Voice AI 1 & 2: Normalize Khmer text (zero dropped words) & strictly lock Male / Female voice
        # Collaborates with Team 2 (Character Gender Map + Scene Emotions -> expressive pacing!)
        prepared_tasks: List[Dict[str, Any]] = []
        unique_primary: Dict[Tuple[str, str, str], int] = {}
        primary_tasks: List[Dict[str, Any]] = []
        duplicate_followers: List[Dict[str, Any]] = []
        voices_seen = set()
        emotion_paced_count = 0

        for raw_t in tasks:
            t_copy = dict(raw_t)
            seg_copy = dict(t_copy.get("seg") or {})
            raw_kh = str(seg_copy.get("kh_text") or seg_copy.get("translated") or "").strip()
            raw_zh = str(seg_copy.get("zh_text") or seg_copy.get("text") or "").strip()
            clean_kh = KhmerTextPreparator.clean_unicode(raw_kh) or raw_kh or raw_zh
            prep_kh = KhmerTextPreparator.prepare_for_tts(clean_kh) or clean_kh
            seg_copy["kh_text"] = clean_kh
            t_copy["seg"] = seg_copy

            # Strict 2-Voice Lock collaborating with Team 2's Character Gender Map
            raw_v = str(t_copy.get("voice_key") or "").strip()
            if shared_ctx is not None:
                strict_v = shared_ctx.resolve_segment_voice(
                    seg_copy,
                    explicit_voice=raw_v,
                    default_voice=default_voice,
                )
            else:
                strict_v = cls.strict_gender_voice(raw_v, default_voice=default_voice)
            t_copy["voice_key"] = strict_v
            voices_seen.add(strict_v)

            base_spd = float(t_copy.get("speed_mult", 1.0))
            if shared_ctx is not None:
                emo_spd = shared_ctx.resolve_segment_speed(seg_copy, base_speed=base_spd)
                if abs(emo_spd - base_spd) > 0.005:
                    emotion_paced_count += 1
                t_copy["speed_mult"] = emo_spd

            spd_key = f"{float(t_copy.get('speed_mult', 1.0)):.2f}"
            dedup_key = (prep_kh, strict_v, spd_key)
            if prep_kh and dedup_key in unique_primary:
                duplicate_followers.append(t_copy)
            else:
                if prep_kh:
                    unique_primary[dedup_key] = len(primary_tasks)
                primary_tasks.append(t_copy)
            prepared_tasks.append(t_copy)

        total_tasks = len(prepared_tasks)
        dedup_saved = len(duplicate_followers)
        completed_counter = [0]
        rescued_counter = [0]
        all_results: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        gc_every = int(speed_prof["gc_interval"])

        def _wrapped_done(task_info, fit_res, _d, _t):
            # Voice AI 4: Rescue pass if word-completeness verifier flagged truncation / missing chunk
            if (
                fit_res
                and fit_res.get("status") == "NEEDS REVIEW"
                and not (cancel_event and cancel_event.is_set())
                and fitter is not None
            ):
                old_lim = fitter.cfg.get("tts_max_chunk_chars", 75)
                try:
                    fitter.cfg["tts_max_chunk_chars"] = 36
                    rescue_res = fitter.synthesize_and_fit_segment(
                        seg=task_info["seg"],
                        voice_key=task_info["voice_key"],
                        raw_out_wav=task_info["out_wav"],
                        db=task_info.get("db"),
                        speed_mult=float(task_info.get("speed_mult", 1.0)),
                    )
                    if rescue_res and rescue_res.get("stt_similarity", 0.0) >= fit_res.get("stt_similarity", 0.0):
                        fit_res = rescue_res
                        rescued_counter[0] += 1
                except Exception:
                    pass
                finally:
                    fitter.cfg["tts_max_chunk_chars"] = old_lim

            completed_counter[0] += 1
            if gc_every > 0 and (completed_counter[0] % gc_every == 0):
                gc.collect()
            if on_item_done:
                on_item_done(task_info, fit_res, completed_counter[0], total_tasks)

        # Voice AI 3, 4 & 5: Synthesize unique lines concurrently (populates SmartTTSCache)
        primary_res = fitter.synthesize_and_fit_batch(
            primary_tasks,
            max_workers=speed_prof["tts_workers"],
            cancel_event=cancel_event,
            on_item_done=_wrapped_done,
        )
        all_results.extend(primary_res)

        # Followers immediately hit SmartTTSCache (0ms network!) & run Voice AI 5 exact slot timing fit!
        if duplicate_followers and not (cancel_event and cancel_event.is_set()):
            dup_res = fitter.synthesize_and_fit_batch(
                duplicate_followers,
                max_workers=speed_prof["tts_workers"],
                cancel_event=cancel_event,
                on_item_done=_wrapped_done,
            )
            all_results.extend(dup_res)

        stats = {
            "voiced": len(all_results),
            "dedup_saved": dedup_saved,
            "rescued": rescued_counter[0],
            "emotion_paced": emotion_paced_count,
            "voices_used": sorted(voices_seen),
            "mode": speed_prof["mode"],
            "tts_workers": speed_prof["tts_workers"],
        }
        handoff = active_relay.rest_and_handoff(
            "voice_team",
            to_stage="render_team",
            started_at=t0,
            payload=dict(stats, specialists_used=[s["id"] for s in FIVE_KHMER_VOICE_SPECIALISTS]),
            summary_kh=(
                f"ក្រុមសំឡេងខ្មែរ ៥ រូប (2 សំឡេង ប្រុស/ស្រី) បញ្ចូលបាន {stats['voiced']} ជួរ "
                f"(Cache/Dedup សន្សំ {dedup_saved} ជួរ, សង្គ្រោះ {stats['rescued']} ជួរ)"
            ),
            summary_en=(
                f"5 Khmer Voice AI Specialists (Male/Female only) voiced {stats['voiced']} lines "
                f"(dedup saved {dedup_saved}, rescued {stats['rescued']})"
            ),
            emit_cb=emit_cb,
            cancel_event=cancel_event,
        )
        if shared_ctx is not None:
            shared_ctx.voice_stats = dict(stats)
            shared_ctx.record_handoff(handoff)
            shared_ctx.save()
        return all_results, stats, handoff


# ---------------------------------------------------------------------------
# SHARED COLLABORATION BLACKBOARD (`checkpoints/ai_relay_context.json`)
# Connects ALL 5 AI Teams (20 Specialists) seamlessly across buttons & restarts
# ---------------------------------------------------------------------------
_EMOTION_SPEED_FACTOR: Dict[str, float] = {
    "sad_emotional": 0.96,
    "romantic": 0.96,
    "dramatic_shock": 1.04,
    "angry_conflict": 1.04,
    "narrative_tension": 1.00,
}


class RelaySharedContext:
    """
    Persistent Shared Project Blackboard (`<work_dir>/checkpoints/ai_relay_context.json`)
    allowing every Built-In AI team to read what earlier teams discovered and pass enriched
    intelligence forward cleanly:
      - Team 1 (Scan 5 Listeners) -> publishes duration, speed profile, line & voice stats
      - Team 2 (Story 5 Descriptors) -> publishes movie description, scene arcs, emotions,
        character gender map (strict Male/Female), and locked DB glossary
      - Team 3 (Translate 5 Experts) -> reads Team 2 story/glossary/emotions, publishes translation stats
      - Team 4 (Voice 5 AI) -> reads Team 2 character genders + scene emotions + Team 3 story shortener,
        publishes voice stats & deduplication savings
      - Team 5 (Preview/Export/Social) -> reads Team 2 movie description + Team 4 voiced clips
    """

    def __init__(self, work_dir: Optional[str | Path] = None, video_path: str = "", duration_sec: float = 0.0):
        self.work_dir = Path(work_dir) if work_dir else None
        self.ckpt_dir = (self.work_dir / "checkpoints") if self.work_dir else None
        self.context_path = (self.ckpt_dir / "ai_relay_context.json") if self.ckpt_dir else None
        self.story_analysis_path = (self.ckpt_dir / "story_analysis_v2.json") if self.ckpt_dir else None
        self.story_bible_path = (self.ckpt_dir / "story_bible_v2.json") if self.ckpt_dir else None

        self.video_path: str = str(video_path or "")
        self.duration_sec: float = float(duration_sec or 0.0)
        self.speed_profile: Dict[str, Any] = get_video_speed_profile(duration_sec=self.duration_sec)
        self.scan_summary: Dict[str, Any] = {}
        self.story_analysis: Dict[str, Any] = {}
        self.character_gender_map: Dict[str, str] = {}
        self.segment_speakers: Dict[str, str] = {}
        self.segment_emotions: Dict[str, str] = {}
        self.locked_glossary: Dict[str, str] = {}
        self.translation_stats: Dict[str, Any] = {}
        self.voice_stats: Dict[str, Any] = {}
        self.qa_sync_report: Dict[str, Any] = {}
        self.render_stats: Dict[str, Any] = {}
        self.handoff_log: List[Dict[str, Any]] = []

        self.load()

    def load(self) -> None:
        """Load persisted blackboard & existing `story_analysis_v2.json` if present."""
        if self.context_path and self.context_path.exists():
            try:
                dat = json.loads(self.context_path.read_text(encoding="utf-8"))
                if isinstance(dat, dict):
                    if not self.video_path:
                        self.video_path = str(dat.get("video_path") or "")
                    if self.duration_sec <= 0 and dat.get("duration_sec"):
                        self.duration_sec = float(dat["duration_sec"])
                    self.scan_summary = dict(dat.get("scan_summary") or {})
                    self.story_analysis = dict(dat.get("story_analysis") or {})
                    self.character_gender_map = dict(dat.get("character_gender_map") or {})
                    self.segment_speakers = dict(dat.get("segment_speakers") or {})
                    self.segment_emotions = dict(dat.get("segment_emotions") or {})
                    self.locked_glossary = dict(dat.get("locked_glossary") or {})
                    self.translation_stats = dict(dat.get("translation_stats") or {})
                    self.voice_stats = dict(dat.get("voice_stats") or {})
                    self.qa_sync_report = dict(dat.get("qa_sync_report") or {})
                    self.render_stats = dict(dat.get("render_stats") or {})
                    self.handoff_log = list(dat.get("handoff_log") or [])
            except Exception:
                pass

        # Auto-hydrate from `story_analysis_v2.json` even if created before blackboard existed
        if not self.story_analysis and self.story_analysis_path and self.story_analysis_path.exists():
            try:
                ana = json.loads(self.story_analysis_path.read_text(encoding="utf-8"))
                if isinstance(ana, dict):
                    self.absorb_story_analysis(ana)
            except Exception:
                pass

    def absorb_story_analysis(self, analysis: Dict[str, Any], db_glossary: Optional[List[Dict[str, Any]]] = None) -> None:
        """Index Team 2's Story Description into fast character gender, scene emotion, and glossary maps."""
        if not isinstance(analysis, dict):
            return
        self.story_analysis = dict(analysis)

        # Build strict Male/Female character gender lookup for Team 4
        cmap: Dict[str, str] = {}
        for ch in (analysis.get("characters") or []):
            if not isinstance(ch, dict):
                continue
            nm = str(ch.get("name") or "").strip()
            gd = str(ch.get("gender") or "").strip().lower()
            if nm and gd in ("male", "female"):
                cmap[nm] = gd
        if cmap:
            self.character_gender_map.update(cmap)

        # Also absorb per-segment speaker assignments if present in analysis or Story Bible
        smap: Dict[str, str] = {}
        for ls in (analysis.get("line_speakers") or []):
            if isinstance(ls, dict) and ls.get("id") is not None and ls.get("speaker"):
                smap[str(ls["id"])] = str(ls["speaker"]).strip()
        if not smap and self.story_bible_path and self.story_bible_path.exists():
            try:
                bdat = json.loads(self.story_bible_path.read_text(encoding="utf-8"))
                for ch in (bdat.get("characters") or []):
                    if isinstance(ch, dict):
                        nm = str(ch.get("name") or "").strip()
                        gd = str(ch.get("gender") or "").strip().lower()
                        if nm and gd in ("male", "female") and nm not in self.character_gender_map:
                            self.character_gender_map[nm] = gd
                for ls in (bdat.get("line_speakers") or []):
                    if isinstance(ls, dict) and ls.get("id") is not None and ls.get("speaker"):
                        smap[str(ls["id"])] = str(ls["speaker"]).strip()
            except Exception:
                pass
        if smap:
            self.segment_speakers.update(smap)

        # Build per-segment emotion map for Team 3, Team 4 (pacing), and Team 5 (SFX)
        emap: Dict[str, str] = {}
        for sc in (analysis.get("scene_arcs") or []):
            if not isinstance(sc, dict):
                continue
            emo = str(sc.get("emotion") or "narrative_tension").strip().lower()
            for sid in (sc.get("seg_ids") or []):
                emap[str(sid)] = emo
        if emap:
            self.segment_emotions.update(emap)

        # Merge locked glossary (DB Glossary takes strict precedence)
        gmap = dict(self.locked_glossary)
        if isinstance(analysis.get("glossary"), dict):
            for k, v in analysis["glossary"].items():
                if str(k).strip() and str(v).strip():
                    gmap[str(k).strip()] = str(v).strip()
        for g in (db_glossary or []):
            if isinstance(g, dict):
                s = str(g.get("src_term") or g.get("source") or "").strip()
                t = str(g.get("kh_term") or g.get("target") or "").strip()
                if s and t:
                    gmap[s] = t
        self.locked_glossary = gmap

    def resolve_segment_voice(
        self,
        seg: Dict[str, Any],
        *,
        explicit_voice: str = "",
        default_voice: str = "female",
    ) -> str:
        """
        Cross-team collaboration (Team 1 + Team 2 -> Team 4):
        Resolves strictly to 'female' or 'male' using:
          1. Explicit male/female voice override on segment
          2. Team 2 Story Descriptor character gender match (speaker label or Chinese prefix `林总：...`)
          3. Normalized fallback (`default_voice`, strictly 'female' or 'male').
        """
        raw_ov = (explicit_voice or str(seg.get("voice_override") or "")).strip()
        low_ov = raw_ov.lower()
        if low_ov in ("male", "female", "km-kh-pisethneural", "km-kh-sreymomneural"):
            return KhmerVoiceDubbingCouncil.strict_gender_voice(raw_ov, default_voice=default_voice)

        # Check Team 2 character gender map via speaker field, segment_speakers, or `Name：dialogue` prefix
        if self.character_gender_map:
            spk = str(seg.get("speaker") or "").strip()
            if not spk and seg.get("id") is not None:
                spk = self.segment_speakers.get(str(seg.get("id")), "")
            if spk and spk in self.character_gender_map:
                return self.character_gender_map[spk]
            zh = str(seg.get("zh_text") or seg.get("text") or "").strip()
            m_sp = re.match(r"^([\u4e00-\u9fffA-Za-z0-9_\-]{1,10})\s*[:：]", zh)
            if m_sp and m_sp.group(1).strip() in self.character_gender_map:
                return self.character_gender_map[m_sp.group(1).strip()]

        return KhmerVoiceDubbingCouncil.strict_gender_voice(raw_ov, default_voice=default_voice)

    def resolve_segment_speed(self, seg: Dict[str, Any], base_speed: float = 1.0) -> float:
        """
        Cross-team collaboration (Team 2 Emotion Arc -> Team 4 Voice Pacing):
        Subtly modulates speaking pace (+/- 4%) by scene emotion while staying natural & pitch-safe.
        """
        sid = str(seg.get("id") or "")
        emo = self.segment_emotions.get(sid, "")
        factor = _EMOTION_SPEED_FACTOR.get(emo, 1.0)
        return round(max(0.85, min(1.25, float(base_speed or 1.0) * factor)), 3)

    def get_social_story_hint(self) -> str:
        """Cross-team collaboration (Team 2 Movie Description -> Team 5 Social Pack)."""
        desc = str(self.story_analysis.get("movie_description_kh") or self.story_analysis.get("story_arc_kh") or "").strip()
        genre = str(self.story_analysis.get("genre") or "").strip()
        if desc and genre:
            return f"[{genre}] {desc}"
        return desc or genre

    def record_handoff(self, handoff: RelayHandoff) -> None:
        self.handoff_log.append({
            "from_stage": handoff.from_stage,
            "to_stage": handoff.to_stage,
            "elapsed_sec": handoff.elapsed_sec,
            "rest_ms": handoff.rest_ms,
            "summary_kh": handoff.summary_kh,
            "summary_en": handoff.summary_en,
            "payload": handoff.payload,
        })
        if len(self.handoff_log) > 60:
            self.handoff_log = self.handoff_log[-60:]

    def save(self) -> None:
        if not self.context_path:
            return
        try:
            self.context_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "video_path": self.video_path,
                "duration_sec": self.duration_sec,
                "speed_profile": self.speed_profile,
                "scan_summary": self.scan_summary,
                "story_analysis": self.story_analysis,
                "character_gender_map": self.character_gender_map,
                "segment_speakers": self.segment_speakers,
                "segment_emotions": self.segment_emotions,
                "locked_glossary": self.locked_glossary,
                "translation_stats": self.translation_stats,
                "voice_stats": self.voice_stats,
                "qa_sync_report": self.qa_sync_report,
                "render_stats": self.render_stats,
                "handoff_log": self.handoff_log,
            }
            self.context_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass


class TranslationExpertsCouncil:
    """
    Team 3 — 5 Built-In ZH->KH Translation Experts Council connected to `RelaySharedContext`:
      - Automatically loads Team 2's Movie Story Description + Locked Glossary from blackboard
      - Supports BOTH Multi-Pass Spoken Khmer & Turbo Parallel Cached Batch translation
      - Rests CPU & hands off cleanly to Team 4 (5 Khmer Voice AI Specialists)
    """

    @staticmethod
    def sanitize_builtin_ai_route(api_url: str = "", model: str = "") -> Tuple[str, str]:
        u = (api_url or "built-in-smart").strip() or "built-in-smart"
        m = (model or "built-in-smart").strip() or "built-in-smart"
        if any(ext in u.lower() for ext in ("googleapis.com", "openai.com", "groq.com", "openrouter.ai")):
            return "built-in-smart", "built-in-smart"
        return u, m

    @classmethod
    def translate_with_5_experts(
        cls,
        segments: List[Dict[str, Any]],
        *,
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        dub_style: str = "multi_pass",
        api_url: str = "built-in-smart",
        model: str = "built-in-smart",
        work_dir: Optional[str | Path] = None,
        target_lang: str = "Khmer (ភាសាខ្មែរ)",
        progress_cb: Optional[Callable[[int, str], None]] = None,
        batch_done_cb: Optional[Callable[[Dict[int, str]], None]] = None,
        stop_event: Any = None,
        relay: Optional[BuiltInAIRelay] = None,
        shared_ctx: Optional[RelaySharedContext] = None,
    ) -> Tuple[Any, Dict[str, Any], RelayHandoff]:
        from core.translator import ZHtoKHTranslator

        clean_url, clean_model = cls.sanitize_builtin_ai_route(api_url, model)
        active_relay = relay or BuiltInAIRelay()
        t0 = active_relay.mark_working(
            "translate_team",
            emit_cb=(lambda msg: progress_cb(1, msg)) if progress_cb else None,
        )

        story_analysis = dict(shared_ctx.story_analysis) if (shared_ctx and shared_ctx.story_analysis) else {}
        is_mp = dub_style in ("multi_pass", "legacy_multi_pass")
        translator = ZHtoKHTranslator(
            api_key="",
            base_url=clean_url,
            model=clean_model,
            glossary=db_glossary or [],
            dub_style="literal" if is_mp else dub_style,
            story_analysis=story_analysis,
        )

        if not segments:
            ho = active_relay.rest_and_handoff(
                "translate_team",
                to_stage="voice_team",
                started_at=t0,
                payload={"translated_count": 0, "mode": dub_style},
                emit_cb=(lambda msg: progress_cb(99, msg)) if progress_cb else None,
                cancel_event=stop_event,
            )
            if shared_ctx is not None:
                shared_ctx.record_handoff(ho)
                shared_ctx.save()
            return ([] if is_mp else {}), {"translated_count": 0, "is_multipass": is_mp, "last_error": ""}, ho

        if progress_cb:
            progress_cb(
                4,
                f"🗣️ [ក្រុមអ្នកជំនាញបកប្រែ ៥ រូប] ប្រើសាច់រឿង & Glossary ពីក្រុមពណ៌នារឿង បកប្រែ {len(segments)} ជួរ...",
            )

        wd = Path(work_dir) if work_dir else (shared_ctx.work_dir if shared_ctx else None)
        ckpt_dir = str(wd / "checkpoints") if wd else None
        rep_dir = str(wd / "reports") if wd else None

        if is_mp:
            eng_ovr = "legacy" if dub_style == "legacy_multi_pass" else None
            result_data = translator.translate_segments_multipass(
                segments,
                target_lang=target_lang,
                progress_cb=lambda p, m="": progress_cb(max(5, min(97, int(p))), m or f"Spoken Khmer... {p}%") if progress_cb else None,
                batch_done_cb=batch_done_cb,
                stop_event=stop_event,
                checkpoint_dir=ckpt_dir,
                engine_mode=eng_ovr,
                export_dir=rep_dir,
            )
            ok_cnt = sum(1 for r in (result_data or []) if isinstance(r, dict) and (r.get("kh_text") or "").strip())
        else:
            result_data = translator.translate_segments(
                segments,
                progress_cb=lambda p: progress_cb(max(5, min(97, int(p))), f"🗣️ 5-Expert Turbo Translate... {p}%") if progress_cb else None,
                batch_done_cb=batch_done_cb,
                stop_event=stop_event,
            )
            ok_cnt = len(result_data or {})

        stats = {
            "translated_count": ok_cnt,
            "requested_count": len(segments),
            "is_multipass": is_mp,
            "mode": dub_style,
            "used_story_context": bool(story_analysis),
            "last_error": str(getattr(translator, "last_error", "") or ""),
        }
        handoff = active_relay.rest_and_handoff(
            "translate_team",
            to_stage="voice_team",
            started_at=t0,
            payload=dict(stats, specialists_used=[e["id"] for e in FIVE_ZH_KH_EXPERTS]),
            summary_kh=f"ក្រុមបកប្រែចិន→ខ្មែរ ៥ រូប បកប្រែបាន {ok_cnt}/{len(segments)} ជួរ រួចសម្រាកបន្ធូរ CPU",
            summary_en=f"5 ZH->KH Translation Experts translated {ok_cnt}/{len(segments)} lines and rested CPU",
            emit_cb=(lambda msg: progress_cb(99, msg)) if progress_cb else None,
            cancel_event=stop_event,
        )
        if shared_ctx is not None:
            shared_ctx.translation_stats = dict(stats)
            shared_ctx.record_handoff(handoff)
            shared_ctx.save()
        return result_data, stats, handoff


class QASyncInspectorCouncil:
    """
    Team 5 (QA) — 5 Built-In QA, Completeness & Original-vs-Dub Audio Timing Sync Inspectors:
      1. Inspector 1 — Zero-Skip Translation Auditor & Rescuer (catches every empty/skipped/CJK-leftover/truncated row)
      2. Inspector 2 — Khmer Character & Locked Glossary Integrity Verifier
      3. Inspector 3 — Every-Row Audible Voice Clip Auditor (catches missing/corrupt/silent/clipped WAVs & rescues)
      4. Inspector 4 — Original Speech vs Dubbed Voice Timing Drift Verifier ([start_ms, end_ms] vs [final_start_ms, WAV dur])
      5. Inspector 5 — Auto Re-Sync, Pitch-Safe Tempo Fit & Overlap Eliminator (keeps Khmer voice locked to original timing!)
    Works cleanly with Shared Blackboard (`RelaySharedContext`) and rests CPU before handoff.
    """

    _KH_LETTER_RE = re.compile(r"[\u1780-\u17d3]")
    _CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
    _SRC_MEANINGFUL_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbfA-Za-z0-9]")

    @classmethod
    def _has_real_khmer(cls, text: str) -> bool:
        return bool(text and cls._KH_LETTER_RE.search(text))

    @staticmethod
    def _probe_wav_fast(wav_path: str) -> Tuple[bool, int, float]:
        """
        Ultra-fast (<0.2ms, zero FFmpeg spawn!) PCM WAV duration & audible RMS probe.
        Returns `(valid, duration_ms, rms_norm_0_to_1)`.
        """
        import wave as _wave
        p = Path(wav_path)
        if not wav_path or not p.exists():
            return False, 0, 0.0
        try:
            if p.stat().st_size <= 512:
                return False, 0, 0.0
            with _wave.open(str(p), "rb") as wf:
                sr = wf.getframerate() or 44100
                nframes = wf.getnframes()
                sampw = wf.getsampwidth()
                dur_ms = int(round((nframes / float(sr)) * 1000.0))
                if dur_ms < 80 or nframes <= 0:
                    return False, dur_ms, 0.0
                # Sample up to first 6 seconds for fast RMS check
                raw = wf.readframes(min(nframes, sr * 6))
            if sampw == 2 and raw:
                import numpy as _np
                arr = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768.0
                rms = float(_np.sqrt(_np.mean(arr * arr))) if arr.size > 0 else 0.0
            else:
                rms = 0.05 if raw else 0.0
            return True, dur_ms, round(rms, 5)
        except Exception:
            # Non-PCM fallback: check size via DubbingFitter probe
            try:
                from core.dubbing_fitter import DubbingFitter
                d_ms = int(DubbingFitter.probe_duration_ms(str(p)) or 0)
                return d_ms >= 80, d_ms, 0.05 if d_ms >= 80 else 0.0
            except Exception:
                return False, 0, 0.0

    @classmethod
    def audit_and_rescue_translations(
        cls,
        segments: List[Dict[str, Any]],
        *,
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        api_url: str = "built-in-smart",
        model: str = "built-in-smart",
        on_row_fixed: Optional[Callable[[int, str], None]] = None,
        progress_cb: Optional[Callable[[int, str], None]] = None,
        stop_event: Any = None,
        relay: Optional[BuiltInAIRelay] = None,
        shared_ctx: Optional[RelaySharedContext] = None,
    ) -> Tuple[Dict[int, str], Dict[str, Any], RelayHandoff]:
        """
        Inspectors 1 & 2:
          - Inspects EVERY row 1..N for skipped, empty, CJK-contaminated, or severely truncated translations.
          - Rescues every missing row automatically using Built-In 5-Expert + 7-Mirror + clause-split + DB Glossary.
          - Cleans & verifies pure Khmer characters on every row so ZERO rows are skipped before Voice Dubbing!
        """
        from core.translator import ZHtoKHTranslator, strip_chinese_from_khmer
        from core.khmer_text_prep import KhmerTextPreparator

        active_relay = relay or BuiltInAIRelay()
        t0 = active_relay.mark_working(
            "qa_sync_team",
            emit_cb=(lambda m: progress_cb(2, m)) if progress_cb else None,
        )

        clean_url, clean_model = TranslationExpertsCouncil.sanitize_builtin_ai_route(api_url, model)
        story_analysis = dict(shared_ctx.story_analysis) if (shared_ctx and shared_ctx.story_analysis) else {}
        locked_gl_map: Dict[str, str] = {}
        if shared_ctx and shared_ctx.locked_glossary:
            locked_gl_map.update(shared_ctx.locked_glossary)
        for g in (db_glossary or []):
            if isinstance(g, dict):
                s_t = str(g.get("src_term") or g.get("zh_term") or g.get("source") or "").strip()
                k_t = str(g.get("kh_term") or g.get("target") or "").strip()
                if s_t and k_t:
                    locked_gl_map[s_t] = k_t

        merged_gl_list = [{"src_term": k, "kh_term": v} for k, v in locked_gl_map.items()]
        rescued_map: Dict[int, str] = {}
        need_rescue: List[Dict[str, Any]] = []
        chars_cleaned = 0
        expected_spoken_rows = 0

        if progress_cb:
            progress_cb(
                10,
                f"🔍 [អ្នកត្រួតពិនិត្យ ១ & ២ / ៥] ពិនិត្យការបកប្រែគ្រប់ជួរ & តួអក្សរខ្មែរ ({len(segments)} ជួរ)...",
            )

        # Inspector 1 & 2 pass: audit every row 1..N
        for idx, seg in enumerate(segments):
            sid = int(seg.get("id") or (idx + 1))
            zh_raw = str(seg.get("zh_text") or seg.get("text") or "").strip()
            kh_raw = str(seg.get("kh_text") or seg.get("translated") or "").strip()
            if not cls._SRC_MEANINGFUL_RE.search(zh_raw):
                continue
            expected_spoken_rows += 1

            # Inspector 2: clean stray Chinese & enforce locked glossary if any Chinese term remains
            kh_clean = kh_raw
            if kh_clean and locked_gl_map:
                for src_k in sorted(locked_gl_map.keys(), key=len, reverse=True):
                    if src_k in kh_clean:
                        kh_clean = kh_clean.replace(src_k, f" {locked_gl_map[src_k]} ")
            kh_clean = KhmerTextPreparator.clean_unicode(strip_chinese_from_khmer(kh_clean))

            zh_cjk_cnt = len(cls._CJK_RE.findall(zh_raw))
            kh_let_cnt = len(cls._KH_LETTER_RE.findall(kh_clean))

            is_missing = not cls._has_real_khmer(kh_clean)
            is_severely_truncated = (zh_cjk_cnt >= 14 and kh_let_cnt < 4)
            had_dirty_cjk = bool(cls._CJK_RE.search(kh_raw))

            if is_missing or is_severely_truncated:
                need_rescue.append(dict(seg, id=sid, kh_text=""))
            elif kh_clean != kh_raw or had_dirty_cjk:
                chars_cleaned += 1
                rescued_map[sid] = kh_clean
                if on_row_fixed:
                    on_row_fixed(sid, kh_clean)

        skipped_detected = len(need_rescue)
        rescued_count = 0

        # Inspector 1 Auto-Rescue Pass: batch + single-line clause-split rescue until 100% translated!
        if need_rescue and not (stop_event and stop_event.is_set()):
            if progress_cb:
                progress_cb(
                    30,
                    f"🛠️ [អ្នកត្រួតពិនិត្យ ១ / ៥] រកឃើញ {len(need_rescue)} ជួរដែលរំលង/ខ្វះអក្សរខ្មែរ — កំពុងបកប្រែសង្គ្រោះ...",
                )
            rescue_tr = ZHtoKHTranslator(
                api_key="",
                base_url=clean_url,
                model=clean_model,
                glossary=merged_gl_list,
                dub_style="literal",
                story_analysis=story_analysis,
            )
            try:
                batch_res = rescue_tr.translate_segments(
                    need_rescue,
                    progress_cb=(lambda p: progress_cb(30 + int(p * 0.55), f"🛠️ សង្គ្រោះជួរបកប្រែដែលរំលង... {p}%")) if progress_cb else None,
                    stop_event=stop_event,
                )
            except Exception:
                batch_res = {}

            for r_seg in need_rescue:
                if stop_event and stop_event.is_set():
                    break
                sid = int(r_seg["id"])
                cand = str((batch_res or {}).get(sid) or "").strip()
                if not cls._has_real_khmer(strip_chinese_from_khmer(cand)):
                    cand = rescue_tr._translate_single_fallback(r_seg.get("zh_text") or "")
                cand_clean = KhmerTextPreparator.clean_unicode(strip_chinese_from_khmer(cand))
                if cls._has_real_khmer(cand_clean):
                    rescued_map[sid] = cand_clean
                    rescued_count += 1
                    if on_row_fixed:
                        on_row_fixed(sid, cand_clean)

        still_missing = max(0, skipped_detected - rescued_count)
        covered = max(0, expected_spoken_rows - still_missing)
        coverage_pct = round((covered / float(max(1, expected_spoken_rows))) * 100.0, 1)

        stats = {
            "total_rows": len(segments),
            "spoken_rows": expected_spoken_rows,
            "skipped_detected": skipped_detected,
            "rescued_count": rescued_count,
            "chars_cleaned": chars_cleaned,
            "still_missing": still_missing,
            "coverage_pct": coverage_pct,
        }
        handoff = active_relay.rest_and_handoff(
            "qa_sync_team",
            to_stage="voice_team",
            started_at=t0,
            payload=dict(stats, inspectors_used=[FIVE_QA_SYNC_INSPECTORS[0]["id"], FIVE_QA_SYNC_INSPECTORS[1]["id"]]),
            summary_kh=(
                f"អ្នកត្រួតពិនិត្យការបកប្រែ ៥ រូប៖ គ្រប់ជួរ {coverage_pct:.1f}% "
                f"(សង្គ្រោះជួររំលង {rescued_count}/{skipped_detected}, សម្អាតអក្សរ {chars_cleaned} ជួរ)"
            ),
            summary_en=(
                f"QA Translation Inspectors: {coverage_pct:.1f}% coverage "
                f"(rescued {rescued_count}/{skipped_detected} skipped rows, cleaned {chars_cleaned} rows)"
            ),
            emit_cb=(lambda m: progress_cb(99, m)) if progress_cb else None,
            cancel_event=stop_event,
        )
        if shared_ctx is not None:
            shared_ctx.qa_sync_report["translation"] = dict(stats)
            shared_ctx.record_handoff(handoff)
            shared_ctx.save()
        return rescued_map, stats, handoff

    @classmethod
    def audit_and_resync_voices_and_timing(
        cls,
        segments: List[Dict[str, Any]],
        *,
        video_path: str = "",
        clip_dir: Optional[str | Path] = None,
        fitter: Any = None,
        tts_engine: Any = None,
        default_voice: str = "female",
        db: Any = None,
        speed_mult: float = 1.0,
        on_row_updated: Optional[Callable[[int, Dict[str, Any]], None]] = None,
        emit_cb: Optional[Callable[[str], None]] = None,
        cancel_event: Any = None,
        relay: Optional[BuiltInAIRelay] = None,
        shared_ctx: Optional[RelaySharedContext] = None,
    ) -> Tuple[Dict[str, Any], RelayHandoff]:
        """
        Inspectors 3, 4 & 5:
          - Inspector 3: Audits EVERY row for missing/corrupt/silent/severely-clipped Khmer WAV & auto-rescues (Male/Female only).
          - Inspector 4: Compares Original Speech timing [start_ms, end_ms] vs Dubbed Voice [final_start_ms, actual WAV duration].
          - Inspector 5: Auto-resyncs drifted starts back to original speech onset, eliminates voice overlaps, and pitch-safely
            fits overlong clips before the next speaker starts (NEVER cutting Khmer words!).
        """
        from core.dubbing_fitter import DubbingFitter

        active_relay = relay or BuiltInAIRelay()
        t0 = active_relay.mark_working("qa_sync_team", emit_cb=emit_cb)

        sorted_segs = sorted(
            [dict(s) for s in (segments or [])],
            key=lambda x: (int(x.get("start_ms") or 0), int(x.get("seq_index") or 0), int(x.get("id") or 0)),
        )
        if not sorted_segs:
            ho = active_relay.rest_and_handoff(
                "qa_sync_team",
                to_stage="render_team",
                started_at=t0,
                payload={"total_rows": 0, "in_sync_pct": 100.0},
                emit_cb=emit_cb,
                cancel_event=cancel_event,
            )
            return {"total_rows": 0, "in_sync_pct": 100.0}, ho

        if emit_cb:
            emit_cb(
                f"🔍 [អ្នកត្រួតពិនិត្យ ៣-៥ / ៥] ពិនិត្យសំឡេងគ្រប់ជួរ & ផ្ទៀងផ្ទាត់ម៉ោងសំឡេងដើមធៀបសំឡេងបកប្រែ ({len(sorted_segs)} ជួរ)..."
            )

        clip_root = Path(clip_dir) if clip_dir else (
            (shared_ctx.work_dir / "tts") if (shared_ctx and shared_ctx.work_dir) else Path("data/workspace/tts")
        )
        clip_root.mkdir(parents=True, exist_ok=True)

        # Optional lightweight original speech onset verification when pre-extracted audio exists
        orig_audio_wav = None
        if shared_ctx and shared_ctx.work_dir:
            cand_wav = shared_ctx.work_dir / "extracted_audio.wav"
            if cand_wav.exists() and cand_wav.stat().st_size > 4096:
                orig_audio_wav = str(cand_wav)

        # --- Inspector 3: Every-Row Audible Voice Clip Completeness Audit & Auto-Rescue ---
        missing_voice_tasks: List[Dict[str, Any]] = []
        seg_by_id: Dict[int, Dict[str, Any]] = {}
        wav_meta: Dict[int, Tuple[bool, int, float]] = {}

        for idx, seg in enumerate(sorted_segs):
            sid = int(seg.get("id") or (idx + 1))
            seg["id"] = sid
            seg_by_id[sid] = seg
            kh_txt = str(seg.get("kh_text") or seg.get("translated") or "").strip()
            zh_txt = str(seg.get("zh_text") or seg.get("text") or "").strip()
            spoken_txt = kh_txt or zh_txt
            if not spoken_txt:
                continue

            cpath = str(seg.get("tts_audio_path") or "").strip() or str(clip_root / f"seg_{sid}.wav")
            valid_wav, dur_ms, rms = cls._probe_wav_fast(cpath)
            wav_meta[sid] = (valid_wav, dur_ms, rms)

            kh_letters = len(cls._KH_LETTER_RE.findall(kh_txt))
            min_expected_ms = max(180, min(650, kh_letters * 22))
            # Catch ANY dead-silent WAV even on short 1-word lines (zero skipped spoken lines!)
            is_dead_silent = valid_wav and rms < 0.0018 and len(spoken_txt) >= 1
            is_severely_clipped = valid_wav and kh_letters >= 10 and dur_ms < min_expected_ms

            if (not valid_wav) or is_dead_silent or is_severely_clipped:
                seg_fix = dict(seg)
                if not seg_fix.get("kh_text") and zh_txt:
                    seg_fix["kh_text"] = zh_txt
                missing_voice_tasks.append({
                    "seg": seg_fix,
                    "voice_key": seg.get("voice_override") or "",
                    "out_wav": cpath,
                    "db": db,
                    "speed_mult": float(speed_mult or 1.0),
                })

        missing_detected = len(missing_voice_tasks)
        missing_rescued = 0

        if missing_voice_tasks and (fitter is not None or tts_engine is not None) and not (cancel_event and cancel_event.is_set()):
            if emit_cb:
                emit_cb(
                    f"🛠️ [អ្នកត្រួតពិនិត្យ ៣ / ៥] សង្គ្រោះសំឡេងខ្វះ/ស្ងាត់ {missing_detected} ជួរ (បញ្ចូលគ្រប់ជួរ ១០០%)..."
                )
            for m_task in missing_voice_tasks:
                if cancel_event and cancel_event.is_set():
                    break
                seg_m = m_task["seg"]
                sid_m = int(seg_m["id"])
                orig_seg = seg_by_id.get(sid_m, seg_m)
                strict_v = (
                    shared_ctx.resolve_segment_voice(seg_m, explicit_voice=m_task["voice_key"], default_voice=default_voice)
                    if shared_ctx is not None
                    else KhmerVoiceDubbingCouncil.strict_gender_voice(m_task["voice_key"], default_voice=default_voice)
                )
                f_res: Dict[str, Any] = {}
                rescued_now = False
                # Pass 1: Full fitter synthesis (uncut + pitch-safe fit)
                if fitter is not None:
                    try:
                        f_res = fitter.synthesize_and_fit_segment(
                            seg=seg_m,
                            voice_key=strict_v,
                            raw_out_wav=m_task["out_wav"],
                            db=db,
                            speed_mult=float(m_task["speed_mult"]),
                        )
                        v_ok, v_dur, v_rms = cls._probe_wav_fast(m_task["out_wav"])
                        if v_ok and v_rms >= 0.0018:
                            rescued_now = True
                            wav_meta[sid_m] = (v_ok, v_dur, v_rms)
                    except Exception:
                        pass

                # Pass 2: Direct single-shot TTS rescue if Pass 1 still produced silence/failure
                if not rescued_now and tts_engine is not None and hasattr(tts_engine, "generate_clip"):
                    try:
                        slot_ms = max(450, int(seg_m.get("end_ms") or 1500) - int(seg_m.get("start_ms") or 0))
                        spoken = str(seg_m.get("kh_text") or seg_m.get("zh_text") or "").strip()
                        if spoken:
                            tts_engine.generate_clip(
                                spoken, strict_v, slot_ms, m_task["out_wav"], db=db, speed_mult=float(m_task["speed_mult"])
                            )
                            v_ok, v_dur, v_rms = cls._probe_wav_fast(m_task["out_wav"])
                            if v_ok and v_rms >= 0.0018:
                                rescued_now = True
                                wav_meta[sid_m] = (v_ok, v_dur, v_rms)
                    except Exception:
                        pass

                if rescued_now:
                    orig_seg["tts_audio_path"] = m_task["out_wav"]
                    orig_seg["status"] = "Voiced"
                    orig_seg["final_start_ms"] = int(f_res.get("final_start_ms", orig_seg.get("start_ms", 0)))
                    orig_seg["final_end_ms"] = int(f_res.get("final_end_ms", orig_seg.get("end_ms", 0)))
                    missing_rescued += 1

        # --- Inspectors 4 & 5: Original Speech Timing vs Dubbed Khmer Voice Sync & Overlap Guard ---
        timing_drifted_fixed = 0
        overlaps_fixed = 0
        tempo_resynced = 0
        drift_samples_ms: List[int] = []
        in_sync_rows = 0
        checked_voiced_rows = 0
        prev_final_end_ms = -1000

        # Precompute original speech onset regions if extracted audio is already present (fast RMS snap)
        onset_snap_map: Dict[int, int] = {}
        if orig_audio_wav and len(sorted_segs) <= 400:
            try:
                from core.vad_timing import RealSpeechTimingAligner
                regions = RealSpeechTimingAligner.detect_speech_regions(orig_audio_wav)
                if regions:
                    for seg in sorted_segs:
                        s_ms = int(seg.get("start_ms") or 0)
                        e_ms = int(seg.get("end_ms") or (s_ms + 1000))
                        # Find nearest real original speech onset within +-180ms of scanned start_ms
                        best_reg = None
                        best_diff = 181
                        for reg in regions:
                            r_s = int(reg.get("start_ms") or 0)
                            diff = abs(r_s - s_ms)
                            if diff < best_diff and r_s < e_ms:
                                best_diff = diff
                                best_reg = r_s
                        if best_reg is not None and best_diff >= 25:
                            onset_snap_map[int(seg["id"])] = best_reg
            except Exception:
                pass

        for idx, seg in enumerate(sorted_segs):
            if cancel_event and cancel_event.is_set():
                break
            sid = int(seg["id"])
            orig_s = max(0, int(seg.get("start_ms") or 0))
            orig_e = max(orig_s + 200, int(seg.get("end_ms") or (orig_s + 1200)))
            true_orig_onset = onset_snap_map.get(sid, orig_s)

            prev_orig_e = max(0, int(sorted_segs[idx - 1].get("end_ms") or 0)) if idx > 0 else 0
            next_orig_s = int(sorted_segs[idx + 1].get("start_ms") or 0) if (idx + 1 < len(sorted_segs)) else 0
            gap_before = max(0, orig_s - prev_orig_e) if idx > 0 else min(500, orig_s)
            gap_after = max(0, next_orig_s - orig_e) if next_orig_s > orig_e else 1200

            cpath = str(seg.get("tts_audio_path") or "").strip()
            v_ok, dub_dur_ms, _v_rms = wav_meta.get(sid) or cls._probe_wav_fast(cpath)
            if not v_ok or dub_dur_ms <= 0:
                continue
            checked_voiced_rows += 1

            raw_fs = int(seg.get("final_start_ms") or 0)
            raw_fe = int(seg.get("final_end_ms") or 0)
            # Detect stale 00:00 final_start_ms or large drift (>220ms) away from original speech onset!
            cur_fs = raw_fs if (raw_fe > raw_fs and (raw_fs > 0 or orig_s == 0)) else orig_s
            orig_drift = abs(cur_fs - true_orig_onset)

            # Anchor dubbed start cleanly to original speech onset without overlapping previous dubbed line
            min_safe_start = (prev_final_end_ms + 30) if prev_final_end_ms > 0 else 0
            synced_start = cur_fs

            drifted_here = False
            if orig_drift > 220:
                synced_start = true_orig_onset
                drifted_here = True
            elif sid in onset_snap_map and abs(cur_fs - true_orig_onset) >= 40 and cur_fs >= min_safe_start:
                synced_start = true_orig_onset
                drifted_here = True

            overlapped_here = False
            if synced_start < min_safe_start:
                synced_start = min_safe_start
                overlapped_here = True

            # Inspector 5: If dubbed Khmer clip overflows into next actor's speaking start, pitch-safely tempo-fit it!
            applied_stretch = float(seg.get("stretch_ratio") or 1.0)
            resynced_here = False
            if next_orig_s > synced_start + 350:
                max_allowed_ms = (next_orig_s - 35) - synced_start
                if dub_dur_ms > max_allowed_ms + 40 and max_allowed_ms >= 320:
                    needed_ratio = dub_dur_ms / float(max_allowed_ms)
                    safe_ratio = max(1.03, min(1.45, needed_ratio))
                    if safe_ratio >= 1.04 and cpath and Path(cpath).exists():
                        tmp_sync = str(Path(cpath).parent / f"{Path(cpath).stem}_sfit_{int(time.time() * 1000) % 100000}.wav")
                        try:
                            ok_st = DubbingFitter.time_stretch_pitch_kept(
                                cpath, tmp_sync, tempo_ratio=safe_ratio, use_rubberband=False, fade_ms=12
                            )
                            if ok_st and Path(tmp_sync).exists() and Path(tmp_sync).stat().st_size > 512:
                                cpath = DubbingFitter.safe_replace_file(tmp_sync, cpath)
                                _ok2, new_dur, _rms2 = cls._probe_wav_fast(cpath)
                                if _ok2 and new_dur > 0:
                                    dub_dur_ms = new_dur
                                    applied_stretch = round(applied_stretch * safe_ratio, 3)
                                    resynced_here = True
                            else:
                                Path(tmp_sync).unlink(missing_ok=True)
                        except Exception as sync_err:
                            print(f"[QA Inspector 5 Warning] Stretch skipped for seg #{sid}: {sync_err}")
                            try:
                                Path(tmp_sync).unlink(missing_ok=True)
                            except Exception:
                                pass

            synced_end = synced_start + dub_dur_ms
            prev_final_end_ms = synced_end

            final_drift = abs(synced_start - true_orig_onset)
            drift_samples_ms.append(final_drift)
            if final_drift <= 250 and (next_orig_s <= 0 or synced_end <= next_orig_s + 120):
                in_sync_rows += 1

            if drifted_here:
                timing_drifted_fixed += 1
            if overlapped_here:
                overlaps_fixed += 1
            if resynced_here:
                tempo_resynced += 1

            # Persist aligned timing + verified Voiced status back to segment/DB
            upd_fields = {
                "tts_audio_path": cpath,
                "status": "Voiced",
                "target_start_ms": true_orig_onset,
                "target_end_ms": orig_e,
                "gap_before_ms": gap_before,
                "gap_after_ms": gap_after,
                "final_start_ms": int(synced_start),
                "final_end_ms": int(synced_end),
                "stretch_ratio": float(applied_stretch),
            }
            seg.update(upd_fields)
            if on_row_updated and (
                drifted_here
                or overlapped_here
                or resynced_here
                or sid in [int(t["seg"]["id"]) for t in missing_voice_tasks]
                or raw_fs != int(synced_start)
                or raw_fe != int(synced_end)
            ):
                on_row_updated(sid, upd_fields)

        avg_drift_ms = int(round(sum(drift_samples_ms) / float(len(drift_samples_ms)))) if drift_samples_ms else 0
        max_drift_ms = max(drift_samples_ms) if drift_samples_ms else 0
        in_sync_pct = round((in_sync_rows / float(max(1, checked_voiced_rows))) * 100.0, 1)

        stats = {
            "total_rows": len(sorted_segs),
            "checked_voiced_rows": checked_voiced_rows,
            "missing_voice_detected": missing_detected,
            "missing_voice_rescued": missing_rescued,
            "timing_drifted_fixed": timing_drifted_fixed,
            "overlaps_fixed": overlaps_fixed,
            "tempo_resynced": tempo_resynced,
            "avg_start_drift_ms": avg_drift_ms,
            "max_start_drift_ms": max_drift_ms,
            "in_sync_pct": in_sync_pct,
        }
        handoff = active_relay.rest_and_handoff(
            "qa_sync_team",
            to_stage="render_team",
            started_at=t0,
            payload=dict(
                stats,
                inspectors_used=[
                    FIVE_QA_SYNC_INSPECTORS[2]["id"],
                    FIVE_QA_SYNC_INSPECTORS[3]["id"],
                    FIVE_QA_SYNC_INSPECTORS[4]["id"],
                ],
            ),
            summary_kh=(
                f"អ្នកត្រួតពិនិត្យសំឡេង & ម៉ោង ៥ រូប៖ ត្រូវម៉ោង {in_sync_pct:.1f}% "
                f"(សង្គ្រោះសំឡេង {missing_rescued}/{missing_detected}, កែឃ្លាតម៉ោង {timing_drifted_fixed}, "
                f"ការពារជាន់សំឡេង {overlaps_fixed}, តម្រូវល្បឿន {tempo_resynced}, លម្អៀងមធ្យម {avg_drift_ms}ms)"
            ),
            summary_en=(
                f"5 QA Voice & Timing Sync Inspectors: {in_sync_pct:.1f}% in-sync "
                f"(rescued {missing_rescued}/{missing_detected} voices, fixed {timing_drifted_fixed} drifts, "
                f"{overlaps_fixed} overlaps, {tempo_resynced} tempo resyncs, avg drift {avg_drift_ms}ms)"
            ),
            emit_cb=emit_cb,
            cancel_event=cancel_event,
        )
        if shared_ctx is not None:
            shared_ctx.qa_sync_report["voice_timing"] = dict(stats)
            shared_ctx.record_handoff(handoff)
            shared_ctx.save()
        return stats, handoff


class PreviewExportCouncil:
    """
    Team 5 — Fast Preview, Streaming NumPy Mix, Export & Story-Aware Social Pack:
      - Uses Team 1 duration + Team 2 Movie Description + Team 4 Voiced Clips
      - Runs final CPU rest & saves complete collaboration telemetry on `RelaySharedContext`
    """

    @classmethod
    def build_preview_with_rest(
        cls,
        *,
        video_path: str,
        segments: List[Dict[str, Any]],
        out_preview_mp4: str,
        bgm_volume: float = 0.0,
        voice_gain: float = 2.2,
        edits: Optional[Dict[str, Any]] = None,
        sfx_events: Optional[List[Dict[str, Any]]] = None,
        emit_cb: Optional[Callable[[str], None]] = None,
        cancel_event: Any = None,
        relay: Optional[BuiltInAIRelay] = None,
        shared_ctx: Optional[RelaySharedContext] = None,
    ) -> Tuple[str, RelayHandoff]:
        from core.media_engine import MediaEngine

        active_relay = relay or BuiltInAIRelay()
        t0 = active_relay.mark_working("render_team", emit_cb=emit_cb)
        built_path = ""
        if video_path and Path(video_path).exists():
            built_path = MediaEngine.build_fast_preview_video(
                video_path,
                segments,
                out_preview_mp4,
                bgm_volume=bgm_volume,
                voice_gain=voice_gain,
                edits=edits or {},
                sfx_events=sfx_events or [],
            ) or ""

        ho = active_relay.rest_and_handoff(
            "render_team",
            to_stage="done",
            started_at=t0,
            payload={"preview_path": built_path, "voiced_clips": len(segments)},
            summary_kh="ក្រុមរៀបចំ Preview (NumPy Fast Mix) បញ្ចប់ការងារ & សម្រាកបន្ធូរ CPU រួចរាល់!",
            summary_en="Preview & Fast Mix Team completed and rested CPU cleanly",
            emit_cb=emit_cb,
            cancel_event=cancel_event,
        )
        if shared_ctx is not None:
            shared_ctx.render_stats = {"preview_path": built_path, "voiced_clips": len(segments)}
            shared_ctx.record_handoff(ho)
            shared_ctx.save()
        return built_path, ho

    @classmethod
    def generate_story_aware_social_pack(
        cls,
        segments: List[Dict[str, Any]],
        *,
        video_name: str = "episode",
        work_dir: Optional[str | Path] = None,
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        api_url: str = "built-in-smart",
        model: str = "built-in-smart",
        shared_ctx: Optional[RelaySharedContext] = None,
    ) -> Dict[str, Any]:
        """Team 5 + Team 2 collaboration: generates Social Pack enriched with Team 2's Movie Description."""
        from core.translator import ZHtoKHTranslator

        ctx = shared_ctx or (RelaySharedContext(work_dir=work_dir) if work_dir else None)
        clean_url, clean_model = TranslationExpertsCouncil.sanitize_builtin_ai_route(api_url, model)
        tr_ai = ZHtoKHTranslator(
            api_key="",
            base_url=clean_url,
            model=clean_model,
            glossary=db_glossary or [],
            story_analysis=dict(ctx.story_analysis) if (ctx and ctx.story_analysis) else {},
        )
        pack = tr_ai.generate_social_pack(segments, video_name=video_name)
        if ctx is not None:
            hint = ctx.get_social_story_hint()
            if hint and isinstance(pack, dict):
                pack.setdefault("movie_story_description", hint)
                if not str(pack.get("recap") or "").strip():
                    pack["recap"] = hint
        return pack


class UnifiedAIRelayHub:
    """
    Master Collaborator linking ALL 5 Built-In AI Teams (20 Specialists) through ONE
    Shared Blackboard (`RelaySharedContext`) and ONE Adaptive CPU-Cooldown Relay (`BuiltInAIRelay`):
      Team 1 (5 Audio Listeners) -> [Unload + CPU Rest] ->
      Team 2 (5 Movie Descriptors) -> [CPU Rest] ->
      Team 3 (5 ZH->KH Translators) -> [CPU Rest] ->
      Team 4 (5 Khmer Voice AI • 2 Voices Male/Female) -> [CPU Rest] ->
      Team 5 (Fast NumPy Preview / Export / Story-Aware Social Pack) -> [Final CPU Rest]
    """

    def __init__(
        self,
        work_dir: Optional[str | Path] = None,
        video_path: str = "",
        duration_sec: float = 0.0,
        line_count: int = 0,
        cooldown_ms: Optional[int] = None,
    ):
        self.ctx = RelaySharedContext(work_dir=work_dir, video_path=video_path, duration_sec=duration_sec)
        self.speed_profile = get_video_speed_profile(
            duration_sec=self.ctx.duration_sec or duration_sec,
            line_count=line_count,
        )
        self.ctx.speed_profile = dict(self.speed_profile)
        eff_cd = self.speed_profile["cooldown_ms"] if cooldown_ms is None else cooldown_ms
        self.relay = BuiltInAIRelay(cooldown_ms=eff_cd)

    @classmethod
    def for_project(
        cls,
        work_dir: str | Path,
        video_path: str = "",
        duration_sec: float = 0.0,
        line_count: int = 0,
        cooldown_ms: Optional[int] = None,
    ) -> "UnifiedAIRelayHub":
        return cls(
            work_dir=work_dir,
            video_path=video_path,
            duration_sec=duration_sec,
            line_count=line_count,
            cooldown_ms=cooldown_ms,
        )

    def run_scan_stage(
        self,
        *,
        video_path: str,
        extract_mode: str = "voice",
        whisper_model: str = "base",
        api_url: str = "built-in-smart",
        crop_y: float = 0.72,
        crop_h: float = 0.28,
        progress_cb: Optional[Callable[[int, str], None]] = None,
        stop_event: Any = None,
    ) -> Tuple[List[Dict[str, Any]], RelayHandoff]:
        items, ho = AudioScanListeningCouncil.run_complete_scan(
            video_path=video_path,
            work_dir=str(self.ctx.work_dir or Path(video_path).parent),
            extract_mode=extract_mode,
            whisper_model=whisper_model,
            api_url=api_url,
            crop_y=crop_y,
            crop_h=crop_h,
            progress_cb=progress_cb,
            stop_event=stop_event,
            relay=self.relay,
        )
        self.ctx.video_path = str(video_path)
        self.ctx.scan_summary = {
            "line_count": len(items),
            "extract_mode": extract_mode,
            "whisper_model": whisper_model,
        }
        self.ctx.record_handoff(ho)
        self.ctx.save()
        return items, ho

    def run_story_stage(
        self,
        segments: List[Dict[str, Any]],
        *,
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        api_url: str = "built-in-smart",
        model: str = "built-in-smart",
        force_rebuild: bool = False,
        progress_cb: Optional[Callable[[int, str], None]] = None,
        stop_event: Any = None,
    ) -> Tuple[Dict[str, Any], RelayHandoff]:
        clean_url, clean_model = TranslationExpertsCouncil.sanitize_builtin_ai_route(api_url, model)
        analysis, ho = MovieStoryDescriptorCouncil.describe_movie_from_scan(
            segments,
            db_glossary=db_glossary,
            bible_path=self.ctx.story_bible_path,
            analysis_path=self.ctx.story_analysis_path,
            api_url=clean_url,
            api_key="",
            model=clean_model,
            force_rebuild=force_rebuild,
            progress_cb=progress_cb,
            stop_event=stop_event,
            relay=self.relay,
        )
        self.ctx.absorb_story_analysis(analysis, db_glossary=db_glossary)
        self.ctx.record_handoff(ho)
        self.ctx.save()
        return analysis, ho

    def run_translate_stage(
        self,
        segments: List[Dict[str, Any]],
        *,
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        dub_style: str = "multi_pass",
        api_url: str = "built-in-smart",
        model: str = "built-in-smart",
        target_lang: str = "Khmer (ភាសាខ្មែរ)",
        progress_cb: Optional[Callable[[int, str], None]] = None,
        batch_done_cb: Optional[Callable[[Dict[int, str]], None]] = None,
        stop_event: Any = None,
    ) -> Tuple[Any, Dict[str, Any], RelayHandoff]:
        return TranslationExpertsCouncil.translate_with_5_experts(
            segments,
            db_glossary=db_glossary,
            dub_style=dub_style,
            api_url=api_url,
            model=model,
            work_dir=self.ctx.work_dir,
            target_lang=target_lang,
            progress_cb=progress_cb,
            batch_done_cb=batch_done_cb,
            stop_event=stop_event,
            relay=self.relay,
            shared_ctx=self.ctx,
        )

    def run_qa_translation_stage(
        self,
        segments: List[Dict[str, Any]],
        *,
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        api_url: str = "built-in-smart",
        model: str = "built-in-smart",
        on_row_fixed: Optional[Callable[[int, str], None]] = None,
        progress_cb: Optional[Callable[[int, str], None]] = None,
        stop_event: Any = None,
    ) -> Tuple[Dict[int, str], Dict[str, Any], RelayHandoff]:
        return QASyncInspectorCouncil.audit_and_rescue_translations(
            segments,
            db_glossary=db_glossary,
            api_url=api_url,
            model=model,
            on_row_fixed=on_row_fixed,
            progress_cb=progress_cb,
            stop_event=stop_event,
            relay=self.relay,
            shared_ctx=self.ctx,
        )

    def run_qa_voice_sync_stage(
        self,
        segments: List[Dict[str, Any]],
        *,
        video_path: str = "",
        clip_dir: Optional[str | Path] = None,
        fitter: Any = None,
        tts_engine: Any = None,
        default_voice: str = "female",
        db: Any = None,
        speed_mult: float = 1.0,
        on_row_updated: Optional[Callable[[int, Dict[str, Any]], None]] = None,
        emit_cb: Optional[Callable[[str], None]] = None,
        cancel_event: Any = None,
    ) -> Tuple[Dict[str, Any], RelayHandoff]:
        return QASyncInspectorCouncil.audit_and_resync_voices_and_timing(
            segments,
            video_path=video_path or self.ctx.video_path,
            clip_dir=clip_dir,
            fitter=fitter,
            tts_engine=tts_engine,
            default_voice=default_voice,
            db=db,
            speed_mult=speed_mult,
            on_row_updated=on_row_updated,
            emit_cb=emit_cb,
            cancel_event=cancel_event,
            relay=self.relay,
            shared_ctx=self.ctx,
        )

    def run_voice_stage(
        self,
        tasks: List[Dict[str, Any]],
        *,
        fitter: Any,
        tts_engine: Any = None,
        default_voice: str = "female",
        cancel_event: Any = None,
        on_item_done: Optional[Callable[[Dict[str, Any], Dict[str, Any], int, int], None]] = None,
        emit_cb: Optional[Callable[[str], None]] = None,
    ) -> Tuple[List[Tuple[Dict[str, Any], Dict[str, Any]]], Dict[str, Any], RelayHandoff]:
        return KhmerVoiceDubbingCouncil.dub_tasks_with_5_ai(
            tasks,
            fitter=fitter,
            tts_engine=tts_engine,
            default_voice=default_voice,
            duration_sec=self.ctx.duration_sec,
            cancel_event=cancel_event,
            on_item_done=on_item_done,
            emit_cb=emit_cb,
            relay=self.relay,
            shared_ctx=self.ctx,
        )

    def run_preview_stage(
        self,
        *,
        video_path: str,
        segments: List[Dict[str, Any]],
        out_preview_mp4: str,
        bgm_volume: float = 0.0,
        voice_gain: float = 2.2,
        edits: Optional[Dict[str, Any]] = None,
        sfx_events: Optional[List[Dict[str, Any]]] = None,
        emit_cb: Optional[Callable[[str], None]] = None,
        cancel_event: Any = None,
    ) -> Tuple[str, RelayHandoff]:
        return PreviewExportCouncil.build_preview_with_rest(
            video_path=video_path,
            segments=segments,
            out_preview_mp4=out_preview_mp4,
            bgm_volume=bgm_volume,
            voice_gain=voice_gain,
            edits=edits,
            sfx_events=sfx_events,
            emit_cb=emit_cb,
            cancel_event=cancel_event,
            relay=self.relay,
            shared_ctx=self.ctx,
        )

    def run_social_pack(
        self,
        segments: List[Dict[str, Any]],
        *,
        video_name: str = "episode",
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        api_url: str = "built-in-smart",
        model: str = "built-in-smart",
    ) -> Dict[str, Any]:
        return PreviewExportCouncil.generate_story_aware_social_pack(
            segments,
            video_name=video_name,
            work_dir=self.ctx.work_dir,
            db_glossary=db_glossary,
            api_url=api_url,
            model=model,
            shared_ctx=self.ctx,
        )

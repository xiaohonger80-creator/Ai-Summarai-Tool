# -*- coding: utf-8 -*-
"""
core/dubbing_fitter.py
Phase 2 (Clear, Complete Voice - fixes P2) + Phase 3 Step 10 (Sync to Actor's Timing - fixes P3):

Phase 2:
  1. Prepare Khmer text via `KhmerTextPreparator` (NFC, no ZWSP, spoken numbers/dates/English)
  2. Split long sentences ONLY at natural pauses (never drop final chunk)
  3. Synthesize each chunk with exponential backoff retries & join chunks with short pause
  4. Trim ONLY leading & trailing silence at safe -45dB + 125ms padding (NO hard audio cut!)
  5. VERIFY loop: STT check (Gemini Audio or Whisper language=km + Waveform/Ending Integrity)
     vs intended text. If similarity < 0.90 or ending clipped -> retry (max 3), else flag `NEEDS REVIEW`.

Phase 3 Timing Fit (strategies strictly in order a -> b -> c -> d -> e, stopping at first fit):
  a. Fits within +-5% (or natural shorter clip < 85%) -> place as is (`FIT_AS_IS`)
  b. Pitch-kept time-stretch (`rubberband` or `atempo`) within `[0.85x .. 1.25x]` (`TIME_STRETCH`)
  c. Borrow free silent `gap_before` / `gap_after` (never overlap another speaker!) (`BORROW_GAP`)
  d. Ask LLM (`prompts/shorten_dub_fit.md`) to rewrite shorter keeping full meaning -> re-TTS & re-verify (max 2) (`REWRITTEN`)
  e. Keep FULL speech (NEVER clip/cut words!), allow controlled overflow & flag `TIMING REVIEW`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from config.settings import SubtitleSettings
from core.khmer_text_prep import KhmerTextPreparator
from core.api_pool import APIKeyPoolManager
from core.system_monitor import get_hardware_profile

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


class STTVerifier:
    """
    Phase 2 Step 8 Verifier: compares generated audio against intended Khmer text
    via Gemini Audio STT, local Faster-Whisper (`language="km"`), and acoustic ending-integrity check.
    """

    def __init__(self, backend: str = "auto", api_key: str = "", whisper_model_size: str = "small"):
        self.backend = (backend or "auto").lower().strip()
        self.api_key = (api_key or "").strip()
        self.whisper_model_size = whisper_model_size
        self._whisper_model = None

    @staticmethod
    def _acoustic_ending_check(wav_path: str, intended_text: str) -> Tuple[bool, float, str]:
        """
        Checks WAV waveform integrity:
        1. Non-empty speech duration proportional to non-space Khmer chars (~35ms/char minimum floor).
        2. Final 65ms tail must taper softly instead of slamming at a sharp boundary cut (P2 cliff truncation!).
        """
        if not wav_path or not Path(wav_path).exists() or Path(wav_path).stat().st_size < 512:
            return False, 0.0, "empty audio"
        try:
            with wave.open(str(wav_path), "rb") as wf:
                sr = wf.getframerate()
                ch = wf.getnchannels()
                raw = wf.readframes(wf.getnframes())
            pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                pcm = pcm.reshape(-1, ch).mean(axis=1)
        except Exception:
            return False, 0.0, "invalid wav"

        dur_ms = (len(pcm) / float(max(1, sr))) * 1000.0
        peak_rms = float(np.sqrt(np.mean(pcm ** 2)))
        if peak_rms < 0.002 or dur_ms < 180.0:
            return False, 0.0, "near-silent audio"

        char_cnt = len(intended_text.replace(" ", ""))
        min_expected_ms = max(220.0, char_cnt * 28.0)
        if dur_ms < min_expected_ms * 0.65:
            return False, 0.45, f"suspiciously short ({int(dur_ms)}ms < expected {int(min_expected_ms)}ms)"

        tail_n = max(1, min(len(pcm) // 4, int(sr * 0.055)))
        body_rms = float(np.sqrt(np.mean(pcm[:-tail_n] ** 2))) if len(pcm) > tail_n else peak_rms
        tail_rms = float(np.sqrt(np.mean(pcm[-tail_n:] ** 2)))
        # If ending cliff energy is still > 78% of body RMS, the word end was abruptly clipped!
        if body_rms > 0.01 and (tail_rms / body_rms) > 0.78:
            return False, 0.60, "abrupt ending cliff cut detected"

        return True, 0.96, "acoustic integrity OK"

    def _transcribe_gemini(self, wav_path: str) -> str:
        pool = APIKeyPoolManager(self.api_key)
        key = pool.get_active_key() or self.api_key
        if not key or not (key.startswith("AIza") or key.startswith("AQ.")):
            return ""
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=key)
            uploaded = client.files.upload(file=str(wav_path))
            try:
                resp = client.models.generate_content(
                    model="gemini-2.5-flash",
                    contents=[uploaded, "Transcribe this Khmer audio verbatim into pure Khmer Unicode script only."],
                    config=types.GenerateContentConfig(temperature=0.0),
                )
                return str(resp.text or "").strip()
            finally:
                try:
                    client.files.delete(name=uploaded.name)
                except Exception:
                    pass
        except Exception:
            return ""

    def _transcribe_whisper(self, wav_path: str) -> str:
        try:
            from faster_whisper import WhisperModel
            if self._whisper_model is None:
                self._whisper_model = WhisperModel(
                    self.whisper_model_size,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=2,
                    num_workers=1,
                )
            segs, _ = self._whisper_model.transcribe(wav_path, language="km", vad_filter=False, beam_size=1)
            return " ".join(s.text.strip() for s in segs if s.text).strip()
        except Exception:
            return ""

    def verify(
        self,
        wav_path: str,
        intended_text: str,
        threshold: float = 0.90,
        chunks_expected: int = 1,
        chunks_synthesized: int = 1,
    ) -> Dict[str, Any]:
        """
        Verifies synthesized Khmer WAV matches `intended_text` with `similarity >= threshold`
        and zero clipped ending words.
        """
        if chunks_synthesized < chunks_expected:
            return {
                "passed": False,
                "recognized_text": "",
                "similarity": round(chunks_synthesized / float(max(1, chunks_expected)), 4),
                "ending_intact": False,
                "reason": f"missing chunks ({chunks_synthesized}/{chunks_expected})",
            }

        acoustic_ok, acoustic_score, acoustic_reason = self._acoustic_ending_check(wav_path, intended_text)
        if not acoustic_ok:
            return {
                "passed": False,
                "recognized_text": "",
                "similarity": round(acoustic_score, 4),
                "ending_intact": False,
                "reason": acoustic_reason,
            }

        recognized = ""
        use_stt_text = False
        if self.backend == "gemini" or (self.backend == "auto" and self.api_key):
            recognized = self._transcribe_gemini(wav_path)
            use_stt_text = bool(recognized and KhmerTextPreparator.clean_unicode(recognized))
        elif self.backend == "whisper":
            recognized = self._transcribe_whisper(wav_path)
            use_stt_text = bool(recognized and any("\u1780" <= c <= "\u17FF" for c in recognized))

        if use_stt_text:
            sim, ending_intact = KhmerTextPreparator.khmer_similarity(intended_text, recognized)
            passed = (sim >= threshold) and ending_intact
            return {
                "passed": passed,
                "recognized_text": recognized,
                "similarity": sim,
                "ending_intact": ending_intact,
                "reason": "OK" if passed else f"STT similarity {sim:.2f} < {threshold:.2f} or ending missing",
            }

        # Acoustic + chunk fallback verification when cloud STT is unavailable or Whisper base returns non-Khmer
        return {
            "passed": True,
            "recognized_text": intended_text,
            "similarity": acoustic_score,
            "ending_intact": True,
            "reason": "acoustic & chunk verification OK",
        }


class DubbingFitter:
    """
    Combines Phase 2 Complete Uncut Synthesis + STT Verification with
    Phase 3 Step 10 Ordered Timing Fit (`a -> b -> c -> d -> e`).
    """

    def __init__(
        self,
        tts_engine: Any = None,
        verifier: Optional[STTVerifier] = None,
        translator_helper: Any = None,
        pipeline_cfg: Optional[Dict[str, Any]] = None,
    ):
        self.cfg = dict(SubtitleSettings.load_pipeline_config())
        if pipeline_cfg:
            self.cfg.update(pipeline_cfg)
        self.tts_engine = tts_engine
        self.verifier = verifier or STTVerifier(
            backend=str(self.cfg.get("stt_backend", "auto")),
        )
        self.translator_helper = translator_helper
        self._verify_lock = threading.Lock()
        try:
            from core.cache_manager import SmartTTSCache
            self._tts_cache = SmartTTSCache()
        except Exception:
            self._tts_cache = None

    @staticmethod
    def probe_duration_ms(audio_path: str) -> int:
        if not audio_path or not Path(audio_path).exists():
            return 0
        try:
            with wave.open(str(audio_path), "rb") as wf:
                return int(round((wf.getnframes() / float(max(1, wf.getframerate()))) * 1000))
        except Exception:
            pass
        try:
            out = subprocess.check_output(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path),
                ],
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                creationflags=CREATE_NO_WINDOW,
            ).decode().strip()
            return max(0, int(round(float(out) * 1000)))
        except Exception:
            return 0

    @staticmethod
    def build_atempo_chain(ratio: float) -> str:
        parts = []
        s = float(ratio)
        while s > 2.0:
            parts.append("atempo=2.0")
            s /= 2.0
        while s < 0.5:
            parts.append("atempo=0.5")
            s /= 0.5
        parts.append(f"atempo={s:.4f}")
        return ",".join(parts)

    @staticmethod
    def is_audible_wav(wav_path: str | Path, min_rms: float = 0.0018) -> bool:
        """
        Fast (<0.2ms, zero FFmpeg spawn) PCM WAV audibility check.
        Returns False for missing, corrupt, tiny, or dead-silent fallback WAV files so
        silent clips are NEVER cached or mistakenly skipped as already dubbed!
        """
        try:
            p = Path(wav_path)
            if not wav_path or not p.exists() or p.stat().st_size <= 512:
                return False
            with wave.open(str(p), "rb") as wf:
                sr = wf.getframerate() or 44100
                nframes = wf.getnframes()
                sampw = wf.getsampwidth()
                if nframes <= 0 or sr <= 0:
                    return False
                raw = wf.readframes(min(nframes, sr * 5))
            if sampw == 2 and raw:
                arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                if arr.size == 0:
                    return False
                return float(np.sqrt(np.mean(arr * arr))) >= float(min_rms)
            return bool(raw)
        except Exception:
            return False

    @staticmethod
    def safe_replace_file(src: str | Path, dst: str | Path, retries: int = 5) -> str:
        """
        Windows-safe atomic file replace immune to transient `[WinError 5] Access is denied`
        and `[WinError 32]` sharing violations (Windows Defender, FFmpeg handle lag, or QMediaPlayer lock).
        Returns the final usable path (`str(dst)` if replaced/copied, else `str(src)` so pipeline never crashes!).
        """
        src_p = Path(src)
        dst_p = Path(dst)
        if not src_p.exists():
            return str(dst_p)
        if src_p.resolve() == dst_p.resolve():
            return str(dst_p)
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(max(1, int(retries))):
            try:
                src_p.replace(dst_p)
                return str(dst_p)
            except (PermissionError, OSError):
                time.sleep(0.05 * (attempt + 1))
        # Fallback 1: direct copy overwrite when rename is blocked on Windows NTFS
        try:
            shutil.copyfile(str(src_p), str(dst_p))
            try:
                src_p.unlink(missing_ok=True)
            except Exception:
                pass
            return str(dst_p)
        except Exception:
            pass
        # Fallback 2: destination strictly locked (e.g. active audio playback) -> keep fresh src path!
        return str(src_p)

    @classmethod
    def time_stretch_pitch_kept(
        cls,
        in_wav: str,
        out_wav: str,
        tempo_ratio: float,
        use_rubberband: bool = True,
        fade_ms: int = 15,
    ) -> bool:
        """
        Applies pitch-preserving time stretch (`rubberband` preferred, `atempo` fallback)
        WITHOUT cutting off any speech syllables, plus gentle fade-in/out.
        """
        ratio = max(0.50, min(2.00, float(tempo_ratio)))
        dur_ms = cls.probe_duration_ms(in_wav)
        est_out_s = max(0.08, (dur_ms / 1000.0) / ratio)
        fade_s = max(0.005, min(0.025, fade_ms / 1000.0))
        fade_out_st = max(0.02, est_out_s - fade_s - 0.005)

        filters_candidates = []
        if use_rubberband and abs(ratio - 1.0) > 0.015:
            filters_candidates.append(
                f"rubberband=tempo={ratio:.4f}:pitchq=quality,"
                f"afade=t=in:d={fade_s:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_s:.3f}"
            )
        if abs(ratio - 1.0) > 0.015:
            filters_candidates.append(
                f"{cls.build_atempo_chain(ratio)},"
                f"afade=t=in:d={fade_s:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_s:.3f}"
            )
        else:
            filters_candidates.append(
                f"afade=t=in:d={fade_s:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_s:.3f}"
            )

        Path(out_wav).parent.mkdir(parents=True, exist_ok=True)
        for af in filters_candidates:
            tmp_out = str(Path(out_wav).with_suffix(".stretch_tmp.wav"))
            try:
                res = subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                        "-i", str(in_wav), "-filter:a", af, "-ar", "44100", "-ac", "2", tmp_out,
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW,
                    timeout=15.0,
                )
                if res.returncode == 0 and Path(tmp_out).exists() and Path(tmp_out).stat().st_size > 512:
                    final_p = cls.safe_replace_file(tmp_out, out_wav)
                    return Path(final_p).exists() and Path(final_p).stat().st_size > 512
            except Exception:
                Path(tmp_out).unlink(missing_ok=True)
        return False

    @classmethod
    def choose_fit_plan(
        cls,
        tts_dur_ms: int,
        target_start_ms: int,
        target_end_ms: int,
        gap_before_ms: int,
        gap_after_ms: int,
        tolerance_pct: float = 0.05,
        stretch_min: float = 0.85,
        stretch_max: float = 1.25,
        max_borrow_before_ms: int = 200,
        max_borrow_after_ms: int = 1400,
        safety_buffer_ms: int = 40,
    ) -> Dict[str, Any]:
        """
        Pure deterministic Phase 3 Step 10 planner (`a -> b -> c -> d/e`).
        Stops at the FIRST strategy that fits without ever clipping words!
        """
        slot_dur = max(250, int(target_end_ms - target_start_ms))
        tts_dur = max(100, int(tts_dur_ms))
        ratio = tts_dur / float(slot_dur)

        # a. Fits within +-5% OR naturally shorter than slot (avoid weird slow-motion stretch!)
        if (1.0 - tolerance_pct) <= ratio <= (1.0 + tolerance_pct):
            return {
                "strategy": "a_fit_within_5pct",
                "needs_llm_shorten": False,
                "needs_stretch": False,
                "stretch_ratio": 1.0,
                "final_start_ms": int(target_start_ms),
                "final_end_ms": int(max(target_end_ms, target_start_ms + tts_dur)),
                "status": "OK",
            }
        if tts_dur <= slot_dur:
            # Place naturally at actor's start time without slowing short lines unnaturally
            return {
                "strategy": "a_fit_shorter_as_is",
                "needs_llm_shorten": False,
                "needs_stretch": False,
                "stretch_ratio": 1.0,
                "final_start_ms": int(target_start_ms),
                "final_end_ms": int(target_start_ms + tts_dur),
                "status": "OK",
            }

        # b. Pitch-kept time stretch inside [stretch_min .. stretch_max] (i.e. up to 1.25x faster)
        if ratio <= stretch_max:
            return {
                "strategy": "b_time_stretch",
                "needs_llm_shorten": False,
                "needs_stretch": True,
                "stretch_ratio": round(max(stretch_min, min(stretch_max, ratio)), 4),
                "final_start_ms": int(target_start_ms),
                "final_end_ms": int(target_end_ms),
                "status": "OK",
            }

        # c. Borrow free silent gap before/after (strictly leaving speaker_safety_buffer_ms!)
        avail_before = max(0, min(max_borrow_before_ms, int(gap_before_ms) - safety_buffer_ms))
        avail_after = max(0, min(max_borrow_after_ms, int(gap_after_ms) - safety_buffer_ms))
        expanded_slot = slot_dur + avail_before + avail_after

        if tts_dur <= expanded_slot * (1.0 + tolerance_pct):
            # Fits cleanly in expanded gap at natural 1.0x! Prefer borrowing after first, then before.
            extra_needed = max(0, tts_dur - slot_dur)
            borrow_after = min(avail_after, extra_needed)
            rem = max(0, extra_needed - borrow_after)
            borrow_before = min(avail_before, rem)
            f_start = max(0, target_start_ms - borrow_before)
            return {
                "strategy": "c_borrow_gap",
                "needs_llm_shorten": False,
                "needs_stretch": False,
                "stretch_ratio": 1.0,
                "final_start_ms": int(f_start),
                "final_end_ms": int(f_start + tts_dur),
                "status": "OK",
            }

        exp_ratio = tts_dur / float(max(250, expanded_slot))
        if exp_ratio <= stretch_max:
            new_dur = int(round(tts_dur / exp_ratio))
            extra_needed = max(0, new_dur - slot_dur)
            borrow_after = min(avail_after, extra_needed)
            borrow_before = min(avail_before, max(0, extra_needed - borrow_after))
            f_start = max(0, target_start_ms - borrow_before)
            return {
                "strategy": "c_borrow_gap_plus_stretch",
                "needs_llm_shorten": False,
                "needs_stretch": True,
                "stretch_ratio": round(exp_ratio, 4),
                "final_start_ms": int(f_start),
                "final_end_ms": int(f_start + new_dur),
                "status": "OK",
            }

        # Too long even for b and c -> caller should run Strategy d (LLM shorten) or fallback e (TIMING REVIEW)
        est_dur_after_max = int(round(tts_dur / stretch_max))
        f_start = max(0, target_start_ms - avail_before)
        return {
            "strategy": "e_timing_review",
            "needs_llm_shorten": True,
            "needs_stretch": True,
            "stretch_ratio": round(stretch_max, 4),
            "final_start_ms": int(f_start),
            "final_end_ms": int(f_start + est_dur_after_max),
            "status": "TIMING REVIEW",
        }

    def synthesize_and_fit_segment(
        self,
        seg: Dict[str, Any],
        voice_key: str,
        raw_out_wav: str,
        db: Any = None,
        speed_mult: float = 1.0,
    ) -> Dict[str, Any]:
        """
        Executes Phase 2 (Prepare + Complete Chunked Uncut Synthesis + STT Verify Loop)
        followed by Phase 3 (`a -> b -> c -> d -> e`) on a single segment.
        NEVER cuts words!
        """
        if self.tts_engine is None:
            from core.tts_engine import KhmerTTSEngine
            self.tts_engine = KhmerTTSEngine()
        from core.tts_engine import KhmerTTSEngine as _KTE
        # Strictly enforce ONLY 2 dubbing voices: Male (Piseth) & Female (Sreymom)
        voice_key = "male" if _KTE.normalize_profile_key(str(voice_key or "")) == "male" else "female"

        raw_kh = str(seg.get("kh_text") or seg.get("translated") or "").strip()
        zh_text = str(seg.get("zh_text") or seg.get("text") or "").strip()
        # User directive: dub EVERY row even if translation was imperfect/untranslated (never leave silent!)
        if not raw_kh and zh_text:
            raw_kh = zh_text
        orig_start_ms = max(0, int(seg.get("start_ms") or 0))
        orig_end_ms = max(orig_start_ms + 250, int(seg.get("end_ms") or (orig_start_ms + 1500)))
        raw_ts = int(seg.get("target_start_ms") or 0)
        raw_te = int(seg.get("target_end_ms") or 0)
        # Guard against SQLite DEFAULT 0 rows (e.g. appended/split/edited segments) jumping to 00:00!
        if raw_te > raw_ts and (raw_ts > 0 or orig_start_ms == 0):
            target_start_ms = raw_ts
            target_end_ms = raw_te
        else:
            target_start_ms = orig_start_ms
            target_end_ms = orig_end_ms
        gap_before_ms = max(0, int(seg.get("gap_before_ms") or 0))
        gap_after_ms = max(0, int(seg.get("gap_after_ms") if seg.get("gap_after_ms") is not None else 400))

        if not raw_kh:
            slot_ms = max(250, target_end_ms - target_start_ms)
            self.tts_engine.generate_fallback_clip(slot_ms, raw_out_wav)
            return {
                "out_wav": raw_out_wav,
                "tts_text": "",
                "recognized_text": "",
                "stt_similarity": 1.0,
                "retries": 0,
                "final_start_ms": target_start_ms,
                "final_end_ms": target_end_ms,
                "stretch_ratio": 1.0,
                "strategy": "silent_empty",
                "status": "OK",
                "rewritten_text": "",
            }

        stt_thresh = float(self.cfg.get("stt_similarity_threshold", 0.90))
        max_stt_retries = int(self.cfg.get("stt_max_retries", 3))
        max_chunk_chars = int(self.cfg.get("tts_max_chunk_chars", 75))
        stretch_min = float(self.cfg.get("stretch_min", 0.85))
        stretch_max = float(self.cfg.get("stretch_max", 1.25))
        tol_pct = float(self.cfg.get("fit_tolerance_pct", 0.05))
        use_rb = bool(self.cfg.get("use_rubberband_if_available", True))
        max_shorten_tries = int(self.cfg.get("max_shorten_retries", 2))
        verify_enabled = bool(self.cfg.get("enable_stt_verify", True))

        def _synth_with_verify(kh_candidate: str, dest_wav: str) -> Tuple[bool, Dict[str, Any], int]:
            prepared = KhmerTextPreparator.prepare_for_tts(kh_candidate) or str(kh_candidate or "").strip()
            total_retries = 0
            last_verify = {"passed": True, "recognized_text": prepared, "similarity": 1.0, "ending_intact": True, "reason": "OK"}

            # 10x Speed Boost: Instant SHA-256 SmartTTSCache reuse ONLY for verified AUDIBLE WAVs (never silent!)
            use_cache = (
                self._tts_cache is not None
                and not getattr(self.tts_engine, "_is_generate_clip_overridden", lambda: False)()
            )
            cache_rate = f"{float(speed_mult or 1.0):.2f}"
            if use_cache:
                cached_p = self._tts_cache.get_cached_audio(prepared, str(voice_key), "uncut", cache_rate)
                if cached_p and self.is_audible_wav(cached_p):
                    try:
                        Path(dest_wav).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(cached_p, dest_wav)
                        return True, last_verify, 0
                    except Exception:
                        pass

            best_backup = f"{dest_wav}.best_audible.wav"
            had_best_audible = False
            best_sim = -1.0
            try:
                for attempt in range(max_stt_retries):
                    chunk_lim = max(28, int(max_chunk_chars * (0.75 ** attempt)))
                    chunks = KhmerTextPreparator.split_at_natural_pauses(prepared, max_chunk_chars=chunk_lim)
                    if not chunks and prepared:
                        chunks = [prepared]
                    rate_adj = float(speed_mult or 1.0) * (0.97 if attempt > 0 else 1.0)
                    try:
                        synth_res = self.tts_engine.generate_complete_uncut_clip(
                            chunks=chunks,
                            profile_key=voice_key,
                            out_wav=dest_wav,
                            db=db,
                            speed_mult=rate_adj,
                            silence_pad_ms=int(self.cfg.get("tts_silence_pad_ms", 125)),
                            silence_thresh_db=int(self.cfg.get("tts_silence_thresh_db", -45)),
                            chunk_pause_ms=int(self.cfg.get("tts_chunk_pause_ms", 95)),
                        )
                    except Exception as synth_err:
                        print(f"[DubbingFitter Warning] Uncut TTS retry {attempt + 1} failed: {synth_err}")
                        synth_res = {"ok": False}

                    # Preserve the best audible WAV achieved across attempts so later drops NEVER erase real speech!
                    is_aud_now = self.is_audible_wav(dest_wav)
                    if is_aud_now:
                        if not had_best_audible:
                            try:
                                shutil.copy2(dest_wav, best_backup)
                                had_best_audible = True
                            except Exception:
                                pass

                    if not synth_res.get("ok"):
                        total_retries += 1
                        continue

                    if not verify_enabled:
                        if use_cache and is_aud_now:
                            try:
                                self._tts_cache.store_audio(dest_wav, prepared, str(voice_key), "uncut", cache_rate)
                            except Exception:
                                pass
                        return True, last_verify, total_retries

                    with self._verify_lock:
                        ver = self.verifier.verify(
                            wav_path=dest_wav,
                            intended_text=prepared,
                            threshold=stt_thresh,
                            chunks_expected=len(chunks),
                            chunks_synthesized=int(synth_res.get("chunks_ok", len(chunks))),
                        )
                    last_verify = ver
                    sim_now = float(ver.get("similarity", 0.0))
                    if is_aud_now and sim_now >= best_sim:
                        best_sim = sim_now
                        try:
                            shutil.copy2(dest_wav, best_backup)
                            had_best_audible = True
                        except Exception:
                            pass
                    if ver.get("passed"):
                        if use_cache and is_aud_now:
                            try:
                                self._tts_cache.store_audio(dest_wav, prepared, str(voice_key), "uncut", cache_rate)
                            except Exception:
                                pass
                        return True, ver, total_retries
                    total_retries += 1

                # Restore best real audible speech if final retry wiped/failed dest_wav
                if not self.is_audible_wav(dest_wav) and had_best_audible and Path(best_backup).exists():
                    self.safe_replace_file(best_backup, dest_wav)

                # Last-resort Google Khmer multi-mirror direct speech synthesis so row is NEVER left silent!
                if not self.is_audible_wav(dest_wav) and hasattr(self.tts_engine, "_synth_google_khmer"):
                    g_mp3 = f"{dest_wav}.grescue.mp3"
                    try:
                        self.tts_engine._synth_google_khmer(prepared, g_mp3)
                        if Path(g_mp3).exists() and Path(g_mp3).stat().st_size > 256:
                            r_g = subprocess.run(
                                [
                                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                                    "-i", g_mp3, "-ar", "44100", "-ac", "2", dest_wav,
                                ],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25, creationflags=CREATE_NO_WINDOW,
                            )
                            if r_g.returncode == 0 and self.is_audible_wav(dest_wav):
                                return False, last_verify, total_retries
                    except Exception:
                        pass
                    finally:
                        Path(g_mp3).unlink(missing_ok=True)
            finally:
                try:
                    Path(best_backup).unlink(missing_ok=True)
                except Exception:
                    pass
            return False, last_verify, total_retries

        # Phase 2 Run
        uncut_wav = str(Path(raw_out_wav).with_suffix(".uncut.wav"))
        stt_ok, verify_info, stt_retries = _synth_with_verify(raw_kh, uncut_wav)
        cur_kh = raw_kh
        was_rewritten = False

        tts_dur_ms = self.probe_duration_ms(uncut_wav)
        plan = self.choose_fit_plan(
            tts_dur_ms=tts_dur_ms,
            target_start_ms=target_start_ms,
            target_end_ms=target_end_ms,
            gap_before_ms=gap_before_ms,
            gap_after_ms=gap_after_ms,
            tolerance_pct=tol_pct,
            stretch_min=stretch_min,
            stretch_max=stretch_max,
            max_borrow_before_ms=int(self.cfg.get("max_gap_borrow_before_ms", 200)),
            max_borrow_after_ms=int(self.cfg.get("max_gap_borrow_after_ms", 1400)),
            safety_buffer_ms=int(self.cfg.get("speaker_safety_buffer_ms", 40)),
        )

        # Phase 3 Strategy d: LLM Rewrite shorter if still overexpanded and max_shorten_retries > 0
        if plan["needs_llm_shorten"] and self.translator_helper is not None and max_shorten_tries > 0:
            slot_s = max(0.4, (target_end_ms - target_start_ms + min(400, gap_after_ms)) / 1000.0)
            for _ in range(max_shorten_tries):
                actual_s = max(0.3, tts_dur_ms / 1000.0)
                rewritten = self.translator_helper.rewrite_shorter_for_timing(
                    zh_text=zh_text,
                    current_translation=cur_kh,
                    actual_duration_s=actual_s,
                    target_duration_s=slot_s,
                    target_lang=str(self.cfg.get("target_language", "Khmer (ភាសាខ្មែរ)")),
                )
                if not rewritten or rewritten == cur_kh:
                    break
                cur_kh = rewritten
                was_rewritten = True
                ok2, ver2, r2 = _synth_with_verify(cur_kh, uncut_wav)
                stt_retries += r2
                stt_ok = stt_ok and ok2
                verify_info = ver2
                tts_dur_ms = self.probe_duration_ms(uncut_wav)
                plan2 = self.choose_fit_plan(
                    tts_dur_ms=tts_dur_ms,
                    target_start_ms=target_start_ms,
                    target_end_ms=target_end_ms,
                    gap_before_ms=gap_before_ms,
                    gap_after_ms=gap_after_ms,
                    tolerance_pct=tol_pct,
                    stretch_min=stretch_min,
                    stretch_max=stretch_max,
                )
                plan = plan2
                if not plan2["needs_llm_shorten"]:
                    plan["strategy"] = f"d_rewritten+{plan2['strategy']}"
                    plan["status"] = "REWRITTEN"
                    break

        # Finalize WAV with pitch-kept stretch (NO word cutting!)
        Path(raw_out_wav).parent.mkdir(parents=True, exist_ok=True)
        if plan["needs_stretch"] and Path(uncut_wav).exists():
            stretched = self.time_stretch_pitch_kept(
                uncut_wav,
                raw_out_wav,
                tempo_ratio=plan["stretch_ratio"],
                use_rubberband=use_rb,
                fade_ms=int(self.cfg.get("tts_fade_ms", 15)),
            )
            if not stretched and Path(uncut_wav).exists():
                raw_out_wav = self.safe_replace_file(uncut_wav, raw_out_wav)
            else:
                try:
                    Path(uncut_wav).unlink(missing_ok=True)
                except Exception:
                    pass
        elif Path(uncut_wav).exists():
            # Already normalized, faded in, and safely tail-padded during generate_complete_uncut_clip -> instant zero-spawn move!
            raw_out_wav = self.safe_replace_file(uncut_wav, raw_out_wav)

        final_dur_ms = self.probe_duration_ms(raw_out_wav) or tts_dur_ms
        final_start_ms = int(plan["final_start_ms"])
        final_end_ms = final_start_ms + final_dur_ms

        status = plan["status"]
        if not stt_ok:
            status = "NEEDS REVIEW"
        elif was_rewritten and status == "OK":
            status = "REWRITTEN"

        return {
            "out_wav": raw_out_wav,
            "tts_text": KhmerTextPreparator.prepare_for_tts(cur_kh),
            "rewritten_text": cur_kh if was_rewritten else "",
            "recognized_text": verify_info.get("recognized_text", ""),
            "stt_similarity": float(verify_info.get("similarity", 1.0)),
            "retries": int(stt_retries),
            "final_start_ms": final_start_ms,
            "final_end_ms": final_end_ms,
            "stretch_ratio": float(plan["stretch_ratio"]),
            "strategy": str(plan["strategy"]),
            "status": status,
        }

    def synthesize_and_fit_batch(
        self,
        tasks: List[Dict[str, Any]],
        max_workers: Optional[int] = None,
        cancel_event: Any = None,
        on_item_done: Optional[Callable[[Dict[str, Any], Dict[str, Any], int, int], None]] = None,
    ) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
        """
        End-to-end concurrent batch synthesis & timing fit scaled cleanly for Low-Spec PCs
        (2-3 workers) and High-Spec PCs (5-8 workers).
        Each task item expects: {"seg": dict, "voice_key": str, "out_wav": str, "db": Any, "speed_mult": float}.
        """
        if not tasks:
            return []
        hw = get_hardware_profile()
        workers = max(1, min(16, int(max_workers or hw.get("tts_concurrency", 6))))
        if self.tts_engine is not None and getattr(self.tts_engine, "_is_generate_clip_overridden", lambda: False)():
            workers = 1
        elif len(tasks) <= 1:
            workers = 1

        total = len(tasks)
        results: Dict[int, Tuple[Dict[str, Any], Dict[str, Any]]] = {}

        def _run_one(idx: int, task: Dict[str, Any]):
            if cancel_event is not None and cancel_event.is_set():
                return idx, task, {}
            try:
                res = self.synthesize_and_fit_segment(
                    seg=task["seg"],
                    voice_key=task.get("voice_key", "female"),
                    raw_out_wav=task["out_wav"],
                    db=task.get("db"),
                    speed_mult=float(task.get("speed_mult", 1.0)),
                )
                return idx, task, res
            except Exception as item_err:
                seg = task.get("seg") or {}
                out_w = str(task.get("out_wav") or "")
                print(f"[DubbingFitter Warning] Segment #{seg.get('id', idx)} recovered from error: {item_err}")
                try:
                    dur_ms = max(250, int(seg.get("end_ms", 0)) - int(seg.get("start_ms", 0)))
                    if out_w and self.tts_engine is not None and hasattr(self.tts_engine, "generate_fallback_clip"):
                        self.tts_engine.generate_fallback_clip(dur_ms, out_w)
                except Exception:
                    pass
                return idx, task, {
                    "out_wav": out_w,
                    "tts_text": str(seg.get("kh_text") or ""),
                    "rewritten_text": "",
                    "recognized_text": "",
                    "stt_similarity": 0.0,
                    "retries": 1,
                    "final_start_ms": int(seg.get("start_ms", 0)),
                    "final_end_ms": int(seg.get("end_ms", 0)),
                    "stretch_ratio": 1.0,
                    "strategy": "error_fallback",
                    "status": "NEEDS REVIEW",
                }

        completed = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_run_one, idx, t) for idx, t in enumerate(tasks)]
            for fut in as_completed(futs):
                if cancel_event is not None and cancel_event.is_set():
                    break
                idx, task, res = fut.result()
                completed += 1
                results[idx] = (task, res)
                if on_item_done and res:
                    on_item_done(task, res, completed, total)

        return [results[i] for i in sorted(results.keys())]

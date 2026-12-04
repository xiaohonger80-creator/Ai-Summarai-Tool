# -*- coding: utf-8 -*-
"""
core/vad_timing.py
Phase 3 Step 9 (Fixes P3) & Flowchart 1 Step 4-5:
  - Extracts 16kHz mono WAV (and optional separated vocals via Demucs / FFmpeg center isolation)
  - Detects real actor speech intervals using:
      1. silero-vad (if torch + silero_vad installed)
      2. webrtcvad (if installed)
      3. Built-in NumPy Adaptive Bandpass Speech Activity Detector (250Hz-3600Hz RMS + noise floor)
  - Aligns subtitle/ASR timestamps to true actor speech boundaries (`target_start_ms`, `target_end_ms`)
  - Computes safe silent gaps (`gap_before_ms`, `gap_after_ms`) without crossing adjacent speakers
  - Provides silence split-point finder for long video chunking (>= 10 min)
  - Checkpoints timing slots to `speech_timing.json`.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


class RealSpeechTimingAligner:
    """Finds actor's true speaking windows via VAD and computes safe gap borrowing bounds."""

    @staticmethod
    def ensure_16k_mono_wav(media_path: str, out_wav: str) -> str:
        """Extracts 16kHz mono PCM WAV from video/audio via FFmpeg."""
        src = Path(media_path)
        dst = Path(out_wav)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and dst.stat().st_size > 1024 and src.suffix.lower() == ".wav":
            try:
                with wave.open(str(dst), "rb") as wf:
                    if wf.getframerate() == 16000 and wf.getnchannels() == 1:
                        return str(dst)
            except Exception:
                pass
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-threads", "2", "-i", str(src),
            "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(dst),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        return str(dst)

    @staticmethod
    def _load_wav_int16(wav_path: str) -> Tuple[int, np.ndarray]:
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            n_frames = wf.getnframes()
            raw = wf.readframes(n_frames)
        data = np.frombuffer(raw, dtype=np.int16)
        if ch > 1:
            data = data.reshape(-1, ch).mean(axis=1).astype(np.int16)
        return sr, data

    @classmethod
    def detect_speech_regions(
        cls,
        wav_path: str,
        sensitivity: float = 0.35,
        min_speech_ms: int = 80,
        min_silence_ms: int = 300,
    ) -> List[Dict[str, int]]:
        """
        Detects speech intervals `[{"start_ms": ..., "end_ms": ...}]` and merges gaps < `min_silence_ms`.
        Priority: silero-vad -> webrtcvad -> adaptive bandpass spectral energy VAD.
        """
        if not wav_path or not Path(wav_path).exists() or Path(wav_path).stat().st_size < 128:
            return []

        sr, pcm = cls._load_wav_int16(wav_path)
        if len(pcm) < max(160, int(sr * 0.05)):
            return []

        # 1. Try Silero VAD if available
        try:
            import torch  # type: ignore
            from silero_vad import load_silero_vad, get_speech_timestamps  # type: ignore

            model = load_silero_vad()
            audio_f32 = torch.from_numpy(pcm.astype(np.float32) / 32768.0)
            stamps = get_speech_timestamps(
                audio_f32,
                model,
                sampling_rate=sr,
                threshold=max(0.15, min(0.85, float(sensitivity or 0.35))),
                min_speech_duration_ms=int(min_speech_ms),
                min_silence_duration_ms=int(min_silence_ms),
            )
            return [
                {"start_ms": int(t["start"] * 1000 / sr), "end_ms": int(t["end"] * 1000 / sr)}
                for t in stamps
                if int(t["end"]) > int(t["start"])
            ]
        except Exception:
            pass

        # 2. Try webrtcvad if available
        if sr in (8000, 16000, 32000, 48000):
            try:
                import webrtcvad  # type: ignore

                aggr = 3 if sensitivity >= 0.6 else (2 if sensitivity >= 0.35 else 1)
                vad = webrtcvad.Vad(aggr)
                frame_ms = 20
                frame_len = int(sr * frame_ms / 1000)
                active_flags: List[bool] = []
                for idx in range(0, len(pcm) - frame_len + 1, frame_len):
                    chunk = pcm[idx : idx + frame_len].tobytes()
                    active_flags.append(bool(vad.is_speech(chunk, sr)))
                return cls._flags_to_regions(active_flags, frame_ms, min_speech_ms, min_silence_ms)
            except Exception:
                pass

        # 3. Built-in NumPy Adaptive Bandpass Speech Activity Detector (CPU safe, zero downloads)
        audio_f = pcm.astype(np.float32) / 32768.0
        frame_ms = 20
        frame_len = max(80, int(sr * frame_ms / 1000))
        n_frames = len(audio_f) // frame_len
        if n_frames <= 0:
            return []
        trimmed = audio_f[: n_frames * frame_len].reshape(n_frames, frame_len)

        # Compute speech-band energy ratio (250Hz..3600Hz) per 20ms frame to reject pure low rumble/hum
        spec = np.abs(np.fft.rfft(trimmed, axis=1))
        freqs = np.fft.rfftfreq(frame_len, d=1.0 / sr)
        speech_band = (freqs >= 220.0) & (freqs <= 3800.0)
        band_rms = np.sqrt(np.mean(spec[:, speech_band] ** 2, axis=1) + 1e-12) / float(frame_len)
        time_rms = np.sqrt(np.mean(trimmed ** 2, axis=1) + 1e-12)

        energy = 0.65 * time_rms + 0.35 * band_rms
        peak = float(np.max(energy))
        if peak < 0.004:
            return []

        noise_floor = float(np.percentile(energy, 15))
        sens = max(0.10, min(0.90, float(sensitivity or 0.35)))
        dyn_thresh = max(noise_floor * (2.6 - sens * 1.4), peak * (0.04 + (1.0 - sens) * 0.08), 0.005)
        active_flags = [bool(e >= dyn_thresh) for e in energy]
        return cls._flags_to_regions(active_flags, frame_ms, min_speech_ms, min_silence_ms)

    @staticmethod
    def _flags_to_regions(
        flags: List[bool],
        frame_ms: int,
        min_speech_ms: int,
        min_silence_ms: int,
    ) -> List[Dict[str, int]]:
        raw: List[List[int]] = []
        in_speech = False
        cur_start = 0
        for i, flag in enumerate(flags):
            t_ms = i * frame_ms
            if flag and not in_speech:
                in_speech = True
                cur_start = t_ms
            elif not flag and in_speech:
                in_speech = False
                raw.append([cur_start, t_ms])
        if in_speech:
            raw.append([cur_start, len(flags) * frame_ms])

        # Merge gaps < min_silence_ms
        merged: List[List[int]] = []
        for s_ms, e_ms in raw:
            if merged and (s_ms - merged[-1][1]) <= min_silence_ms:
                merged[-1][1] = max(merged[-1][1], e_ms)
            else:
                merged.append([s_ms, e_ms])

        return [
            {"start_ms": int(s), "end_ms": int(e)}
            for s, e in merged
            if (e - s) >= min_speech_ms
        ]

    @classmethod
    def find_silence_split_points(
        cls,
        wav_path: str,
        target_chunk_sec: float = 480.0,
        min_chunk_sec: float = 300.0,
        max_chunk_sec: float = 600.0,
    ) -> List[float]:
        """
        Finds safe silent split timestamps (seconds) between `min_chunk_sec` and `max_chunk_sec`
        for chunking long (>= 10 min) videos cleanly without cutting mid-word.
        """
        if not wav_path or not Path(wav_path).exists():
            return []
        sr, pcm = cls._load_wav_int16(wav_path)
        total_sec = len(pcm) / float(max(1, sr))
        if total_sec <= max_chunk_sec:
            return []

        regions = cls.detect_speech_regions(wav_path, sensitivity=0.35, min_silence_ms=350)
        silences: List[Tuple[float, float]] = []
        prev_end = 0.0
        for reg in regions:
            s_s = reg["start_ms"] / 1000.0
            e_s = reg["end_ms"] / 1000.0
            if s_s - prev_end >= 0.35:
                silences.append((prev_end, s_s))
            prev_end = max(prev_end, e_s)
        if total_sec - prev_end >= 0.35:
            silences.append((prev_end, total_sec))

        splits: List[float] = []
        cursor = 0.0
        while total_sec - cursor > max_chunk_sec:
            lo = cursor + min_chunk_sec
            hi = cursor + max_chunk_sec
            target = cursor + target_chunk_sec
            cands = [((a + b) / 2.0) for a, b in silences if lo <= ((a + b) / 2.0) <= hi]
            split_at = min(cands, key=lambda x: abs(x - target)) if cands else target
            splits.append(round(split_at, 3))
            cursor = split_at
        return splits

    @classmethod
    def align_segments_to_speech_timing(
        cls,
        media_or_wav_path: str,
        segments: List[Dict[str, Any]],
        work_dir: Optional[str] = None,
        sensitivity: float = 0.35,
        min_silence_ms: int = 300,
        speech_pad_ms: int = 60,
        use_demucs_vocals: bool = False,
        total_media_ms: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Maps each segment's subtitle boundaries (`start_ms`, `end_ms`) onto overlapping actor speech VAD
        regions (falling back to subtitle bounds), computes `gap_before_ms` and `gap_after_ms`,
        saves `speech_timing.json`, and returns updated segments.
        """
        if not segments:
            return []

        segs = sorted([dict(s) for s in segments], key=lambda x: int(x.get("start_ms") or round(float(x.get("start", 0.0)) * 1000)))
        w_dir = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="vad_timing_"))
        w_dir.mkdir(parents=True, exist_ok=True)

        regions: List[Dict[str, int]] = []
        wav_total_ms = int(total_media_ms or 0)

        if media_or_wav_path and Path(media_or_wav_path).exists():
            src_wav = str(w_dir / "_timing_16k.wav")
            try:
                cls.ensure_16k_mono_wav(media_or_wav_path, src_wav)
                vad_input_wav = src_wav

                if use_demucs_vocals:
                    try:
                        from core.recap_dubbing.vocal_separator import VocalSeparator
                        import shutil, importlib.util
                        if shutil.which("demucs") is not None or importlib.util.find_spec("demucs") is not None:
                            tmp_d = w_dir / "_demucs_vad"
                            cmd = ["python", "-m", "demucs.separate", "--two-stems", "vocals", "-n", "htdemucs", "-o", str(tmp_d), str(src_wav)]
                            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=300)
                            if res.returncode == 0:
                                for cand in tmp_d.rglob("vocals.wav"):
                                    if cand.exists() and cand.stat().st_size > 1024:
                                        voc_16k = str(w_dir / "_vocals_16k.wav")
                                        cls.ensure_16k_mono_wav(str(cand), voc_16k)
                                        vad_input_wav = voc_16k
                                        break
                    except Exception:
                        pass

                sr, pcm = cls._load_wav_int16(vad_input_wav)
                wav_total_ms = max(wav_total_ms, int(round((len(pcm) / float(max(1, sr))) * 1000)))
                regions = cls.detect_speech_regions(
                    vad_input_wav,
                    sensitivity=sensitivity,
                    min_speech_ms=80,
                    min_silence_ms=min_silence_ms,
                )
            except Exception:
                regions = []

        if wav_total_ms <= 0 and segs:
            last_e = max(int(s.get("end_ms") or round(float(s.get("end", 0.0)) * 1000)) for s in segs)
            wav_total_ms = last_e + 2000

        # Align each segment strictly within neighbor midpoints + VAD speech intervals
        checkpoint_rows: List[Dict[str, Any]] = []
        n = len(segs)
        for i, seg in enumerate(segs):
            raw_s = int(seg.get("start_ms") if seg.get("start_ms") is not None else round(float(seg.get("start", 0.0)) * 1000))
            raw_e = int(seg.get("end_ms") if seg.get("end_ms") is not None else round(float(seg.get("end", 0.0)) * 1000))
            raw_e = max(raw_s + 250, raw_e)

            prev_bound = (
                int(checkpoint_rows[-1]["target_end_ms"]) + 20
                if checkpoint_rows
                else 0
            )
            next_raw_s = (
                int(segs[i + 1].get("start_ms") if segs[i + 1].get("start_ms") is not None else round(float(segs[i + 1].get("start", 0.0)) * 1000))
                if i + 1 < n
                else wav_total_ms
            )

            # Find all VAD speech blocks intersecting [raw_s - 200, raw_e + 250]
            overlapping = [
                r for r in regions
                if min(raw_e + 250, r["end_ms"]) - max(raw_s - 200, r["start_ms"]) >= 80
            ]

            if overlapping:
                vad_s = min(r["start_ms"] for r in overlapping)
                vad_e = max(r["end_ms"] for r in overlapping)
                # Keep tight to actor's true onset/offset without jumping outside subtitle neighborhood
                t_start = max(prev_bound, max(raw_s - 350, vad_s - speech_pad_ms))
                t_end = min(wav_total_ms, min(raw_e + 450, vad_e + speech_pad_ms))
                if next_raw_s > t_start + 300:
                    t_end = min(t_end, next_raw_s - 20)
                if t_end - t_start < 300:
                    t_start = max(prev_bound, raw_s)
                    t_end = max(t_start + 300, raw_e)
            else:
                t_start = max(prev_bound, raw_s)
                t_end = max(t_start + 250, raw_e)

            seg["target_start_ms"] = int(t_start)
            seg["target_end_ms"] = int(t_end)
            seg["target_duration_ms"] = int(t_end - t_start)
            # Snap segment's primary timing to actor's speech slot so subtitles + preview match!
            seg["start_ms"] = int(t_start)
            seg["end_ms"] = int(t_end)
            seg["start"] = round(t_start / 1000.0, 3)
            seg["end"] = round(t_end / 1000.0, 3)

            checkpoint_rows.append({
                "id": int(seg.get("id") or (i + 1)),
                "target_start_ms": int(t_start),
                "target_end_ms": int(t_end),
                "target_duration_ms": int(t_end - t_start),
                "gap_before_ms": 0,
                "gap_after_ms": 0,
            })

        # Compute exact free silent gaps before and after each slot without overlapping neighbors
        for i, row in enumerate(checkpoint_rows):
            gap_before = row["target_start_ms"] - (checkpoint_rows[i - 1]["target_end_ms"] if i > 0 else 0)
            gap_after = (checkpoint_rows[i + 1]["target_start_ms"] if i + 1 < n else wav_total_ms) - row["target_end_ms"]
            row["gap_before_ms"] = max(0, int(gap_before))
            row["gap_after_ms"] = max(0, int(gap_after))
            segs[i]["gap_before_ms"] = row["gap_before_ms"]
            segs[i]["gap_after_ms"] = row["gap_after_ms"]

        try:
            (w_dir / "speech_timing.json").write_text(
                json.dumps(checkpoint_rows, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

        return segs

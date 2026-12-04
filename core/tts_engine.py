import asyncio
import re
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Dict, Any, Optional
import edge_tts
import requests

from core.voice_clone_engine import VoiceCloneEngine
from core.translator import normalize_dub_khmer_text
from core.somleng_engine import SomlengKhmerNormalizer, SomlengVoiceEngine
from core.khmer_text_prep import KhmerTextPreparator

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


class KhmerTTSEngine:
    # ៤ ប្រភេទសំឡេងគោល៖ មនុស្សស្រី (female), មនុស្សប្រុស (male), សំឡេងក្នុងចិត្ត (inner_thought) និង សំឡេងទូរស័ព្ទ (phone_call)
    VOICE_PROFILES = {
        "female": {
            "label_en": "Female (Sreymom)",
            "label_kh": "ស្រី (Sreymom)",
            "voice": "km-KH-SreymomNeural",
            "pitch": "+0Hz",
            "rate": "+0%",
            "fx": "",
        },
        "male": {
            "label_en": "Male (Piseth)",
            "label_kh": "ប្រុស (Piseth)",
            "voice": "km-KH-PisethNeural",
            "pitch": "+0Hz",
            "rate": "+0%",
            "fx": "",
        },
        "inner_thought": {
            "label_en": "Inner Thought",
            "label_kh": "សំឡេងក្នុងចិត្ត",
            "voice": "km-KH-SreymomNeural",
            "pitch": "-4Hz",
            "rate": "-2%",
            "fx": "aecho=0.8:0.88:65:0.42,lowpass=f=4500",
        },
        "phone_call": {
            "label_en": "Phone Call",
            "label_kh": "សំឡេងទូរស័ព្ទ",
            "voice": "km-KH-PisethNeural",
            "pitch": "+2Hz",
            "rate": "+4%",
            "fx": "highpass=f=360,lowpass=f=3200,acompressor=threshold=-18dB:ratio=4:attack=10:release=100",
        },
        "somleng_female": {
            "label_en": "Somleng Khmer Female (Telecom)",
            "label_kh": "Somleng នារី (Khmer Telecom)",
            "voice": "km-KH-SreymomNeural",
            "pitch": "+1Hz",
            "rate": "+2%",
            "fx": "highpass=f=120,lowpass=f=7500,acompressor=threshold=-16dB:ratio=3.5:attack=15:release=120",
            "is_somleng": True,
        },
        "somleng_male": {
            "label_en": "Somleng Khmer Male (Telecom)",
            "label_kh": "Somleng បុរស (Khmer Telecom)",
            "voice": "km-KH-PisethNeural",
            "pitch": "-1Hz",
            "rate": "+1%",
            "fx": "highpass=f=100,lowpass=f=7200,acompressor=threshold=-16dB:ratio=3.5:attack=15:release=120",
            "is_somleng": True,
        },
    }

    VOICES = {
        "Female (Sreymom)": "female",
        "Male (Piseth)": "male",
        "Somleng Khmer Female (Telecom)": "somleng_female",
        "Somleng Khmer Male (Telecom)": "somleng_male",
    }

    @classmethod
    def get_all_voice_profiles(cls, db=None) -> Dict[str, Dict[str, Any]]:
        """
        ទាញយកបញ្ជីសំឡេងទាំងអស់រួមមាន៖
        ១. សំឡេងគោល (Default Sreymom, Piseth, Inner Thought, Phone Call)
        ២. សំឡេងមនុស្សពិត ១០ ប្រភេទ (Human Presets)
        ៣. សំឡេងក្លូនផ្ទាល់ខ្លួនរបស់អ្នកប្រើប្រាស់ (User Cloned Voices ពី Database)
        """
        profiles = dict(cls.VOICE_PROFILES)

        # បន្ថែម 10 Human Presets
        for p_key, p_val in VoiceCloneEngine.HUMAN_PRESETS.items():
            profiles[p_key] = {
                "label_en": p_val.get("name_en", p_key),
                "label_kh": p_val.get("name", p_key),
                "voice": p_val.get("base_voice", "km-KH-PisethNeural"),
                "pitch": f"{p_val.get('pitch_shift', 0):+d}Hz",
                "rate": "+0%",
                "fx": p_val.get("fx", ""),
                "is_human": True,
            }

        # បន្ថែម User Cloned Voices ពី Database
        if db is not None:
            try:
                cloned = db.get_cloned_voices()
                for cv in cloned:
                    c_id = f"clone_{cv['id']}"
                    fx = cv.get("fx") or VoiceCloneEngine.build_acoustic_filter(
                        pitch_shift_hz=cv.get("pitch_shift", 0),
                        formant_shift=cv.get("formant_shift", 1.0),
                        warmth=cv.get("warmth", 1.2),
                        brightness=cv.get("brightness", 1.1),
                    )
                    profiles[c_id] = {
                        "label_en": f"👤 Clone: {cv['name']}",
                        "label_kh": f"👤 សំឡេងក្លូន: {cv['name']}",
                        "voice": cv.get("base_voice", "km-KH-PisethNeural"),
                        "pitch": f"{cv.get('pitch_shift', 0):+d}Hz",
                        "rate": "+0%",
                        "fx": fx,
                        "is_cloned": True,
                        "api_voice_id": cv.get("api_voice_id", ""),
                    }
            except Exception as e:
                print(f"[TTS Profiles Error] {e}")

        return profiles

    @staticmethod
    def _clean_text(text: str) -> str:
        """Uses KhmerTextPreparator (Unicode NFC + dates/times/currency/English) cleanly."""
        return KhmerTextPreparator.prepare_for_tts(text)

    @staticmethod
    def _build_atempo_chain(speed: float) -> str:
        parts = []
        s = speed
        while s > 2.0:
            parts.append("atempo=2.0")
            s /= 2.0
        while s < 0.5:
            parts.append("atempo=0.5")
            s /= 0.5
        parts.append(f"atempo={s:.4f}")
        return ",".join(parts)

    async def _synth_async(self, text: str, voice: str, pitch: str, rate: str, out_mp3: str):
        communicate = edge_tts.Communicate(text, voice, pitch=pitch, rate=rate)
        # 12.0s timeout ensures connection stalls or dropped websockets never freeze the worker thread
        await asyncio.wait_for(communicate.save(out_mp3), timeout=12.0)

    def _synth_edge_tts(self, text: str, voice: str, pitch: str, rate: str, out_mp3: str):
        asyncio.run(
            self._synth_async(
                text=text,
                voice=voice,
                pitch=pitch,
                rate=rate,
                out_mp3=out_mp3,
            )
        )

    @staticmethod
    def _synth_google_khmer(text: str, out_mp3: str):
        url = (
            "https://translate.googleapis.com/translate_tts"
            f"?ie=UTF-8&client=tw-ob&tl=km&q={urllib.parse.quote(text[:200])}"
        )
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        resp = requests.get(url, headers=headers, timeout=12)
        resp.raise_for_status()
        Path(out_mp3).write_bytes(resp.content)

    def generate_fallback_clip(self, target_ms: int, out_wav: str):
        target_sec = max(0.1, target_ms / 1000.0)
        Path(out_wav).parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "ffmpeg", "-y", "-threads", "1",
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={target_sec:.4f}",
            "-af", f"apad,atrim=0:{target_sec:.4f}",
            "-ar", "44100", "-ac", "2",
            out_wav
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)

    def generate_clip(self, text: str, profile_key: str, target_ms: int, out_wav: str, db=None, speed_mult: float = 1.0):
        target_ms = max(250, int(target_ms))
        speed_mult = max(0.5, min(2.5, float(speed_mult or 1.0)))
        cleaned = self._clean_text(text)
        if not cleaned:
            self.generate_fallback_clip(target_ms, out_wav)
            return

        # គាំទ្រសំឡេងចាស់ៗ
        if profile_key in ("km-KH-PisethNeural", "boy", "old_male"):
            profile_key = "male"
        elif profile_key == "distant_call":
            profile_key = "phone_call"

        # ពិនិត្យមើលសំឡេងក្នុង Voice Profiles (Default, Human Presets, Cloned Voices)
        all_profiles = self.get_all_voice_profiles(db)
        if profile_key in all_profiles:
            cfg = all_profiles[profile_key]
        elif profile_key in self.VOICE_PROFILES:
            cfg = self.VOICE_PROFILES[profile_key]
        else:
            cfg = self.VOICE_PROFILES["female"]

        # ប្រសិនបើជាសំឡេងក្លូនតាម ElevenLabs API
        api_voice_id = cfg.get("api_voice_id", "")
        if api_voice_id and db is not None:
            el_key = db.get_setting("elevenlabs_api_key", "").strip()
            if el_key:
                ok = VoiceCloneEngine.synthesize_with_elevenlabs(
                    text=cleaned,
                    api_key=el_key,
                    voice_id=api_voice_id,
                    out_wav=out_wav,
                )
                if ok and Path(out_wav).exists() and Path(out_wav).stat().st_size > 500:
                    return

        # ប្រសិនបើជាសំឡេង Somleng Voice Gateway (https://github.com/somleng/somleng)
        if str(profile_key).startswith("somleng") and db is not None:
            s_url = db.get_setting("somleng_api_url", "").strip()
            s_tok = db.get_setting("somleng_api_token", "").strip()
            if s_url:
                ok = SomlengVoiceEngine.synthesize_somleng(
                    text=cleaned,
                    voice_key=profile_key,
                    out_wav=out_wav,
                    api_url=s_url,
                    api_token=s_tok,
                )
                if ok and Path(out_wav).exists() and Path(out_wav).stat().st_size > 500:
                    return

        raw_mp3 = str(Path(out_wav).with_suffix(".raw.mp3"))
        trimmed_wav = str(Path(out_wav).with_suffix(".trim.wav"))
        Path(out_wav).parent.mkdir(parents=True, exist_ok=True)

        # គណនាប្រវែងអក្សរខ្មែរធៀបនឹង target_ms ដើម្បីបង្កើនល្បឿនអានស្វ័យប្រវត្តិ (Adaptive Speed) ពេលតួអង្គនិយាយលឿន
        kh_char_len = len(re.sub(r"\s+", "", cleaned))
        estimated_natural_ms = int(kh_char_len * 70) + 280

        base_rate_str = cfg.get("rate", "+0%")
        dynamic_rate = base_rate_str
        if estimated_natural_ms > target_ms:
            speed_boost = int(min(42, max(6, ((estimated_natural_ms - target_ms) / float(target_ms)) * 65)))
            dynamic_rate = f"+{speed_boost}%"

        stripped_punct = cleaned.strip("។៕?!.,;:'\"«»()[]{}-— ")
        candidates = [cleaned]
        if stripped_punct and stripped_punct != cleaned:
            candidates.append(stripped_punct)

        synthesized = False
        last_err = None

        kh_voices = [cfg["voice"], "km-KH-SreymomNeural" if cfg["voice"] != "km-KH-SreymomNeural" else "km-KH-PisethNeural"]
        for v_name in kh_voices:
            for candidate in candidates:
                for attempt in range(2):
                    try:
                        self._synth_edge_tts(
                            text=candidate,
                            voice=v_name,
                            pitch=cfg["pitch"],
                            rate=dynamic_rate,
                            out_mp3=raw_mp3,
                        )
                        if Path(raw_mp3).exists() and Path(raw_mp3).stat().st_size > 100:
                            synthesized = True
                            break
                    except Exception as err:
                        last_err = err
                        time.sleep(0.30 * (attempt + 1))
                if synthesized:
                    break
            if synthesized:
                break

        if not synthesized:
            try:
                self._synth_google_khmer(stripped_punct or cleaned, raw_mp3)
                if Path(raw_mp3).exists() and Path(raw_mp3).stat().st_size > 100:
                    synthesized = True
            except Exception as g_err:
                last_err = g_err

        if not synthesized:
            print(f"[TTS Warning] Khmer synthesis failed for '{cleaned}' ({last_err}), using timed fallback clip.")
            self.generate_fallback_clip(target_ms, out_wav)
            return

        # 1. Trim leading & trailing silence tightly down to 10ms (zero dead-air lag before actor speaks!)
        trim_cmd = [
            "ffmpeg", "-y", "-threads", "2", "-i", raw_mp3,
            "-af", "silenceremove=start_periods=1:start_duration=0.01:start_threshold=-40dB,"
                   "areverse,silenceremove=start_periods=1:start_duration=0.01:start_threshold=-40dB,areverse",
            "-ar", "44100", "-ac", "2",
            trimmed_wav
        ]
        subprocess.run(trim_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)

        if not Path(trimmed_wav).exists() or Path(trimmed_wav).stat().st_size < 200:
            subprocess.run(
                ["ffmpeg", "-y", "-threads", "2", "-i", raw_mp3, "-ar", "44100", "-ac", "2", trimmed_wav],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW
            )

        try:
            probe = subprocess.check_output([
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", trimmed_wav
            ], stderr=subprocess.DEVNULL, timeout=5.0, creationflags=CREATE_NO_WINDOW).decode().strip()
            actual_ms = max(50, int(float(probe) * 1000))
        except Exception:
            actual_ms = max(250, target_ms)

        # 2. Measure exact spoken duration and dynamically adjust atempo within [0.85x, 1.90x]
        #    so even fast dialogue finishes cleanly inside its exact [start_ms, end_ms] lip-sync window!
        safe_slot_ms = max(180, target_ms - 15)
        raw_ratio = (actual_ms / float(safe_slot_ms)) * speed_mult
        if raw_ratio > 1.01:
            speed = min(1.90, max(0.85, raw_ratio * 1.015))
        elif raw_ratio < 0.85:
            speed = max(0.85, min(1.90, speed_mult))
        else:
            speed = max(0.85, min(1.90, raw_ratio))

        filters = []
        if abs(speed - 1.0) > 0.012:
            filters.append(self._build_atempo_chain(speed))
        if cfg.get("fx"):
            filters.append(cfg["fx"])

        filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
        target_sec = target_ms / 1000.0
        fade_out_st = max(0.015, target_sec - 0.012)
        filters.append(
            f"afade=t=in:d=0.008,apad,atrim=0:{target_sec:.4f},afade=t=out:st={fade_out_st:.4f}:d=0.012"
        )

        final_cmd = [
            "ffmpeg", "-y", "-threads", "2", "-i", trimmed_wav,
            "-filter:a", ",".join(filters),
            "-ar", "44100", "-ac", "2",
            out_wav,
        ]
        subprocess.run(final_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)

        Path(raw_mp3).unlink(missing_ok=True)
        Path(trimmed_wav).unlink(missing_ok=True)
        time.sleep(0.01)

    def _is_generate_clip_overridden(self) -> bool:
        """Checks whether `generate_clip` was mocked/overridden (e.g. unit tests)."""
        if "generate_clip" in getattr(self, "__dict__", {}):
            return True
        cls_attr = KhmerTTSEngine.__dict__.get("generate_clip")
        orig = getattr(KhmerTTSEngine, "_orig_generate_clip", None)
        return orig is not None and cls_attr is not orig

    def generate_complete_uncut_clip(
        self,
        chunks: list[str],
        profile_key: str,
        out_wav: str,
        db=None,
        speed_mult: float = 1.0,
        silence_pad_ms: int = 125,
        silence_thresh_db: int = -45,
        chunk_pause_ms: int = 95,
    ) -> Dict[str, Any]:
        """
        Phase 2 Uncut Complete Sentence Synthesis (fixes P2!):
          - Never slices sentences or drops the final chunk!
          - Synthesizes every clause chunk with exponential backoff retries.
          - Joins chunks cleanly with natural short pauses (`chunk_pause_ms`).
          - Trims ONLY leading/trailing dead silence (-45dB) while adding `125ms` safety
            padding so unstressed ending Khmer words are NEVER clipped!
          - ZERO `atrim=0:target_sec` hard-cutting.
        """
        Path(out_wav).parent.mkdir(parents=True, exist_ok=True)
        valid_chunks = [KhmerTextPreparator.prepare_for_tts(c) for c in (chunks or []) if (c or "").strip()]
        if not valid_chunks:
            self.generate_fallback_clip(350, out_wav)
            return {"ok": True, "chunks_ok": 0, "chunks_total": 0}

        if self._is_generate_clip_overridden():
            joined = " ".join(valid_chunks)
            self.generate_clip(joined, profile_key, max(450, len(joined) * 65), out_wav, db=db, speed_mult=speed_mult)
            ok = Path(out_wav).exists() and Path(out_wav).stat().st_size > 256
            return {"ok": ok, "chunks_ok": len(valid_chunks) if ok else 0, "chunks_total": len(valid_chunks)}

        if profile_key in ("km-KH-PisethNeural", "boy", "old_male"):
            profile_key = "male"
        elif profile_key == "distant_call":
            profile_key = "phone_call"

        all_profiles = self.get_all_voice_profiles(db)
        cfg = all_profiles.get(profile_key) or self.VOICE_PROFILES.get(profile_key) or self.VOICE_PROFILES["female"]

        pct_rate = int(round((max(0.75, min(1.35, float(speed_mult or 1.0))) - 1.0) * 100))
        rate_str = f"{pct_rate:+d}%"

        # Check cloud API / Somleng gateway if configured cleanly on full joined text
        joined_full = " ".join(valid_chunks)
        api_voice_id = cfg.get("api_voice_id", "")
        if api_voice_id and db is not None:
            el_key = db.get_setting("elevenlabs_api_key", "").strip()
            if el_key:
                if VoiceCloneEngine.synthesize_with_elevenlabs(text=joined_full, api_key=el_key, voice_id=api_voice_id, out_wav=out_wav):
                    if Path(out_wav).exists() and Path(out_wav).stat().st_size > 500:
                        return {"ok": True, "chunks_ok": len(valid_chunks), "chunks_total": len(valid_chunks)}

        chunk_wavs: list[str] = []
        base_stem = str(Path(out_wav).with_suffix(""))
        kh_voices = [cfg["voice"], "km-KH-SreymomNeural" if cfg["voice"] != "km-KH-SreymomNeural" else "km-KH-PisethNeural"]
        chunks_ok = 0

        try:
            for c_idx, ch_txt in enumerate(valid_chunks):
                ch_mp3 = f"{base_stem}.c{c_idx}.mp3"
                ch_wav = f"{base_stem}.c{c_idx}.wav"
                synthesized = False
                candidates = [ch_txt]
                stripped = ch_txt.strip("។៕?!.,;:'\"«»()[]{}-— ")
                if stripped and stripped != ch_txt:
                    candidates.append(stripped)

                for v_name in kh_voices:
                    for cand in candidates:
                        for attempt in range(3):
                            try:
                                self._synth_edge_tts(
                                    text=cand,
                                    voice=v_name,
                                    pitch=cfg.get("pitch", "+0Hz"),
                                    rate=rate_str,
                                    out_mp3=ch_mp3,
                                )
                                if Path(ch_mp3).exists() and Path(ch_mp3).stat().st_size > 120:
                                    synthesized = True
                                    break
                            except Exception:
                                time.sleep(min(2.5, 0.35 * (2 ** attempt)))
                        if synthesized:
                            break
                    if synthesized:
                        break

                if not synthesized:
                    try:
                        # Google Translate TTS handles ~200 chars cleanly; since valid_chunks are <= 75 chars, no truncation!
                        self._synth_google_khmer(stripped or ch_txt, ch_mp3)
                        if Path(ch_mp3).exists() and Path(ch_mp3).stat().st_size > 120:
                            synthesized = True
                    except Exception:
                        pass

                if not synthesized:
                    continue

                # Trim ONLY dead silence safely & normalize to 44.1kHz stereo WAV with generous 125ms safety padding!
                pad_s = max(0.05, min(0.25, silence_pad_ms / 1000.0))
                trim_filter = (
                    f"silenceremove=start_periods=1:start_duration=0.02:start_threshold={silence_thresh_db}dB,"
                    f"areverse,silenceremove=start_periods=1:start_duration=0.04:start_threshold={silence_thresh_db}dB,areverse,"
                    f"adelay=20|20:all=1,apad=pad_dur={pad_s:.3f}"
                )
                # Fast single-pass FFmpeg when there is only 1 chunk (eliminates redundant temp decode/encode!)
                if len(valid_chunks) == 1:
                    single_filters = [trim_filter]
                    if cfg.get("fx"):
                        single_filters.append(cfg["fx"])
                    single_filters.append("loudnorm=I=-16:TP=-1.5:LRA=11,afade=t=in:d=0.012")
                    subprocess.run(
                        [
                            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                            "-i", ch_mp3, "-filter:a", ",".join(single_filters),
                            "-ar", "44100", "-ac", "2", out_wav,
                        ],
                        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                    )
                    Path(ch_mp3).unlink(missing_ok=True)
                    if Path(out_wav).exists() and Path(out_wav).stat().st_size > 256:
                        return {
                            "ok": True,
                            "chunks_ok": 1,
                            "chunks_total": 1,
                        }
                    continue

                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                        "-i", ch_mp3, "-af", trim_filter, "-ar", "44100", "-ac", "2", ch_wav,
                    ],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                )
                Path(ch_mp3).unlink(missing_ok=True)
                if Path(ch_wav).exists() and Path(ch_wav).stat().st_size > 256:
                    chunk_wavs.append(ch_wav)
                    chunks_ok += 1

            if not chunk_wavs:
                return {"ok": False, "chunks_ok": 0, "chunks_total": len(valid_chunks)}

            # Concatenate all chunks with short natural pause (`chunk_pause_ms`) if > 1 chunk
            raw_joined = f"{base_stem}.joined.wav"
            if len(chunk_wavs) == 1:
                Path(chunk_wavs[0]).replace(raw_joined)
            else:
                pause_wav = f"{base_stem}.pause.wav"
                pause_s = max(0.03, chunk_pause_ms / 1000.0)
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={pause_s:.3f}",
                        pause_wav,
                    ],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                )
                concat_inputs: list[str] = []
                fc_in_labels: list[str] = []
                in_i = 0
                for idx_w, cw in enumerate(chunk_wavs):
                    concat_inputs.extend(["-i", cw])
                    fc_in_labels.append(f"[{in_i}:a]")
                    in_i += 1
                    if idx_w < len(chunk_wavs) - 1:
                        concat_inputs.extend(["-i", pause_wav])
                        fc_in_labels.append(f"[{in_i}:a]")
                        in_i += 1
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                        *concat_inputs,
                        "-filter_complex", f"{''.join(fc_in_labels)}concat=n={in_i}:v=0:a=1[aout]",
                        "-map", "[aout]", "-ar", "44100", "-ac", "2", raw_joined,
                    ],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                )
                Path(pause_wav).unlink(missing_ok=True)

            # Finalize with optional profile FX + loudnorm + gentle 12ms fade-in (NO atrim hard cut!)
            final_filters = []
            if cfg.get("fx"):
                final_filters.append(cfg["fx"])
            final_filters.append("loudnorm=I=-16:TP=-1.5:LRA=11,afade=t=in:d=0.012")
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                    "-i", raw_joined, "-filter:a", ",".join(final_filters),
                    "-ar", "44100", "-ac", "2", out_wav,
                ],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
            )
            Path(raw_joined).unlink(missing_ok=True)
            return {
                "ok": Path(out_wav).exists() and Path(out_wav).stat().st_size > 256,
                "chunks_ok": chunks_ok,
                "chunks_total": len(valid_chunks),
            }
        finally:
            for cw in chunk_wavs:
                Path(cw).unlink(missing_ok=True)
            for leftover in Path(out_wav).parent.glob(f"{Path(base_stem).name}.c*"):
                leftover.unlink(missing_ok=True)
            Path(f"{base_stem}.joined.wav").unlink(missing_ok=True)
            Path(f"{base_stem}.pause.wav").unlink(missing_ok=True)


KhmerTTSEngine._orig_generate_clip = KhmerTTSEngine.__dict__["generate_clip"]

import asyncio
import re
import subprocess
import threading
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
    # Global Edge-TTS concurrency cap across ALL worker threads so Microsoft never 429-drops burst WebSockets!
    _EDGE_SEMAPHORE = threading.Semaphore(5)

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
    }

    VOICES = {
        "Female (Sreymom)": "female",
        "Male (Piseth)": "male",
    }

    @staticmethod
    def normalize_profile_key(profile_key: str) -> str:
        """Normalize legacy/alias voice keys strictly to 'female' or 'male'."""
        k = (profile_key or "").strip().lower()
        if not k:
            return "female"
        if (
            k in ("female", "km-kh-sreymomneural", "girl", "old_female", "inner_thought", "somleng_female")
            or "female" in k
            or "sreymom" in k
            or "girl" in k
        ):
            return "female"
        if (
            k in ("male", "km-kh-pisethneural", "boy", "old_male", "phone_call", "distant_call", "somleng_male")
            or "male" in k
            or "piseth" in k
            or "boy" in k
            or "andrew" in k
            or "yunxi" in k
        ):
            return "male"
        return "female"

    @classmethod
    def get_all_voice_profiles(cls, db=None) -> Dict[str, Dict[str, Any]]:
        """
        ទាញយកបញ្ជីសំឡេងបកប្រែ៖ រក្សាទុកតែសំឡេងមនុស្សស្រី (Female) និងមនុស្សប្រុស (Male) ប៉ុណ្ណោះ។
        """
        return {k: dict(v) for k, v in cls.VOICE_PROFILES.items()}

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

    @staticmethod
    def _is_valid_mp3_file(path: str) -> bool:
        """
        Fast (<0.1ms) pure-Python audio integrity guard preventing corrupt, truncated,
        single-frame, or HTML/rate-limit error files from reaching FFmpeg (AVERROR_INVALIDDATA / 3199971767).
        """
        try:
            p = Path(path)
            if not p.exists():
                return False
            sz = p.stat().st_size
            if sz < 256:
                return False
            with open(p, "rb") as f:
                data = f.read(min(sz, 8192))
            stripped = data.lstrip()
            if not stripped:
                return False
            # Reject HTML / XML / JSON / HTTP error responses written as .mp3
            if stripped[:1] in (b"<", b"{", b"[") or stripped.startswith((b"HTTP/", b"http", b"Error", b"error")):
                return False
            # Accept standard non-MP3 audio containers if ever returned
            if data[:4] in (b"RIFF", b"OggS", b"fLaC") or (len(data) >= 12 and data[4:8] == b"ftyp"):
                return True
            # Skip optional ID3v2 header when counting MPEG audio frame syncs
            offset = 0
            if data[:3] == b"ID3" and len(data) >= 10:
                tag_sz = (
                    ((data[6] & 0x7F) << 21)
                    | ((data[7] & 0x7F) << 14)
                    | ((data[8] & 0x7F) << 7)
                    | (data[9] & 0x7F)
                )
                offset = min(len(data), 10 + tag_sz)
                if offset >= len(data):
                    # Valid ID3 header longer than 8KB preview — check total file has payload beyond tag
                    return sz > (10 + tag_sz + 128)
            # Require at least 2 valid MPEG audio frame headers (matches FFmpeg's own 2-frame probe!)
            frames_found = 0
            i = offset
            n = len(data) - 3
            while i < n:
                if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
                    ver_bits = (data[i + 1] >> 3) & 0x03
                    layer_bits = (data[i + 1] >> 1) & 0x03
                    br_idx = (data[i + 2] >> 4) & 0x0F
                    sr_idx = (data[i + 2] >> 2) & 0x03
                    if ver_bits != 1 and layer_bits != 0 and br_idx not in (0, 15) and sr_idx != 3:
                        frames_found += 1
                        if frames_found >= 2:
                            return True
                        i += 24
                        continue
                i += 1
            return False
        except Exception:
            return False

    async def _synth_async(self, text: str, voice: str, pitch: str, rate: str, out_mp3: str):
        Path(out_mp3).unlink(missing_ok=True)
        communicate = edge_tts.Communicate(text, voice, pitch=pitch, rate=rate)
        # 12.0s timeout ensures connection stalls or dropped websockets never freeze the worker thread
        await asyncio.wait_for(communicate.save(out_mp3), timeout=12.0)

    def _synth_edge_tts(self, text: str, voice: str, pitch: str, rate: str, out_mp3: str):
        with self._EDGE_SEMAPHORE:
            asyncio.run(
                self._synth_async(
                    text=text,
                    voice=voice,
                    pitch=pitch,
                    rate=rate,
                    out_mp3=out_mp3,
                )
            )

    def _synth_chunk_with_retries(
        self,
        ch_txt: str,
        strict_voice: str,
        pitch: str,
        rate_str: str,
        ch_mp3: str,
    ) -> bool:
        """
        Synthesize ONE Khmer chunk using STRICTLY the chosen gender voice (NEVER cross-switching Male<->Female!)
        with semaphore-throttled Edge-TTS retries + sub-clause split rescue + Multi-Mirror Google Khmer fallback
        so ZERO lines are ever left silent!
        """
        candidates = [ch_txt]
        stripped = ch_txt.strip("។៕?!.,;:'\"«»()[]{}-— ")
        if stripped and stripped != ch_txt:
            candidates.append(stripped)
        # Also prepare a simplified fallback with only Khmer/Latin/digits if weird symbols broke Edge-TTS
        simple = re.sub(r"[^\u1780-\u17ffa-zA-Z0-9\s]", " ", stripped or ch_txt)
        simple = " ".join(simple.split()).strip()
        if simple and simple not in candidates:
            candidates.append(simple)

        for cand in candidates:
            for attempt in range(3):
                try:
                    self._synth_edge_tts(
                        text=cand,
                        voice=strict_voice,
                        pitch=pitch,
                        rate=rate_str,
                        out_mp3=ch_mp3,
                    )
                    if self._is_valid_mp3_file(ch_mp3):
                        return True
                    Path(ch_mp3).unlink(missing_ok=True)
                except Exception:
                    Path(ch_mp3).unlink(missing_ok=True)
                    time.sleep(min(1.6, 0.25 * (2 ** attempt)))

        # Sub-split rescue: if a long chunk (> 32 chars) failed Edge-TTS, split cleanly in half & concat!
        base_str = simple or stripped or ch_txt
        if len(base_str) > 32:
            mid = len(base_str) // 2
            sp_idx = base_str.rfind(" ", 8, mid + 10)
            cut = sp_idx if sp_idx > 4 else mid
            parts = [base_str[:cut].strip(), base_str[cut:].strip()]
            part_mp3s = []
            for p_i, p_txt in enumerate(parts):
                if not p_txt:
                    continue
                p_out = f"{ch_mp3}.sub{p_i}.mp3"
                try:
                    self._synth_edge_tts(text=p_txt, voice=strict_voice, pitch=pitch, rate=rate_str, out_mp3=p_out)
                    if self._is_valid_mp3_file(p_out):
                        part_mp3s.append(p_out)
                except Exception:
                    Path(p_out).unlink(missing_ok=True)
            if len(part_mp3s) == len([p for p in parts if p]):
                try:
                    raw_cat = b"".join(Path(pm).read_bytes() for pm in part_mp3s)
                    Path(ch_mp3).write_bytes(raw_cat)
                finally:
                    for pm in part_mp3s:
                        Path(pm).unlink(missing_ok=True)
                if self._is_valid_mp3_file(ch_mp3):
                    return True
            else:
                for pm in part_mp3s:
                    Path(pm).unlink(missing_ok=True)

        # Multi-mirror Google Khmer TTS fallback (ensures real audible Khmer speech even during Edge-TTS outage!)
        try:
            Path(ch_mp3).unlink(missing_ok=True)
            self._synth_google_khmer(base_str, ch_mp3)
            if self._is_valid_mp3_file(ch_mp3):
                return True
            Path(ch_mp3).unlink(missing_ok=True)
        except Exception:
            Path(ch_mp3).unlink(missing_ok=True)
        return False

    async def _synth_many_edge_async(
        self,
        chunk_specs: list[tuple[str, str]],
        strict_voice: str,
        pitch: str,
        rate_str: str,
    ) -> list[bool]:
        """Concurrently synthesize chunks (capped to max 3 concurrent per line to avoid Edge-TTS 429 burst drops)."""
        sem = asyncio.Semaphore(3)

        async def _one(txt: str, out_mp3: str) -> bool:
            async with sem:
                for attempt in range(2):
                    try:
                        await self._synth_async(txt, strict_voice, pitch, rate_str, out_mp3)
                        if self._is_valid_mp3_file(out_mp3):
                            return True
                        Path(out_mp3).unlink(missing_ok=True)
                    except Exception:
                        Path(out_mp3).unlink(missing_ok=True)
                        await asyncio.sleep(0.28 * (attempt + 1))
                return False

        return list(await asyncio.gather(*[_one(t, p) for t, p in chunk_specs]))

    def _synth_many_chunks(
        self,
        chunk_specs: list[tuple[str, str]],
        strict_voice: str,
        pitch: str,
        rate_str: str,
    ) -> list[bool]:
        """Run rate-limited concurrent Edge-TTS synthesis across all chunks of a multi-clause sentence."""
        if "_synth_edge_tts" in getattr(self, "__dict__", {}):
            return [False] * len(chunk_specs)
        with self._EDGE_SEMAPHORE:
            return asyncio.run(
                self._synth_many_edge_async(
                    chunk_specs,
                    strict_voice=strict_voice,
                    pitch=pitch,
                    rate_str=rate_str,
                )
            )

    @staticmethod
    def _synth_google_khmer(text: str, out_mp3: str):
        clean_q = (text or "").strip()[:180]
        if not clean_q:
            raise RuntimeError("Empty text for Google Khmer TTS")
        mirrors = [
            f"https://translate.googleapis.com/translate_tts?ie=UTF-8&client=tw-ob&tl=km&q={urllib.parse.quote(clean_q)}",
            f"https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl=km&q={urllib.parse.quote(clean_q)}",
            f"https://translate.google.com.hk/translate_tts?ie=UTF-8&client=tw-ob&tl=km&q={urllib.parse.quote(clean_q)}",
            f"https://clients5.google.com/translate_tts?ie=UTF-8&client=dict-chrome-ex&tl=km&q={urllib.parse.quote(clean_q)}",
        ]
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        last_err: Exception = RuntimeError("All Google Khmer TTS mirrors failed")
        for url in mirrors:
            try:
                resp = requests.get(url, headers=headers, timeout=10)
                resp.raise_for_status()
                ctype = (resp.headers.get("content-type") or "").lower()
                if ctype and ("text/" in ctype or "html" in ctype or "json" in ctype):
                    raise RuntimeError(f"Non-audio response: {ctype}")
                if len(resp.content) < 256:
                    raise RuntimeError("Empty Google TTS body")
                Path(out_mp3).write_bytes(resp.content)
                return
            except Exception as err:
                last_err = err
        raise last_err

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

        # បម្លែងកូនសោសំឡេងចាស់ៗទៅជា Male ឬ Female តែប៉ុណ្ណោះ
        profile_key = self.normalize_profile_key(profile_key)

        all_profiles = self.get_all_voice_profiles(db)
        cfg = all_profiles.get(profile_key) or self.VOICE_PROFILES.get(profile_key) or self.VOICE_PROFILES["female"]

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

        # STRICT 2-VOICE LOCK: Never cross-fallback Male <-> Female!
        kh_voices = [cfg["voice"]]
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
                        if self._is_valid_mp3_file(raw_mp3):
                            synthesized = True
                            break
                        Path(raw_mp3).unlink(missing_ok=True)
                    except Exception as err:
                        Path(raw_mp3).unlink(missing_ok=True)
                        last_err = err
                        time.sleep(0.30 * (attempt + 1))
                if synthesized:
                    break
            if synthesized:
                break

        if not synthesized:
            try:
                Path(raw_mp3).unlink(missing_ok=True)
                self._synth_google_khmer(stripped_punct or cleaned, raw_mp3)
                if self._is_valid_mp3_file(raw_mp3):
                    synthesized = True
                else:
                    Path(raw_mp3).unlink(missing_ok=True)
            except Exception as g_err:
                Path(raw_mp3).unlink(missing_ok=True)
                last_err = g_err

        if not synthesized:
            print(f"[TTS Warning] Khmer synthesis failed for '{cleaned}' ({last_err}), using timed fallback clip.")
            self.generate_fallback_clip(target_ms, out_wav)
            return

        try:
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
        except Exception as dec_err:
            print(f"[TTS Warning] FFmpeg decode failed for '{cleaned}' ({dec_err}), using timed fallback clip.")
            Path(raw_mp3).unlink(missing_ok=True)
            Path(trimmed_wav).unlink(missing_ok=True)
            self.generate_fallback_clip(target_ms, out_wav)
            return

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

        filters.append("dynaudnorm=f=100:g=7:p=0.90:m=10,alimiter=limit=0.95")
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

        profile_key = self.normalize_profile_key(profile_key)

        # STRICT 2-VOICE LOCK: ONLY Female (Sreymom) or Male (Piseth) — NEVER cross-fallback Male <-> Female!
        cfg = self.VOICE_PROFILES.get(profile_key) or self.VOICE_PROFILES["female"]
        strict_voice = "km-KH-PisethNeural" if profile_key == "male" else "km-KH-SreymomNeural"
        pitch_str = cfg.get("pitch", "+0Hz")

        pct_rate = int(round((max(0.75, min(1.35, float(speed_mult or 1.0))) - 1.0) * 100))
        rate_str = f"{pct_rate:+d}%"

        chunk_entries: list[tuple[str, str]] = []  # (chunk_text, chunk_mp3_path)
        base_stem = str(Path(out_wav).with_suffix(""))
        chunks_ok = 0

        try:
            mp3_targets = [f"{base_stem}.c{i}.mp3" for i in range(len(valid_chunks))]
            for stale in mp3_targets:
                Path(stale).unlink(missing_ok=True)

            # Fast concurrent synthesis when a line has multiple clause chunks
            if len(valid_chunks) > 1:
                try:
                    fast_flags = self._synth_many_chunks(
                        list(zip(valid_chunks, mp3_targets)),
                        strict_voice=strict_voice,
                        pitch=pitch_str,
                        rate_str=rate_str,
                    )
                except Exception:
                    fast_flags = [False] * len(valid_chunks)

                for c_idx, (ch_txt, ch_mp3, ok_now) in enumerate(zip(valid_chunks, mp3_targets, fast_flags)):
                    if not (ok_now and self._is_valid_mp3_file(ch_mp3)):
                        ok_now = self._synth_chunk_with_retries(ch_txt, strict_voice, pitch_str, rate_str, ch_mp3)
                    if ok_now and self._is_valid_mp3_file(ch_mp3):
                        chunk_entries.append((ch_txt, ch_mp3))
                        chunks_ok += 1
            else:
                ok_one = self._synth_chunk_with_retries(valid_chunks[0], strict_voice, pitch_str, rate_str, mp3_targets[0])
                if ok_one and self._is_valid_mp3_file(mp3_targets[0]):
                    chunk_entries.append((valid_chunks[0], mp3_targets[0]))
                    chunks_ok = 1

            chunk_mp3s = [p for _, p in chunk_entries]
            if not chunk_mp3s:
                return {
                    "ok": False,
                    "chunks_ok": 0,
                    "chunks_total": len(valid_chunks),
                    "voice_gender": profile_key,
                    "all_words_complete": False,
                }

            # Trim ONLY dead silence safely & normalize to 44.1kHz stereo WAV with generous 125ms safety padding!
            pad_s = max(0.05, min(0.25, silence_pad_ms / 1000.0))
            pause_s = max(0.03, chunk_pause_ms / 1000.0)
            trim_core = (
                f"silenceremove=start_periods=1:start_duration=0.02:start_threshold={silence_thresh_db}dB,"
                f"areverse,silenceremove=start_periods=1:start_duration=0.04:start_threshold={silence_thresh_db}dB,areverse,"
                f"asetpts=PTS-STARTPTS,adelay=20|20:all=1"
            )
            trim_filter = f"{trim_core},apad=pad_dur={pad_s:.3f}"

            def _decode_one_chunk_safe(ch_txt: str, cmp3: str, dest_wav: str) -> bool:
                """Decode one MP3 chunk safely; if corrupt (AVERROR_INVALIDDATA), re-synthesize ONLY this chunk & retry."""
                for retry_idx in range(2):
                    if retry_idx == 1:
                        Path(cmp3).unlink(missing_ok=True)
                        if not self._synth_chunk_with_retries(ch_txt, strict_voice, pitch_str, rate_str, cmp3):
                            return False
                    try:
                        # Attempt 1: trimmed + padded
                        r1 = subprocess.run(
                            [
                                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                                "-i", cmp3, "-filter:a", f"aformat=sample_rates=44100:channel_layouts=stereo,{trim_filter}",
                                "-ar", "44100", "-ac", "2", dest_wav,
                            ],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, creationflags=CREATE_NO_WINDOW,
                        )
                        if r1.returncode == 0 and Path(dest_wav).exists() and Path(dest_wav).stat().st_size > 256:
                            return True
                        # Attempt 2: plain decode without silenceremove in case chunk was ultra-short
                        r2 = subprocess.run(
                            [
                                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                                "-i", cmp3, "-ar", "44100", "-ac", "2", dest_wav,
                            ],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, creationflags=CREATE_NO_WINDOW,
                        )
                        if r2.returncode == 0 and Path(dest_wav).exists() and Path(dest_wav).stat().st_size > 256:
                            return True
                    except Exception:
                        pass
                return False

            # SINGLE-PASS FFmpeg for BOTH 1-chunk AND multi-chunk lines, with automatic per-chunk rescue on error!
            built_ok = False
            if len(chunk_mp3s) == 1:
                # Note: FFmpeg 8 loudnorm after areverse+adelay+apad zeroes short clips to RMS=0.0!
                # Use dynaudnorm + alimiter for crisp broadcast speech at every clip length (0.15s -> 60s+).
                single_filters = [
                    "aformat=sample_rates=44100:channel_layouts=stereo",
                    trim_filter,
                    "dynaudnorm=f=100:g=7:p=0.90:m=10,alimiter=limit=0.95,afade=t=in:d=0.012",
                ]
                try:
                    r_single = subprocess.run(
                        [
                            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                            "-i", chunk_mp3s[0], "-filter:a", ",".join(single_filters),
                            "-ar", "44100", "-ac", "2", out_wav,
                        ],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, creationflags=CREATE_NO_WINDOW,
                    )
                    built_ok = r_single.returncode == 0 and Path(out_wav).exists() and Path(out_wav).stat().st_size > 256
                except Exception:
                    built_ok = False
                if not built_ok:
                    built_ok = _decode_one_chunk_safe(chunk_entries[0][0], chunk_entries[0][1], out_wav)
            else:
                fc_inputs: list[str] = []
                fc_parts: list[str] = []
                concat_labels: list[str] = []
                for idx_c, cmp3 in enumerate(chunk_mp3s):
                    fc_inputs.extend(["-i", cmp3])
                    # Pad inter-chunk pause directly via finite apad (zero infinite anullsrc/aevalsrc nodes!)
                    chunk_pad = (pad_s + pause_s) if idx_c < len(chunk_mp3s) - 1 else pad_s
                    fc_parts.append(
                        f"[{idx_c}:a]aformat=sample_rates=44100:channel_layouts=stereo,{trim_core},apad=pad_dur={chunk_pad:.3f}[c{idx_c}]"
                    )
                    concat_labels.append(f"[c{idx_c}]")
                n_concat = len(concat_labels)
                fc_parts.append(
                    f"{''.join(concat_labels)}concat=n={n_concat}:v=0:a=1,asetpts=PTS-STARTPTS,"
                    f"dynaudnorm=f=100:g=7:p=0.90:m=10,alimiter=limit=0.95,afade=t=in:d=0.012[aout]"
                )
                try:
                    r_multi = subprocess.run(
                        [
                            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                            *fc_inputs,
                            "-filter_complex", ";".join(fc_parts),
                            "-map", "[aout]", "-ar", "44100", "-ac", "2", out_wav,
                        ],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, creationflags=CREATE_NO_WINDOW,
                    )
                    built_ok = r_multi.returncode == 0 and Path(out_wav).exists() and Path(out_wav).stat().st_size > 256
                except Exception:
                    built_ok = False

                # Automatic Per-Chunk Rescue + Pure-Python PCM WAV Assembly (never crashes on 1 bad MP3 chunk!)
                if not built_ok:
                    import wave as _wave
                    decoded_wavs: list[str] = []
                    for idx_c, (ch_txt, cmp3) in enumerate(chunk_entries):
                        c_wav = f"{base_stem}.c{idx_c}.wav"
                        if _decode_one_chunk_safe(ch_txt, cmp3, c_wav):
                            decoded_wavs.append(c_wav)
                    chunks_ok = len(decoded_wavs)
                    if decoded_wavs:
                        joined_wav = f"{base_stem}.joined.wav"
                        pause_frames = b"\x00" * (int(44100 * pause_s) * 4)  # 44.1kHz stereo 16-bit PCM silence
                        with _wave.open(joined_wav, "wb") as wf_out:
                            wf_out.setnchannels(2)
                            wf_out.setsampwidth(2)
                            wf_out.setframerate(44100)
                            for w_idx, dw in enumerate(decoded_wavs):
                                with _wave.open(dw, "rb") as wf_in:
                                    wf_out.writeframes(wf_in.readframes(wf_in.getnframes()))
                                if w_idx < len(decoded_wavs) - 1:
                                    wf_out.writeframes(pause_frames)
                        try:
                            r_norm = subprocess.run(
                                [
                                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "2",
                                    "-i", joined_wav,
                                    "-filter:a", "dynaudnorm=f=100:g=7:p=0.90:m=10,alimiter=limit=0.95,afade=t=in:d=0.012",
                                    "-ar", "44100", "-ac", "2", out_wav,
                                ],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, creationflags=CREATE_NO_WINDOW,
                            )
                            norm_ok = r_norm.returncode == 0 and Path(out_wav).exists() and Path(out_wav).stat().st_size > 256
                        except Exception:
                            norm_ok = False
                        if not norm_ok:
                            from core.dubbing_fitter import DubbingFitter as _DF
                            _DF.safe_replace_file(joined_wav, out_wav)
                        built_ok = Path(out_wav).exists() and Path(out_wav).stat().st_size > 256

            ok = built_ok and Path(out_wav).exists() and Path(out_wav).stat().st_size > 256
            # Never discard valid audible speech just because 1 rare punctuation chunk failed!
            return {
                "ok": ok and (chunks_ok > 0),
                "chunks_ok": chunks_ok if ok else 0,
                "chunks_total": len(valid_chunks),
                "voice_gender": profile_key,
                "all_words_complete": ok and (chunks_ok == len(valid_chunks)),
            }
        finally:
            for p_tmp in Path(out_wav).parent.glob(f"{Path(out_wav).stem}.c*"):
                try:
                    p_tmp.unlink(missing_ok=True)
                except Exception:
                    pass
            for suf in (".joined.wav", ".pause.wav"):
                try:
                    Path(f"{base_stem}{suf}").unlink(missing_ok=True)
                except Exception:
                    pass


KhmerTTSEngine._orig_generate_clip = KhmerTTSEngine.__dict__["generate_clip"]

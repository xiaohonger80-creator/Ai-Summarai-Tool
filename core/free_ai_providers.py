# -*- coding: utf-8 -*-
"""
core/free_ai_providers.py
Unified Free AI API Registry, Official Get-Key Links, Workflow Links & Zero-Key Router.

Makes ALL AI features work without paid subscriptions:
  1. Zero-Key Pollinations Free AI (`https://text.pollinations.ai/openai`) — supports JSON,
     Multi-Pass Story Bible, Pass 1/Pass 2/Critic, Recap Writer, Shorten Fit & Social Captions.
  2. Built-in Google-Free Multi-Mirror Translate (`google-free` / Lingva / MyMemory).
  3. Free-Tier API Key Providers with instant preset URLs & 1-click links:
     - Google AI Studio (Gemini 2.5 Flash) -> https://aistudio.google.com/apikey
     - Groq Cloud (Llama 3.3 70B / Qwen3) -> https://console.groq.com/keys
     - OpenRouter (:free models)            -> https://openrouter.ai/keys
     - Cerebras Cloud (Ultra-fast Llama)   -> https://cloud.cerebras.ai/
     - Ollama Local (100% Offline)         -> https://ollama.com/download
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import requests


FREE_AI_PROVIDERS: List[Dict[str, Any]] = [
    {
        "id": "built-in-smart",
        "name": "✨ Built-In Free Smart AI (Auto: Ollama + Free LLM + 7 Mirrors + 5 Experts)",
        "short_name": "Built-In Smart AI",
        "base_url": "built-in-smart",
        "default_model": "built-in-smart",
        "models": ["built-in-smart", "openai", "qwen-coder", "mistral"],
        "requires_key": False,
        "signup_url": "https://pollinations.ai/",
        "docs_url": "https://github.com/xiaohonger80-creator/Ai-Summarai-Tool/releases",
        "badge": "BUILT-IN 0-KEY",
        "description": "100% Free Built-In Smart Ensemble: Auto-routes Local Ollama -> Pollinations Free LLM -> 7 Free Mirrors + 5 Experts.",
    },
    {
        "id": "pollinations-free",
        "name": "🌸 Pollinations AI (100% Free LLM — No API Key Needed)",
        "short_name": "Pollinations Free AI",
        "base_url": "https://text.pollinations.ai/openai",
        "default_model": "openai",
        "models": ["openai", "openai-fast", "qwen-coder", "mistral"],
        "requires_key": False,
        "signup_url": "https://pollinations.ai/",
        "docs_url": "https://github.com/pollinations/pollinations/blob/master/APIDOCS.md",
        "badge": "0-KEY ALL FEATURES",
        "description": "Free keyless OpenAI-compatible AI powering Multi-Pass Translation, Critic QA, Story Recap, Shorten Fit & Social Hooks.",
    },
    {
        "id": "google-free",
        "name": "🌐 Google-Free + 4 Mirrors (Instant Free — No API Key Needed)",
        "short_name": "Google-Free Mirrors",
        "base_url": "google-free",
        "default_model": "google-free",
        "models": ["google-free"],
        "requires_key": False,
        "signup_url": "https://aistudio.google.com/apikey",
        "docs_url": "https://ai.google.dev/gemini-api/docs",
        "badge": "INSTANT FREE",
        "description": "Fast multi-mirror free translation + spoken Khmer slang/pronoun localization offline guard.",
    },
    {
        "id": "gemini-free",
        "name": "⚡ Google Gemini (Free AI Studio Key — Best ZH->KH Drama)",
        "short_name": "Google Gemini Free",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": "gemini-2.5-flash",
        "models": ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"],
        "requires_key": True,
        "signup_url": "https://aistudio.google.com/apikey",
        "docs_url": "https://ai.google.dev/pricing",
        "badge": "FREE KEY",
        "description": "Free tier quota from Google AI Studio; highest nuance for Chinese-to-Khmer Multi-Pass + Audio STT QA.",
    },
    {
        "id": "groq-free",
        "name": "🚀 Groq Cloud (Free Ultra-Fast Llama / Qwen Key)",
        "short_name": "Groq Free",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.3-70b-versatile",
        "models": ["llama-3.3-70b-versatile", "qwen/qwen3-32b", "llama-3.1-8b-instant"],
        "requires_key": True,
        "signup_url": "https://console.groq.com/keys",
        "docs_url": "https://console.groq.com/docs/quickstart",
        "badge": "FREE KEY",
        "description": "Ultra-low latency LPU inference free tier for rapid multi-pass batch translation & recap scripts.",
    },
    {
        "id": "openrouter-free",
        "name": "🌐 OpenRouter (:free Models Free Tier Key)",
        "short_name": "OpenRouter :free",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "meta-llama/llama-3.3-70b-instruct:free",
        "models": [
            "meta-llama/llama-3.3-70b-instruct:free",
            "qwen/qwen3-235b-a22b:free",
            "google/gemma-3-27b-it:free",
        ],
        "requires_key": True,
        "signup_url": "https://openrouter.ai/keys",
        "docs_url": "https://openrouter.ai/models?max_price=0",
        "badge": "FREE TIER",
        "description": "Single key accessing dozens of zero-cost :free models including Qwen3, Llama 3.3 & Gemma 3.",
    },
    {
        "id": "cerebras-free",
        "name": "⚡ Cerebras Inference (Free Fast API Key)",
        "short_name": "Cerebras Free",
        "base_url": "https://api.cerebras.ai/v1",
        "default_model": "llama-3.3-70b",
        "models": ["llama-3.3-70b", "qwen-3-32b"],
        "requires_key": True,
        "signup_url": "https://cloud.cerebras.ai/",
        "docs_url": "https://inference-docs.cerebras.ai/",
        "badge": "FREE KEY",
        "description": "High-speed free tier inference API compatible with OpenAI chat completions.",
    },
    {
        "id": "ollama-local",
        "name": "🦙 Ollama Local AI (100% Free & Private Offline)",
        "short_name": "Ollama Offline",
        "base_url": "http://localhost:11434/v1",
        "default_model": "qwen2.5:7b",
        "models": ["qwen2.5:7b", "qwen2.5:3b", "qwen2.5:14b", "gemma2:9b"],
        "requires_key": False,
        "signup_url": "https://ollama.com/download",
        "docs_url": "https://ollama.com/library/qwen2.5",
        "badge": "OFFLINE FREE",
        "description": "Runs locally on your PC GPU/CPU with zero internet required and zero rate limits.",
    },
]

TOOL_LINKS: List[Dict[str, str]] = [
    {
        "title": "🔑 Get Free Google Gemini Key",
        "url": "https://aistudio.google.com/apikey",
        "desc": "Google AI Studio free tier API key for Gemini 2.5 Flash (Multi-Pass & Audio QA).",
    },
    {
        "title": "🚀 Get Free Groq API Key",
        "url": "https://console.groq.com/keys",
        "desc": "Fast free API key for Llama 3.3 70B & Qwen3.",
    },
    {
        "title": "🌐 Get Free OpenRouter (:free) Key",
        "url": "https://openrouter.ai/keys",
        "desc": "Access free Qwen, Gemma & Llama models via one unified key.",
    },
    {
        "title": "🌸 Pollinations Free AI (No Key)",
        "url": "https://pollinations.ai/",
        "desc": "Zero-key free AI endpoint used automatically when no cloud key is set.",
    },
    {
        "title": "🦙 Download Ollama (Local Offline AI)",
        "url": "https://ollama.com/download",
        "desc": "Run Qwen2.5 / Gemma2 100% offline on your own PC.",
    },
    {
        "title": "📘 Project Releases & Updates (GitHub)",
        "url": "https://github.com/xiaohonger80-creator/Ai-Summarai-Tool/releases",
        "desc": "Check latest releases, changelog, and desktop installers.",
    },
]

TOOL_WORKFLOW_STEPS: List[Dict[str, str]] = [
    {"step": "01", "key": "input", "title": "1. Load Video & FFprobe Inspect", "detail": "Open MP4/MKV/MOV or URL and probe exact resolution, FPS, rotation & audio stream."},
    {"step": "02", "key": "scan", "title": "2. Complete Speech Scan (00:00→End) + VAD Clean", "detail": "Scan all dialogue start-to-end with gap recovery & Whisper VAD, then clean & merge fragments."},
    {"step": "03", "key": "translate", "title": "3. Story Analyst + 5 Built-In ZH→KH Experts", "detail": "Assemble Whole-Story Plot + Glossary -> 5 Experts translate & QA without straying off-topic."},
    {"step": "04", "key": "dub", "title": "4. Grapheme Fit + Complete Khmer TTS", "detail": "True Khmer grapheme cluster CPS fit + Female/Male Edge-TTS + STT Verification."},
    {"step": "05", "key": "fx", "title": "5. RenderSpec Preview=Export (ASS + 48kHz)", "detail": "Unified % RenderSpec, libass+HarfBuzz ASS, 48kHz loudnorm audio & Exact Frame Preview."},
    {"step": "06", "key": "export", "title": "6. Export v2 + Parity Check (SSIM >= 0.98)", "detail": "HW probe / fast_lowend single-pass or chunked resume + automatic SSIM parity report."},
]


def get_free_provider(provider_id: str) -> Optional[Dict[str, Any]]:
    pid = (provider_id or "").strip().lower()
    for p in FREE_AI_PROVIDERS:
        if p["id"] == pid or pid in p["name"].lower() or pid == p["base_url"].lower():
            return p
    return None


def detect_provider_for_key(api_key: str, base_url: str = "", model: str = "") -> Dict[str, Any]:
    """Auto-detects the appropriate provider preset from key prefix, URL, or model name."""
    k = (api_key or "").strip()
    u = (base_url or "").strip().lower()
    m = (model or "").strip().lower()

    if "built-in" in u or "built-in" in m:
        return get_free_provider("built-in-smart") or FREE_AI_PROVIDERS[0]
    if "pollinations" in u or "pollinations" in m or m == "free-ai":
        return get_free_provider("pollinations-free") or FREE_AI_PROVIDERS[1]
    if u == "google-free" or m == "google-free":
        return get_free_provider("google-free") or FREE_AI_PROVIDERS[2]
    if "localhost:11434" in u or "127.0.0.1:11434" in u or m.startswith(("qwen2.5", "gemma2", "llama3.2")):
        return get_free_provider("ollama-local") or FREE_AI_PROVIDERS[-1]
    if k.startswith("AIza") or k.startswith("AQ.") or "googleapis.com" in u or "gemini" in m:
        return get_free_provider("gemini-free") or FREE_AI_PROVIDERS[2]
    if k.startswith("gsk_") or "groq.com" in u:
        return get_free_provider("groq-free") or FREE_AI_PROVIDERS[3]
    if k.startswith("sk-or-") or "openrouter.ai" in u or ":free" in m:
        return get_free_provider("openrouter-free") or FREE_AI_PROVIDERS[4]
    if "cerebras.ai" in u:
        return get_free_provider("cerebras-free") or FREE_AI_PROVIDERS[5]
    if not k:
        return get_free_provider("pollinations-free") or FREE_AI_PROVIDERS[0]
    return {
        "id": "custom",
        "name": "Custom OpenAI-Compatible Endpoint",
        "base_url": base_url or "https://api.openai.com/v1",
        "default_model": model or "gpt-4o-mini",
        "requires_key": True,
        "signup_url": "",
        "docs_url": "",
    }


class FreeAIRouter:
    """
    Shared HTTP connection-pooled router supporting zero-key Free AI (`text.pollinations.ai`)
    as well as Groq, OpenRouter (`:free`), Cerebras, Gemini OpenAI/REST, and Ollama.
    """

    _session: Optional[requests.Session] = None
    _pollinations_cooldown_until: float = 0.0
    _ollama_probe_cache: Tuple[float, Optional[str]] = (0.0, None)

    @classmethod
    def detect_local_ollama_model(cls, ollama_base: str = "http://localhost:11434") -> Optional[str]:
        """Fast cached check for a running offline Ollama server & preferred ZH->KH model."""
        now = time.monotonic()
        if now - cls._ollama_probe_cache[0] < 15.0:
            return cls._ollama_probe_cache[1]
        chosen: Optional[str] = None
        try:
            r = cls.session().get(f"{ollama_base.rstrip('/')}/api/tags", timeout=0.9)
            if r.status_code == 200:
                models = [str(m.get("name") or "").strip() for m in r.json().get("models", []) if m.get("name")]
                for pref in ("qwen2.5:14b", "qwen2.5:7b", "qwen2.5:3b", "gemma2:9b", "llama3.2:3b"):
                    hit = next((nm for nm in models if pref in nm.lower()), None)
                    if hit:
                        chosen = hit
                        break
                if not chosen and models:
                    chosen = models[0]
        except Exception:
            chosen = None
        cls._ollama_probe_cache = (now, chosen)
        return chosen

    @classmethod
    def session(cls) -> requests.Session:
        if cls._session is None:
            cls._session = requests.Session()
        return cls._session

    @staticmethod
    def extract_json_from_text(raw_text: str) -> Any:
        if not raw_text:
            return None
        cleaned = str(raw_text).strip()
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()
        try:
            return json.loads(cleaned)
        except Exception:
            pass
        for opener, closer in (("{", "}"), ("[", "]")):
            i0 = cleaned.find(opener)
            i1 = cleaned.rfind(closer)
            if i0 >= 0 and i1 > i0:
                try:
                    return json.loads(cleaned[i0 : i1 + 1])
                except Exception:
                    continue
        return None

    @classmethod
    def _is_network_blocked_recently(cls) -> bool:
        return time.monotonic() < cls._pollinations_cooldown_until

    @classmethod
    def _mark_network_cooldown(cls, seconds: float = 20.0) -> None:
        cls._pollinations_cooldown_until = time.monotonic() + max(5.0, seconds)

    @classmethod
    def call_pollinations_free(
        cls,
        messages: List[Dict[str, str]],
        model: str = "openai",
        json_mode: bool = False,
        temperature: float = 0.25,
        timeout: int = 18,
    ) -> Tuple[str, str]:
        """
        Calls Pollinations Zero-Key AI API cleanly (`text.pollinations.ai/openai` -> plain POST fallback).
        Returns `(content_text, provider_tag)` or `("", "")` if offline/unreachable.
        """
        if cls._is_network_blocked_recently():
            return "", ""

        clean_model = model if model in ("openai", "openai-fast", "qwen-coder", "mistral", "gemini", "searchgpt") else "openai"
        headers = {"Content-Type": "application/json", "User-Agent": "AiSummarai/1.8"}
        payload: Dict[str, Any] = {
            "model": clean_model,
            "messages": messages,
            "temperature": temperature,
            "seed": 42,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        req_timeout = (3.5, max(5, int(timeout)))
        try:
            resp = cls.session().post(
                "https://text.pollinations.ai/openai",
                json=payload,
                headers=headers,
                timeout=req_timeout,
            )
            if resp.status_code == 200:
                data = resp.json()
                txt = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
                if txt and txt.strip():
                    return txt.strip(), f"pollinations:{clean_model}"
        except requests.exceptions.RequestException:
            cls._mark_network_cooldown(18.0)
            return "", ""
        except Exception:
            pass

        # Fallback: direct Pollinations POST text body
        try:
            joined = "\n\n".join(f"{m.get('role', 'user').upper()}: {m.get('content', '')}" for m in messages)
            r2 = cls.session().post(
                "https://text.pollinations.ai/",
                json={"messages": messages, "model": clean_model, "jsonMode": json_mode},
                headers=headers,
                timeout=req_timeout,
            )
            if r2.status_code == 200 and r2.text.strip():
                return r2.text.strip(), f"pollinations_text:{clean_model}"
            if not joined:
                return "", ""
        except Exception:
            cls._mark_network_cooldown(18.0)

        return "", ""

    @classmethod
    def chat_completion(
        cls,
        prompt: str,
        system_prompt: str = "",
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        json_mode: bool = False,
        temperature: float = 0.25,
        max_tokens: int = 2400,
        timeout: int = 25,
        allow_zero_key_free: bool = True,
    ) -> Tuple[str, str]:
        """
        Universal AI completion router covering Gemini, Groq, OpenRouter (:free), Cerebras,
        Ollama Local, OpenAI, and Zero-Key Pollinations AI.
        """
        messages: List[Dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        u = (base_url or "").strip().rstrip("/")
        k = (api_key or "").strip()
        m = (model or "").strip()

        # Skip live network calls for unit-test dummy keys
        if k.startswith("AIzaFake") or k == "test-key":
            return "", ""

        # 0. Built-In Free Smart AI Ensemble (Ollama Local Offline -> Pollinations Free Multi-Model)
        if "built-in" in u.lower() or "built-in" in m.lower():
            local_ol = cls.detect_local_ollama_model()
            if local_ol:
                ol_txt, ol_tag = cls.chat_completion(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    base_url="http://localhost:11434/v1",
                    api_key="",
                    model=local_ol,
                    json_mode=json_mode,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                    allow_zero_key_free=False,
                )
                if ol_txt:
                    return ol_txt, ol_tag
            for p_mdl in ("openai", "qwen-coder", "mistral"):
                p_txt, p_tag = cls.call_pollinations_free(
                    messages=messages,
                    model=p_mdl,
                    json_mode=json_mode,
                    temperature=temperature,
                    timeout=min(20, max(8, timeout)),
                )
                if p_txt:
                    return p_txt, p_tag
            return "", ""

        # 1. Google Gemini Native REST API
        if k and (k.startswith("AIza") or k.startswith("AQ.") or "generativelanguage.googleapis.com" in u):
            gm = m if ("gemini" in m.lower() and m.lower() != "google-free") else "gemini-2.5-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{gm}:generateContent?key={k}"
            gen_cfg: Dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
            if json_mode:
                gen_cfg["response_mime_type"] = "application/json"
            body = {
                "contents": [{"parts": [{"text": f"{system_prompt}\n\n{prompt}".strip()}]}],
                "generationConfig": gen_cfg,
            }
            try:
                resp = cls.session().post(url, json=body, timeout=(4.0, max(6, timeout)))
                if resp.status_code == 200:
                    data = resp.json()
                    txt = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                    if txt:
                        return txt, f"gemini:{gm}"
            except Exception:
                pass

        # 2. Local Ollama API (/api/generate or /v1/chat/completions)
        if "11434" in u or ("ollama" in u.lower()):
            ol_base = re.sub(r"/v1/?$", "", u) or "http://localhost:11434"
            ol_model = m or "qwen2.5:7b"
            try:
                resp = cls.session().post(
                    f"{ol_base}/api/generate",
                    json={
                        "model": ol_model,
                        "prompt": prompt,
                        "system": system_prompt,
                        "format": "json" if json_mode else "",
                        "stream": False,
                        "options": {"temperature": temperature},
                    },
                    timeout=(2.5, max(8, timeout)),
                )
                if resp.status_code == 200:
                    txt = str(resp.json().get("response") or "").strip()
                    if txt:
                        return txt, f"ollama:{ol_model}"
            except Exception:
                pass

        # 3. OpenAI-Compatible APIs (Groq / OpenRouter :free / Cerebras / Custom OpenAI)
        if k and u and "google-free" not in u.lower() and "pollinations" not in u.lower():
            endpoint = u if u.endswith("/chat/completions") else f"{u}/chat/completions"
            headers = {
                "Authorization": f"Bearer {k}",
                "Content-Type": "application/json",
            }
            if "openrouter.ai" in u.lower():
                headers["HTTP-Referer"] = "https://github.com/xiaohonger80-creator/Ai-Summarai-Tool"
                headers["X-Title"] = "Ai Summarai"
            body = {
                "model": m or "llama-3.3-70b-versatile",
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            try:
                resp = cls.session().post(endpoint, json=body, headers=headers, timeout=(4.0, max(6, timeout)))
                if resp.status_code == 200:
                    txt = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
                    if txt and txt.strip():
                        return txt.strip(), f"openai_compat:{m or 'default'}"
            except Exception:
                pass

        # 4. Zero-Key Pollinations Free AI Fallback / Primary
        if allow_zero_key_free and ("pollinations" in u.lower() or "pollinations" in m.lower() or "free" in m.lower() or not k):
            return cls.call_pollinations_free(
                messages=messages,
                model=m if "pollinations" not in m.lower() else "openai",
                json_mode=json_mode,
                temperature=temperature,
                timeout=min(18, max(8, timeout)),
            )

        return "", ""

    @classmethod
    def check_provider_health(cls, provider_id: str, api_key: str = "", base_url: str = "") -> Tuple[bool, str]:
        """Tests connectivity & auth cleanly for diagnostics and API pool UI."""
        p = get_free_provider(provider_id)
        u = (base_url or (p["base_url"] if p else "")).strip()
        k = (api_key or "").strip()

        if provider_id == "built-in-smart" or "built-in" in u.lower():
            local_ol = cls.detect_local_ollama_model()
            if local_ol:
                return True, f"✅ Built-In Smart AI Ready (Local Ollama Offline: {local_ol})"
            txt, tag = cls.call_pollinations_free(
                [{"role": "user", "content": "Reply with OK"}],
                model="openai",
                json_mode=False,
                timeout=10,
            )
            if txt:
                return True, f"✅ Built-In Smart AI Ready ({tag} + 7 Mirrors)"
            return True, "✅ Built-In Offline 5-Expert Linguistic & Glossary Engine Ready (No Key Needed)"

        if provider_id == "pollinations-free" or "pollinations" in u.lower():
            txt, tag = cls.call_pollinations_free(
                [{"role": "user", "content": "Reply with OK"}],
                model="openai",
                json_mode=False,
                timeout=10,
            )
            if txt:
                return True, f"✅ Pollinations Zero-Key Free AI Ready ({tag})"
            return False, "⚠️ Pollinations Free AI unreachable (check internet connection; local fallback active)"

        if provider_id == "google-free" or u.lower() == "google-free":
            try:
                url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=zh-CN&tl=km&dt=t&q=%E4%BD%A0%E5%A5%BD"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    if resp.status == 200:
                        return True, "✅ Google-Free Mirror Translator Ready (No Key Needed)"
            except Exception as ex:
                return False, f"⚠️ Google-Free Mirror offline ({str(ex)[:80]})"
            return False, "⚠️ Google-Free Mirror unreachable"

        if "11434" in u or provider_id == "ollama-local":
            ol_base = re.sub(r"/v1/?$", "", u) or "http://localhost:11434"
            try:
                r = cls.session().get(f"{ol_base}/api/tags", timeout=3)
                if r.status_code == 200:
                    mods = [m.get("name", "") for m in r.json().get("models", [])]
                    return True, f"✅ Ollama Running ({len(mods)} models)"
            except Exception:
                pass
            return False, "⚠️ Ollama Local Server is not running (Start Ollama or switch to Pollinations Free AI)"

        if not k:
            return False, f"❌ API Key required for {provider_id} (Click the Get Free Key link)"

        if k.startswith("AIza") or k.startswith("AQ.") or "googleapis.com" in u:
            try:
                r = cls.session().get(f"https://generativelanguage.googleapis.com/v1beta/models?key={k}", timeout=8)
                if r.status_code == 200:
                    return True, "✅ Gemini Free/Pro API Key Verified!"
                if r.status_code == 429:
                    return False, "⚠️ Gemini Key Rate-Limited (429 Quota)"
                return False, f"❌ Gemini Key Rejected ({r.status_code})"
            except Exception as ex:
                return False, f"❌ Gemini connection error: {str(ex)[:80]}"

        try:
            endpoint = re.sub(r"/chat/completions/?$", "", u.rstrip("/")) + "/models"
            r = cls.session().get(endpoint, headers={"Authorization": f"Bearer {k}"}, timeout=8)
            if r.status_code == 200:
                return True, f"✅ {p['short_name'] if p else 'API'} Key Verified!"
            return False, f"❌ API Key Failed ({r.status_code})"
        except Exception as ex:
            return False, f"❌ Connection error: {str(ex)[:80]}"

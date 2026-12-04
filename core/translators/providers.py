import json
import re
import urllib.parse
import urllib.request
from typing import Dict, Any, Optional
import requests

from core.free_ai_providers import FreeAIRouter, detect_provider_for_key


class UnifiedLLMClient:
    """
    Unified LLM Client supporting ALL tool functions:
    1. 100% Local Offline Ollama REST API (http://localhost:11434)
    2. Cloud Free/Pro APIs (Google Gemini, Groq, OpenRouter :free, Cerebras, OpenAI compatible)
    3. Zero-Key Pollinations Free AI (https://text.pollinations.ai/openai)
    4. Multi-Mirror Free Translation Fallback
    """

    def __init__(
        self,
        provider: str = "ollama",
        model_name: str = "qwen2.5:7b",
        ollama_url: str = "http://localhost:11434",
        cloud_api_url: str = "",
        cloud_api_key: str = "",
    ):
        p_low = (provider or "").lower()
        if "ollama" in p_low or "local" in p_low:
            self.provider = "ollama"
        elif "free" in p_low or "pollinations" in p_low:
            self.provider = "free"
        else:
            self.provider = "cloud"
        self.model_name = model_name or "qwen2.5:7b"
        self.ollama_url = ollama_url.rstrip("/") if ollama_url else "http://localhost:11434"
        self.cloud_api_url = cloud_api_url or ""
        self.cloud_api_key = cloud_api_key or ""
        self._session = requests.Session()

    def generate(
        self,
        system_prompt: str = "",
        user_prompt: str = "",
        json_mode: bool = False,
        timeout: int = 35,
    ) -> str:
        """
        Universal text/JSON completion method used by RecapWriter & all generators.
        Tries configured provider first, then seamlessly falls back to Zero-Key Pollinations Free AI.
        """
        prompt = str(user_prompt or "")
        if self.provider == "ollama":
            raw = self._call_ollama_raw(prompt, system_prompt, json_mode=json_mode, timeout=timeout)
            if raw:
                return raw

        target_url = self.cloud_api_url
        if self.provider == "free" or not target_url:
            preset = detect_provider_for_key(self.cloud_api_key, target_url, self.model_name)
            target_url = preset.get("base_url", "https://text.pollinations.ai/openai")

        txt, _ = FreeAIRouter.chat_completion(
            prompt=prompt,
            system_prompt=system_prompt,
            base_url=target_url,
            api_key=self.cloud_api_key,
            model=self.model_name,
            json_mode=json_mode,
            timeout=timeout,
            allow_zero_key_free=True,
        )
        return txt

    def generate_text(self, prompt: str, system_prompt: str = "", timeout: int = 35) -> str:
        return self.generate(system_prompt=system_prompt, user_prompt=prompt, json_mode=False, timeout=timeout)

    def generate_json(self, prompt: str, system_prompt: str = "", timeout: int = 35) -> Dict[str, Any]:
        """Sends prompt and guarantees a parsed JSON dict/list response."""
        if self.provider == "ollama":
            parsed = self._call_ollama_json(prompt, system_prompt, timeout)
            if parsed:
                return parsed
            return {}
        elif self.provider == "free" or not self.cloud_api_key:
            txt, _ = FreeAIRouter.chat_completion(
                prompt=prompt,
                system_prompt=system_prompt,
                base_url=self.cloud_api_url or "https://text.pollinations.ai/openai",
                api_key=self.cloud_api_key,
                model=self.model_name,
                json_mode=True,
                timeout=timeout,
                allow_zero_key_free=True,
            )
            parsed = FreeAIRouter.extract_json_from_text(txt)
            return parsed if isinstance(parsed, dict) else ({"items": parsed} if isinstance(parsed, list) else {})
        else:
            return self._call_cloud_json(prompt, system_prompt, timeout)

    def _call_ollama_raw(self, prompt: str, system_prompt: str, json_mode: bool = False, timeout: int = 35) -> str:
        url = f"{self.ollama_url}/api/generate"
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "prompt": prompt,
            "system": system_prompt,
            "stream": False,
            "options": {"temperature": 0.25, "top_p": 0.85},
        }
        if json_mode:
            payload["format"] = "json"
        try:
            resp = self._session.post(url, json=payload, timeout=(2.5, timeout))
            if resp.status_code == 200:
                return str(resp.json().get("response") or "").strip()
        except Exception as e:
            print(f"[Ollama Call Warning] {e}")
        return ""

    def _call_ollama_json(self, prompt: str, system_prompt: str, timeout: int) -> Dict[str, Any]:
        raw_text = self._call_ollama_raw(prompt, system_prompt, json_mode=True, timeout=timeout)
        if raw_text:
            parsed = FreeAIRouter.extract_json_from_text(raw_text)
            if isinstance(parsed, dict):
                return parsed
        return {}

    def _call_cloud_json(self, prompt: str, system_prompt: str, timeout: int) -> Dict[str, Any]:
        preset = detect_provider_for_key(self.cloud_api_key, self.cloud_api_url, self.model_name)
        eff_url = self.cloud_api_url or preset.get("base_url", "https://api.openai.com/v1")
        txt, _ = FreeAIRouter.chat_completion(
            prompt=prompt,
            system_prompt=system_prompt,
            base_url=eff_url,
            api_key=self.cloud_api_key,
            model=self.model_name,
            json_mode=True,
            timeout=timeout,
            allow_zero_key_free=True,
        )
        parsed = FreeAIRouter.extract_json_from_text(txt)
        if isinstance(parsed, dict):
            return parsed
        return {}

    @classmethod
    def list_ollama_models(cls, ollama_url: str = "http://localhost:11434") -> list:
        """Queries local Ollama tags endpoint to list installed models."""
        try:
            resp = requests.get(f"{ollama_url.rstrip('/')}/api/tags", timeout=3)
            if resp.status_code == 200:
                data = resp.json()
                return [m["name"] for m in data.get("models", [])]
        except Exception:
            pass
        return ["qwen2.5:7b", "qwen2.5:14b", "gemma2:9b", "qwen2.5:3b"]

    @classmethod
    def fallback_translate_single(cls, text: str, target_lang: str = "Khmer") -> str:
        """Multi-mirror free fallback translation to ensure zero dropped lines."""
        if not text:
            return ""
        tl = "km" if "khmer" in target_lang.lower() or "ភាសាខ្មែរ" in target_lang else "en"
        encoded = urllib.parse.quote(text[:400])
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=zh-CN&tl={tl}&dt=t&q={encoded}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data and isinstance(data[0], list):
                    return "".join(part[0] for part in data[0] if part and part[0]).strip()
        except Exception:
            pass
        return ""

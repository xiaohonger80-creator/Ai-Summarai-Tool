# -*- coding: utf-8 -*-
"""
core/translators/gemini_structured.py
Config loader, versioned prompt loader, deterministic disk cache, and strict Pydantic
structured LLM runner using official `google-genai` SDK (`response_schema`),
plus OpenAI/Ollama/UnifiedLLMClient fallback and automatic batch-halving recovery.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Type, TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from core.api_pool import APIKeyPoolManager
from core.free_ai_providers import FreeAIRouter

T = TypeVar("T", bound=BaseModel)

DEFAULT_V2_CONFIG: Dict[str, Any] = {
    "translation": {
        "engine": "v2",
        "source_lang": "auto",
        "target_lang": "km",
        "model_bible": "gemini-2.5-flash",
        "model_translate": "gemini-2.5-flash",
        "model_critic": "gemini-2.5-flash",
        "model_fit": "gemini-2.5-flash-lite",
        "temperature_story_bible": 0.20,
        "temperature_understand": 0.20,
        "temperature_rewrite": 0.65,
        "temperature_critic": 0.15,
        "temperature_fit": 0.20,
        "batch_size": 10,
        "context_window_prev": 5,
        "context_window_next": 3,
        "cache_dir": "data/cache/translation_v2",
        "max_retries": 3,
        "timeout_sec": 45,
    },
    "critic": {
        "score_threshold": 8,
        "max_loops": 2,
        "sample_clean_check_pct": 0.10,
    },
    "dubbing": {
        "tolerance_pct": 12,
        "default_voice": "km-KH-SreymomNeural",
        "voices": {
            "km-KH-SreymomNeural": {"target_cps": 8.5, "min_cps": 4.5, "max_cps": 11.5},
            "km-KH-PisethNeural": {"target_cps": 8.2, "min_cps": 4.2, "max_cps": 11.0},
            "female": {"target_cps": 8.5, "min_cps": 4.5, "max_cps": 11.5},
            "male": {"target_cps": 8.2, "min_cps": 4.2, "max_cps": 11.0},
            "narrator": {"target_cps": 7.8, "min_cps": 4.0, "max_cps": 10.5},
        },
    },
    "memory": {
        "db_path": "data/translation_memory.db",
        "top_k": 4,
        "use_embeddings": False,
    },
    "ui": {
        "khmer_fonts": ["Kantumruy Pro", "Noto Sans Khmer", "Khmer OS Battambang", "Leelawadee UI"],
        "font_size": 10,
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_v2_config(config_path: str | Path = "config.yaml") -> Dict[str, Any]:
    """Load `config.yaml` deep-merged onto `DEFAULT_V2_CONFIG`."""
    p = Path(config_path)
    if not p.exists():
        return _deep_merge(DEFAULT_V2_CONFIG, {})
    try:
        loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            return _deep_merge(DEFAULT_V2_CONFIG, {})
        return _deep_merge(DEFAULT_V2_CONFIG, loaded)
    except Exception:
        return _deep_merge(DEFAULT_V2_CONFIG, {})


def save_v2_config(cfg: Dict[str, Any], config_path: str | Path = "config.yaml") -> Path:
    """Persist updated config.yaml cleanly."""
    p = Path(config_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return p


def load_prompt_template(prompt_name: str, prompts_dir: str | Path = "prompts") -> Tuple[str, str]:
    """Read `prompts/<prompt_name>` and return `(prompt_version, template_body)`."""
    p = Path(prompts_dir) / prompt_name
    if not p.exists():
        return "2.0.0", ""
    text = p.read_text(encoding="utf-8")
    ver = "2.0.0"
    m = re.match(r"^\s*<!--\s*prompt_version:\s*([^\s>]+)\s*-->\s*\n?", text)
    if m:
        ver = m.group(1).strip()
        text = text[m.end():]
    return ver, text


class StructuredCache:
    """Deterministic hash(model + prompt_version + input) disk cache."""

    def __init__(self, cache_dir: str | Path = "data/cache/translation_v2"):
        self.root = Path(cache_dir)
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def compute_key(
        stage: str,
        model: str,
        prompt_version: str,
        temperature: float,
        schema_name: str,
        prompt_text: str,
    ) -> str:
        raw = json.dumps(
            {
                "stage": stage,
                "model": model,
                "prompt_version": prompt_version,
                "temperature": round(float(temperature), 3),
                "schema": schema_name,
                "prompt": prompt_text,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        p = self.root / f"{key}.json"
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def put(self, key: str, data: Dict[str, Any]) -> None:
        p = self.root / f"{key}.json"
        try:
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass


class StructuredLLMRunner:
    """
    Unified Pydantic-validated LLM client:
      1. Official `google-genai` SDK with `response_schema` when using Gemini API keys.
      2. OpenAI-compatible SDK (`openai`, Ollama, Groq, OpenRouter, or custom base URL)
         and `UnifiedLLMClient` / Pollinations free AI fallback when not using Gemini SDK.
      3. Strict schema validation + retry (up to `max_retries`) + optional batch-halving fallback.
      4. Optional `mock_caller(stage, prompt, model, schema_cls) -> dict` hook for deterministic tests.
    """

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        config: Optional[Dict[str, Any]] = None,
        fallback_client: Any = None,
        mock_caller: Optional[Callable[[str, str, str, Type[BaseModel]], Any]] = None,
    ):
        self.config = config or load_v2_config()
        trans_cfg = self.config.get("translation", {})
        self.api_key = (api_key or os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")).strip()
        self.base_url = (base_url or "").strip()
        self.key_pool = APIKeyPoolManager(self.api_key)
        self.fallback_client = fallback_client
        self.mock_caller = mock_caller
        self.max_retries = max(1, int(trans_cfg.get("max_retries", 3)))
        self.timeout_sec = max(10, int(trans_cfg.get("timeout_sec", 45)))
        self.cache = StructuredCache(trans_cfg.get("cache_dir", "data/cache/translation_v2"))
        self.stats = {"cache_hits": 0, "llm_calls": 0, "retries": 0, "failures": 0}
        self.fatal_error: str = ""

    @staticmethod
    def _is_auth_error(err_text: str) -> bool:
        es = str(err_text or "").lower()
        return any(
            tok in es
            for tok in (
                "401",
                "403",
                "api_key_invalid",
                "api key not valid",
                "invalid api key",
                "permission_denied",
                "unauthenticated",
                "unauthorized",
            )
        )

    @staticmethod
    def _is_quota_error(err_text: str) -> bool:
        es = str(err_text or "").lower()
        return any(tok in es for tok in ("429", "quota", "resource_exhausted", "rate_limit", "too many requests"))

    def _use_gemini_sdk(self) -> bool:
        if self.mock_caller is not None:
            return False
        key = self.key_pool.get_active_key() or self.api_key
        b = self.base_url.lower()
        if b and ("localhost" in b or "127.0.0.1" in b or "pollinations" in b or "built-in" in b or b == "google-free"):
            return False
        if b and "googleapis.com" in b and key:
            return True
        if key and (key.startswith("AIza") or key.startswith("AQ.")):
            return True
        return False

    def _call_gemini_once(
        self,
        prompt: str,
        model_name: str,
        schema_cls: Type[T],
        temperature: float,
        system_instruction: str = "",
    ) -> Dict[str, Any]:
        from google import genai
        from google.genai import types

        candidates_models = [model_name] + [
            m for m in ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash") if m != model_name
        ]
        max_keys = max(1, min(self.key_pool.total_count, 5))
        last_err: Optional[Exception] = None

        for key_idx in range(max_keys):
            curr_key = (
                self.key_pool.get_next_round_robin_key()
                if key_idx == 0 and self.key_pool.total_count > 1
                else (self.key_pool.get_active_key() or self.api_key)
            )
            if not curr_key:
                break
            client = genai.Client(api_key=curr_key)
            for mdl in candidates_models:
                try:
                    cfg_kwargs: Dict[str, Any] = {
                        "response_mime_type": "application/json",
                        "response_schema": schema_cls,
                        "temperature": float(temperature),
                    }
                    if system_instruction:
                        cfg_kwargs["system_instruction"] = system_instruction
                    config = types.GenerateContentConfig(**cfg_kwargs)
                    resp = client.models.generate_content(
                        model=mdl,
                        contents=prompt,
                        config=config,
                    )
                    if getattr(resp, "parsed", None) is not None:
                        parsed = resp.parsed
                        if isinstance(parsed, BaseModel):
                            return parsed.model_dump()
                        if isinstance(parsed, dict):
                            return parsed
                    raw_txt = (getattr(resp, "text", None) or "").strip()
                    extracted = FreeAIRouter.extract_json_from_text(raw_txt)
                    if isinstance(extracted, dict) and extracted:
                        return extracted
                    if raw_txt:
                        return json.loads(raw_txt)
                except Exception as exc:
                    last_err = exc
                    es = str(exc).lower()
                    if self._is_quota_error(es):
                        self.key_pool._rotate_next_key(failed_key=curr_key, error_msg=str(exc)[:100])
                        break
                    if self._is_auth_error(es):
                        self.key_pool._rotate_next_key(failed_key=curr_key, error_msg=str(exc)[:100])
                        break
                    if any(tok in es for tok in ("404", "not found", "not supported", "unsupported")):
                        continue
                    raise
        if last_err:
            if self._is_auth_error(str(last_err)) or self._is_quota_error(str(last_err)):
                self.fatal_error = str(last_err)[:240]
            raise last_err
        self.fatal_error = "No valid Gemini API key available."
        raise RuntimeError(self.fatal_error)

    def _call_openai_compat_once(
        self,
        prompt: str,
        model_name: str,
        schema_cls: Type[T],
        temperature: float,
        system_instruction: str = "",
    ) -> Dict[str, Any]:
        schema_hint = json.dumps(schema_cls.model_json_schema(), ensure_ascii=False)
        full_prompt = (
            f"{prompt}\n\n"
            f"IMPORTANT: Respond ONLY with valid JSON conforming strictly to this JSON Schema:\n"
            f"{schema_hint}"
        )

        # Path A: explicit fallback client (UnifiedLLMClient or custom wrapper)
        if self.fallback_client is not None and hasattr(self.fallback_client, "generate_json"):
            data = self.fallback_client.generate_json(
                full_prompt,
                system_prompt=system_instruction,
                temperature=float(temperature),
                timeout=self.timeout_sec,
            )
            if isinstance(data, dict) and data:
                return data

        # Path B: OpenAI SDK against Built-In Smart Free AI / Ollama / OpenAI / Pollinations
        b_url = self.base_url
        if (
            not b_url
            or b_url.lower() in ("google-free", "built-in-smart", "built-in-free")
            or "pollinations" in b_url.lower()
        ):
            txt, _ = FreeAIRouter.chat_completion(
                prompt=full_prompt,
                system_prompt=system_instruction or "Return strict JSON only.",
                base_url=b_url or "built-in-smart",
                api_key=self.api_key,
                model=model_name or "built-in-smart",
                json_mode=True,
                temperature=float(temperature),
                max_tokens=2400,
                timeout=min(30, self.timeout_sec),
                allow_zero_key_free=True,
            )
            parsed = FreeAIRouter.extract_json_from_text(txt)
            if isinstance(parsed, dict) and parsed:
                return parsed
            raise ValueError("Built-In Free LLM endpoint returned empty or unparseable JSON.")

        from openai import OpenAI

        key_val = self.key_pool.get_active_key() or self.api_key or "local-no-key-needed"
        client = OpenAI(api_key=key_val, base_url=b_url, timeout=float(self.timeout_sec))
        msgs = []
        if system_instruction:
            msgs.append({"role": "system", "content": system_instruction})
        msgs.append({"role": "user", "content": full_prompt})
        resp = client.chat.completions.create(
            model=model_name or "qwen2.5:7b",
            messages=msgs,
            temperature=float(temperature),
        )
        raw_t = (resp.choices[0].message.content or "").strip()
        extracted = FreeAIRouter.extract_json_from_text(raw_t)
        if isinstance(extracted, dict) and extracted:
            return extracted
        return json.loads(raw_t)

    def generate_structured(
        self,
        *,
        stage: str,
        prompt: str,
        schema_cls: Type[T],
        model_name: str,
        prompt_version: str = "2.0.0",
        temperature: float = 0.2,
        system_instruction: str = "",
        use_cache: bool = True,
    ) -> T:
        """
        Invoke LLM with strict Pydantic validation, cache lookup, and validation-repair retry.
        """
        cache_key = self.cache.compute_key(
            stage=stage,
            model=model_name,
            prompt_version=prompt_version,
            temperature=temperature,
            schema_name=schema_cls.__name__,
            prompt_text=f"{system_instruction}\n{prompt}",
        )
        if use_cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                try:
                    validated = schema_cls.model_validate(cached)
                    self.stats["cache_hits"] += 1
                    return validated
                except ValidationError:
                    pass

        if self.fatal_error:
            raise RuntimeError(self.fatal_error)

        repair_prompt = prompt
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries):
            if self.fatal_error:
                raise RuntimeError(self.fatal_error)
            try:
                self.stats["llm_calls"] += 1
                if self.mock_caller is not None:
                    raw_obj = self.mock_caller(stage, repair_prompt, model_name, schema_cls)
                    if isinstance(raw_obj, BaseModel):
                        raw_dict = raw_obj.model_dump()
                    elif isinstance(raw_obj, str):
                        raw_dict = json.loads(raw_obj)
                    else:
                        raw_dict = dict(raw_obj)
                elif self._use_gemini_sdk():
                    try:
                        raw_dict = self._call_gemini_once(
                            repair_prompt, model_name, schema_cls, temperature, system_instruction=system_instruction
                        )
                    except Exception as gem_exc:
                        if self.fallback_client is not None and hasattr(self.fallback_client, "generate_json"):
                            self.fatal_error = ""
                            raw_dict = self._call_openai_compat_once(
                                repair_prompt, model_name, schema_cls, temperature, system_instruction=system_instruction
                            )
                        else:
                            raise gem_exc
                else:
                    raw_dict = self._call_openai_compat_once(
                        repair_prompt, model_name, schema_cls, temperature, system_instruction=system_instruction
                    )

                validated = schema_cls.model_validate(raw_dict)
                if use_cache:
                    self.cache.put(cache_key, validated.model_dump())
                return validated
            except (ValidationError, json.JSONDecodeError, ValueError, TypeError) as exc:
                last_err = exc
                self.stats["retries"] += 1
                repair_prompt = (
                    f"{prompt}\n\n"
                    f"[SCHEMA REPAIR NOTE]: Previous output failed validation with error: {str(exc)[:300]}. "
                    f"Output STRICT valid JSON matching the exact required schema fields."
                )
                time.sleep(0.25 * (attempt + 1))
            except Exception as exc:
                last_err = exc
                self.stats["retries"] += 1
                if self.fatal_error or self._is_auth_error(str(exc)):
                    if not self.fatal_error:
                        self.fatal_error = str(exc)[:240]
                    break
                time.sleep(0.4 * (attempt + 1))

        self.stats["failures"] += 1
        if last_err:
            raise last_err
        raise RuntimeError(f"Structured call failed for stage={stage}")

    def generate_batch_with_split(
        self,
        *,
        stage: str,
        items: List[Dict[str, Any]],
        build_prompt_fn: Callable[[List[Dict[str, Any]]], str],
        schema_cls: Type[T],
        list_field: str,
        model_name: str,
        prompt_version: str = "2.0.0",
        temperature: float = 0.2,
        system_instruction: str = "",
        use_cache: bool = True,
    ) -> List[Any]:
        """
        Execute a batch structured call; if validation/JSON fails or drops items completely,
        recursively halve the batch down to single-item fallback so partial progress is never lost.
        """
        if not items:
            return []
        if self.fatal_error:
            raise RuntimeError(self.fatal_error)
        prompt = build_prompt_fn(items)
        try:
            res_model = self.generate_structured(
                stage=stage,
                prompt=prompt,
                schema_cls=schema_cls,
                model_name=model_name,
                prompt_version=prompt_version,
                temperature=temperature,
                system_instruction=system_instruction,
                use_cache=use_cache,
            )
            rows = list(getattr(res_model, list_field, []) or [])
            if rows or len(items) == 1:
                return rows
        except Exception:
            if self.fatal_error or len(items) == 1:
                raise

        mid = max(1, len(items) // 2)
        left_rows = self.generate_batch_with_split(
            stage=stage,
            items=items[:mid],
            build_prompt_fn=build_prompt_fn,
            schema_cls=schema_cls,
            list_field=list_field,
            model_name=model_name,
            prompt_version=prompt_version,
            temperature=temperature,
            system_instruction=system_instruction,
            use_cache=use_cache,
        )
        right_rows = self.generate_batch_with_split(
            stage=stage,
            items=items[mid:],
            build_prompt_fn=build_prompt_fn,
            schema_cls=schema_cls,
            list_field=list_field,
            model_name=model_name,
            prompt_version=prompt_version,
            temperature=temperature,
            system_instruction=system_instruction,
            use_cache=use_cache,
        )
        return left_rows + right_rows

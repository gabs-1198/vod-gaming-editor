"""Cliente Gemini otimizado para economia de tokens com Structured Outputs e fallback."""

from __future__ import annotations

import logging
import time
from typing import TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

from config import Settings
from db import log_agent_run, log_token_usage

T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger("vod_editor.llm")


class GeminiClient:
    def __init__(self, settings: Settings) -> None:
        if not settings.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY nao configurada. Copie .env.example para .env e adicione sua chave."
            )
        self.settings = settings
        self.client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(timeout=60000),
        )

    def _generate_with_fallback(
        self,
        agent_name: str,
        model: str,
        contents: str | list,
        response_schema: type[T],
        temperature: float = 0.2,
        max_retries: int = 2,
        vod_id: str | None = None,
        clip_id: int | None = None,
    ) -> T:
        config = types.GenerateContentConfig(
            temperature=temperature,
            response_mime_type="application/json",
            response_schema=response_schema,
        )

        candidates: list[str] = []
        for candidate in (
            model,
            self.settings.model_fast,
            "gemini-3.5-flash-lite",
            "gemini-3.6-flash",
            "gemini-3.1-flash-lite",
        ):
            if candidate and candidate not in candidates:
                candidates.append(candidate)

        last_exc: Exception | None = None
        for idx, current_model in enumerate(candidates):
            for attempt in range(max_retries):
                try:
                    logger.info("[LLM:%s] Chamando %s...", agent_name, current_model)
                    t0 = time.monotonic()
                    response = self.client.models.generate_content(
                        model=current_model,
                        contents=contents,
                        config=config,
                    )

                    usage = getattr(response, "usage_metadata", None)
                    input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
                    output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
                    elapsed = time.monotonic() - t0
                    logger.info(
                        "[LLM:%s] OK em %.1fs (%d in / %d out tokens)",
                        agent_name,
                        elapsed,
                        input_tokens,
                        output_tokens,
                    )
                    log_token_usage(
                        self.settings.db_path,
                        agent=agent_name,
                        model=current_model,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        vod_id=vod_id,
                        clip_id=clip_id,
                    )
                    log_agent_run(
                        self.settings.db_path,
                        agent=agent_name,
                        model=current_model,
                        status="ok",
                        latency_ms=int(elapsed * 1000),
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        vod_id=vod_id,
                        clip_id=clip_id,
                    )

                    if getattr(response, "parsed", None) is not None:
                        return response.parsed  # type: ignore[return-value]

                    if response.text:
                        return response_schema.model_validate_json(response.text)

                    raise ValueError("Resposta vazia do modelo Gemini.")

                except Exception as exc:
                    last_exc = exc
                    msg = str(exc).lower()
                    is_transient = any(
                        code in msg
                        for code in ("429", "resource_exhausted", "500", "503", "unavailable", "timeout")
                    )
                    is_fallback_eligible = any(
                        code in msg for code in ("503", "unavailable", "404", "not_found")
                    )
                    if is_transient and attempt < max_retries - 1:
                        wait_sec = 2 ** (attempt + 1)
                        logger.warning(
                            "[%s] Erro transitorio em %s (%s). Tentando novamente em %ds...",
                            agent_name,
                            current_model,
                            exc,
                            wait_sec,
                        )
                        time.sleep(wait_sec)
                        continue

                    if is_fallback_eligible and idx < len(candidates) - 1:
                        logger.warning(
                            "[%s] Modelo %s indisponivel (%s). Fallback para %s.",
                            agent_name,
                            current_model,
                            exc,
                            candidates[idx + 1],
                        )
                        break

                    log_agent_run(
                        self.settings.db_path,
                        agent=agent_name,
                        model=current_model,
                        status="error",
                        latency_ms=0,
                        vod_id=vod_id,
                        clip_id=clip_id,
                        error_message=str(exc),
                    )
                    raise

        assert last_exc is not None
        raise last_exc

    def generate_structured(
        self,
        agent_name: str,
        model: str,
        prompt: str,
        response_schema: type[T],
        temperature: float = 0.2,
        max_retries: int = 2,
        vod_id: str | None = None,
        clip_id: int | None = None,
    ) -> T:
        return self._generate_with_fallback(
            agent_name=agent_name,
            model=model,
            contents=prompt,
            response_schema=response_schema,
            temperature=temperature,
            max_retries=max_retries,
            vod_id=vod_id,
            clip_id=clip_id,
        )

    def generate_multimodal_structured(
        self,
        agent_name: str,
        model: str,
        parts: list,
        response_schema: type[T],
        temperature: float = 0.2,
        max_retries: int = 2,
        vod_id: str | None = None,
        clip_id: int | None = None,
    ) -> T:
        return self._generate_with_fallback(
            agent_name=agent_name,
            model=model,
            contents=parts,
            response_schema=response_schema,
            temperature=temperature,
            max_retries=max_retries,
            vod_id=vod_id,
            clip_id=clip_id,
        )

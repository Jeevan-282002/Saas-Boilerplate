import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.cache import cache
from pydantic import BaseModel
from rest_framework import status
from rest_framework.exceptions import APIException

from apps.crm_ai.models import AIExecutionLog
from apps.crm_ai.security import PROMPT_INJECTION_GUARD_INSTRUCTION, scrub_sensitive_error
from apps.crm_ai.tracking import (
    finalize_ai_execution,
    get_effective_provider_mode,
    reserve_ai_execution,
)

logger = logging.getLogger(__name__)


class AIServiceError(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "AI service is temporarily unavailable."
    default_code = "ai_service_unavailable"


@dataclass
class AIResult:
    data: dict[str, Any]
    model_name: str
    provider_mode: str
    prompt_tokens: int
    output_tokens: int
    latency_ms: int
    log_id: int | None = None


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text or "") + 3) // 4)


def deterministic_embedding(text: str, dim: int = 64) -> list[float]:
    """Generate a deterministic unit-normalized vector for offline/mock semantic search."""
    vec = [0.0] * dim
    tokens = [tok for tok in (text or "").lower().split() if tok]
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:2], "big") % dim
        sign = 1.0 if (digest[2] % 2 == 0) else -1.0
        weight = 1.0 + (digest[3] / 255.0)
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def get_target_embedding_dim(mode: str | None = None) -> int:
    """Return active embedding dimensionality (64 in mock mode, GEMINI_EMBEDDING_DIM in live)."""
    eff_mode = mode or get_effective_provider_mode()
    if eff_mode == "mock":
        return 64
    return int(getattr(settings, "GEMINI_EMBEDDING_DIM", 768))


class GeminiGateway:
    """Tenant-aware Gemini API gateway with structured JSON schemas, retries, and mock fallback."""

    CB_FAILURE_THRESHOLD = 3
    CB_COOLDOWN_SECONDS = 60

    def __init__(self, tenant, user=None):
        self.tenant = tenant
        self.tenant_db = tenant.database_alias
        self.user_id = getattr(user, "pk", None)

    def _provider_mode(self) -> str:
        return get_effective_provider_mode()

    def _cb_key(self) -> str:
        return f"crm_ai:cb:{self.tenant.slug}"

    def _is_circuit_open(self) -> bool:
        state = cache.get(self._cb_key()) or {}
        return bool(state.get("open"))

    def _record_cb_failure(self) -> None:
        key = self._cb_key()
        state = cache.get(key) or {"failures": 0, "open": False}
        failures = int(state.get("failures", 0)) + 1
        is_open = failures >= self.CB_FAILURE_THRESHOLD
        cache.set(key, {"failures": failures, "open": is_open}, timeout=self.CB_COOLDOWN_SECONDS)

    def _reset_cb(self) -> None:
        cache.delete(self._cb_key())

    def _get_genai_client(self):
        api_key = getattr(settings, "GEMINI_API_KEY", "")
        if not api_key:
            raise AIServiceError("GEMINI_API_KEY is not configured for live Gemini mode.")
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise AIServiceError("google-genai SDK is not installed.") from exc

        timeout_seconds = max(1, int(getattr(settings, "GEMINI_TIMEOUT_SECONDS", 20)))
        http_opts = types.HttpOptions(timeout=timeout_seconds * 1000)
        return genai.Client(api_key=api_key, http_options=http_opts)

    def generate_structured(
        self,
        *,
        feature: str,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[BaseModel],
        mock_builder=None,
        model_name: str | None = None,
        use_reasoning_model: bool = False,
        entity_type: str = "",
        entity_id: int | None = None,
    ) -> AIResult:
        """Invoke Gemini with strict Pydantic JSON schema validation, tracking, and retries."""
        initial_model = model_name or getattr(
            settings, "GEMINI_MODEL_FAST", "gemini-3.5-flash-lite"
        )
        ai_cfg, log_obj = reserve_ai_execution(
            self.tenant,
            self.tenant_db,
            feature=feature,
            model_name=initial_model,
            actor_id=self.user_id,
            entity_type=entity_type,
            entity_id=entity_id,
        )
        cfg_model = ai_cfg.reasoning_model if use_reasoning_model else ai_cfg.default_model
        # Upgrade deprecated/free-tier-exhausted legacy defaults automatically
        if not use_reasoning_model and cfg_model == "gemini-2.5-flash":
            cfg_model = getattr(settings, "GEMINI_MODEL_FAST", "gemini-3.5-flash-lite")
        elif use_reasoning_model and cfg_model == "gemini-2.5-pro":
            cfg_model = getattr(settings, "GEMINI_MODEL_REASONING", "gemini-3.5-flash")
        chosen_model = model_name or cfg_model
        mode = self._provider_mode()
        full_system = f"{PROMPT_INJECTION_GUARD_INSTRUCTION}\n\n{system_prompt}".strip()
        started = time.monotonic()

        if mode == "mock":
            raw_mock = mock_builder() if callable(mock_builder) else {}
            validated = response_schema.model_validate(raw_mock)
            data = validated.model_dump()
            p_tok = _estimate_tokens(full_system + user_prompt)
            o_tok = _estimate_tokens(json.dumps(data, default=str))
            latency_ms = int((time.monotonic() - started) * 1000)
            finalize_ai_execution(
                log_obj,
                tenant_db=self.tenant_db,
                model_name=chosen_model,
                provider_mode="mock",
                prompt_tokens=p_tok,
                output_tokens=o_tok,
                latency_ms=latency_ms,
                status=AIExecutionLog.Status.FALLBACK,
            )
            return AIResult(
                data=data,
                model_name=chosen_model,
                provider_mode="mock",
                prompt_tokens=p_tok,
                output_tokens=o_tok,
                latency_ms=latency_ms,
                log_id=log_obj.pk,
            )

        if self._is_circuit_open():
            if callable(mock_builder) and getattr(settings, "AI_PROVIDER_MODE", "auto") != "live":
                return self._fallback_after_error(
                    log_obj=log_obj,
                    model_name=chosen_model,
                    response_schema=response_schema,
                    mock_builder=mock_builder,
                    started=started,
                    error_msg="Circuit breaker open; served deterministic fallback.",
                )
            finalize_ai_execution(
                log_obj,
                tenant_db=self.tenant_db,
                model_name=chosen_model,
                provider_mode="live",
                latency_ms=int((time.monotonic() - started) * 1000),
                status=AIExecutionLog.Status.ERROR,
                error_message="Gemini circuit breaker is temporarily open.",
            )
            raise AIServiceError("Gemini circuit breaker is temporarily open.")

        max_retries = max(0, int(getattr(settings, "GEMINI_MAX_RETRIES", 2)))
        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                client = self._get_genai_client()
                from google.genai import types

                response = client.models.generate_content(
                    model=chosen_model,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=full_system,
                        response_mime_type="application/json",
                        response_schema=response_schema,
                        temperature=0.2,
                    ),
                )
                raw_text = (getattr(response, "text", None) or "").strip()
                parsed_obj = getattr(response, "parsed", None)
                if isinstance(parsed_obj, response_schema):
                    validated = parsed_obj
                elif isinstance(parsed_obj, dict):
                    validated = response_schema.model_validate(parsed_obj)
                else:
                    validated = response_schema.model_validate_json(raw_text)

                usage = getattr(response, "usage_metadata", None)
                p_tok = int(
                    getattr(usage, "prompt_token_count", 0) or _estimate_tokens(user_prompt)
                )
                candidates_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
                thoughts_tok = int(getattr(usage, "thoughts_token_count", 0) or 0)
                o_tok = (candidates_tok + thoughts_tok) or _estimate_tokens(raw_text)
                latency_ms = int((time.monotonic() - started) * 1000)
                self._reset_cb()
                data = validated.model_dump()
                finalize_ai_execution(
                    log_obj,
                    tenant_db=self.tenant_db,
                    model_name=chosen_model,
                    provider_mode="live",
                    prompt_tokens=p_tok,
                    output_tokens=o_tok,
                    latency_ms=latency_ms,
                    status=AIExecutionLog.Status.SUCCESS,
                )
                return AIResult(
                    data=data,
                    model_name=chosen_model,
                    provider_mode="live",
                    prompt_tokens=p_tok,
                    output_tokens=o_tok,
                    latency_ms=latency_ms,
                    log_id=log_obj.pk,
                )
            except Exception as exc:
                last_exc = exc
                safe_err = scrub_sensitive_error(str(exc))
                logger.warning(
                    "Gemini call attempt %s/%s failed (%s): %s",
                    attempt + 1,
                    max_retries + 1,
                    chosen_model,
                    safe_err,
                )
                if attempt < max_retries:
                    time.sleep(0.25 * (2**attempt))

        safe_last_err = scrub_sensitive_error(str(last_exc))
        self._record_cb_failure()
        if callable(mock_builder) and getattr(settings, "AI_PROVIDER_MODE", "auto") != "live":
            return self._fallback_after_error(
                log_obj=log_obj,
                model_name=chosen_model,
                response_schema=response_schema,
                mock_builder=mock_builder,
                started=started,
                error_msg=safe_last_err,
            )

        latency_ms = int((time.monotonic() - started) * 1000)
        finalize_ai_execution(
            log_obj,
            tenant_db=self.tenant_db,
            model_name=chosen_model,
            provider_mode="live",
            latency_ms=latency_ms,
            status=AIExecutionLog.Status.ERROR,
            error_message=safe_last_err,
        )
        raise AIServiceError(f"Gemini request failed: {safe_last_err}")

    def _fallback_after_error(
        self,
        *,
        log_obj: AIExecutionLog,
        model_name: str,
        response_schema: type[BaseModel],
        mock_builder,
        started: float,
        error_msg: str,
    ) -> AIResult:
        validated = response_schema.model_validate(mock_builder())
        data = validated.model_dump()
        latency_ms = int((time.monotonic() - started) * 1000)
        safe_err = scrub_sensitive_error(error_msg)
        finalize_ai_execution(
            log_obj,
            tenant_db=self.tenant_db,
            model_name=model_name,
            provider_mode="fallback",
            prompt_tokens=0,
            output_tokens=0,
            latency_ms=latency_ms,
            status=AIExecutionLog.Status.FALLBACK,
            error_message=safe_err,
        )
        return AIResult(
            data=data,
            model_name=model_name,
            provider_mode="fallback",
            prompt_tokens=0,
            output_tokens=0,
            latency_ms=latency_ms,
            log_id=log_obj.pk,
        )

    def embed_text(
        self,
        text: str,
        *,
        entity_type: str = "",
        entity_id: int | None = None,
        task_type: str = "RETRIEVAL_DOCUMENT",
    ) -> tuple[list[float], str]:
        """Compute embedding vector using Gemini or deterministic local vector in mock mode."""
        emb_default = getattr(settings, "GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
        ai_cfg, log_obj = reserve_ai_execution(
            self.tenant,
            self.tenant_db,
            feature=AIExecutionLog.Feature.EMBEDDING,
            model_name=emb_default,
            actor_id=self.user_id,
            entity_type=entity_type,
            entity_id=entity_id,
        )
        emb_model = ai_cfg.embedding_model or emb_default
        mode = self._provider_mode()
        started = time.monotonic()

        if mode == "mock":
            vec = deterministic_embedding(text, dim=64)
            finalize_ai_execution(
                log_obj,
                tenant_db=self.tenant_db,
                model_name=emb_model,
                provider_mode="mock",
                prompt_tokens=_estimate_tokens(text),
                output_tokens=0,
                latency_ms=int((time.monotonic() - started) * 1000),
                status=AIExecutionLog.Status.FALLBACK,
            )
            return vec, emb_model

        target_dim = get_target_embedding_dim("live")
        if self._is_circuit_open():
            if getattr(settings, "AI_PROVIDER_MODE", "auto") != "live":
                vec = deterministic_embedding(text, dim=64)
                finalize_ai_execution(
                    log_obj,
                    tenant_db=self.tenant_db,
                    model_name=emb_model,
                    provider_mode="fallback",
                    prompt_tokens=0,
                    output_tokens=0,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status=AIExecutionLog.Status.FALLBACK,
                    error_message="Circuit breaker open; served deterministic fallback embedding.",
                )
                return vec, emb_model
            finalize_ai_execution(
                log_obj,
                tenant_db=self.tenant_db,
                model_name=emb_model,
                provider_mode="live",
                latency_ms=int((time.monotonic() - started) * 1000),
                status=AIExecutionLog.Status.ERROR,
                error_message="Gemini circuit breaker is temporarily open.",
            )
            raise AIServiceError("Gemini circuit breaker is temporarily open.")

        max_retries = max(0, int(getattr(settings, "GEMINI_MAX_RETRIES", 2)))
        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                client = self._get_genai_client()
                from google.genai import types

                emb_cfg = types.EmbedContentConfig(
                    output_dimensionality=target_dim,
                    task_type=task_type,
                )
                resp = client.models.embed_content(
                    model=emb_model,
                    contents=text,
                    config=emb_cfg,
                )
                embeddings = getattr(resp, "embeddings", None) or []
                raw_vals = getattr(embeddings[0], "values", None) if embeddings else None
                if not raw_vals:
                    raise ValueError("Gemini returned empty embedding values.")
                values = [float(v) for v in raw_vals]

                usage = getattr(resp, "usage_metadata", None)
                stats = getattr(embeddings[0], "statistics", None)
                p_tok = int(
                    getattr(usage, "prompt_token_count", 0)
                    or getattr(stats, "token_count", 0)
                    or _estimate_tokens(text)
                )
                self._reset_cb()
                finalize_ai_execution(
                    log_obj,
                    tenant_db=self.tenant_db,
                    model_name=emb_model,
                    provider_mode="live",
                    prompt_tokens=p_tok,
                    output_tokens=0,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status=AIExecutionLog.Status.SUCCESS,
                )
                return values, emb_model
            except Exception as exc:
                last_exc = exc
                safe_err = scrub_sensitive_error(str(exc))
                logger.warning(
                    "Gemini embedding attempt %s/%s failed (%s): %s",
                    attempt + 1,
                    max_retries + 1,
                    emb_model,
                    safe_err,
                )
                if attempt < max_retries:
                    time.sleep(0.25 * (2**attempt))

        safe_last_err = scrub_sensitive_error(str(last_exc))
        self._record_cb_failure()
        if getattr(settings, "AI_PROVIDER_MODE", "auto") == "live":
            finalize_ai_execution(
                log_obj,
                tenant_db=self.tenant_db,
                model_name=emb_model,
                provider_mode="live",
                latency_ms=int((time.monotonic() - started) * 1000),
                status=AIExecutionLog.Status.ERROR,
                error_message=safe_last_err,
            )
            raise AIServiceError(f"Gemini embedding failed: {safe_last_err}")

        vec = deterministic_embedding(text, dim=64)
        finalize_ai_execution(
            log_obj,
            tenant_db=self.tenant_db,
            model_name=emb_model,
            provider_mode="fallback",
            prompt_tokens=0,
            output_tokens=0,
            latency_ms=int((time.monotonic() - started) * 1000),
            status=AIExecutionLog.Status.FALLBACK,
            error_message=safe_last_err,
        )
        return vec, emb_model

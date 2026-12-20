"""OpenRouter-compatible JSON client with budget, retry and validation.

Every request is checked against the monthly budget before it is sent. Every
response that returns usage is recorded, even when the JSON is invalid. Paid
calls are disabled unless ``AI_PAID_CALLS_ENABLED=true``; dry-run mode never
sends a request.
"""

from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ValidationError

from ..config import Settings
from ..logging import get_logger
from .budget import AIBudgetError, AIConfigurationError, BudgetManager

logger = get_logger(__name__)


class AIProviderError(RuntimeError):
    pass


class AIInvalidResponse(AIProviderError):
    pass


@dataclass
class AIResult:
    data: dict[str, Any] | None
    model: str
    dry_run: bool = False
    reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    reported_cost_usd: float | None = None
    request_id: str | None = None
    usage_id: str | None = None
    attempts: int = 0

    @property
    def ok(self) -> bool:
        return self.data is not None and not self.dry_run


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


def extract_json_object(text: str) -> dict[str, Any]:
    if not text or not text.strip():
        raise ValueError("empty response")
    cleaned = _FENCE_RE.sub("", text.strip())
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object found") from None
        parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("response JSON is not an object")
    return parsed


class OpenRouterClient:
    def __init__(
        self,
        settings: Settings,
        session,
        *,
        transport: httpx.BaseTransport | None = None,
        sleeper=time.sleep,
    ) -> None:
        self._settings = settings
        self._session = session
        self._budget = BudgetManager(session, settings)
        self._sleep = sleeper
        self._client = httpx.Client(
            timeout=httpx.Timeout(settings.ai_timeout_seconds),
            transport=transport,
            headers={
                "Authorization": f"Bearer {settings.openrouter_api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://localhost/project-signal",
                "X-Title": "Project Signal",
            },
        )
        base = urlsplit(settings.openrouter_base_url)
        if base.scheme not in {"http", "https"}:
            raise AIConfigurationError("OPENROUTER_BASE_URL must be http(s)")

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OpenRouterClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def complete_json(
        self,
        *,
        purpose: str,
        messages: list[dict[str, str]],
        schema: type[BaseModel] | None = None,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AIResult:
        chosen_model = model or self._settings.openrouter_model_reasoning
        if self._settings.ai_dry_run:
            return AIResult(data=None, model=chosen_model, dry_run=True, reason="dry-run mode")
        if not self._settings.ai_paid_calls_enabled:
            return AIResult(
                data=None,
                model=chosen_model,
                dry_run=True,
                reason="paid AI calls are disabled",
            )
        if not self._settings.ai_configured:
            raise AIConfigurationError(
                "OPENROUTER_API_KEY and both model IDs are required for paid calls"
            )
        if not chosen_model:
            raise AIConfigurationError("no model configured for this request")

        conversation = list(messages)
        if schema is not None:
            insert_at = 0
            while (
                insert_at < len(conversation)
                and conversation[insert_at].get("role") == "system"
            ):
                insert_at += 1
            conversation.insert(
                insert_at,
                {
                    "role": "system",
                    "content": (
                        "Return exactly ONE JSON object matching this JSON Schema. "
                        "Do not wrap it in another object or list, and do not add "
                        "markdown fences. JSON Schema: "
                        + json.dumps(schema.model_json_schema(), separators=(",", ":"))
                    ),
                },
            )
        attempts = 1 + self._settings.ai_max_json_retries
        last_error: str | None = None
        for attempt in range(1, attempts + 1):
            self._budget.assert_can_spend()
            payload = {
                "model": chosen_model,
                "messages": conversation,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
                "reasoning": {"enabled": self._settings.ai_reasoning_enabled},
                "usage": {"include": True},
            }
            if max_tokens is not None:
                payload["max_tokens"] = max_tokens
            response = self._post_with_backoff(payload)
            body = response.json()
            choices = body.get("choices") or []
            if not choices:
                raise AIProviderError("provider returned no choices")
            content = choices[0].get("message", {}).get("content") or ""
            usage = body.get("usage") or {}
            input_tokens = _as_int(usage.get("prompt_tokens") or usage.get("input_tokens"))
            output_tokens = _as_int(usage.get("completion_tokens") or usage.get("output_tokens"))
            reported_cost = _as_float(usage.get("cost") or usage.get("total_cost"))
            request_id = response.headers.get("x-request-id") or body.get("id")
            usage_row = self._budget.record_usage(
                model=chosen_model,
                purpose=purpose,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reported_cost_usd=reported_cost,
                request_id=request_id,
                metadata={
                    "status_code": response.status_code,
                    "attempt": attempt,
                    "dry_run": False,
                },
            )

            try:
                parsed = extract_json_object(content)
                validated: dict[str, Any]
                if schema is not None:
                    model_instance = schema.model_validate(parsed)
                    validated = model_instance.model_dump(mode="json")
                else:
                    validated = parsed
            except (ValueError, ValidationError) as exc:
                last_error = str(exc)[:800]
                logger.warning(
                    "ai_invalid_json",
                    extra={"purpose": purpose, "attempt": attempt, "error": last_error},
                )
                usage_row.metadata_json = {
                    **(usage_row.metadata_json or {}),
                    "json_valid": False,
                    "validation_error": last_error,
                }
                if attempt >= attempts:
                    break
                conversation = [
                    *conversation,
                    {"role": "assistant", "content": content},
                    {
                        "role": "user",
                        "content": (
                            "Your previous response was rejected. Return ONLY one valid "
                            "JSON object matching the requested shape. Validation error: "
                            f"{last_error}"
                        ),
                    },
                ]
                continue

            usage_row.metadata_json = {
                **(usage_row.metadata_json or {}),
                "json_valid": True,
            }
            return AIResult(
                data=validated,
                model=chosen_model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reported_cost_usd=reported_cost,
                request_id=request_id,
                usage_id=str(usage_row.id),
                attempts=attempt,
            )
        raise AIInvalidResponse(
            f"model did not return valid JSON after {attempts} attempts: {last_error}"
        )

    def _post_with_backoff(self, payload: dict[str, Any]) -> httpx.Response:
        url = self._settings.openrouter_base_url.rstrip("/") + "/chat/completions"
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = self._client.post(url, json=payload)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < 2:
                    self._sleep(_backoff(attempt))
                    continue
                raise AIProviderError(f"provider request failed: {exc}") from exc
            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("retry-after")
                if attempt < 2:
                    delay = _parse_retry_after(retry_after) or _backoff(attempt)
                    logger.warning(
                        "ai_provider_retry",
                        extra={"status": response.status_code, "delay": delay},
                    )
                    self._sleep(delay)
                    continue
            if response.status_code >= 400:
                raise AIProviderError(
                    f"provider returned HTTP {response.status_code}: {response.text[:300]}"
                )
            return response
        raise AIProviderError(f"provider request failed after retries: {last_error}")


def _backoff(attempt: int) -> float:
    return min(20.0, (2**attempt) + random.uniform(0.0, 0.75))


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return min(30.0, max(0.0, float(value)))
    except ValueError:
        return None


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


__all__ = [
    "AIBudgetError",
    "AIConfigurationError",
    "AIInvalidResponse",
    "AIProviderError",
    "AIResult",
    "OpenRouterClient",
    "extract_json_object",
]

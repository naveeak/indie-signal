from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from project_signal.ai.client import (
    AIInvalidResponse,
    AIProviderError,
    OpenRouterClient,
    extract_json_object,
)
from project_signal.ai.schemas import SignalAssessment
from project_signal.config import Settings
from project_signal.db import Database
from project_signal.models import ModelUsage


def _response(content: str, *, cost: float | None = 0.001) -> httpx.Response:
    usage: dict[str, object] = {"prompt_tokens": 10, "completion_tokens": 5}
    if cost is not None:
        usage["cost"] = cost
    return httpx.Response(
        200,
        json={
            "id": "request-1",
            "choices": [{"message": {"content": content}}],
            "usage": usage,
        },
        headers={"x-request-id": "request-1"},
    )


def _client(settings: Settings, session, handler, *, sleeper=None) -> OpenRouterClient:
    return OpenRouterClient(
        settings,
        session,
        transport=httpx.MockTransport(handler),
        sleeper=sleeper or (lambda _seconds: None),
    )


def test_dry_run_sends_no_request(settings: Settings, db: Database) -> None:
    dry = settings.model_copy(update={"ai_dry_run": True})

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("dry-run must not send a request")

    with db.session() as session:
        result = _client(dry, session, handler).complete_json(
            purpose="test", messages=[{"role": "user", "content": "hi"}]
        )
        assert result.dry_run is True
        assert result.data is None
        assert session.scalar(select(ModelUsage)) is None


def test_paid_calls_disabled_sends_no_request(settings: Settings, db: Database) -> None:
    disabled = settings.model_copy(update={"ai_dry_run": False, "ai_paid_calls_enabled": False})

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("disabled paid calls must not send a request")

    with db.session() as session:
        result = _client(disabled, session, handler).complete_json(
            purpose="test", messages=[{"role": "user", "content": "hi"}]
        )
        assert result.dry_run is True
        assert "disabled" in str(result.reason)


def test_successful_call_validates_and_records_reported_cost(
    ai_settings: Settings, db: Database
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-key"
        return _response('{"title": "A title", "significance": 0.4}', cost=0.002)

    with db.session() as session:
        result = _client(ai_settings, session, handler).complete_json(
            purpose="signal_assessment",
            messages=[{"role": "user", "content": "hi"}],
            schema=SignalAssessment,
        )
        assert result.data is not None
        assert result.data["title"] == "A title"
        assert result.data["significance"] == pytest.approx(0.4)
        assert result.reported_cost_usd == pytest.approx(0.002)
        assert result.attempts == 1
        usage = session.scalar(select(ModelUsage))
        assert usage is not None
        assert usage.reported_cost_usd == pytest.approx(0.002)
        assert usage.cost_confidence == "reported"
        assert usage.request_id == "request-1"


def test_request_disables_reasoning_and_includes_schema(
    ai_settings: Settings, db: Database
) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response('{"title": "A title"}')

    with db.session() as session:
        result = _client(ai_settings, session, handler).complete_json(
            purpose="test",
            messages=[{"role": "user", "content": "hi"}],
            schema=SignalAssessment,
        )
        assert result.data is not None
        payload = captured
        assert payload["reasoning"] == {"enabled": True}
        assert "max_tokens" not in payload
        messages = payload["messages"]
        assert any(message["role"] == "system" for message in messages)
        assert any(
            message["role"] == "system" and "JSON Schema" in message["content"]
            for message in messages
        )


def test_invalid_json_is_retried_then_succeeds(
    ai_settings: Settings, db: Database
) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return _response("this is not json")
        return _response('{"title": "Recovered"}')

    with db.session() as session:
        result = _client(ai_settings, session, handler).complete_json(
            purpose="test",
            messages=[{"role": "user", "content": "hi"}],
            schema=SignalAssessment,
        )
        assert result.data is not None
        assert result.data["title"] == "Recovered"
        assert result.data["significance"] == pytest.approx(0.0)
        assert result.attempts == 2
        rows = list(session.scalars(select(ModelUsage).order_by(ModelUsage.created_at)))
        assert len(rows) == 2
        assert rows[0].metadata_json["json_valid"] is False
        assert rows[1].metadata_json["json_valid"] is True


def test_invalid_json_exhausts_retries(ai_settings: Settings, db: Database) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _response("still not json")

    with db.session() as session:
        client = _client(ai_settings, session, handler)
        with pytest.raises(AIInvalidResponse):
            client.complete_json(
                purpose="test",
                messages=[{"role": "user", "content": "hi"}],
                schema=SignalAssessment,
            )
        assert len(list(session.scalars(select(ModelUsage)))) == 3


def test_schema_validation_failure_is_retried(
    ai_settings: Settings, db: Database
) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return _response("{}")
        return _response('{"title": "Valid now"}')

    with db.session() as session:
        result = _client(ai_settings, session, handler).complete_json(
            purpose="test",
            messages=[{"role": "user", "content": "hi"}],
            schema=SignalAssessment,
        )
        assert result.data is not None
        assert result.data["title"] == "Valid now"
        assert result.attempts == 2


def test_server_error_is_retried(ai_settings: Settings, db: Database) -> None:
    calls = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(503, text="temporarily unavailable")
        return _response('{"title": "Recovered"}')

    with db.session() as session:
        result = _client(
            ai_settings, session, handler, sleeper=delays.append
        ).complete_json(
            purpose="test",
            messages=[{"role": "user", "content": "hi"}],
            schema=SignalAssessment,
        )
        assert result.data is not None
        assert len(calls) == 3
        assert len(delays) == 2


def test_server_error_exhausts_retries(ai_settings: Settings, db: Database) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    with db.session() as session:
        with pytest.raises(AIProviderError):
            _client(ai_settings, session, handler).complete_json(
                purpose="test",
                messages=[{"role": "user", "content": "hi"}],
            )


def test_retry_after_is_honoured(ai_settings: Settings, db: Database) -> None:
    calls = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "3"}, text="slow down")
        return _response('{"title": "After wait"}')

    with db.session() as session:
        result = _client(
            ai_settings, session, handler, sleeper=delays.append
        ).complete_json(
            purpose="test",
            messages=[{"role": "user", "content": "hi"}],
            schema=SignalAssessment,
        )
        assert result.data is not None
        assert delays == [3.0]


def test_extract_json_object_handles_fences_and_prose() -> None:
    assert extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_object('Here is the result: {"a": 1} done') == {"a": 1}


@pytest.mark.parametrize("text", ["", "no json here", "[1, 2]"])
def test_extract_json_object_rejects_bad_shapes(text: str) -> None:
    with pytest.raises(ValueError):
        extract_json_object(text)

"""OTLP HTTP push (§4.5)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from afinar.errors import AfinarError
from afinar.otlp_push import (
    OtlpPushError,
    env_headers,
    parse_header_pairs,
    push_batches,
    resolve_headers,
    validate_endpoint,
)


class FakeResponse:
    def __init__(self, status_code: int, payload: object = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> object:
        return self._payload


class FakeHttpx:
    def __init__(self, responses: list[FakeResponse | BaseException]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, bytes, dict[str, str]]] = []

    def post(
        self,
        url: str,
        *,
        content: bytes,
        headers: dict[str, str],
        timeout: float,
    ) -> FakeResponse:
        del timeout
        self.calls.append((url, content, headers))
        if not self.responses:
            return FakeResponse(200, {})
        step = self.responses.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step


def test_parse_header_pairs_roundtrip() -> None:
    assert parse_header_pairs(["Authorization=Bearer x"]) == {"Authorization": "Bearer x"}


def test_parse_header_pairs_rejects_bad_name() -> None:
    with pytest.raises(AfinarError, match="Bad header"):
        parse_header_pairs(["bad header=value"])


def test_env_headers_reads_otel_vars() -> None:
    merged = env_headers(
        {
            "OTEL_EXPORTER_OTLP_HEADERS": "api-key=secret",
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS": "x-custom=1",
        }
    )
    assert merged["api-key"] == "secret"
    assert merged["x-custom"] == "1"


def test_resolve_headers_sets_json_content_type() -> None:
    headers = resolve_headers(["x-test=1"], environ={})
    assert headers["Content-Type"] == "application/json"
    assert headers["x-test"] == "1"


def test_env_headers_uses_os_environ_when_environ_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=Bearer from-env")
    merged = env_headers(None)
    assert merged["Authorization"] == "Bearer from-env"


def test_resolve_headers_merges_os_environ_when_environ_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "api-key=super-secret-value")
    headers = resolve_headers([], environ=None)
    assert headers["api-key"] == "super-secret-value"


def test_validate_endpoint_rejects_ftp() -> None:
    with pytest.raises(AfinarError, match="http"):
        validate_endpoint("ftp://example.com/v1/traces")


def test_push_batches_success(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeHttpx([FakeResponse(200, {"partialSuccess": {}})])
    monkeypatch.setattr(httpx, "post", client.post)
    batches: list[dict[str, Any]] = [{"resourceSpans": []}]
    result = push_batches(
        "http://localhost:4318/v1/traces",
        batches,
        {"Content-Type": "application/json"},
    )
    assert result.requests == 1
    assert result.status_codes == [200]
    assert client.calls[0][0] == "http://localhost:4318/v1/traces"


def test_push_batches_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeHttpx([FakeResponse(503, text="down")])
    monkeypatch.setattr(httpx, "post", client.post)
    with pytest.raises(OtlpPushError, match="503"):
        push_batches(
            "http://localhost:4318/v1/traces",
            [{"resourceSpans": []}],
            {"Content-Type": "application/json"},
        )


def test_push_batches_rejected_spans(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeHttpx([FakeResponse(200, {"partialSuccess": {"rejectedSpans": 2}})])
    monkeypatch.setattr(httpx, "post", client.post)
    with pytest.raises(OtlpPushError, match="rejected"):
        push_batches(
            "http://localhost:4318/v1/traces",
            [{"resourceSpans": []}],
            {"Content-Type": "application/json"},
        )


def test_push_batches_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeHttpx([httpx.ConnectError("nope")])
    monkeypatch.setattr(httpx, "post", client.post)
    with pytest.raises(OtlpPushError, match="Couldn't reach"):
        push_batches(
            "http://localhost:4318/v1/traces",
            [{"resourceSpans": []}],
            {"Content-Type": "application/json"},
        )

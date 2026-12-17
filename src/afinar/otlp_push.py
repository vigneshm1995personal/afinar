"""Push OTLP JSON envelopes over HTTP."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import httpx

from afinar.errors import AfinarError
from afinar.otlp_export import encode_line
from afinar.redact import redact_harness_text

OTLP_HEADERS_ENV: Final = "OTEL_EXPORTER_OTLP_HEADERS"
OTLP_TRACES_HEADERS_ENV: Final = "OTEL_EXPORTER_OTLP_TRACES_HEADERS"
PUSH_TIMEOUT_SEC: Final = 30.0
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class OtlpPushError(AfinarError):
    exit_code = 1


@dataclass
class PushResult:
    endpoint: str
    requests: int
    status_codes: list[int]
    rejected_spans: int


def parse_header_pairs(values: Iterable[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in values:
        if "=" not in raw:
            key = raw.strip()
            raise AfinarError(
                f"Bad header {key!r}: use KEY=VALUE.", exit_code=2
            )
        key, value = raw.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not _HEADER_NAME_RE.match(key):
            raise AfinarError(
                f"Bad header {key!r}: use KEY=VALUE.", exit_code=2
            )
        out[key] = value
    return out


def _parse_comma_headers(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for segment in text.split(","):
        segment = segment.strip()
        if not segment:
            continue
        if "=" not in segment:
            raise AfinarError(
                f"Bad header segment {segment.split('=')[0]!r}: use KEY=VALUE.",
                exit_code=2,
            )
        key, value = segment.split("=", 1)
        key = key.strip()
        if not _HEADER_NAME_RE.match(key):
            raise AfinarError(
                f"Bad header {key!r}: use KEY=VALUE.", exit_code=2
            )
        out[key] = urllib.parse.unquote(value.strip())
    return out


def env_headers(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(environ or {})
    out: dict[str, str] = {}
    if OTLP_HEADERS_ENV in env and env[OTLP_HEADERS_ENV].strip():
        out.update(_parse_comma_headers(env[OTLP_HEADERS_ENV]))
    if OTLP_TRACES_HEADERS_ENV in env and env[OTLP_TRACES_HEADERS_ENV].strip():
        out.update(_parse_comma_headers(env[OTLP_TRACES_HEADERS_ENV]))
    return out


def resolve_headers(
    cli_values: Sequence[str] | None, environ: Mapping[str, str] | None = None
) -> dict[str, str]:
    merged = {**env_headers(environ), **parse_header_pairs(cli_values or [])}
    merged["Content-Type"] = "application/json"
    return merged


def validate_endpoint(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise AfinarError(
            "--otlp-endpoint must be an http(s) URL, e.g. http://localhost:4318/v1/traces",
            exit_code=2,
        )
    return url


def display_endpoint(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        netloc = f"{host}:{parts.port}"
    else:
        netloc = host
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def push_batches(
    endpoint: str,
    batches: Sequence[Mapping[str, Any]],
    headers: Mapping[str, str],
    *,
    timeout: float = PUSH_TIMEOUT_SEC,
) -> PushResult:
    status_codes: list[int] = []
    rejected = 0
    disp = display_endpoint(endpoint)
    for batch in batches:
        body = encode_line(batch).encode("utf-8")
        try:
            response = httpx.post(
                endpoint, content=body, headers=dict(headers), timeout=timeout
            )
        except httpx.HTTPError as exc:
            raise OtlpPushError(
                f"Couldn't reach {disp}.",
                hint="Check the URL and that the collector is running.",
            ) from exc
        status_codes.append(response.status_code)
        if response.status_code < 200 or response.status_code >= 300:
            hint = redact_harness_text((response.text or "")[:200])
            raise OtlpPushError(
                f"{disp} returned HTTP {response.status_code}.",
                hint=hint or None,
            )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            partial = payload.get("partialSuccess")
            if isinstance(partial, dict):
                rs = partial.get("rejectedSpans")
                if isinstance(rs, int):
                    rejected += rs
                elif isinstance(rs, str) and rs.isdigit():
                    rejected += int(rs)
    if rejected > 0:
        raise OtlpPushError(f"The collector rejected {rejected} span(s).")
    return PushResult(
        endpoint=disp,
        requests=len(batches),
        status_codes=status_codes,
        rejected_spans=rejected,
    )
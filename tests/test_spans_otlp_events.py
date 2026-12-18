from __future__ import annotations

from afinar.spans import (
    any_value_to_python,
    make_event,
    otlp_attributes,
    spans_from_jsonl,
)


def test_make_event_shape() -> None:
    assert make_event("x", time_ns=5, attributes={"a": 1, "b": None}) == {
        "timeUnixNano": "5",
        "name": "x",
        "attributes": [{"key": "a", "value": {"intValue": "1"}}],
    }


def test_otlp_attributes_types() -> None:
    attrs = otlp_attributes({"s": "a", "b": True, "i": 1, "f": 0.5, "n": None})
    by = {a["key"]: a["value"] for a in attrs}
    assert by["s"]["stringValue"] == "a"
    assert by["b"]["boolValue"] is True
    assert by["i"]["intValue"] == "1"
    assert by["f"]["doubleValue"] == 0.5
    assert "n" not in by


def test_any_value_to_python_scalars() -> None:
    assert any_value_to_python({"intValue": "7"}) == 7
    assert any_value_to_python({"intValue": 7}) == 7
    assert any_value_to_python({"intValue": "x"}) is None
    assert any_value_to_python({"doubleValue": 0.5}) == 0.5
    assert any_value_to_python({"boolValue": False}) is False
    assert any_value_to_python({"stringValue": "s"}) == "s"
    assert any_value_to_python("nope") is None
    assert any_value_to_python({"bytesValue": "AA=="}) is None


def test_any_value_to_python_array_and_kvlist() -> None:
    array_val = {"arrayValue": {"values": [{"stringValue": "a"}, {"intValue": "1"}]}}
    assert any_value_to_python(array_val) == '["a",1]'
    kv = {
        "kvlistValue": {
            "values": [
                {"key": "b", "value": {"intValue": "2"}},
                {"key": "a", "value": {"stringValue": "x"}},
            ]
        }
    }
    assert any_value_to_python(kv) == '{"a":"x","b":2}'


def test_spans_from_jsonl_has_no_events_key() -> None:
    spans = spans_from_jsonl(
        '{"type":"tool_call","tool_call":{"readToolCall":{"args":{"path":"a"}}}}'
    )
    for span in spans:
        assert "events" not in span
        assert "message" not in (span.get("status") or {})

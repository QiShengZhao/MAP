from MAPstore.core.trace import (
    get_trace_id,
    new_trace_id,
    reset_trace_id,
    set_trace_id,
    trace_id_from_headers,
)


def test_request_trace_round_trips_and_resets_context():
    token = set_trace_id("  upstream-123  ")
    try:
        assert get_trace_id() == "upstream-123"
    finally:
        reset_trace_id(token)
    assert get_trace_id() == ""


def test_header_trace_prefers_request_id_and_generates_when_missing():
    assert trace_id_from_headers({"x-request-id": " req-1 ", "x-correlation-id": "corr-1"}) == "req-1"
    assert trace_id_from_headers({"x-correlation-id": " corr-2 "}) == "corr-2"
    generated = trace_id_from_headers({})
    assert generated == new_trace_id() or len(generated) == 32


def test_request_trace_truncates_values_to_sixty_four_characters():
    value = "x" * 80
    token = set_trace_id(value)
    try:
        assert get_trace_id() == value[:64]
    finally:
        reset_trace_id(token)
    assert trace_id_from_headers({"x-request-id": value}) == value[:64]

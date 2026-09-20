import json

import pytest

from thor_platform.observability.t15_signal_dispatcher import _error_text, _safe_error_record


class ProviderFailure(RuntimeError):
    error_code = "provider_internal_details_must_not_escape"


def test_dispatcher_error_record_allowlists_code_and_never_persists_sensitive_text():
    secrets = (
        "Bearer super-secret-token",
        "https://provider.example.test/v1/dispatch?api_key=secret-key",
        "response body password=secret-password token=secret-response-token",
    )
    error = ProviderFailure("; ".join(secrets))

    record = _safe_error_record(error)
    rendered = _error_text(error)
    persisted = json.loads(rendered)

    assert {key: value for key, value in record.items() if key != "diagnostic_id"} == {
        key: value for key, value in persisted.items() if key != "diagnostic_id"
    }
    assert record["error_code"] == "adapter_error"
    assert record["exception_type"] == "ProviderFailure"
    assert record["summary"] == "adapter dispatch failed"
    assert record["diagnostic_id"]
    assert persisted["diagnostic_id"]
    for secret in secrets:
        assert secret not in rendered
    assert "secret-token" not in rendered
    assert "secret-key" not in rendered
    assert "secret-password" not in rendered


def test_dispatcher_timeout_has_allowlisted_code_without_timeout_message():
    rendered = _error_text(TimeoutError("provider URL https://secret.example/token=abc"))
    record = json.loads(rendered)

    assert record["error_code"] == "adapter_timeout"
    assert record["exception_type"] == "TimeoutError"
    assert record["summary"] == "adapter dispatch timed out"
    assert "https://secret.example" not in rendered


@pytest.mark.parametrize("error_code", ["adapter_unavailable", "invalid_response"])
def test_dispatcher_preserves_only_known_error_codes(error_code):
    error = RuntimeError("credentials must never be included")
    error.error_code = error_code

    record = _safe_error_record(error)

    assert record["error_code"] == error_code
    assert "credentials" not in json.dumps(record)

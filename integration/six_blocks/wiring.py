"""Explicit scopes for disposable native connector integration fixtures."""
import json


TENANT = "00000000-0000-4000-8000-000000000921"
APPLICATION = "registered-signal-real-http"
SCOPE = {"tenant_id": TENANT, "env": "sim", "application_id": APPLICATION}
SIGNAL_CONNECTOR = "registered-signal-real-http"
OUTCOME_CONNECTOR = "registered-outcome-real-http"
SIGNAL_SOURCE = "registered-signal-real-http-source"
OUTCOME_SOURCE = "registered-outcome-real-http-source"


def registered_connector_owner_env(signal_token: str, outcome_token: str) -> dict[str, str]:
    assert len(signal_token) >= 32 and len(outcome_token) >= 32 and signal_token != outcome_token
    return {
        "COMMERCE_SIGNAL_REAL_HTTP_TOKEN": signal_token,
        "COMMERCE_OUTCOME_REAL_HTTP_TOKEN": outcome_token,
        "COMMERCE_SIGNAL_CONNECTORS": json.dumps({SIGNAL_CONNECTOR: {
            **SCOPE, "schema_version": 1, "source_id": SIGNAL_SOURCE,
            "secret_ref": "env://COMMERCE_SIGNAL_REAL_HTTP_TOKEN"}}),
        "COMMERCE_OUTCOME_CONNECTORS": json.dumps({OUTCOME_CONNECTOR: {
            **SCOPE, "schema_version": 1, "secret_ref": "env://COMMERCE_OUTCOME_REAL_HTTP_TOKEN"}}),
        "COMMERCE_SIGNAL_PROVENANCE": json.dumps({TENANT: {**SCOPE, "schema_version": 1}}),
    }

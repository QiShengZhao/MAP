"""Commerce-owned OpenTelemetry bootstrap."""
from __future__ import annotations

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from MAPstore.core.config import settings


def _exporter_headers(raw: str) -> dict[str, str] | None:
    headers = {}
    for pair in str(raw or "").split(","):
        if "=" in pair:
            key, value = pair.split("=", 1)
            if key.strip():
                headers[key.strip()] = value.strip()
    return headers or None


def setup_tracing(service_name: str):
    """Configure this Commerce process' tracer using Commerce-only settings."""
    provider = TracerProvider(resource=Resource.create(
        {"service.name": service_name}))
    endpoint = settings.OTEL_EXPORTER_OTLP_ENDPOINT.strip()
    if endpoint:
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(
            endpoint=endpoint,
            headers=_exporter_headers(settings.OTEL_EXPORTER_HEADERS),
            insecure=not endpoint.startswith("https://"),
        )))
    trace.set_tracer_provider(provider)
    return trace.get_tracer(service_name)


tracer = trace.get_tracer("commerce")

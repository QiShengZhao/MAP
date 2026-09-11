from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from thor_platform.config import settings

def setup_tracing(service_name: str):
    provider = TracerProvider(resource=Resource.create(
        {"service.name": service_name}))
    if settings.OTEL_EXPORTER_OTLP_ENDPOINT:
        # 附加头（如 Axiom 的 Authorization）：格式 k1=v1,k2=v2
        headers = None
        raw = settings.OTEL_EXPORTER_HEADERS.strip()
        if raw:
            headers = dict(pair.split("=", 1) for pair in raw.split(",")
                           if "=" in pair)
        endpoint = settings.OTEL_EXPORTER_OTLP_ENDPOINT
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(
            endpoint=endpoint, headers=headers,
            insecure=not endpoint.startswith("https://"))))
    trace.set_tracer_provider(provider)
    return trace.get_tracer(service_name)

tracer = trace.get_tracer("agent-platform")
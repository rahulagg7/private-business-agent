"""
Workaround for Windows Smart App Control blocking grpc's native DLL.

chromadb imports an OpenTelemetry gRPC exporter at startup even though this
app never sends telemetry. If grpc can't load, register a stub so chromadb
still imports. Import this module before chromadb.
"""
import sys
import types

try:
    import grpc  # noqa: F401
except ImportError:
    _name = "opentelemetry.exporter.otlp.proto.grpc.trace_exporter"
    _stub = types.ModuleType(_name)

    class OTLPSpanExporter:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("OTLP gRPC export is unavailable (grpc failed to load)")

    _stub.OTLPSpanExporter = OTLPSpanExporter
    sys.modules[_name] = _stub

"""Voice exports, loaded only when their runtime is actually selected.

The CarePlus HTTP server can reuse a hosted speech adapter without importing
the separate Pipecat pipeline, ONNX, or model dependencies.
"""
from importlib import import_module

__all__ = [
    "VoiceConfig",
    "VoiceMode",
    "VoiceSession",
    "get_session_registry",
    "say_proactive",
]

_MODULES = {"VoiceConfig": ".config", "VoiceMode": ".config", "VoiceSession": ".pipeline",
            "get_session_registry": ".proactive", "say_proactive": ".proactive"}


def __getattr__(name):
    if name not in _MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(_MODULES[name], __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))

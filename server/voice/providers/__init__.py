"""Lazy provider exports: hosted speech does not require local voice models."""
from importlib import import_module

__all__ = [
    "CartesiaTTSProvider",
    "DeepgramSTTProvider",
    "ElevenLabsTTSProvider",
    "KOKORO_VOICE_PRESETS",
    "KokoroTTSProvider",
    "MockSTTProvider",
    "MockTTSProvider",
    "STTEvent",
    "STTKind",
    "STTProvider",
    "TTSProvider",
    "create_stt_provider",
    "create_tts_provider",
    "kokoro_models_available",
    "synthesize_pcm16_tone",
]

_MODULES = {
    **dict.fromkeys(("STTEvent", "STTKind", "STTProvider", "TTSProvider"), ".base"),
    **dict.fromkeys(("KOKORO_VOICE_PRESETS", "KokoroTTSProvider", "kokoro_models_available"), ".kokoro_provider"),
    **dict.fromkeys(("CartesiaTTSProvider", "DeepgramSTTProvider", "ElevenLabsTTSProvider", "create_stt_provider", "create_tts_provider"), ".live_providers"),
    **dict.fromkeys(("MockSTTProvider", "MockTTSProvider", "synthesize_pcm16_tone"), ".mock_providers"),
}


def __getattr__(name):
    if name not in _MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(_MODULES[name], __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))

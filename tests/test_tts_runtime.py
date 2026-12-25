"""Offline regressions for deployed voice admission, fallback and privacy."""
from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from server.voice.tts_runtime import SpeechRuntime, SpeechUnavailable


class SpeechRuntimeTests(unittest.TestCase):
    def test_hosted_adapter_import_does_not_require_pipecat_numpy_or_models(self):
        script = """
import builtins,sys
original=builtins.__import__
def guarded(name,*args,**kwargs):
    if name.split('.')[0] in {'pipecat','numpy','kokoro_onnx','onnxruntime'}:
        raise AssertionError('Unexpected optional import: '+name)
    return original(name,*args,**kwargs)
builtins.__import__=guarded
from server.voice import VoiceConfig
from server.voice.providers import CartesiaTTSProvider,ElevenLabsTTSProvider,MockTTSProvider
from server.voice.tts_runtime import SpeechRuntime
assert VoiceConfig and CartesiaTTSProvider and ElevenLabsTTSProvider and MockTTSProvider
assert not any(name.split('.')[0] in {'pipecat','numpy','kokoro_onnx','onnxruntime'} for name in sys.modules)
"""
        result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hosted_adapter_collects_mock_pcm_without_models(self):
        async def audio(*args):
            yield bytes(160)
        provider = Mock(connect=AsyncMock(), close=AsyncMock(), synthesize_stream=audio)
        with patch.dict("os.environ", {"VANI_ALLOW_EXTERNAL_TTS": "true", "CARTESIA_API_KEY": "fake-test-key"}), \
             patch("server.voice.providers.live_providers.CartesiaTTSProvider", return_value=provider):
            runtime = SpeechRuntime(Path("missing"), mode="cartesia")
            rendered = runtime.render("Fictional greeting", "af_heart", .9)
            self.assertTrue(rendered.audio.startswith(b"RIFF"))
            self.assertIsNone(runtime._synth)
            provider.connect.assert_awaited_once()
            provider.close.assert_awaited_once()

    def test_public_browser_mode_needs_no_models_or_provider(self):
        render = Mock(side_effect=AssertionError("Must not render"))
        with tempfile.TemporaryDirectory() as directory, patch.dict("sys.modules", {"kokoro_onnx": None, "onnxruntime": None}):
            runtime = SpeechRuntime(Path(directory), public=True, mode="browser", renderer=render)
            self.assertEqual(runtime.diagnostics(), {"mode": "browser", "configured": True, "modelLoaded": False})
            with self.assertRaises(SpeechUnavailable) as error:
                runtime.render("Hello", "af_heart", .9)
            self.assertEqual(error.exception.code, "browser_tts")
            self.assertEqual(error.exception.status, 409)
            self.assertIsNone(runtime._worker)
            render.assert_not_called()

    def test_lazy_kokoro_missing_models_has_controlled_error(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = SpeechRuntime(Path(directory), mode="kokoro")
            self.assertIsNone(runtime._synth)
            self.assertFalse(runtime.diagnostics()["configured"])
            with self.assertRaises(SpeechUnavailable) as error:
                runtime.render("Hello", "af_heart", .9)
            self.assertEqual(error.exception.code, "voice_models_missing")

    def test_explicit_external_privacy_gate_precedes_provider_import(self):
        with patch.dict("os.environ", {"VANI_ALLOW_EXTERNAL_TTS": "false", "CARTESIA_API_KEY": "fake-test-key"}):
            runtime = SpeechRuntime(Path("missing"), mode="cartesia")
            with self.assertRaises(SpeechUnavailable) as error:
                runtime.render("Fictional patient", "af_heart", .9)
            self.assertEqual(error.exception.code, "external_voice_disabled")

    def test_single_flight_shares_identical_concurrent_work_and_cache(self):
        entered, release = threading.Event(), threading.Event()
        def render(*args):
            entered.set()
            self.assertTrue(release.wait(2))
            return b"RIFF-test-audio"
        renderer = Mock(side_effect=render)
        runtime = SpeechRuntime(Path("missing"), mode="kokoro", renderer=renderer)
        with ThreadPoolExecutor(max_workers=4) as pool:
            first = pool.submit(runtime.render, "Hello", "af_heart", .9)
            self.assertTrue(entered.wait(2))
            second = pool.submit(runtime.render, "Hello", "af_heart", .9)
            third = pool.submit(runtime.render, "Hello", "af_heart", .9)
            release.set()
            results = [item.result(2) for item in (first, second, third)]
        self.assertEqual(renderer.call_count, 1)
        self.assertTrue(all(result.audio == b"RIFF-test-audio" for result in results))
        cached = runtime.render("Hello", "af_heart", .9)
        self.assertTrue(cached.cache_hit)
        self.assertIn("tts_queue;dur=", cached.server_timing)
        self.assertEqual(renderer.call_count, 1)

    def test_admission_is_bounded_and_queue_has_deadline(self):
        entered, release = threading.Event(), threading.Event()
        def render(*args):
            entered.set()
            self.assertTrue(release.wait(2))
            return b"RIFF-test-audio"
        runtime = SpeechRuntime(Path("missing"), mode="kokoro", renderer=render,
                                deadline_seconds=1, queue_seconds=.06, max_pending=2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(runtime.render, "First", "af_heart", .9)
            self.assertTrue(entered.wait(2))
            second = pool.submit(runtime.render, "Second", "af_heart", .9)
            limit = time.monotonic() + 1
            while len(runtime._flights) < 2 and time.monotonic() < limit:
                time.sleep(.001)
            with self.assertRaises(SpeechUnavailable) as error:
                runtime.render("Third", "af_heart", .9)
            self.assertEqual(error.exception.code, "voice_busy")
            with self.assertRaises(SpeechUnavailable) as queued:
                second.result(1)
            self.assertEqual(queued.exception.code, "voice_queue_timeout")
            release.set()
            self.assertTrue(first.result(1).audio)

    def test_timed_out_inference_keeps_single_worker_lock(self):
        entered, release = threading.Event(), threading.Event()
        renderer = Mock(side_effect=lambda *args: (entered.set(), release.wait(2), b"RIFF-test-audio")[-1])
        runtime = SpeechRuntime(Path("missing"), mode="kokoro", renderer=renderer,
                                deadline_seconds=.05, queue_seconds=.03, max_pending=2)
        with self.assertRaises(SpeechUnavailable) as error:
            runtime.render("First", "af_heart", .9)
        self.assertTrue(entered.is_set())
        self.assertEqual(error.exception.code, "voice_timeout")
        with self.assertRaises(SpeechUnavailable) as queued:
            runtime.render("Second", "af_heart", .9)
        self.assertEqual(queued.exception.code, "voice_queue_timeout")
        self.assertEqual(renderer.call_count, 1)
        release.set()
        runtime._jobs.join()
        # A timed out job is never placed into the reusable audio cache.
        self.assertEqual(len(runtime._cache), 0)
        self.assertEqual(renderer.call_count, 1)

    def test_cache_expires_and_logs_only_timing(self):
        renderer = Mock(return_value=b"RIFF-test-audio")
        runtime = SpeechRuntime(Path("missing"), mode="kokoro", renderer=renderer, cache_seconds=.01)
        with self.assertLogs("server.voice.tts_runtime", logging.INFO) as output:
            first = runtime.render("Private fictional name 9876543210", "af_heart", .9)
        self.assertFalse(first.cache_hit)
        self.assertNotIn("9876543210", " ".join(output.output))
        self.assertNotIn("fictional", " ".join(output.output))
        time.sleep(.02)
        self.assertFalse(runtime.render("Private fictional name 9876543210", "af_heart", .9).cache_hit)
        self.assertEqual(renderer.call_count, 2)

    def test_provider_error_details_are_not_returned(self):
        renderer = Mock(side_effect=RuntimeError("Authorization key secret-provider-value; patient text"))
        runtime = SpeechRuntime(Path("missing"), mode="kokoro", renderer=renderer)
        with self.assertRaises(SpeechUnavailable) as error:
            runtime.render("Hello", "af_heart", .9)
        self.assertNotIn("secret-provider-value", str(error.exception))
        self.assertNotIn("patient text", str(error.exception))


if __name__ == "__main__":
    unittest.main()

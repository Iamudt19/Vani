"""Bounded, process-local speech synthesis with single-flight caching.

The native synthesizer is deliberately serialized. A timed-out HTTP caller
does not interrupt native inference, but outstanding work remains bounded.
"""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import hashlib
import threading
import time


class SpeechBusy(Exception):
    """All synthesis slots are occupied."""


class SpeechTimeout(Exception):
    """The caller's wait budget elapsed."""


class SpeechFailed(Exception):
    """The synthesizer failed; the underlying exception may contain text."""


class SpeechQueue:
    def __init__(self, synthesize, *, max_pending=2, timeout=60, cache_bytes=16 * 1024 * 1024,
                 cache_ttl=120, report=None):
        self._synthesize = synthesize
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='vani-speech')
        self._lock = threading.RLock()
        self._pending = {}
        self._cache = OrderedDict()
        self._cache_size = 0
        self._max_pending = max_pending
        self._timeout = timeout
        self._cache_bytes = cache_bytes
        self._cache_ttl = cache_ttl
        self._report = report

    @staticmethod
    def _key(text, voice, speed):
        # Cache keys should not retain the patient's spoken text.
        return hashlib.sha256(repr((text, voice, speed)).encode('utf-8')).digest()

    def _prune(self, now):
        for key, (expires, audio) in list(self._cache.items()):
            if expires <= now:
                self._cache_size -= len(audio)
                del self._cache[key]

    def _run(self, submitted, text, voice, speed):
        started = time.monotonic()
        try:
            return self._synthesize(text, voice, speed)
        finally:
            if self._report:
                self._report(started - submitted, time.monotonic() - started)

    def _complete(self, key, future, cache):
        with self._lock:
            if self._pending.get(key) is not future:
                return
            self._pending.pop(key, None)
            if not cache or future.cancelled() or future.exception() is not None:
                return
            audio = future.result()
            if not isinstance(audio, bytes) or len(audio) > self._cache_bytes:
                return
            now = time.monotonic()
            self._prune(now)
            self._cache[key] = (now + self._cache_ttl, audio)
            self._cache_size += len(audio)
            # Bound entries as well as bytes, including very short replies.
            while self._cache_size > self._cache_bytes or len(self._cache) > 32:
                _, (_, removed) = self._cache.popitem(last=False)
                self._cache_size -= len(removed)

    def render(self, text, voice, speed, *, cache=True):
        # Uncached benchmark requests must not share results with normal calls.
        key = self._key(text, voice, speed) if cache else object()
        with self._lock:
            self._prune(time.monotonic())
            if cache and key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key][1]
            future = self._pending.get(key)
            if future is None:
                if len(self._pending) >= self._max_pending:
                    raise SpeechBusy()
                future = self._pool.submit(self._run, time.monotonic(), text, voice, speed)
                self._pending[key] = future
                future.add_done_callback(lambda done: self._complete(key, done, cache))
        try:
            return future.result(timeout=self._timeout)
        except TimeoutError:
            raise SpeechTimeout() from None
        except Exception:
            raise SpeechFailed() from None
        finally:
            # Future waiters can wake before its callbacks have completed.
            if future.done():
                self._complete(key, future, cache)

    def close(self):
        self._pool.shutdown(wait=True, cancel_futures=True)

"""Offline tests for bounded speech scheduling; no model or provider needed."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server' / 'voice'))
from speech_queue import SpeechQueue, SpeechBusy, SpeechFailed, SpeechTimeout


class SpeechQueueTest(unittest.TestCase):
    def test_identical_requests_share_one_synthesis(self):
        started, release = threading.Event(), threading.Event()
        calls = []

        def synth(*args):
            calls.append(args)
            started.set()
            release.wait(3)
            return b'RIFF test'

        queue = SpeechQueue(synth)
        try:
            with ThreadPoolExecutor(max_workers=2) as callers:
                first = callers.submit(queue.render, 'hello', 'voice', .9)
                self.assertTrue(started.wait(2))
                second = callers.submit(queue.render, 'hello', 'voice', .9)
                release.set()
                self.assertEqual(first.result(3), second.result(3))
            self.assertEqual(queue.render('hello', 'voice', .9), b'RIFF test')
            self.assertEqual(len(calls), 1)
        finally:
            release.set()
            queue.close()

    def test_timeout_keeps_native_work_bounded(self):
        started, release = threading.Event(), threading.Event()

        def synth(*args):
            started.set()
            release.wait(3)
            return b'audio'

        queue = SpeechQueue(synth, max_pending=1, timeout=.05)
        try:
            with self.assertRaises(SpeechTimeout):
                queue.render('one', 'voice', 1)
            self.assertTrue(started.is_set())
            with self.assertRaises(SpeechBusy):
                queue.render('two', 'voice', 1)
        finally:
            release.set()
            queue.close()

    def test_failure_is_sanitized_and_not_cached(self):
        calls = []

        def synth(*args):
            calls.append(1)
            raise RuntimeError('sensitive text')

        queue = SpeechQueue(synth)
        try:
            for _ in range(2):
                with self.assertRaises(SpeechFailed) as error:
                    queue.render('private', 'voice', 1)
                self.assertNotIn('sensitive', str(error.exception))
            self.assertEqual(len(calls), 2)
        finally:
            queue.close()

    def test_uncached_mode_runs_each_time(self):
        calls = []
        queue = SpeechQueue(lambda *args: calls.append(1) or b'audio')
        try:
            queue.render('hello', 'voice', 1, cache=False)
            queue.render('hello', 'voice', 1, cache=False)
            self.assertEqual(len(calls), 2)
        finally:
            queue.close()


if __name__ == '__main__':
    unittest.main()

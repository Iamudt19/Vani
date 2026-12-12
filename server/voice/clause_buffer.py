"""Clause-level text splitter so TTS flushes on first comma or sentence boundary."""

from __future__ import annotations

import re

_CLAUSE_END_RE = re.compile(r"([.,?!;:\n।])(?:\s+|$)")


class ClauseSplitter:
    """Buffers streaming agent text and yields TTS-ready clauses immediately."""

    def __init__(self, *, min_clause_chars: int = 12) -> None:
        self._min_clause_chars = min_clause_chars
        self._buf = ""

    def push(self, text: str) -> list[str]:
        """Append incoming text and return zero or more complete clauses."""
        if not text:
            return []
        self._buf += text
        clauses: list[str] = []

        while True:
            match = _CLAUSE_END_RE.search(self._buf)
            if not match:
                break
            punct = match.group(1)
            end_idx = match.end()
            candidate = self._buf[:end_idx].strip()
            # Flush immediately on sentence terminators, or on commas once clause is substantial
            if punct in {".", "?", "!", "।", "\n"} or len(candidate) >= self._min_clause_chars:
                if candidate:
                    clauses.append(candidate)
                self._buf = self._buf[end_idx:]
            else:
                # Look for a later boundary if comma came after just 1-2 words
                next_match = _CLAUSE_END_RE.search(self._buf, pos=end_idx)
                if not next_match:
                    break
                end_idx = next_match.end()
                candidate = self._buf[:end_idx].strip()
                if candidate:
                    clauses.append(candidate)
                self._buf = self._buf[end_idx:]

        return clauses

    def flush(self) -> str | None:
        """Flush any trailing text at the end of a turn."""
        remaining = self._buf.strip()
        self._buf = ""
        return remaining or None

    def clear(self) -> None:
        """Discard buffered text (on barge-in or speculative cancel)."""
        self._buf = ""

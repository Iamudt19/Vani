"""Contract types for /server/knowledge."""

from __future__ import annotations

from dataclasses import dataclass

try:
    from contracts import KnowledgeResult  # type: ignore
except ImportError:

    @dataclass(frozen=True)
    class KnowledgeResult:
        """Grounded retrieval result from approved hospital data only."""

        answer: str
        source_id: str
        confidence: float

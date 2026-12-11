"""Root adapter exposing Aman's grounded knowledge package as server.knowledge."""

from __future__ import annotations

from pathlib import Path

_AMAN_KB_DIR = Path(__file__).resolve().parents[2] / "Aman" / "server" / "knowledge"
__path__ = [str(_AMAN_KB_DIR)]

from .medical_guard import is_disallowed_query
from .mock import mock_search
from .retriever import ApprovedKnowledgeRetriever, search
from .types import KnowledgeResult

__all__ = [
    "ApprovedKnowledgeRetriever",
    "KnowledgeResult",
    "is_disallowed_query",
    "mock_search",
    "search",
]

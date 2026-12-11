"""Public API for /server/knowledge."""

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

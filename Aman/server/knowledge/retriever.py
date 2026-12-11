"""Offline-capable grounded knowledge retriever over approved hospital documents only."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import unicodedata

from .medical_guard import is_disallowed_query
from .types import KnowledgeResult

_KB_PATH = Path(__file__).with_name("data") / "approved_kb.json"
_TOKEN_RE = re.compile(r"[\w\u0900-\u097F]+")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "at",
        "be",
        "can",
        "do",
        "does",
        "for",
        "from",
        "get",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "please",
        "tell",
        "the",
        "there",
        "to",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
        "hai",
        "hain",
        "ho",
        "ka",
        "ke",
        "ki",
        "ko",
        "kya",
        "me",
        "mein",
        "mujhe",
        "par",
        "pe",
        "se",
        "yeh",
        "क्या",
        "है",
        "हैं",
        "में",
        "के",
        "का",
        "की",
        "को",
        "से",
        "मुझे",
    }
)


@dataclass(frozen=True)
class _KBDoc:
    source_id: str
    lang: str
    topic: str
    title: str
    keywords: tuple[str, ...]
    answer: str
    tokens: tuple[str, ...]


def _tokenize(text: str) -> list[str]:
    norm = unicodedata.normalize("NFC", text).lower()
    return [t for t in _TOKEN_RE.findall(norm) if t not in _STOPWORDS and len(t) > 1]


class ApprovedKnowledgeRetriever:
    """BM25 + approved-keyword retriever over server/knowledge/data/approved_kb.json."""

    def __init__(self, kb_path: Path = _KB_PATH, threshold: float | None = None) -> None:
        raw = json.loads(kb_path.read_text(encoding="utf-8"))
        self.version: str = raw.get("version", "1.0.0")
        self.threshold: float = (
            threshold if threshold is not None else float(os.getenv("KNOWLEDGE_CONFIDENCE_THRESHOLD", "0.35"))
        )
        self._docs: list[_KBDoc] = []
        for entry in raw.get("documents", []):
            keywords = tuple(k.lower() for k in entry.get("keywords", []))
            combined = f"{entry.get('title', '')} {' '.join(keywords)} {entry.get('answer', '')}"
            tokens = tuple(_tokenize(combined))
            self._docs.append(
                _KBDoc(
                    source_id=entry["source_id"],
                    lang=entry.get("lang", "en"),
                    topic=entry.get("topic", ""),
                    title=entry.get("title", ""),
                    keywords=keywords,
                    answer=entry["answer"],
                    tokens=tokens,
                )
            )
        self._idf = self._compute_idf()

    def _compute_idf(self) -> dict[str, float]:
        n_docs = len(self._docs) or 1
        df: dict[str, int] = {}
        for doc in self._docs:
            for tok in set(doc.tokens):
                df[tok] = df.get(tok, 0) + 1
        return {tok: math.log(1 + (n_docs - freq + 0.5) / (freq + 0.5)) for tok, freq in df.items()}

    def _preferred_lang(self, query: str, lang: str) -> str:
        norm_lang = (lang or "en").lower()
        if _DEVANAGARI_RE.search(query) or norm_lang == "hi":
            return "hi"
        return "en"

    def search_sync(self, query: str, lang: str = "en") -> KnowledgeResult | None:
        """Search approved hospital documents; return None if disallowed or below threshold."""
        if is_disallowed_query(query) is not None:
            return None

        norm_query = unicodedata.normalize("NFC", query).lower().strip()
        q_tokens = _tokenize(norm_query)
        if not q_tokens:
            return None

        pref_lang = self._preferred_lang(norm_query, lang)
        best_doc: _KBDoc | None = None
        best_conf = 0.0

        for doc in self._docs:
            kw_hits = sum(1 for kw in doc.keywords if kw in norm_query)
            doc_tok_set = set(doc.tokens)
            overlap = [t for t in q_tokens if t in doc_tok_set]
            if not overlap and kw_hits == 0:
                continue

            idf_overlap = sum(self._idf.get(t, 1.0) for t in set(overlap))
            idf_total = sum(self._idf.get(t, 1.0) for t in set(q_tokens)) or 1.0
            lexical_score = idf_overlap / idf_total
            keyword_bonus = min(0.55, kw_hits * 0.28)
            lang_bonus = 0.06 if doc.lang == pref_lang else 0.0
            confidence = min(0.99, round(0.55 * lexical_score + keyword_bonus + lang_bonus, 3))

            if confidence > best_conf:
                best_conf = confidence
                best_doc = doc

        if best_doc is None or best_conf < self.threshold:
            return None

        return KnowledgeResult(
            answer=best_doc.answer,
            source_id=best_doc.source_id,
            confidence=best_conf,
        )

    async def search(self, query: str, lang: str = "en") -> KnowledgeResult | None:
        """Async contract entrypoint: knowledge.search(query, lang) -> KnowledgeResult | None."""
        return self.search_sync(query, lang)


_default_retriever = ApprovedKnowledgeRetriever()


async def search(query: str, lang: str = "en") -> KnowledgeResult | None:
    """Module-level async knowledge.search(query, lang) -> KnowledgeResult | None."""
    return await _default_retriever.search(query, lang)

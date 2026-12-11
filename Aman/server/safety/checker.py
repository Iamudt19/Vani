"""Deterministic, pure-rule emergency red-flag detector (<20 ms SLA, zero LLM calls)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Literal

from .normalizer import is_negated_in_clause, normalize_text, split_clauses
from .types import RedFlagResult

_RULES_PATH = Path(__file__).with_name("rules.json")
_SAFE_NONE = RedFlagResult(matched=False, category=None, severity=None, response_key="none")


@dataclass(frozen=True)
class _CompiledCategory:
    category: str
    severity: Literal["emergency", "urgent"]
    response_key: str
    absence_re: re.Pattern[str] | None
    symptom_re: re.Pattern[str] | None


def _compile_phrase_group(phrases: list[str]) -> re.Pattern[str] | None:
    if not phrases:
        return None
    # Sort longest first so multi-word phrases win over shorter subphrases.
    escaped = [re.escape(normalize_text(p)) for p in sorted(phrases, key=len, reverse=True) if p.strip()]
    if not escaped:
        return None
    # Boundary that works across ASCII and Devanagari combining marks.
    pattern = r"(?<!\S)(?:" + "|".join(escaped) + r")(?:s)?(?!\S)"
    return re.compile(pattern)


class DeterministicSafetyChecker:
    """Pure-rule emergency detector compiled once from rules.json."""

    def __init__(self, rules_path: Path = _RULES_PATH) -> None:
        raw = json.loads(rules_path.read_text(encoding="utf-8"))
        self.version: str = raw.get("version", "1.0.0")
        self._neg_prefixes: tuple[str, ...] = tuple(normalize_text(p) + " " for p in raw.get("negation_prefixes", []))
        self._neg_suffixes: tuple[str, ...] = tuple(" " + normalize_text(s) for s in raw.get("negation_suffixes", []))
        self._categories: list[_CompiledCategory] = [
            _CompiledCategory(
                category=entry["category"],
                severity=entry["severity"],
                response_key=entry["response_key"],
                absence_re=_compile_phrase_group(entry.get("absence_phrases", [])),
                symptom_re=_compile_phrase_group(entry.get("symptom_phrases", [])),
            )
            for entry in raw.get("categories", [])
        ]

    def check_sync(self, text: str, lang: str = "en") -> RedFlagResult:
        """Synchronous pure-rule check (< 2 ms typical)."""
        del lang  # Rules intentionally cover EN, HI, and Hinglish regardless of STT lang hint.
        norm = normalize_text(text)
        if not norm:
            return _SAFE_NONE

        clauses = split_clauses(norm)
        for cat in self._categories:
            for clause in clauses:
                if cat.absence_re is not None and cat.absence_re.search(clause):
                    return RedFlagResult(
                        matched=True,
                        category=cat.category,
                        severity=cat.severity,
                        response_key=cat.response_key,
                    )
                if cat.symptom_re is not None:
                    for match in cat.symptom_re.finditer(clause):
                        if not is_negated_in_clause(
                            clause,
                            match.start(),
                            match.end(),
                            self._neg_prefixes,
                            self._neg_suffixes,
                        ):
                            return RedFlagResult(
                                matched=True,
                                category=cat.category,
                                severity=cat.severity,
                                response_key=cat.response_key,
                            )
        return _SAFE_NONE

    async def check(self, text: str, lang: str = "en") -> RedFlagResult:
        """Async contract entrypoint: safety.check(text, lang) -> RedFlagResult."""
        return self.check_sync(text, lang)


_default_checker = DeterministicSafetyChecker()


async def check(text: str, lang: str = "en") -> RedFlagResult:
    """Module-level async safety.check(text, lang) -> RedFlagResult."""
    return await _default_checker.check(text, lang)

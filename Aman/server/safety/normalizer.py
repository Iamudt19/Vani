"""Fast text normalization and clause-level negation helpers for deterministic safety rules."""

from __future__ import annotations

import re
import unicodedata

_MULTI_SPACE_RE = re.compile(r"\s+")
_PUNCT_SPACE_RE = re.compile(r"[:()\[\]{}\"/\\]+")
_REPEAT_3_RE = re.compile(r"(.)\1{2,}")
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[,;\n.!?]+|\s+(?:but|however|though|lekin|par|magar|parantu|aur|and)\s+)"
)
# Normalize common Hinglish double-vowel elongations while preserving standard English words.
_HINGLISH_CANONICAL_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("nahin", "nahi"),
    ("nahee", "nahi"),
    ("nai ", "nahi "),
    ("taklif", "takleef"),
    ("behoosh", "behosh"),
    ("khood", "khud"),
)


def normalize_text(text: str) -> str:
    """Normalize text in < 1 ms for rule matching across EN, HI, and Hinglish."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFC", text).lower()
    norm = norm.replace("\u2019", "'").replace("\u2018", "'").replace("-", " ")
    norm = _PUNCT_SPACE_RE.sub(" ", norm)
    norm = _REPEAT_3_RE.sub(r"\1\1", norm)
    norm = _MULTI_SPACE_RE.sub(" ", norm).strip()
    padded = f" {norm} "
    for src, dst in _HINGLISH_CANONICAL_REPLACEMENTS:
        padded = padded.replace(f" {src}", f" {dst}")
    return padded.strip()


def split_clauses(normalized_text: str) -> list[str]:
    """Split normalized text into clauses so negation in one clause never masks another."""
    if not normalized_text:
        return []
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(normalized_text) if c.strip()]
    return clauses or [normalized_text]


def is_negated_in_clause(
    clause: str,
    start_idx: int,
    end_idx: int,
    negation_prefixes: tuple[str, ...],
    negation_suffixes: tuple[str, ...],
) -> bool:
    """Return True only if a negation cue directly precedes or follows the matched phrase."""
    before = clause[max(0, start_idx - 24) : start_idx]
    after = clause[end_idx : min(len(clause), end_idx + 24)]

    if any(before.endswith(prefix) or f" {prefix}" in before for prefix in negation_prefixes):
        return True
    if any(after.startswith(suffix) for suffix in negation_suffixes):
        return True
    return False

"""Zero-dependency mock of /server/knowledge for teammates."""

from __future__ import annotations

from .types import KnowledgeResult

_MOCK_ENTRIES: tuple[tuple[tuple[str, ...], KnowledgeResult], ...] = (
    (
        ("visiting", "visit"),
        KnowledgeResult(
            answer="Visiting hours are 11:00 AM-1:00 PM and 5:00 PM-7:00 PM daily. [Source: kb_visiting_hours_en]",
            source_id="kb_visiting_hours_en",
            confidence=0.91,
        ),
    ),
    (
        ("opd", "timing", "hours"),
        KnowledgeResult(
            answer="OPD runs Mon-Sat 8:30 AM-6:00 PM; Emergency is 24/7. [Source: kb_opd_timings_en]",
            source_id="kb_opd_timings_en",
            confidence=0.90,
        ),
    ),
    (
        ("icu", "bed", "ward"),
        KnowledgeResult(
            answer=(
                "General, Semi-Private, and Private beds support 10-minute holds; ICU requires a doctor's "
                "admission order. [Source: kb_bed_ward_policy_en]"
            ),
            source_id="kb_bed_ward_policy_en",
            confidence=0.89,
        ),
    ),
)


async def mock_search(query: str, lang: str = "en") -> KnowledgeResult | None:
    """Deterministic mock matching knowledge.search(query, lang) -> KnowledgeResult | None."""
    del lang
    lowered = (query or "").lower()
    for triggers, result in _MOCK_ENTRIES:
        if any(t in lowered for t in triggers):
            return result
    return None

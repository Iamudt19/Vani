from __future__ import annotations

from .contracts import KnowledgeResult


_APPROVED_FAQ: tuple[tuple[tuple[str, ...], KnowledgeResult], ...] = (
    (
        ("opd", "timing", "hours", "open", "time", "samay", "kab"),
        KnowledgeResult(
            answer="OPD hours are 8:00 AM to 8:00 PM, Monday through Saturday. Emergency services operate 24x7.",
            source_id="faq_opd_hours",
            confidence=0.95,
        ),
    ),
    (
        ("visiting", "visitor", "visit", "milne"),
        KnowledgeResult(
            answer="General ward visiting hours are 4:00 PM to 6:00 PM daily, with at most two visitors per patient.",
            source_id="faq_visiting_hours",
            confidence=0.92,
        ),
    ),
    (
        ("address", "location", "where", "parking", "kahan"),
        KnowledgeResult(
            answer="Cassette Memorial Hospital is located at 14 MG Road, Indiranagar, Bengaluru, with basement visitor parking available.",
            source_id="faq_location",
            confidence=0.94,
        ),
    ),
    (
        ("insurance", "cashless", "tpa", "payment"),
        KnowledgeResult(
            answer="We accept UPI, cards, netbanking, and major cashless TPA panels at the billing desk.",
            source_id="faq_billing",
            confidence=0.90,
        ),
    ),
)


class MockKnowledgeService:
    """In-process stub for Aman's knowledge.search (approved hospital info only)."""

    async def search(self, query: str, lang: str = "en") -> KnowledgeResult | None:
        del lang
        lowered = query.lower().strip()
        if not lowered:
            return None

        for keywords, result in _APPROVED_FAQ:
            if any(kw in lowered for kw in keywords):
                return result
        return None

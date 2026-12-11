"""Handoff packet builder, persistent/in-memory store, and human-request detector."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Literal
from uuid import uuid4

from .masking import mask_dict, mask_text, mask_turns
from .normalizer import normalize_text
from .types import HandoffPacket

_HUMAN_REQUEST_RE = re.compile(
    r"(?<!\S)(?:"
    r"talk to a person|speak to a person|talk to a human|speak to a human|"
    r"talk to someone|speak to someone|connect me to staff|human agent|"
    r"real person|live agent|receptionist se baat|insaan se baat|"
    r"kisi se baat|staff se baat|operator|manager se baat|"
    r"इंसान से बात|स्टाफ से बात|किसी से बात"
    r")(?!\S)"
)


def detect_human_request(text: str, lang: str = "en") -> bool:
    """Always-available deterministic trigger when caller asks to talk to a person."""
    del lang
    norm = normalize_text(text)
    if not norm:
        return False
    return _HUMAN_REQUEST_RE.search(norm) is not None


def build_handoff_packet(
    session_id: str,
    reason: str,
    urgency: Literal["emergency", "urgent", "normal"],
    summary: str,
    collected_fields: dict[str, Any] | None = None,
    turns: list[dict[str, str]] | None = None,
) -> HandoffPacket:
    """Create a PII-masked HandoffPacket with the last 5 conversation turns."""
    return HandoffPacket(
        handoff_id=f"hoff_{uuid4().hex[:8]}",
        session_id=session_id,
        reason=reason,
        urgency=urgency,
        summary=mask_text(summary),
        collected_fields=mask_dict(collected_fields or {}),
        last_5_turns=mask_turns(turns or [], limit=5),
        created_at=datetime.now(timezone.utc).isoformat(),
    )


class HandoffStore:
    """Stores escalation handoff packets and emits escalation + audit events."""

    def __init__(
        self,
        persist_path: Path | None = None,
        event_sink: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._packets: list[HandoffPacket] = []
        self._persist_path = persist_path
        self._event_sink = event_sink
        self._seq_by_session: dict[str, int] = {}

    def _next_seq(self, session_id: str) -> int:
        seq = self._seq_by_session.get(session_id, 0) + 1
        self._seq_by_session[session_id] = seq
        return seq

    async def record_and_push(self, packet: HandoffPacket) -> HandoffPacket:
        """Store the handoff packet and push an escalation WebSocket event if sink is configured."""
        self._packets.append(packet)
        if self._persist_path is not None:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            with self._persist_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(asdict(packet), ensure_ascii=False) + "\n")

        if self._event_sink is not None:
            ts = datetime.now(timezone.utc).isoformat()
            await self._event_sink(
                {
                    "type": "escalation",
                    "session_id": packet.session_id,
                    "ts": ts,
                    "seq": self._next_seq(packet.session_id),
                    "payload": {
                        "handoff_id": packet.handoff_id,
                        "reason": packet.reason,
                        "urgency": packet.urgency,
                        "summary": packet.summary,
                        "collected_fields": packet.collected_fields,
                        "last_5_turns": packet.last_5_turns,
                    },
                }
            )
            await self._event_sink(
                {
                    "type": "audit",
                    "session_id": packet.session_id,
                    "ts": ts,
                    "seq": self._next_seq(packet.session_id),
                    "payload": {
                        "actor": "safety_escalation",
                        "action": "handoff_created",
                        "detail_masked": f"Handoff {packet.handoff_id} ({packet.urgency}): {packet.reason}",
                    },
                }
            )
        return packet

    def list_packets(self, session_id: str | None = None) -> list[HandoffPacket]:
        """Return stored handoff packets, optionally filtered by session_id."""
        if session_id is None:
            return list(self._packets)
        return [p for p in self._packets if p.session_id == session_id]

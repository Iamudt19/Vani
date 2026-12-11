from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from server.db.masking import mask_payload
from server.tools.payments import confirm_payment_transaction, verify_razorpay_signature
from server.tools.schemas import get_tool_schemas

from .orchestrator import HospitalAgent


class SimulatePaymentRequest(BaseModel):
    session_id: Optional[str] = None
    hold_id: Optional[str] = None
    payment_id: Optional[str] = None
    status: str = "paid"
    source: str = "simulate_button"


class AgentTurnRequest(BaseModel):
    session_id: str
    text: str
    lang: str = "en"


class BedOverrideRequest(BaseModel):
    session_id: str
    hold_id: str
    actor: str = "bed_coordinator_staff"


def create_backend_router(agent: HospitalAgent) -> APIRouter:
    """Create FastAPI router exposing webhooks, simulate-payment, tool schemas, and session inspection."""
    router = APIRouter()

    @router.get("/api/tools/schemas")
    async def list_tool_schemas(include_internal: bool = False) -> dict[str, Any]:
        return {"tools": get_tool_schemas(include_internal=include_internal)}

    @router.get("/api/sessions/{session_id}")
    async def get_session_state(session_id: str) -> dict[str, Any]:
        session = await agent.repo.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session_not_found")
        messages = await agent.repo.list_mock_messages(session_id)
        audit = await agent.repo.list_audit(session_id)
        hold = await agent.repo.get_hold(session.active_hold_id) if session.active_hold_id else None
        return {
            "session_id": session.session_id,
            "state": session.state,
            "lang": session.lang,
            "verified": session.verified,
            "active_hold": {
                "hold_id": hold.id,
                "resource_type": hold.resource_type,
                "status": hold.status,
                "expires_at": hold.expires_at,
            }
            if hold
            else None,
            "collected_fields_masked": mask_payload(session.collected_fields),
            "mock_messages": messages,
            "audit_count": len(audit),
        }

    @router.post("/api/agent/turn")
    async def run_agent_turn(req: AgentTurnRequest) -> dict[str, Any]:
        chunks = []
        async for chunk in agent.handle_turn(req.session_id, req.text, req.lang):
            chunks.append({"kind": chunk.kind, "text": chunk.text})
        session = await agent.repo.get_session(req.session_id)
        return {
            "session_id": req.session_id,
            "state": session.state if session else "UNKNOWN",
            "verified": session.verified if session else False,
            "chunks": chunks,
        }

    @router.post("/webhooks/razorpay")
    async def razorpay_webhook(
        request: Request,
        x_razorpay_signature: Optional[str] = Header(default=None),
    ) -> dict[str, Any]:
        raw_body = await request.body()
        secret = agent.settings.razorpay_webhook_secret
        if not verify_razorpay_signature(raw_body, x_razorpay_signature or "", secret):
            raise HTTPException(status_code=401, detail="invalid_razorpay_signature")

        payload = await request.json()
        event_name = payload.get("event", "")
        if event_name and event_name not in ("payment.captured", "payment_link.paid"):
            return {"ok": True, "ignored_event": event_name}

        entity = payload.get("payload", {}).get("payment", {}).get("entity", {})
        plink_entity = payload.get("payload", {}).get("payment_link", {}).get("entity", {})
        notes = entity.get("notes") or plink_entity.get("notes") or {}

        try:
            result = await confirm_payment_transaction(
                agent.repo,
                agent.event_bus,
                agent.voice,
                session_id=notes.get("session_id") or payload.get("session_id"),
                hold_id=notes.get("hold_id") or plink_entity.get("reference_id") or payload.get("hold_id"),
                payment_link_id=plink_entity.get("id") or payload.get("payment_link_id"),
                provider_payment_id=str(entity.get("id") or f"rzp_{datetime.now(tz=timezone.utc).timestamp()}"),
                source="razorpay_webhook",
            )
            return result
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/webhooks/simulate-payment")
    async def simulate_payment(req: SimulatePaymentRequest) -> dict[str, Any]:
        """Demo fallback calling the exact same confirmation handler as the Razorpay webhook."""
        try:
            return await confirm_payment_transaction(
                agent.repo,
                agent.event_bus,
                agent.voice,
                session_id=req.session_id,
                hold_id=req.hold_id,
                payment_id=req.payment_id,
                provider_payment_id="sim_payment_button",
                source=req.source,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/dashboard/override-bed")
    async def override_bed(req: BedOverrideRequest) -> dict[str, Any]:
        try:
            hold = await agent.repo.override_bed_hold_atomic(hold_id=req.hold_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        expires_iso = datetime.fromtimestamp(hold.expires_at, tz=timezone.utc).isoformat()
        await agent.event_bus.emit(
            hold.session_id,
            "hold_update",
            {
                "hold_id": hold.id,
                "resource_type": hold.resource_type,
                "expires_at": expires_iso,
                "status": "overridden",
            },
        )
        await agent.repo.add_audit(
            hold.session_id,
            req.actor,
            "confirmed_bed_override",
            {"hold_id": hold.id, "bed_id": hold.resource_id},
        )
        await agent.event_bus.emit(
            hold.session_id,
            "audit",
            {
                "actor": req.actor,
                "action": "confirmed_bed_override",
                "detail_masked": f"Staff overrode bed hold {hold.id}.",
            },
        )
        return {"ok": True, "hold_id": hold.id, "status": hold.status}

    return router

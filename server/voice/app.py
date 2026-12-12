"""FastAPI WebSocket & HTTP server wiring voice, agent, DB, safety, tools, and payments."""

from __future__ import annotations

# The macOS demo runs this file directly. Module imports retain the FastAPI app.
if __name__ == "__main__" and not __package__:
    import runpy
    import sys
    from pathlib import Path

    if "--frontdesk" not in sys.argv:
        runpy.run_path(str(Path(__file__).with_name("careplus_app.py")), run_name="__main__")
        raise SystemExit

import asyncio
import json
import mimetypes
import os
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if not __package__:
    import sys as _sys

    _repo_root = str(Path(__file__).resolve().parents[2])
    if _repo_root not in _sys.path:
        _sys.path.insert(0, _repo_root)
    __package__ = "server.voice"

from fastapi import FastAPI, Header, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from contracts import EventEnvelope, EventType
from server.agent import ReceptionistAgent
from server.db import HospitalConfig, HospitalRepository
from server.knowledge import ApprovedKnowledgeRetriever
from server.safety import DeterministicSafetyChecker, mask_dict, mask_text
from server.tools import (
    HoldExpiryWorker,
    PaymentWebhookService,
    RazorpayAPIError,
    RazorpayAuthError,
    RazorpayValidationError,
    ScopedToolRegistry,
    StaffEscalationService,
    create_razorpay_order,
    sign_webhook_body,
    verify_razorpay_signature,
)

from .audio_cache import AudioCache
from .config import VoiceConfig, VoiceMode
from .metrics import TurnMetricsCollector
from .pipeline import VoiceSession
from .proactive import get_session_registry, say_proactive
from .providers import create_stt_provider, create_tts_provider


class ProactiveRequest(BaseModel):
    session_id: str
    text: str


class ModeRequest(BaseModel):
    mode: VoiceMode


class SMSRequest(BaseModel):
    message: str
    sender: str = "VANI-HOSP"


class KeypadVerifyRequest(BaseModel):
    session_id: str
    code: str


class StaffOverrideRequest(BaseModel):
    session_id: str
    hold_id: str
    reason: str


class HandoffBoardUpdateRequest(BaseModel):
    board_status: str
    staff_id: str | None = None
    note: str | None = None


class ManualDeskActionRequest(BaseModel):
    action: str
    payload: dict[str, Any] = {}
    staff_id: str = "frontdesk_staff"


class VoiceRenderRequest(BaseModel):
    text: str
    voice: str = "soft_warm"
    speed: float = 0.90
    lang: str = "en"


class CreateOrderRequest(BaseModel):
    amount: int
    currency: str = "INR"
    receipt: str | None = None
    session_id: str | None = None
    hold_id: str | None = None
    local_order_id: str | None = None


class VerifyPaymentRequest(BaseModel):
    razorpay_payment_id: str = ""
    razorpay_order_id: str = ""
    razorpay_signature: str = ""
    session_id: str | None = None


class LiveEventBus:
    """Thread/async-safe EventBus emitting masked ISO-timestamped EventEnvelopes."""

    def __init__(self) -> None:
        self._seq_by_session: dict[str, int] = defaultdict(int)
        self._listeners: list[Any] = []
        self.history: list[EventEnvelope] = []

    def subscribe(self, listener: Any) -> None:
        self._listeners.append(listener)

    async def emit(
        self, session_id: str, event_type: EventType, payload: dict[str, Any]
    ) -> EventEnvelope:
        self._seq_by_session[session_id] += 1
        seq = self._seq_by_session[session_id]
        masked_payload = mask_dict(payload)
        envelope = EventEnvelope(
            type=event_type,
            session_id=session_id,
            ts=datetime.now(timezone.utc).isoformat(),
            seq=seq,
            payload=masked_payload,
        )
        self.history.append(envelope)
        for listener in list(self._listeners):
            res = listener(envelope)
            if asyncio.iscoroutine(res):
                await res
        return envelope


class _ProactiveVoiceBridge:
    """Adapter exposing say_proactive(session_id, text) -> bool to PaymentWebhookService."""

    async def say_proactive(self, session_id: str, text: str) -> bool:
        return await say_proactive(session_id, text)


class VoiceRuntime:
    """Shared dependencies for live voice sessions, agent, tools, DB, and dashboard."""

    def __init__(
        self,
        *,
        config: VoiceConfig | None = None,
        hospital_config: HospitalConfig | None = None,
    ) -> None:
        self.config = config or VoiceConfig.from_env()
        self.hospital_config = hospital_config or HospitalConfig.from_env()
        self.repo = HospitalRepository(self.hospital_config)
        self.safety = DeterministicSafetyChecker()
        self.knowledge = ApprovedKnowledgeRetriever()
        self.event_bus = LiveEventBus()
        self.escalation = StaffEscalationService(self.repo, self.event_bus)
        self.tools = ScopedToolRegistry(
            repo=self.repo,
            knowledge=self.knowledge,
            event_bus=self.event_bus,
            escalation=self.escalation,
            oob_sender=self.send_oob_sms,
        )
        self.agent = ReceptionistAgent(
            repo=self.repo,
            safety=self.safety,
            tools=self.tools,
            event_bus=self.event_bus,
        )
        self.voice_bridge = _ProactiveVoiceBridge()
        self.payments = PaymentWebhookService(
            self.repo,
            self.event_bus,
            self.voice_bridge,
            oob_sms_sender=self.send_oob_sms,
        )
        self.hold_worker = HoldExpiryWorker(self.repo, self.event_bus, interval_sec=10.0)
        self.metrics = TurnMetricsCollector(self.event_bus)
        self.audio_cache = AudioCache(sample_rate=self.config.sample_rate)
        self.dashboard_clients: set[WebSocket] = set()
        self.call_sockets: dict[str, WebSocket] = {}
        self.oob_inbox: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._warm_task: asyncio.Task[None] | None = None
        self.event_bus.subscribe(self._broadcast_event)

    async def startup(self) -> None:
        tts = create_tts_provider(self.config)
        # Mark cache ready immediately (<5ms) so WebSocket/HTTP startup never blocks
        await self.audio_cache.warm(tts, use_provider=False)
        use_cloud_warm = not self.config.use_mock_providers and self.config.tts_provider in {"cartesia", "elevenlabs"}
        if use_cloud_warm:
            async def _warm_bg() -> None:
                try:
                    await tts.connect("cache-warm")
                    await self.audio_cache.warm(tts, use_provider=True)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
                finally:
                    await tts.close()

            self._warm_task = asyncio.create_task(_warm_bg())
        self.hold_worker.start()

    async def shutdown(self) -> None:
        if self._warm_task is not None and not self._warm_task.done():
            self._warm_task.cancel()
            try:
                await self._warm_task
            except (asyncio.CancelledError, Exception):
                pass
        await self.hold_worker.stop()

    async def send_oob_sms(self, session_id: str, sender: str, message: str) -> None:
        """Deliver OTP / secure verification link / payment link ONLY to the out-of-band phone panel."""
        entry = {"type": "mock_sms", "sender": sender, "message": message, "ts": time.time()}
        self.oob_inbox[session_id].append(entry)
        ws = self.call_sockets.get(session_id)
        if ws is not None:
            try:
                await ws.send_text(json.dumps(entry))
            except Exception:
                pass

    async def _broadcast_event(self, envelope: EventEnvelope) -> None:
        if not self.dashboard_clients:
            return
        payload = json.dumps(envelope.to_dict(), default=str)
        stale: list[WebSocket] = []
        for ws in list(self.dashboard_clients):
            try:
                await ws.send_text(payload)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.dashboard_clients.discard(ws)


runtime = VoiceRuntime()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await runtime.startup()
    try:
        yield
    finally:
        await runtime.shutdown()


app = FastAPI(title="Vani AI Hospital Receptionist", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "mode": runtime.config.mode,
        "stt_provider": runtime.config.stt_provider,
        "tts_provider": runtime.config.tts_provider,
        "use_mock_providers": runtime.config.use_mock_providers,
        "audio_cache_warmed": runtime.audio_cache.is_warmed,
        "active_sessions": get_session_registry().list_session_ids(),
    }


@app.get("/api/voice/metrics")
async def get_metrics(session_id: str | None = None) -> dict[str, Any]:
    return {
        "summary": runtime.metrics.summary(session_id=session_id),
        "turns": [
            r for r in runtime.metrics.records if session_id is None or r.get("session_id") == session_id
        ],
    }


@app.post("/api/voice/proactive")
async def post_proactive(req: ProactiveRequest) -> dict[str, Any]:
    ok = await say_proactive(req.session_id, req.text)
    return {"ok": ok, "session_id": req.session_id}


@app.post("/api/voice/session/{session_id}/mode")
async def post_session_mode(session_id: str, req: ModeRequest) -> dict[str, Any]:
    session = get_session_registry().get(session_id)
    if session is None:
        return {"ok": False, "error": "session_not_found"}
    await session.set_mode(req.mode)
    return {"ok": True, "session_id": session_id, "mode": req.mode}


@app.post("/api/voice/session/{session_id}/sms")
async def post_mock_sms(session_id: str, req: SMSRequest) -> dict[str, Any]:
    await runtime.send_oob_sms(session_id, req.sender, req.message)
    return {"ok": True, "session_id": session_id}


@app.get("/api/sessions/{session_id}/notifications")
async def get_session_notifications(session_id: str) -> dict[str, Any]:
    return {
        "notifications": runtime.repo.list_notifications(session_id),
        "oob_sms": runtime.oob_inbox.get(session_id, []),
    }


@app.get("/api/judge/proof/{session_id}")
async def get_judge_proof(session_id: str) -> dict[str, Any]:
    """Staging-only judge proof endpoint combining authoritative DB state, handoff, and voice timings."""
    proof = runtime.repo.get_judge_proof(session_id)
    metrics_summary = runtime.metrics.summary(session_id=session_id)
    turns = [r for r in runtime.metrics.records if r.get("session_id") == session_id]
    return {
        **proof,
        "timings_summary": metrics_summary,
        "latest_turn": turns[-1] if turns else None,
        "turns": turns[-10:],
    }


@app.get("/api/debug/trace/{session_id}")
async def get_debug_trace(session_id: str) -> dict[str, Any]:
    """Return PII-redacted turn trace (transcript -> context -> NLU -> tool -> reply)."""
    return {
        "session_id": session_id,
        "traces": runtime.agent.get_traces(session_id),
    }


@app.get("/api/frontdesk/console")
async def get_frontdesk_console() -> dict[str, Any]:
    """Return live Frontdesk team console: calls, department queues, callbacks board, evals, and records."""
    active_ids = get_session_registry().list_session_ids()
    console = runtime.repo.get_frontdesk_console(active_sessions=active_ids)
    # Attach recent trace eval summaries for Quality Review view
    reviews: list[dict[str, Any]] = []
    for sid, trace_list in list(runtime.agent.traces.items())[-15:]:
        if not trace_list:
            continue
        latest = trace_list[-1]
        reviews.append(
            {
                "session_id": sid,
                "turns_count": len(trace_list),
                "last_intent": (latest.get("interpretation") or {}).get("intent"),
                "context_chips": latest.get("context_chips", []),
                "rules_checked": latest.get("rules_checked", []),
                "tools_ok": all(t.get("ok", True) for t in latest.get("tools", [])),
                "last_reply_masked": latest.get("spoken_reply_masked", ""),
            }
        )
    return {
        **console,
        "reviews": reviews,
        "metrics_summary": runtime.metrics.summary(),
    }


@app.post("/api/frontdesk/handoffs/{handoff_id}/status")
async def post_handoff_board_status(handoff_id: str, req: HandoffBoardUpdateRequest) -> JSONResponse:
    try:
        updated = runtime.repo.update_handoff_board_status(
            handoff_id,
            board_status=req.board_status,
            staff_id=req.staff_id,
            note=req.note,
        )
        return JSONResponse(status_code=200, content={"ok": True, "handoff": updated})
    except Exception as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.post("/api/frontdesk/manual-action")
async def post_frontdesk_manual_action(req: ManualDeskActionRequest) -> JSONResponse:
    """Execute a Front Desk manual action (book/cancel appointment, bed status, doctor fee, add nurse)."""
    try:
        result = runtime.repo.manual_frontdesk_action(
            action=req.action,
            payload=req.payload,
            staff_id=req.staff_id,
        )
        sid = str(req.payload.get("session_id") or "frontdesk-console")
        await runtime.event_bus.emit(
            sid,
            "audit",
            {
                "actor": req.staff_id,
                "action": f"manual:{req.action}",
                "detail_masked": str(result),
            },
        )
        return JSONResponse(status_code=200, content={"ok": True, "result": result})
    except Exception as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.post("/api/voice/preview")
async def post_voice_preview(req: VoiceRenderRequest) -> Response:
    """Render soft Kokoro WAV audio on demand for replay or voice preset preview."""
    from .providers.kokoro_provider import KokoroTTSProvider, kokoro_models_available

    if kokoro_models_available():
        provider = KokoroTTSProvider(
            sample_rate=runtime.config.sample_rate,
            voice=req.voice,
            speed=req.speed,
            softness_peak=runtime.config.kokoro_softness,
        )
        wav_bytes = await asyncio.to_thread(
            provider.render_wav_sync, req.text, req.lang, voice=req.voice, speed=req.speed
        )
        return Response(content=wav_bytes, media_type="audio/wav")
    return JSONResponse(status_code=503, content={"ok": False, "error": "Kokoro models not loaded."})


@app.post("/api/auth/verify-keypad")
async def post_verify_keypad(req: KeypadVerifyRequest) -> JSONResponse:
    try:
        res = runtime.repo.verify_keypad_otp(req.session_id, req.code)
    except Exception as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    if not res.get("verified"):
        return JSONResponse(status_code=401, content={"ok": False, **res})
    await _notify_verified_session(req.session_id, res)
    return JSONResponse(status_code=200, content={"ok": True, **res})


@app.get("/verify/{token}", response_class=HTMLResponse)
async def get_verify_magic_link(token: str, session_id: str) -> HTMLResponse:
    try:
        res = runtime.repo.verify_magic_link(session_id, token)
    except Exception as exc:
        return HTMLResponse(f"<h3>Verification failed: {mask_text(str(exc))}</h3>", status_code=400)
    await _notify_verified_session(session_id, res)
    return HTMLResponse(
        "<h2>Verification complete!</h2><p>You can return to your call—Vani has verified your session.</p>"
    )


async def _notify_verified_session(session_id: str, res: dict[str, Any]) -> None:
    ws = runtime.call_sockets.get(session_id)
    if ws is not None:
        try:
            await ws.send_text(json.dumps({"type": "session_verified", "patient_name": res.get("patient_name", "")}))
        except Exception:
            pass
    try:
        rec = runtime.repo.get_recovery_state(session_id)
        unann_appts = rec.get("unannounced_appointments", [])
        if unann_appts:
            a = unann_appts[0]
            runtime.repo.mark_announced(appointment_id=a["appointment_id"])
            await say_proactive(
                session_id,
                f"Welcome back {res.get('patient_name', '')}. Your payment cleared and your appointment with {a['doctor_name']} is confirmed. Booking reference: {a['appointment_id']}.",
            )
            return
        unann_cases = rec.get("unannounced_cases", [])
        if unann_cases:
            c = unann_cases[0]
            runtime.repo.mark_announced(case_id=c["case_id"])
            await say_proactive(
                session_id,
                f"Welcome back {res.get('patient_name', '')}. Payment was received, but your booking could not be confirmed ({c['reason']}). Staff reconciliation case {c['case_id']} and refund are underway.",
            )
            return
        pending_attempt = rec.get("pending_attempt")
        if pending_attempt:
            await say_proactive(
                session_id,
                f"Welcome back {res.get('patient_name', '')}. I recovered your existing hold {pending_attempt['hold_id']} (order {pending_attempt.get('order_id')}). Please use that payment link—no second payment is needed.",
            )
            return
    except Exception:
        pass
    session = runtime.repo.get_session(session_id)
    collected = session.get("collected") or {}
    if collected.get("selected_slot_id") or collected.get("intent") in {"book", "reschedule", "bed", "cancel"}:
        await say_proactive(
            session_id,
            f"Thank you {res.get('patient_name', '')}, your identity is verified. Say 'continue' or confirm your selection so I can proceed.",
        )
    else:
        await say_proactive(session_id, f"Thank you {res.get('patient_name', '')}, your identity is now verified.")


@app.get("/checkout/{order_id}", response_class=HTMLResponse)
async def get_sandbox_checkout(order_id: str) -> HTMLResponse:
    return HTMLResponse(
        f"""
        <html><body style="font-family:sans-serif;max-width:460px;margin:40px auto">
          <h2>Cassette Hospital — Sandbox Checkout</h2>
          <p>Order: <code>{order_id}</code></p>
          <form method="post" action="/checkout/{order_id}/pay">
            <button type="submit" style="padding:12px 20px;background:#0f766e;color:#fff;border:0;border-radius:8px;font-size:16px;cursor:pointer">
              Pay Sandbox Amount
            </button>
          </form>
        </body></html>
        """
    )


@app.post("/checkout/{order_id}/pay")
async def post_sandbox_checkout_pay(order_id: str) -> JSONResponse:
    with runtime.repo._lock:
        pay = runtime.repo._conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
    if pay is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "order_not_found"})
    body_obj = {
        "event_id": f"evt_sbx_{uuid.uuid4().hex[:10]}",
        "event": "payment.captured",
        "order_id": order_id,
        "amount_inr": pay["amount_inr"],
        "currency": pay["currency"],
        "status": "captured",
        "provider_payment_id": f"pay_sbx_{uuid.uuid4().hex[:8]}",
    }
    raw = json.dumps(body_obj).encode("utf-8")
    sig = sign_webhook_body(raw, runtime.hospital_config.webhook_secret)
    code, result = await runtime.payments.handle_raw_webhook(raw_body=raw, signature=sig)
    return JSONResponse(status_code=code, content=result)


@app.post("/api/create-order")
async def post_create_order(request: Request) -> JSONResponse:
    """Create a Razorpay order (amount in paise >= 100) via https://api.razorpay.com/v1/orders."""
    try:
        raw_json = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid JSON body."})

    if not isinstance(raw_json, dict) or raw_json.get("amount") is None:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Missing required field: amount (in paise)."})

    try:
        amount_paise = int(raw_json["amount"])
    except (TypeError, ValueError):
        return JSONResponse(status_code=400, content={"ok": False, "error": "amount must be an integer in paise."})

    currency = str(raw_json.get("currency") or "INR")
    receipt = str(raw_json["receipt"]) if raw_json.get("receipt") else None
    session_id = str(raw_json["session_id"]) if raw_json.get("session_id") else None
    hold_id = str(raw_json["hold_id"]) if raw_json.get("hold_id") else None
    local_order_id = str(raw_json["local_order_id"]) if raw_json.get("local_order_id") else None

    try:
        order = await asyncio.to_thread(
            create_razorpay_order,
            amount_paise=amount_paise,
            currency=currency,
            receipt=receipt,
        )
    except RazorpayValidationError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    except RazorpayAuthError as exc:
        return JSONResponse(status_code=401, content={"ok": False, "error": str(exc)})
    except RazorpayAPIError as exc:
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})

    # Optional link to an active Vani hold/payment row so verify-payment commits the booking on the call
    try:
        if not hold_id and local_order_id:
            with runtime.repo._lock:
                prow = runtime.repo._conn.execute(
                    "SELECT session_id, hold_id FROM payments WHERE order_id = ?",
                    (local_order_id,),
                ).fetchone()
                if prow:
                    session_id = session_id or prow["session_id"]
                    hold_id = prow["hold_id"]
        if session_id and hold_id:
            runtime.repo.link_external_payment_order(
                session_id=session_id,
                hold_id=hold_id,
                order_id=order["order_id"],
                amount_inr=max(1, int(round(order["amount"] / 100))),
                currency=order["currency"],
            )
    except Exception:
        pass

    return JSONResponse(
        status_code=200,
        content={
            "order_id": order["order_id"],
            "amount": order["amount"],
            "currency": order["currency"],
        },
    )


@app.post("/api/verify-payment")
async def post_verify_payment(request: Request) -> JSONResponse:
    """Verify Razorpay Standard Checkout HMAC-SHA256 signature and confirm linked booking."""
    try:
        raw_json = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "verified": False, "error": "Invalid JSON body."})

    if not isinstance(raw_json, dict):
        return JSONResponse(status_code=400, content={"ok": False, "verified": False, "error": "Invalid payload."})

    order_id = str(raw_json.get("razorpay_order_id") or "").strip()
    payment_id = str(raw_json.get("razorpay_payment_id") or "").strip()
    signature = str(raw_json.get("razorpay_signature") or "").strip()

    try:
        matched = verify_razorpay_signature(
            razorpay_order_id=order_id,
            razorpay_payment_id=payment_id,
            razorpay_signature=signature,
        )
    except RazorpayValidationError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "verified": False, "error": str(exc)})
    except RazorpayAuthError as exc:
        return JSONResponse(status_code=401, content={"ok": False, "verified": False, "error": str(exc)})

    if not matched:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "verified": False, "error": "Invalid payment signature. Payment not confirmed."},
        )

    # If this Razorpay order is linked to a hospital hold, commit booking & announce live
    booking_result: dict[str, Any] | None = None
    with runtime.repo._lock:
        pay_row = runtime.repo._conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
    if pay_row is not None:
        webhook_body = json.dumps(
            {
                "event_id": f"evt_rzp_{payment_id}",
                "event": "payment.captured",
                "order_id": order_id,
                "amount_inr": pay_row["amount_inr"],
                "currency": pay_row["currency"],
                "status": "captured",
                "provider_payment_id": payment_id,
            }
        ).encode("utf-8")
        internal_sig = sign_webhook_body(webhook_body, runtime.hospital_config.webhook_secret)
        _, booking_result = await runtime.payments.handle_raw_webhook(
            raw_body=webhook_body,
            signature=internal_sig,
        )

    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "verified": True,
            "order_id": order_id,
            "payment_id": payment_id,
            "booking": booking_result,
        },
    )


@app.post("/webhooks/payment")
@app.post("/webhooks/razorpay")
async def post_payment_webhook(
    request: Request,
    x_razorpay_signature: str | None = Header(default=None),
    x_payment_signature: str | None = Header(default=None),
) -> JSONResponse:
    raw = await request.body()
    sig = x_razorpay_signature or x_payment_signature
    code, result = await runtime.payments.handle_raw_webhook(raw_body=raw, signature=sig)
    return JSONResponse(status_code=code, content=result)


@app.post("/api/staff/override-bed")
async def post_staff_override(
    req: StaffOverrideRequest,
    x_staff_id: str | None = Header(default=None),
    x_staff_role: str | None = Header(default=None),
    x_hospital_id: str | None = Header(default=None),
) -> JSONResponse:
    if not x_staff_id or not x_staff_role or not x_hospital_id:
        return JSONResponse(status_code=401, content={"ok": False, "error": "missing_staff_credentials"})
    runtime.repo.get_or_create_session(req.session_id, hospital_id=x_hospital_id)
    runtime.repo.assign_staff_identity(
        req.session_id,
        staff_id=x_staff_id,
        staff_role=x_staff_role,
        hospital_id=x_hospital_id,
    )
    res = await runtime.tools.call_tool(
        req.session_id,
        "staff_override_bed_hold",
        {"hold_id": req.hold_id, "reason": req.reason},
        allow_staff=True,
    )
    return JSONResponse(status_code=200 if res.get("ok") else 403, content=res)


@app.websocket("/ws/events")
@app.websocket("/ws/dashboard")
async def ws_dashboard(websocket: WebSocket) -> None:
    await websocket.accept()
    runtime.dashboard_clients.add(websocket)
    try:
        for env in runtime.event_bus.history[-100:]:
            await websocket.send_text(json.dumps(env.to_dict(), default=str))
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            action = msg.get("action")
            session_id = str(msg.get("session_id") or "")
            if action == "simulate_payment_success" and session_id:
                with runtime.repo._lock:
                    pay = runtime.repo._conn.execute(
                        "SELECT * FROM payments WHERE session_id = ? AND status = 'link_sent' ORDER BY created_at DESC LIMIT 1",
                        (session_id,),
                    ).fetchone()
                if pay is not None:
                    await post_sandbox_checkout_pay(pay["order_id"])
            elif action == "staff_bed_override" and session_id:
                hold_id = str(msg.get("hold_id") or "")
                staff_sess = f"staff_{uuid.uuid4().hex[:6]}"
                runtime.repo.get_or_create_session(staff_sess)
                runtime.repo.assign_staff_identity(
                    staff_sess,
                    staff_id="staff_bed_coord",
                    staff_role="bed_coordinator",
                    hospital_id=runtime.hospital_config.default_hospital_id,
                )
                await runtime.tools.call_tool(
                    staff_sess,
                    "staff_override_bed_hold",
                    {"hold_id": hold_id, "reason": "Dashboard staff override"},
                    allow_staff=True,
                )
    except WebSocketDisconnect:
        pass
    finally:
        runtime.dashboard_clients.discard(websocket)


@app.websocket("/ws/call/{session_id}")
async def ws_call(websocket: WebSocket, session_id: str) -> None:
    await websocket.accept()
    if not runtime.audio_cache.is_warmed:
        await runtime.startup()

    runtime.repo.get_or_create_session(session_id)
    runtime.repo.update_session(session_id, active=True)
    runtime.call_sockets[session_id] = websocket
    send_lock = asyncio.Lock()

    async def send_audio(pcm16: bytes, turn_id: str | None, is_first: bool) -> None:
        async with send_lock:
            if is_first and turn_id is not None:
                await websocket.send_text(
                    json.dumps(
                        {
                            "type": "turn_audio_start",
                            "turn_id": turn_id,
                            "server_ts_ms": time.perf_counter() * 1000.0,
                        }
                    )
                )
            await websocket.send_bytes(pcm16)

    async def send_control(payload: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_text(json.dumps(payload))

    session = VoiceSession(
        session_id=session_id,
        config=runtime.config,
        stt=create_stt_provider(runtime.config),
        tts=create_tts_provider(runtime.config),
        safety=runtime.safety,
        agent=runtime.agent,
        escalator=runtime.escalation,
        event_bus=runtime.event_bus,
        metrics=runtime.metrics,
        audio_cache=runtime.audio_cache,
        on_audio=send_audio,
        on_control=send_control,
    )
    registry = get_session_registry()
    registry.register(session)
    await session.start()

    try:
        await send_control(
            {
                "type": "session_ready",
                "session_id": session_id,
                "mode": session.mode,
                "sample_rate": runtime.config.sample_rate,
                "stt_provider": runtime.config.stt_provider,
                "tts_provider": runtime.config.tts_provider,
            }
        )
        disclosure_task = asyncio.create_task(session.send_ai_disclosure())
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                await session.push_audio(msg["bytes"])
            elif msg.get("text") is not None:
                data = json.loads(msg["text"])
                await _handle_client_control(session, data, send_control)
    except WebSocketDisconnect:
        pass
    finally:
        if "disclosure_task" in locals() and not disclosure_task.done():
            disclosure_task.cancel()
        registry.unregister(session_id)
        runtime.call_sockets.pop(session_id, None)
        runtime.repo.mark_call_disconnected(session_id)
        await session.close()


async def _handle_client_control(
    session: VoiceSession,
    data: dict[str, Any],
    send_control: Any,
) -> None:
    msg_type = data.get("type")
    if msg_type == "vad_start":
        await session.trigger_barge_in(reason="client_vad_start")
    elif msg_type == "vad_end":
        t0_ms = data.get("t0_ms")
        session.mark_vad_speech_end(t0_client_ms=float(t0_ms) if t0_ms is not None else None)
    elif msg_type == "audio_played":
        turn_id = data.get("turn_id")
        t_audio_ms = data.get("t_audio_ms")
        if turn_id and t_audio_ms is not None:
            await session.record_client_audio_played(str(turn_id), float(t_audio_ms))
    elif msg_type == "set_mode":
        mode_val = "naive" if data.get("mode") == "naive" else "optimized"
        await session.set_mode(mode_val)
    elif msg_type == "set_voice_settings":
        await session.set_voice_profile(
            voice=str(data["voice"]) if data.get("voice") else None,
            speed=float(data["speed"]) if data.get("speed") is not None else None,
        )
    elif msg_type == "talk_to_person":
        await session.handle_talk_to_person()
    elif msg_type == "keypad_otp":
        code = str(data.get("code", "")).strip()
        try:
            res = runtime.repo.verify_keypad_otp(session.session_id, code)
        except Exception as exc:
            await send_control({"type": "verification_error", "error": str(exc)})
            return
        if res.get("verified"):
            await send_control({"type": "session_verified", "patient_name": res.get("patient_name", "")})
            await _notify_verified_session(session.session_id, res)
        else:
            await send_control({"type": "verification_error", "error": f"Invalid code. Attempts remaining: {res.get('attempts_remaining', 0)}"})
    elif msg_type == "text_turn":
        text = str(data.get("text", "")).strip()
        lang = str(data.get("lang", "en"))
        t0_ms = data.get("t0_ms")
        if text:
            await session.inject_text_turn(
                text,
                lang=lang,
                t0_client_ms=float(t0_ms) if t0_ms is not None else None,
            )
    elif msg_type == "clock_ping":
        await send_control(
            {
                "type": "clock_pong",
                "client_ts_ms": data.get("client_ts_ms"),
                "server_ts_ms": time.perf_counter() * 1000.0,
            }
        )


_DIST_DIR = Path(__file__).resolve().parents[2] / "web" / "frontdesk" / "dist"


@app.get("/{full_path:path}")
async def serve_spa(full_path: str) -> Response:
    """Serve built React call & Frontdesk console UI so http://127.0.0.1:8770 works directly."""
    if not _DIST_DIR.is_dir():
        return JSONResponse(status_code=404, content={"detail": "Frontend dist not built yet."})
    rel = full_path.lstrip("/") or "index.html"
    target = (_DIST_DIR / rel).resolve()
    if not target.is_relative_to(_DIST_DIR.resolve()) or not target.is_file():
        target = (_DIST_DIR / "index.html").resolve()
    if not target.is_file():
        return JSONResponse(status_code=404, content={"detail": "index.html not found."})
    mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return Response(content=target.read_bytes(), media_type=mime)


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("VANI_PORT") or os.getenv("VOICE_PORT") or "8770")
    uvicorn.run(app, host="127.0.0.1", port=port)

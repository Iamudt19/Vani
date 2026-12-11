from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from server.agent.stubs.contracts import EventBus, VoiceService
from server.db.config import BackendSettings
from server.db.masking import mask_payload
from server.db.repository import DatabaseRepository

from .availability import check_bed_availability, check_doctor_availability
from .booking import cancel_appointment, hold_bed, hold_slot, reschedule_appointment
from .escalation import escalate_to_staff
from .guardrails import ToolExecutionError, ToolTimeoutError
from .payments import NotificationCallback, create_payment_link
from .pharmacy import check_pharmacy
from .verification import SmsCallback, identify_by_phone, register_patient, send_otp, verify_dob, verify_otp


class ToolRegistry:
    """Central tool dispatcher with fault injection, latency timing, and masked tool_call events."""

    def __init__(
        self,
        repo: DatabaseRepository,
        event_bus: EventBus,
        voice: VoiceService,
        settings: BackendSettings | None = None,
        *,
        on_mock_sms: SmsCallback | None = None,
        on_mock_notification: NotificationCallback | None = None,
    ) -> None:
        self.repo = repo
        self.event_bus = event_bus
        self.voice = voice
        self.settings = settings or repo.settings
        self.on_mock_sms = on_mock_sms
        self.on_mock_notification = on_mock_notification
        self._transient_timeouts: dict[str, int] = {}
        self._transient_errors: dict[str, int] = {}

    def inject_timeout(self, tool_name: str, count: int = 1) -> None:
        self._transient_timeouts[tool_name] = count

    def inject_error(self, tool_name: str, count: int = 1) -> None:
        self._transient_errors[tool_name] = count

    async def call(self, session_id: str, name: str, args: dict[str, Any]) -> Any:
        t0 = time.perf_counter()
        ok = False
        result: Any = None
        try:
            if self.settings.simulated_tool_delay_ms > 0:
                await asyncio.sleep(self.settings.simulated_tool_delay_ms / 1000.0)

            if self._consume_fault(self._transient_timeouts, name) or name in self.settings.simulated_timeout_tools:
                raise ToolTimeoutError(f"Simulated timeout in tool '{name}'")
            if self._consume_fault(self._transient_errors, name) or name in self.settings.simulated_error_tools:
                raise ToolExecutionError(f"Simulated failure in tool '{name}'")

            handler = self._resolve_handler(name)
            result = await handler(session_id, args)
            ok = bool(result.get("ok", True)) if isinstance(result, dict) else True
            return result
        except Exception as exc:
            result = {"ok": False, "error": str(exc), "error_type": type(exc).__name__}
            raise
        finally:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            masked_args = mask_payload(args)
            masked_res = mask_payload(result)
            await self.event_bus.emit(
                session_id,
                "tool_call",
                {
                    "name": name,
                    "args_masked": masked_args if isinstance(masked_args, dict) else {"value": masked_args},
                    "result_masked": masked_res if isinstance(masked_res, dict) else {"value": str(masked_res)},
                    "ms": elapsed_ms,
                    "ok": ok,
                },
            )

    def _consume_fault(self, store: dict[str, int], name: str) -> bool:
        rem = store.get(name, 0)
        if rem > 0:
            store[name] = rem - 1
            return True
        return False

    def _resolve_handler(self, name: str) -> Callable[[str, dict[str, Any]], Awaitable[Any]]:
        handlers: dict[str, Callable[[str, dict[str, Any]], Awaitable[Any]]] = {
            "check_doctor_availability": self._h_check_doctor_availability,
            "check_bed_availability": self._h_check_bed_availability,
            "hold_slot": self._h_hold_slot,
            "hold_bed": self._h_hold_bed,
            "create_payment_link": self._h_create_payment_link,
            "reschedule_appointment": self._h_reschedule_appointment,
            "cancel_appointment": self._h_cancel_appointment,
            "check_pharmacy": self._h_check_pharmacy,
            "escalate_to_staff": self._h_escalate_to_staff,
            "identify_by_phone": self._h_identify_by_phone,
            "register_patient": self._h_register_patient,
            "verify_dob": self._h_verify_dob,
            "send_otp": self._h_send_otp,
            "verify_otp": self._h_verify_otp,
        }
        if name not in handlers:
            raise ValueError(f"Unknown tool: {name}")
        return handlers[name]

    async def _h_check_doctor_availability(self, _sid: str, args: dict[str, Any]) -> Any:
        return await check_doctor_availability(
            self.repo,
            department=args.get("department"),
            doctor_name=args.get("doctor_name"),
            date=args.get("date"),
            time_window=args.get("time_window"),
        )

    async def _h_check_bed_availability(self, _sid: str, args: dict[str, Any]) -> Any:
        return await check_bed_availability(
            self.repo,
            self.settings.hospital,
            ward_type=args.get("ward_type"),
            date=args.get("date"),
        )

    async def _h_hold_slot(self, sid: str, args: dict[str, Any]) -> Any:
        return await hold_slot(
            self.repo,
            self.event_bus,
            self.settings.hospital,
            session_id=args.get("session_id", sid),
            slot_id=str(args["slot_id"]),
        )

    async def _h_hold_bed(self, sid: str, args: dict[str, Any]) -> Any:
        return await hold_bed(
            self.repo,
            self.event_bus,
            self.settings.hospital,
            session_id=args.get("session_id", sid),
            bed_id=str(args["bed_id"]),
            urgency=str(args.get("urgency", "planned")),
        )

    async def _h_create_payment_link(self, sid: str, args: dict[str, Any]) -> Any:
        return await create_payment_link(
            self.repo,
            self.event_bus,
            self.voice,
            self.settings,
            session_id=args.get("session_id", sid),
            hold_id=str(args["hold_id"]),
            resource_type=args["resource_type"],
            on_mock_notification=self.on_mock_notification,
        )

    async def _h_reschedule_appointment(self, sid: str, args: dict[str, Any]) -> Any:
        return await reschedule_appointment(
            self.repo,
            self.event_bus,
            session_id=args.get("session_id", sid),
            appointment_id=str(args["appointment_id"]),
            new_slot_id=str(args["new_slot_id"]),
        )

    async def _h_cancel_appointment(self, sid: str, args: dict[str, Any]) -> Any:
        return await cancel_appointment(
            self.repo,
            self.event_bus,
            session_id=args.get("session_id", sid),
            appointment_id=str(args["appointment_id"]),
            reason=str(args.get("reason", "caller_requested")),
        )

    async def _h_check_pharmacy(self, sid: str, args: dict[str, Any]) -> Any:
        return await check_pharmacy(
            self.repo,
            self.event_bus,
            session_id=args.get("session_id", sid),
            prescription_id=args.get("prescription_id"),
            medication_name=args.get("medication_name"),
        )

    async def _h_escalate_to_staff(self, sid: str, args: dict[str, Any]) -> Any:
        packet = await escalate_to_staff(
            self.repo,
            self.event_bus,
            session_id=args.get("session_id", sid),
            reason=str(args.get("reason", "caller_requested")),
            urgency=str(args.get("urgency", "normal")),
            summary=str(args.get("summary", "")),
            collected_fields=args.get("collected_fields"),
        )
        return {
            "ok": True,
            "handoff_id": packet.handoff_id,
            "session_id": packet.session_id,
            "reason": packet.reason,
            "urgency": packet.urgency,
            "summary": packet.summary,
        }

    async def _h_identify_by_phone(self, sid: str, args: dict[str, Any]) -> Any:
        return await identify_by_phone(
            self.repo,
            self.event_bus,
            session_id=args.get("session_id", sid),
            phone=str(args["phone"]),
        )

    async def _h_register_patient(self, sid: str, args: dict[str, Any]) -> Any:
        return await register_patient(
            self.repo,
            self.event_bus,
            session_id=args.get("session_id", sid),
            full_name=str(args["full_name"]),
            phone=str(args["phone"]),
            dob=str(args["dob"]),
            email=str(args.get("email", "")),
            preferred_lang=str(args.get("preferred_lang", "en")),
        )

    async def _h_verify_dob(self, sid: str, args: dict[str, Any]) -> Any:
        return await verify_dob(
            self.repo,
            self.event_bus,
            self.settings.hospital,
            session_id=args.get("session_id", sid),
            dob=str(args["dob"]),
        )

    async def _h_send_otp(self, sid: str, args: dict[str, Any]) -> Any:
        return await send_otp(
            self.repo,
            self.event_bus,
            self.settings.hospital,
            session_id=args.get("session_id", sid),
            on_mock_sms=self.on_mock_sms,
        )

    async def _h_verify_otp(self, sid: str, args: dict[str, Any]) -> Any:
        return await verify_otp(
            self.repo,
            self.event_bus,
            self.settings.hospital,
            session_id=args.get("session_id", sid),
            code=str(args["code"]),
        )

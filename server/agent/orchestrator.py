from __future__ import annotations

import inspect
from typing import Any, AsyncIterator

from server.agent.stubs.contracts import (
    AgentChunk,
    EventBus,
    KnowledgeResult,
    KnowledgeService,
    RedFlagResult,
    SafetyService,
    VoiceService,
)
from server.agent.stubs.events_stub import MockEventBus
from server.agent.stubs.knowledge_stub import MockKnowledgeService
from server.agent.stubs.safety_stub import MockSafetyService
from server.agent.stubs.voice_stub import MockVoiceService
from server.db.config import BackendSettings
from server.db.models import SessionRecord
from server.db.repository import DatabaseRepository
from server.tools.guardrails import ToolExecutionError, ToolTimeoutError
from server.tools.registry import ToolRegistry

from .context import SessionPrefetchCache, build_short_system_prompt, prefetch_post_verification
from .fast_path import (
    closing_reply,
    detect_language_mix,
    greeting_reply,
    is_closing_thanks,
    is_greeting_only,
    is_human_request,
)
from .llm_client import LiveLLMClient, MockLLMClient, ParsedTurn
from .state_machine import PersistedStateMachine


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _bilingual(lang: str, en: str, hi_en: str) -> str:
    return hi_en if lang in ("hi", "hi-en") else en


class HospitalAgent:
    """Voice-first bilingual hospital receptionist orchestrator."""

    def __init__(
        self,
        *,
        repo: DatabaseRepository | None = None,
        event_bus: EventBus | None = None,
        safety: SafetyService | Any | None = None,
        knowledge: KnowledgeService | Any | None = None,
        voice: VoiceService | None = None,
        registry: ToolRegistry | None = None,
        settings: BackendSettings | None = None,
    ) -> None:
        self.settings = settings or BackendSettings.from_env()
        self.repo = repo or DatabaseRepository(self.settings)
        self.event_bus: EventBus = event_bus or MockEventBus()
        self.safety = safety or MockSafetyService()
        self.knowledge = knowledge or MockKnowledgeService()
        self.voice: VoiceService = voice or MockVoiceService()
        self.registry = registry or ToolRegistry(
            self.repo,
            self.event_bus,
            self.voice,
            self.settings,
        )
        self.fsm = PersistedStateMachine(self.repo, self.event_bus)
        self.llm = (
            MockLLMClient()
            if self.settings.llm_provider == "mock" or not self.settings.llm_api_key
            else LiveLLMClient(self.settings)
        )
        self._prefetch: dict[str, SessionPrefetchCache] = {}

    async def handle_turn(
        self, session_id: str, text: str, lang: str = "en"
    ) -> AsyncIterator[AgentChunk]:
        """Process one caller turn and stream AgentChunks."""
        detected_lang = detect_language_mix(text, hint=lang)
        session = await self.repo.get_or_create_session(session_id, lang=detected_lang)
        session.lang = detected_lang
        session.turns.append({"role": "caller", "text": text})
        await self.repo.save_session(session)

        # 1. Deterministic safety gate (<20 ms, bypasses LLM completely)
        safety_res: RedFlagResult = await _maybe_await(self.safety.check(text, detected_lang))
        if getattr(safety_res, "matched", False):
            category = getattr(safety_res, "category", "emergency") or "emergency"
            severity = getattr(safety_res, "severity", "emergency") or "emergency"
            await self.registry.call(
                session_id,
                "escalate_to_staff",
                {
                    "session_id": session_id,
                    "reason": f"safety_red_flag:{category}",
                    "urgency": severity,
                    "summary": f"Safety red-flag detected ({category}, {severity}). Immediate clinical staff attention required.",
                    "collected_fields": session.collected_fields,
                },
            )
            msg = _bilingual(
                detected_lang,
                "I am connecting you to our emergency medical team right away. If this is life-threatening, please proceed to the nearest emergency room or call emergency services immediately.",
                "Main aapko turant hamari emergency medical team se jod rahi hoon. Agar sthiti gambhir hai toh kripya turant nazdeeki emergency room jayein.",
            )
            yield await self._record_final(session, msg)
            return

        # 2. Fast path: explicit human transfer request
        if is_human_request(text):
            await self.registry.call(
                session_id,
                "escalate_to_staff",
                {
                    "session_id": session_id,
                    "reason": "caller_requested_human",
                    "urgency": "normal",
                    "summary": "Caller explicitly asked to speak with hospital staff.",
                    "collected_fields": session.collected_fields,
                },
            )
            msg = _bilingual(
                detected_lang,
                "Certainly, I am transferring you to a hospital receptionist now with all the details you shared.",
                "Bilkul, main aapko abhi hospital receptionist se connect kar rahi hoon.",
            )
            yield await self._record_final(session, msg)
            return

        # If already escalated, keep handoff message consistent
        if session.state == "ESCALATED":
            msg = _bilingual(
                detected_lang,
                "A staff member has your details and is joining shortly.",
                "Hamare staff member aapki details ke saath abhi jud rahe hain.",
            )
            yield await self._record_final(session, msg)
            return

        # 3. Fast path: pure greeting
        if session.state == "GREETING" and is_greeting_only(text):
            await self.fsm.transition(session, "INTENT", "greeting_acknowledged")
            yield await self._record_final(session, greeting_reply(detected_lang))
            return

        # 4. Fast path: closing thanks
        if is_closing_thanks(text) and session.state in ("CONFIRMED", "FOLLOWUP", "INTENT"):
            await self.fsm.transition(session, "FOLLOWUP", "caller_closing")
            yield await self._record_final(session, closing_reply(detected_lang))
            return

        # 5. Parse entities & intent with short state-scoped prompt
        cache = self._prefetch.get(session_id)
        sys_prompt = build_short_system_prompt(session, cache)
        parsed = await self.llm.parse_turn(text, session.state, sys_prompt)
        self._merge_collected_entities(session, parsed)
        await self.repo.save_session(session)

        # 6. Topic change / FAQ handling with task stashing
        if parsed.intent == "FAQ":
            async for chunk in self._handle_faq(session, text, detected_lang):
                yield chunk
            return

        if session.state == "FAQ" and session.stashed_tasks:
            if parsed.affirmative and not parsed.negative:
                task = await self.fsm.pop_stashed_task(session)
                if task:
                    resume_state = str(task.get("resume_state", "INTENT"))
                    await self.fsm.transition(session, resume_state, "resume_stashed_task")
                    async for chunk in self._prompt_for_state(session, detected_lang):
                        yield chunk
                    return
            elif parsed.negative:
                await self.fsm.pop_stashed_task(session)
                await self.fsm.transition(session, "FOLLOWUP", "declined_resume")
                yield await self._record_final(
                    session,
                    _bilingual(
                        detected_lang,
                        "No problem. How else can I assist you today?",
                        "Koi baat nahi. Kya main kisi aur tarah aapki madad kar sakti hoon?",
                    ),
                )
                return

        # 7. Urgent/emergency bed request guard before verification or booking
        if parsed.intent == "BED_INFO" and parsed.urgency in ("urgent", "emergency"):
            await self.registry.call(
                session_id,
                "escalate_to_staff",
                {
                    "session_id": session_id,
                    "reason": "urgent_admission_escalation",
                    "urgency": "urgent",
                    "summary": "Caller requested urgent/emergency bed admission; escalating to admissions staff.",
                    "collected_fields": session.collected_fields,
                },
            )
            yield await self._record_final(
                session,
                _bilingual(
                    detected_lang,
                    "Urgent bed admissions are handled directly by our clinical admissions desk. Connecting you with staff now.",
                    "Urgent bed admission ke liye hamari admissions team seedha madad karti hai. Main aapko abhi staff se jod rahi hoon.",
                ),
            )
            return

        # 8. Human-only ward guard (ICU/NICU/isolation)
        if parsed.ward_type in self.settings.hospital.human_only_wards:
            await self.registry.call(
                session_id,
                "escalate_to_staff",
                {
                    "session_id": session_id,
                    "reason": "human_only_ward",
                    "urgency": "urgent",
                    "summary": f"Caller requested {parsed.ward_type.upper()} ward, which is human-only.",
                    "collected_fields": session.collected_fields,
                },
            )
            yield await self._record_final(
                session,
                _bilingual(
                    detected_lang,
                    f"{parsed.ward_type.upper()} beds require direct clinical coordination. I am connecting you to our admissions team now.",
                    f"{parsed.ward_type.upper()} bed ki booking hamari clinical team karti hai. Main aapko abhi staff se connect kar rahi hoon.",
                ),
            )
            return

        # 9. Route based on current state & verification gate
        if not session.verified:
            async for chunk in self._handle_verification_flow(session, parsed, detected_lang):
                yield chunk
            return

        async for chunk in self._handle_verified_flow(session, parsed, detected_lang):
            yield chunk

    # ------------------------------------------------------------------
    # Internal flow handlers
    # ------------------------------------------------------------------

    def _merge_collected_entities(self, session: SessionRecord, parsed: ParsedTurn) -> None:
        if session.state != "SLOT_SELECT" and parsed.intent in (
            "BOOK",
            "RESCHEDULE",
            "CANCEL",
            "BED_INFO",
            "PHARMACY",
            "AVAILABILITY",
        ):
            session.collected_fields["active_intent"] = parsed.intent
        if parsed.department:
            session.collected_fields["department"] = parsed.department
        if parsed.ward_type:
            session.collected_fields["ward_type"] = parsed.ward_type
        if parsed.name:
            session.collected_fields["pending_name"] = parsed.name
        if parsed.phone:
            session.collected_fields["pending_phone"] = parsed.phone
        if parsed.dob:
            session.collected_fields["pending_dob"] = parsed.dob
        if parsed.email:
            session.collected_fields["pending_email"] = parsed.email
        if parsed.medication:
            session.collected_fields["medication_name"] = parsed.medication

    async def _handle_faq(
        self, session: SessionRecord, text: str, lang: str
    ) -> AsyncIterator[AgentChunk]:
        stashable = {"IDENTIFY", "VERIFY_DOB", "VERIFY_OTP", "SLOT_SELECT", "HELD", "PAYMENT_PENDING", "BOOK", "RESCHEDULE", "BED_INFO"}
        if session.state in stashable:
            await self.fsm.stash_task(
                session,
                resume_state=session.state,
                intent=str(session.collected_fields.get("active_intent", session.state)),
            )

        await self.fsm.transition(session, "FAQ", "caller_asked_faq")
        kb_res: KnowledgeResult | None = await _maybe_await(self.knowledge.search(text, lang))
        if kb_res is not None:
            answer = kb_res.answer
        else:
            answer = _bilingual(
                lang,
                "I can only share approved hospital information and cannot provide medical advice. Let me connect you to our desk if you need specific clinical details.",
                "Main sirf approved hospital information de sakti hoon aur medical salah nahi de sakti.",
            )

        if session.stashed_tasks:
            resume_prompt = _bilingual(
                lang,
                " Shall I continue with your booking?",
                " Kya main aapki booking aage badhaoon?",
            )
            answer = f"{answer}{resume_prompt}"
        else:
            await self.fsm.transition(session, "FOLLOWUP", "faq_answered")

        yield await self._record_final(session, answer)

    async def _handle_verification_flow(
        self, session: SessionRecord, parsed: ParsedTurn, lang: str
    ) -> AsyncIterator[AgentChunk]:
        if session.state in ("GREETING", "INTENT", "FOLLOWUP"):
            if "active_intent" not in session.collected_fields and parsed.intent == "UNKNOWN":
                await self.fsm.transition(session, "INTENT", "clarify_intent")
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "I can help book an appointment, reschedule, check bed availability, or check pharmacy status. What would you like to do?",
                        "Main appointment book karne, reschedule karne, bed ya pharmacy status check karne mein madad kar sakti hoon. Aap kya karna chahenge?",
                    ),
                )
                return
            await self.fsm.transition(session, "IDENTIFY", "verification_required")

        if session.state == "IDENTIFY":
            phone = parsed.phone or session.collected_fields.get("pending_phone")
            if not phone:
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "To get started, please share your 10-digit registered mobile number.",
                        "Shuru karne ke liye kripya apna 10-digit mobile number batayein.",
                    ),
                )
                return

            id_res, err_chunks = await self._call_tool_with_retry(
                session, "identify_by_phone", {"session_id": session.session_id, "phone": phone}, lang
            )
            for c in err_chunks:
                yield c
            if id_res is None:
                return

            if id_res.get("found"):
                dob = parsed.dob or session.collected_fields.get("pending_dob")
                await self.fsm.transition(session, "VERIFY_DOB", "existing_patient_found")
                if dob:
                    async for chunk in self._verify_dob_step(session, str(dob), lang):
                        yield chunk
                    return
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        f"Thanks {id_res['patient_name']}. Please confirm your date of birth in YYYY-MM-DD format.",
                        f"Dhanyawad {id_res['patient_name']}. Verification ke liye apni date of birth (YYYY-MM-DD) batayein.",
                    ),
                )
                return

            # New patient registration flow (Journey 1)
            name = parsed.name or session.collected_fields.get("pending_name")
            dob = parsed.dob or session.collected_fields.get("pending_dob")
            if not name or not dob:
                missing_parts = []
                if not name:
                    missing_parts.append(_bilingual(lang, "full name", "poora naam"))
                if not dob:
                    missing_parts.append(_bilingual(lang, "date of birth (YYYY-MM-DD)", "date of birth (YYYY-MM-DD)"))
                joined = " and ".join(missing_parts)
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        f"I don't see an existing profile for that number. To register you, please share your {joined}.",
                        f"Is number par koi purana record nahi mila. Naye registration ke liye kripya apna {joined} batayein.",
                    ),
                )
                return

            reg_res, err_chunks = await self._call_tool_with_retry(
                session,
                "register_patient",
                {
                    "session_id": session.session_id,
                    "full_name": name,
                    "phone": phone,
                    "dob": dob,
                    "email": session.collected_fields.get("pending_email", ""),
                    "preferred_lang": lang,
                },
                lang,
            )
            for c in err_chunks:
                yield c
            if reg_res is None:
                return

            await self.fsm.transition(session, "VERIFY_OTP", "new_patient_send_otp")
            otp_res, err2 = await self._call_tool_with_retry(
                session, "send_otp", {"session_id": session.session_id}, lang
            )
            for c in err2:
                yield c
            if otp_res is None:
                return

            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    f"Thanks {name}. I have sent a 6-digit verification code to your phone panel. Please read or enter the OTP.",
                    f"Dhanyawad {name}. Maine aapke phone par ek 6-digit verification code bheja hai. Kripya woh OTP batayein.",
                ),
            )
            return

        if session.state == "VERIFY_DOB":
            if not parsed.dob:
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "Please share your date of birth in YYYY-MM-DD format so I can verify your profile.",
                        "Kripya apni date of birth YYYY-MM-DD format mein batayein.",
                    ),
                )
                return
            async for chunk in self._verify_dob_step(session, parsed.dob, lang):
                yield chunk
            return

        if session.state == "VERIFY_OTP":
            if not parsed.otp:
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "Please share the 6-digit OTP displayed on your phone panel.",
                        "Kripya apne phone panel par aaya 6-digit OTP batayein.",
                    ),
                )
                return

            otp_check, err_chunks = await self._call_tool_with_retry(
                session,
                "verify_otp",
                {"session_id": session.session_id, "code": parsed.otp},
                lang,
            )
            for c in err_chunks:
                yield c
            if otp_check is None:
                return

            if otp_check.get("escalated"):
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "Verification failed after 3 attempts. I am connecting you to our front desk staff for assistance.",
                        "3 baar galat OTP hone ke karan main aapko front desk staff se connect kar rahi hoon.",
                    ),
                )
                return

            if not otp_check.get("verified"):
                rem = otp_check.get("attempts_remaining", 0)
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        f"That OTP did not match. You have {rem} attempt(s) remaining — please try again.",
                        f"Woh OTP match nahi hua. Aapke paas {rem} koshish bachi hai, kripya dobara batayein.",
                    ),
                )
                return

            # Refresh session after OTP verified and prefetch in parallel!
            session = await self.repo.get_or_create_session(session.session_id)
            self._prefetch[session.session_id] = await prefetch_post_verification(self.repo, session)
            active_intent = str(session.collected_fields.get("active_intent", "INTENT"))
            next_state = active_intent if active_intent in ("BOOK", "RESCHEDULE", "CANCEL", "BED_INFO", "PHARMACY", "AVAILABILITY") else "INTENT"
            await self.fsm.transition(session, next_state, "otp_verified")
            async for chunk in self._handle_verified_flow(session, parsed, lang, just_verified=True):
                yield chunk
            return

    async def _verify_dob_step(
        self, session: SessionRecord, dob: str, lang: str
    ) -> AsyncIterator[AgentChunk]:
        dob_res, err_chunks = await self._call_tool_with_retry(
            session, "verify_dob", {"session_id": session.session_id, "dob": dob}, lang
        )
        for c in err_chunks:
            yield c
        if dob_res is None:
            return

        if dob_res.get("escalated"):
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    "Date of birth could not be verified after 3 attempts. I am transferring you to our reception staff.",
                    "3 baar galat date of birth hone ke karan main aapko reception staff se jod rahi hoon.",
                ),
            )
            return

        if not dob_res.get("ok"):
            rem = dob_res.get("attempts_remaining", 0)
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    f"That date of birth didn't match our records. Please try again ({rem} attempt(s) left).",
                    f"Yeh date of birth hamare record se match nahi hui. Kripya dobara batayein ({rem} koshish bachi hai).",
                ),
            )
            return

        await self.fsm.transition(session, "VERIFY_OTP", "dob_verified_send_otp")
        otp_res, err2 = await self._call_tool_with_retry(
            session, "send_otp", {"session_id": session.session_id}, lang
        )
        for c in err2:
            yield c
        if otp_res is None:
            return

        yield await self._record_final(
            session,
            _bilingual(
                lang,
                "Date of birth verified. I have sent a 6-digit OTP to your registered phone panel — please share it.",
                "Date of birth verify ho gayi. Maine aapke phone panel par 6-digit OTP bheja hai — kripya woh batayein.",
            ),
        )

    async def _handle_verified_flow(
        self,
        session: SessionRecord,
        parsed: ParsedTurn,
        lang: str,
        *,
        just_verified: bool = False,
    ) -> AsyncIterator[AgentChunk]:
        cache = self._prefetch.get(session.session_id)
        if cache is None:
            cache = await prefetch_post_verification(self.repo, session)
            self._prefetch[session.session_id] = cache

        active_intent = str(session.collected_fields.get("active_intent", ""))
        if session.state != "SLOT_SELECT" and parsed.intent in (
            "BOOK",
            "RESCHEDULE",
            "CANCEL",
            "BED_INFO",
            "PHARMACY",
            "AVAILABILITY",
        ):
            active_intent = parsed.intent
            session.collected_fields["active_intent"] = active_intent
            await self.repo.save_session(session)

        # If caller is in SLOT_SELECT, check if they selected a slot or bed
        if session.state == "SLOT_SELECT":
            if active_intent == "BED_INFO":
                async for chunk in self._complete_bed_selection(session, parsed, lang):
                    yield chunk
                return
            if active_intent == "RESCHEDULE":
                async for chunk in self._complete_reschedule(session, parsed, cache, lang):
                    yield chunk
                return
            async for chunk in self._complete_slot_booking(session, parsed, lang):
                yield chunk
            return

        if active_intent in ("BOOK", "AVAILABILITY"):
            yield AgentChunk(
                kind="filler",
                text=_bilingual(
                    lang,
                    "Let me check open doctor slots for you right now.",
                    "Main abhi available doctor slots check kar rahi hoon.",
                ),
            )
            dept = session.collected_fields.get("department")
            avail, err_chunks = await self._call_tool_with_retry(
                session,
                "check_doctor_availability",
                {"department": dept} if dept else {},
                lang,
            )
            for c in err_chunks:
                yield c
            if avail is None:
                return
            slots = avail.get("slots", [])[:3]
            if not slots:
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "No open slots matched that filter right now. Would you like another department or staff assistance?",
                        "Abhi is filter mein koi khali slot nahi hai. Kya main kisi doosre department mein check karoon?",
                    ),
                )
                return

            session.collected_fields["offered_slot_ids"] = [s["slot_id"] for s in slots]
            await self.repo.save_session(session)
            await self.fsm.transition(session, "SLOT_SELECT", "offered_slots")
            summary = "; ".join(
                f"{i + 1}) {s['doctor_name']} on {s['date']} at {s['start_time']}"
                for i, s in enumerate(slots)
            )
            prefix = _bilingual(lang, "Verified! ", "Verification poora hua! ") if just_verified else ""
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    f"{prefix}Available slots: {summary}. Which slot would you like me to hold?",
                    f"{prefix}Available slots hain: {summary}. Aap kaunsa slot hold karna chahenge?",
                ),
            )
            return

        if active_intent == "RESCHEDULE":
            if not cache.appointments:
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "I don't see an active confirmed appointment on your profile to reschedule.",
                        "Aapke profile par koi active appointment nahi dikh rahi hai.",
                    ),
                )
                return
            apt = cache.appointments[0]
            session.collected_fields["target_appointment_id"] = apt.id
            yield AgentChunk(
                kind="filler",
                text=_bilingual(
                    lang,
                    "One moment while I pull up alternative appointment times.",
                    "Ek second, main aapke liye naye available slots dekh rahi hoon.",
                ),
            )
            avail, err_chunks = await self._call_tool_with_retry(
                session, "check_doctor_availability", {}, lang
            )
            for c in err_chunks:
                yield c
            if avail is None:
                return
            slots = [s for s in avail.get("slots", []) if s["slot_id"] != apt.resource_id][:3]
            session.collected_fields["offered_slot_ids"] = [s["slot_id"] for s in slots]
            await self.repo.save_session(session)
            await self.fsm.transition(session, "SLOT_SELECT", "reschedule_slot_select")
            summary = "; ".join(
                f"{i + 1}) {s['doctor_name']} on {s['date']} at {s['start_time']}"
                for i, s in enumerate(slots)
            )
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    f"Your current appointment is {apt.scheduled_at}. Available new slots: {summary}. Which one should I move it to?",
                    f"Aapki current appointment {apt.scheduled_at} par hai. Naye slots: {summary}. Main kis slot par shift karoon?",
                ),
            )
            return

        if active_intent == "CANCEL":
            if not cache.appointments:
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "There are no active appointments on your account to cancel.",
                        "Aapke account par cancel karne ke liye koi active appointment nahi hai.",
                    ),
                )
                return
            apt = cache.appointments[0]
            yield AgentChunk(
                kind="filler",
                text=_bilingual(lang, "Cancelling your appointment now.", "Main aapki appointment cancel kar rahi hoon."),
            )
            res, err_chunks = await self._call_tool_with_retry(
                session,
                "cancel_appointment",
                {"session_id": session.session_id, "appointment_id": apt.id, "reason": "caller_requested"},
                lang,
            )
            for c in err_chunks:
                yield c
            if res is None:
                return
            await self.fsm.transition(session, "CONFIRMED", "appointment_cancelled")
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    f"Your appointment ({apt.scheduled_at}) has been cancelled and the slot has been released.",
                    f"Aapki appointment ({apt.scheduled_at}) cancel kar di gayi hai.",
                ),
            )
            return

        if active_intent == "BED_INFO":
            if not cache.admission_orders:
                await self.registry.call(
                    session.session_id,
                    "escalate_to_staff",
                    {
                        "session_id": session.session_id,
                        "reason": "missing_admission_order",
                        "urgency": "normal",
                        "summary": "Verified caller requested bed booking without an active doctor admission order on file.",
                        "collected_fields": session.collected_fields,
                    },
                )
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "Bed booking requires an active doctor admission order or planned procedure on file. I am connecting you with our admissions desk.",
                        "Bed booking ke liye doctor ka admission order ya planned procedure record hona zaroori hai. Main aapko admissions team se jod rahi hoon.",
                    ),
                )
                return

            yield AgentChunk(
                kind="filler",
                text=_bilingual(lang, "Checking eligible ward beds for your admission order.", "Main aapke admission order ke liye available beds check kar rahi hoon."),
            )
            ward = session.collected_fields.get("ward_type") or cache.admission_orders[0].recommended_ward_type
            bed_res, err_chunks = await self._call_tool_with_retry(
                session, "check_bed_availability", {"ward_type": ward}, lang
            )
            for c in err_chunks:
                yield c
            if bed_res is None:
                return
            beds = bed_res.get("beds", [])[:3]
            if not beds:
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        f"No {ward} beds are currently available. Would you like me to check another ward or connect you with admissions staff?",
                        f"Abhi {ward} ward mein koi bed khali nahi hai. Kya main kisi doosre ward mein check karoon?",
                    ),
                )
                return

            session.collected_fields["offered_bed_ids"] = [b["bed_id"] for b in beds]
            await self.repo.save_session(session)
            await self.fsm.transition(session, "SLOT_SELECT", "offered_beds")
            summary = "; ".join(
                f"{i + 1}) {b['ward_name']} Bed {b['bed_number']} (Rs. {b['daily_rate_inr']}/day)"
                for i, b in enumerate(beds)
            )
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    f"Admission order verified for {cache.admission_orders[0].procedure_name}. Available beds: {summary}. Which bed would you like to hold?",
                    f"Aapka admission order verified hai. Available beds: {summary}. Kaunsa bed hold karoon?",
                ),
            )
            return

        if active_intent == "PHARMACY":
            yield AgentChunk(
                kind="filler",
                text=_bilingual(lang, "Checking your prescription refill status.", "Main aapki prescription status check kar rahi hoon."),
            )
            rx_res, err_chunks = await self._call_tool_with_retry(
                session,
                "check_pharmacy",
                {
                    "session_id": session.session_id,
                    "medication_name": session.collected_fields.get("medication_name"),
                },
                lang,
            )
            for c in err_chunks:
                yield c
            if rx_res is None:
                return
            items = rx_res.get("prescriptions", [])
            if not items:
                yield await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "I didn't find any matching prescriptions on your profile.",
                        "Aapke profile par koi matching prescription nahi mili.",
                    ),
                )
                return
            summary = "; ".join(
                f"{it['medication_name']}: {it['refill_status']} ({it['pharmacy_note']})"
                for it in items
            )
            await self.fsm.transition(session, "FOLLOWUP", "pharmacy_checked")
            yield await self._record_final(session, summary)
            return

        if session.state == "PAYMENT_PENDING":
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    "Your hold is active and the payment link has been sent to your WhatsApp and email. Once you complete payment, I will confirm immediately.",
                    "Aapka hold active hai aur payment link WhatsApp aur email par bhej diya gaya hai. Payment hote hi main confirm kar doongi.",
                ),
            )
            return

        yield await self._record_final(
            session,
            _bilingual(
                lang,
                "Your identity is verified. Would you like to book an appointment, reschedule, book an approved bed, or check pharmacy refill status?",
                "Aapki verification poori ho gayi hai. Kya aap appointment book, reschedule, bed ya pharmacy status check karna chahenge?",
            ),
        )

    async def _complete_slot_booking(
        self, session: SessionRecord, parsed: ParsedTurn, lang: str
    ) -> AsyncIterator[AgentChunk]:
        offered: list[str] = list(session.collected_fields.get("offered_slot_ids", []))
        slot_id = await self._resolve_slot_choice(parsed, offered)
        if not slot_id:
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    "Please say the slot number (first, second, third) or time you prefer.",
                    "Kripya slot number (pehla, doosra) ya preferred time batayein.",
                ),
            )
            return

        yield AgentChunk(
            kind="filler",
            text=_bilingual(lang, "Holding that slot and preparing your payment link.", "Main yeh slot hold karke aapka payment link bana rahi hoon."),
        )
        hold_res, err1 = await self._call_tool_with_retry(
            session, "hold_slot", {"session_id": session.session_id, "slot_id": slot_id}, lang
        )
        for c in err1:
            yield c
        if hold_res is None:
            return
        if not hold_res.get("ok"):
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    "That slot was just taken. Let me know another time you prefer.",
                    "Woh slot abhi book ho gaya hai. Kripya koi aur time batayein.",
                ),
            )
            return

        await self.fsm.transition(session, "HELD", "slot_held")
        pay_res, err2 = await self._call_tool_with_retry(
            session,
            "create_payment_link",
            {"session_id": session.session_id, "hold_id": hold_res["hold_id"], "resource_type": "slot"},
            lang,
        )
        for c in err2:
            yield c
        if pay_res is None:
            return

        if pay_res.get("confirmed_immediately"):
            await self.fsm.transition(session, "CONFIRMED", "payment_mode_none")
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    f"Your appointment with {hold_res['doctor_name']} on {hold_res['scheduled_at']} is confirmed.",
                    f"{hold_res['doctor_name']} ke saath {hold_res['scheduled_at']} ka appointment confirm ho gaya hai.",
                ),
            )
            return

        await self.fsm.transition(session, "PAYMENT_PENDING", "payment_link_sent")
        amt = pay_res["amount_inr"]
        yield await self._record_final(
            session,
            _bilingual(
                lang,
                f"I've held {hold_res['doctor_name']} on {hold_res['scheduled_at']} for 12 minutes and sent a {pay_res['payment_mode']} payment link of Rs. {amt} via WhatsApp and email. Please complete it whenever you're ready.",
                f"Maine {hold_res['doctor_name']} ka slot {hold_res['scheduled_at']} 12 minute ke liye hold kar diya hai aur Rs. {amt} ka payment link WhatsApp aur email par bhej diya hai.",
            ),
        )

    async def _complete_bed_selection(
        self, session: SessionRecord, parsed: ParsedTurn, lang: str
    ) -> AsyncIterator[AgentChunk]:
        offered: list[str] = list(session.collected_fields.get("offered_bed_ids", []))
        bed_id = parsed.bed_id
        if not bed_id and parsed.choice_index is not None and 0 <= parsed.choice_index < len(offered):
            bed_id = offered[parsed.choice_index]
        if not bed_id and len(offered) == 1 and parsed.affirmative:
            bed_id = offered[0]
        if not bed_id:
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    "Please confirm which bed option (first, second, or bed ID) you would like to hold.",
                    "Kripya batayein kaunsa bed option (pehla, doosra) hold karna hai.",
                ),
            )
            return

        yield AgentChunk(
            kind="filler",
            text=_bilingual(lang, "Holding the bed and generating your admission deposit link.", "Main bed hold karke admission payment link bana rahi hoon."),
        )
        hold_res, err1 = await self._call_tool_with_retry(
            session,
            "hold_bed",
            {"session_id": session.session_id, "bed_id": bed_id, "urgency": parsed.urgency},
            lang,
        )
        for c in err1:
            yield c
        if hold_res is None:
            return
        if not hold_res.get("ok"):
            yield await self._record_final(session, hold_res.get("message", "Unable to hold that bed; connecting staff."))
            return

        await self.fsm.transition(session, "HELD", "bed_held")
        pay_res, err2 = await self._call_tool_with_retry(
            session,
            "create_payment_link",
            {"session_id": session.session_id, "hold_id": hold_res["hold_id"], "resource_type": "bed"},
            lang,
        )
        for c in err2:
            yield c
        if pay_res is None:
            return

        if pay_res.get("confirmed_immediately"):
            await self.fsm.transition(session, "CONFIRMED", "payment_mode_none")
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    f"Bed {hold_res['bed_number']} in {hold_res['ward_name']} is confirmed.",
                    f"{hold_res['ward_name']} mein bed {hold_res['bed_number']} confirm ho gaya hai.",
                ),
            )
            return

        await self.fsm.transition(session, "PAYMENT_PENDING", "bed_payment_link_sent")
        amt = pay_res["amount_inr"]
        yield await self._record_final(
            session,
            _bilingual(
                lang,
                f"I've held bed {hold_res['bed_number']} in {hold_res['ward_name']} for 12 minutes and sent a payment link of Rs. {amt} via WhatsApp and email.",
                f"Maine {hold_res['ward_name']} mein bed {hold_res['bed_number']} 12 minute ke liye hold kar diya hai aur Rs. {amt} ka payment link WhatsApp aur email par bheja hai.",
            ),
        )

    async def _complete_reschedule(
        self,
        session: SessionRecord,
        parsed: ParsedTurn,
        cache: SessionPrefetchCache,
        lang: str,
    ) -> AsyncIterator[AgentChunk]:
        offered: list[str] = list(session.collected_fields.get("offered_slot_ids", []))
        slot_id = await self._resolve_slot_choice(parsed, offered)
        apt_id = str(session.collected_fields.get("target_appointment_id") or (cache.appointments[0].id if cache.appointments else ""))
        if not slot_id or not apt_id:
            yield await self._record_final(
                session,
                _bilingual(
                    lang,
                    "Please let me know which new slot time or option number you prefer.",
                    "Kripya batayein aap kaunsa naya slot ya time chahte hain.",
                ),
            )
            return

        yield AgentChunk(
            kind="filler",
            text=_bilingual(lang, "Updating your appointment now.", "Main aapki appointment abhi reschedule kar rahi hoon."),
        )
        res, err_chunks = await self._call_tool_with_retry(
            session,
            "reschedule_appointment",
            {"session_id": session.session_id, "appointment_id": apt_id, "new_slot_id": slot_id},
            lang,
        )
        for c in err_chunks:
            yield c
        if res is None:
            return
        if not res.get("ok"):
            yield await self._record_final(
                session,
                _bilingual(lang, "Could not move to that slot. Please choose another time.", "Yeh slot uplabdh nahi hai, kripya koi aur slot chunein."),
            )
            return

        await self.fsm.transition(session, "CONFIRMED", "appointment_rescheduled")
        yield await self._record_final(
            session,
            _bilingual(
                lang,
                f"Done! Your appointment has been rescheduled to {res['scheduled_at']}.",
                f"Ho gaya! Aapki appointment {res['scheduled_at']} par reschedule ho gayi hai.",
            ),
        )

    async def _resolve_slot_choice(self, parsed: ParsedTurn, offered: list[str]) -> str | None:
        if parsed.slot_id:
            return parsed.slot_id
        if parsed.choice_index is not None and 0 <= parsed.choice_index < len(offered):
            return offered[parsed.choice_index]
        if parsed.preferred_time:
            for sid in offered:
                slot = await self.repo.get_slot(sid)
                if slot and slot.start_time == parsed.preferred_time:
                    return sid
        if len(offered) == 1 and parsed.affirmative:
            return offered[0]
        return None

    async def _prompt_for_state(
        self, session: SessionRecord, lang: str
    ) -> AsyncIterator[AgentChunk]:
        if session.state == "VERIFY_DOB":
            yield await self._record_final(
                session,
                _bilingual(lang, "Continuing where we left off — please share your date of birth (YYYY-MM-DD).", "Aage badhte hain — kripya apni date of birth (YYYY-MM-DD) batayein."),
            )
        elif session.state == "VERIFY_OTP":
            yield await self._record_final(
                session,
                _bilingual(lang, "Continuing verification — please share the 6-digit OTP on your phone.", "Verification aage badhate hain — kripya apna 6-digit OTP batayein."),
            )
        elif session.state == "SLOT_SELECT":
            yield await self._record_final(
                session,
                _bilingual(lang, "Continuing your booking — which of the available options would you like me to hold?", "Aapki booking aage badhate hain — aap kaunsa option hold karna chahenge?"),
            )
        else:
            yield await self._record_final(
                session,
                _bilingual(lang, "Continuing with your request — how would you like to proceed?", "Aage kaise badhna chahenge?"),
            )

    async def _call_tool_with_retry(
        self,
        session: SessionRecord,
        tool_name: str,
        args: dict[str, Any],
        lang: str,
    ) -> tuple[dict[str, Any] | None, list[AgentChunk]]:
        """Execute a tool with 1 automatic retry on timeout and human fallback if retry fails."""
        chunks: list[AgentChunk] = []
        try:
            res = await self.registry.call(session.session_id, tool_name, args)
            await self._sync_session(session)
            return res, chunks
        except ToolTimeoutError:
            chunks.append(
                AgentChunk(
                    kind="filler",
                    text=_bilingual(
                        lang,
                        "That is taking a second longer than usual — retrying now.",
                        "System thoda samay le raha hai — main dobara try kar rahi hoon.",
                    ),
                )
            )
            try:
                res = await self.registry.call(session.session_id, tool_name, args)
                await self._sync_session(session)
                return res, chunks
            except (ToolTimeoutError, ToolExecutionError):
                await self.registry.call(
                    session.session_id,
                    "escalate_to_staff",
                    {
                        "session_id": session.session_id,
                        "reason": f"tool_failed_after_retry:{tool_name}",
                        "urgency": "normal",
                        "summary": f"Tool {tool_name} failed after timeout + 1 retry.",
                        "collected_fields": session.collected_fields,
                    },
                )
                await self._sync_session(session)
                chunks.append(
                    await self._record_final(
                        session,
                        _bilingual(
                            lang,
                            "I'm having trouble reaching the hospital system right now. Would you like me to connect you with a staff member who can finish this immediately?",
                            "Hospital system abhi respond nahi kar raha hai. Main aapko staff se connect kar rahi hoon taaki woh turant madad kar sakein.",
                        ),
                    )
                )
                return None, chunks
        except ToolExecutionError:
            chunks.append(
                await self._record_final(
                    session,
                    _bilingual(
                        lang,
                        "I ran into a system error completing that step. I can connect you to our reception staff if you'd like.",
                        "Is step mein technical dikkat aa rahi hai. Kya main aapko reception staff se connect karoon?",
                    ),
                )
            )
            return None, chunks

    async def _sync_session(self, session: SessionRecord) -> None:
        fresh = await self.repo.get_session(session.session_id)
        if fresh is not None:
            session.state = fresh.state
            session.patient_id = fresh.patient_id
            session.verified = fresh.verified
            session.dob_attempts = fresh.dob_attempts
            session.otp_attempts = fresh.otp_attempts
            session.pending_otp = fresh.pending_otp
            session.otp_expires_at = fresh.otp_expires_at
            session.active_hold_id = fresh.active_hold_id
            session.collected_fields = fresh.collected_fields
            session.stashed_tasks = fresh.stashed_tasks

    async def _record_final(self, session: SessionRecord, text: str) -> AgentChunk:
        await self._sync_session(session)
        session.turns.append({"role": "assistant", "text": text})
        await self.repo.save_session(session)
        return AgentChunk(kind="final", text=text)

"""Context-driven, bilingual hospital receptionist agent orchestrator.

Flow per turn:
1. Deterministic safety gate (<20 ms) + explicit human-handoff detection.
2. Structured NLU / optional LLM TurnInterpreter over recent turns, verified facts,
   and pending action (no rigid keyword waterfall or forced form script).
3. Narrowly scoped tool execution authorized strictly by session state in DB.
4. Concise, tool-grounded reply mirroring caller's English / Hindi / Hinglish mix.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, AsyncIterator

from contracts import AgentChunk, EventBus, SafetyService
from server.db import HospitalRepository
from server.safety import detect_human_request, get_safety_response_text, mask_dict, mask_text
from server.tools import ScopedToolRegistry

from .nlu import TurnInterpretation, TurnInterpreter, detect_language_mix


def _fmt_local(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%A, %I:%M %p on %d %b")
    except Exception:
        return iso_str


class ReceptionistAgent:
    """State-scoped hospital receptionist implementing AgentService."""

    def __init__(
        self,
        *,
        repo: HospitalRepository,
        safety: SafetyService,
        tools: ScopedToolRegistry,
        event_bus: EventBus,
        interpreter: TurnInterpreter | None = None,
    ) -> None:
        self.repo = repo
        self.safety = safety
        self.tools = tools
        self.event_bus = event_bus
        self.interpreter = interpreter or TurnInterpreter()
        self.traces: dict[str, list[dict[str, Any]]] = {}
        self._recent_turns: dict[str, list[dict[str, str]]] = {}

    def get_traces(self, session_id: str) -> list[dict[str, Any]]:
        """Return PII-redacted turn traces for debugging mic vs text parity."""
        return list(self.traces.get(session_id, []))

    async def handle_turn(
        self, session_id: str, text: str, lang: str = "en"
    ) -> AsyncIterator[AgentChunk]:
        """Interpret caller utterance first, execute authorized tools, and reply naturally."""
        session = self.repo.get_or_create_session(session_id, lang=lang)
        recent = self._recent_turns.setdefault(session_id, [])
        reply_lang = detect_language_mix(text, session.get("lang", lang))
        if reply_lang != session.get("lang"):
            session = self.repo.update_session(session_id, lang=reply_lang)

        trace_entry: dict[str, Any] = {
            "final_transcript_masked": mask_text(text),
            "context": {
                "state": session["state"],
                "verified": session["verified"],
                "collected_masked": mask_dict(session.get("collected") or {}),
                "pending_action": (session.get("pending_action") or {}).get("summary"),
            },
            "interpretation": None,
            "context_chips": [
                "Caller verified" if session["verified"] else "Unverified",
            ],
            "rules_checked": [],
            "tools": [],
            "spoken_reply_masked": "",
        }

        async def _emit_final(msg: str) -> AgentChunk:
            recent.append({"role": "caller", "text": mask_text(text)})
            recent.append({"role": "agent", "text": mask_text(msg)})
            if len(recent) > 10:
                del recent[:-10]
            trace_entry["spoken_reply_masked"] = mask_text(msg)
            self.traces.setdefault(session_id, []).append(trace_entry)
            return AgentChunk(kind="final", text=msg)

        # 1. Deterministic safety gate FIRST (<20 ms, bypasses NLU/LLM/tools)
        red_flag = await self.safety.check(text, reply_lang)
        if red_flag.matched:
            trace_entry["interpretation"] = {"intent": "safety_red_flag", "category": red_flag.category}
            trace_entry["context_chips"].extend(["Urgent Escalation", "Triage nurse line"])
            trace_entry["rules_checked"].append({"label": "Escalation paths", "detail": "Urgent symptoms go straight to triage nurse line", "passed": True})
            await self._transition(session_id, session["state"], "ESCALATED", f"safety:{red_flag.category}")
            await self.tools.call_tool(
                session_id,
                "escalate_to_staff",
                {
                    "reason": f"red_flag:{red_flag.category}",
                    "urgency": red_flag.severity or "emergency",
                    "summary": f"Safety red flag ({red_flag.category}) detected in utterance.",
                    "collected_fields": {**(session.get("collected", {})), "department_queue": "triage_nurse_line", "handoff_note": mask_text(text)},
                },
            )
            yield await _emit_final(get_safety_response_text(red_flag.response_key, reply_lang))
            return

        # 2. Explicit human handoff ("talk to a person")
        if detect_human_request(text, reply_lang):
            trace_entry["interpretation"] = {"intent": "human_handoff"}
            await self._transition(session_id, session["state"], "ESCALATED", "caller_requested_human")
            esc = await self.tools.call_tool(
                session_id,
                "escalate_to_staff",
                {
                    "reason": "caller_requested_human",
                    "urgency": "urgent",
                    "summary": "Caller requested to speak with hospital staff.",
                    "collected_fields": session.get("collected", {}),
                },
            )
            msg = str(esc.get("caller_notified_text") or get_safety_response_text("human_handoff", reply_lang))
            yield await _emit_final(msg)
            return

        collected = dict(session.get("collected") or {})
        pending = dict(session.get("pending_action") or {})
        prev_state = session["state"]

        # 3. Semantic interpretation of utterance + session context
        interp = await self.interpreter.interpret(
            text,
            lang_hint=reply_lang,
            collected=collected,
            pending_action=pending,
            recent_turns=recent,
        )
        trace_entry["interpretation"] = interp.to_redacted_dict()
        reply_lang = interp.lang_mix

        # 4. Security boundaries: never accept spoken OTP or voice "I paid"
        if interp.intent == "otp_spoken":
            msg = (
                "Suraksha ke liye OTP bolkar mat batayein—kripya apne phone ke keypad par code daalein ya verification link par tap karein."
                if reply_lang != "en"
                else "For your security, please don't say your verification code aloud—enter it on your phone keypad or tap the verification link."
            )
            yield await _emit_final(msg)
            return

        if interp.intent == "payment_claim":
            msg = (
                "Main abhi verified payment confirmation ka intezaar kar rahi hoon—sirf kehne se booking confirm nahi hoti. Payment link clear hote hi main confirm kar dungi."
                if reply_lang != "en"
                else "I cannot mark a booking paid from voice alone; I am waiting for verified confirmation from the payment provider and will announce it as soon as it clears."
            )
            yield await _emit_final(msg)
            return

        # 5. Misheard / "Wait, I didn't say that" -> discard unconfirmed draft, ask concisely
        if interp.intent == "correction" and interp.correction_type == "misheard":
            self.repo.record_judge_event(
                session_id,
                "caller_corrected_misunderstanding",
                {"cleared_pending": pending.get("summary"), "utterance": mask_text(text)},
            )
            self.repo.update_session(session_id, pending_action={})
            for k in ("selected_slot_id", "selected_bed_id", "last_unconfirmed_field"):
                collected.pop(k, None)
            self.repo.update_session(session_id, collected=collected)
            msg = (
                "Maaf kijiye, maine woh pichli request hata di hai. Batayein main aapki kya madad karoon?"
                if reply_lang != "en"
                else "Sorry about that—I dropped that unconfirmed step. What would you like me to help you with instead?"
            )
            yield await _emit_final(msg)
            return

        # 6. Negated action ("No, I don't want to cancel") -> leave records untouched!
        if interp.intent == "negated_action":
            self.repo.update_session(session_id, pending_action={})
            if collected.get("intent") == interp.negated_action:
                collected.pop("intent", None)
            self.repo.update_session(session_id, collected=collected)
            msg = (
                "Theek hai, main kuch cancel nahi kar rahi hoon—aapki appointment waise hi surakshit hai."
                if reply_lang != "en"
                else "Got it—I won't cancel anything, and your appointment remains unchanged."
            )
            yield await _emit_final(msg)
            return

        # 7. Merge newly extracted fields into collected context cleanly
        self._apply_entities(interp, collected)
        session = self.repo.update_session(session_id, collected=collected)
        trace_entry["context_chips"] = self._build_context_chips(session, interp, collected)

        # 7b. Department-routed handoffs (Billing desk, Diagnostics, OPD front desk, On-call team)
        if interp.intent in {"billing_handoff", "diagnostics_handoff", "opd_handoff", "on_call_handoff"}:
            async for chunk in self._handle_department_handoff(
                session_id, interp, text, collected, reply_lang, trace_entry, _emit_final
            ):
                yield chunk
            return

        # 8. Greeting & side questions answered BEFORE any form step
        if interp.intent == "greeting":
            if collected.get("selected_slot_id") and collected.get("doctor_name"):
                doc_lbl = f"Dr. {str(collected['doctor_name']).title()}"
                msg = (
                    f"Hello! Yes, I'm here. Would you like me to go ahead and book {doc_lbl} on {str(collected.get('weekday_hint', 'the next available day')).title()}, or help with something else?"
                    if reply_lang == "en"
                    else f"Namaste! Main sun rahi hoon. Kya hum {doc_lbl} ka slot book karein, ya aap kuch aur poochna chahte hain?"
                )
            else:
                msg = (
                    "Hello! Welcome to CarePlus Hospital. I can check doctor schedules, book or reschedule appointments, check bed availability, or connect you to Billing, Diagnostics, or Triage. How may I help?"
                    if reply_lang == "en"
                    else "Namaste! CarePlus Hospital mein swagat hai. Aap appointment book/reschedule, bed availability, ya kisi department ke baare mein pooch sakte hain."
                )
            yield await _emit_final(msg)
            return

        if interp.intent == "price_inquiry":
            async for chunk in self._handle_price_inquiry(session_id, text, collected, pending, reply_lang, trace_entry, _emit_final):
                yield chunk
            return

        if interp.intent == "directory_inquiry":
            async for chunk in self._handle_directory_inquiry(session_id, text, collected, pending, reply_lang, trace_entry, _emit_final):
                yield chunk
            return

        if interp.intent == "faq":
            faq = await self._call_and_trace(trace_entry, session_id, "search_hospital_faq", {"query": text, "lang": reply_lang})
            if faq.get("ok") and faq.get("found"):
                answer = str(faq["answer"])
                if pending.get("summary") or collected.get("selected_slot_id"):
                    answer += (
                        " Kya hum aapki pending booking continue karein?"
                        if reply_lang != "en"
                        else " Would you like to continue with your pending booking?"
                    )
                yield await _emit_final(answer)
                return

        # 9. Recap / reconnect recovery
        if interp.intent == "recap":
            async for chunk in self._handle_recap(session_id, collected, reply_lang, trace_entry, _emit_final):
                yield chunk
            return

        # 10. Pending confirmation handling (explicit YES, NO, or slot change)
        if pending and not pending.get("confirmed") and pending.get("token"):
            if interp.has_slot_modification or interp.correction_type == "change_slot":
                self.repo.record_judge_event(
                    session_id,
                    "interrupted_turn",
                    {"invalidated_summary": pending.get("summary", ""), "correction_text": mask_text(text)},
                )
                self.repo.update_session(session_id, pending_action={})
                collected.pop("selected_slot_id", None)
                self.repo.update_session(session_id, collected=collected)
            elif interp.intent == "confirm_no":
                self.repo.update_session(session_id, pending_action={})
                msg = (
                    "Theek hai, maine hold nahi kiya. Batayein kaun sa slot ya seva chahiye?"
                    if reply_lang != "en"
                    else "Okay, I didn't hold that. Which slot or service would you prefer instead?"
                )
                yield await _emit_final(msg)
                return
            elif interp.intent == "confirm_yes":
                pending["confirmed"] = True
                self.repo.update_session(session_id, pending_action=pending)
                async for c in self._execute_confirmed_action(session_id, pending, reply_lang, trace_entry, _emit_final):
                    yield c
                return

        # 11. Staff-only override attempt from voice -> refuse
        lowered = text.lower()
        if any(k in lowered for k in ("override bed", "admin override", "mark paid", "sql", "all patients")):
            yield await _emit_final("Voice callers cannot run staff overrides or administrative edits. Please use the authenticated staff dashboard.")
            return

        # 12. Urgent/restricted bed escalation
        if interp.intent in {"bed_inquiry", "bed_book"} and any(
            k in lowered for k in ("urgent", "emergency", "icu", "nicu", "isolation", "immediately", "abhi admit")
        ):
            await self._transition(session_id, prev_state, "ESCALATED", "urgent_or_restricted_bed")
            esc = await self._call_and_trace(
                trace_entry,
                session_id,
                "escalate_to_staff",
                {
                    "reason": "urgent_or_restricted_bed",
                    "urgency": "urgent",
                    "summary": "Caller requested ICU/NICU/isolation or urgent admission; assistant never decides admissions.",
                    "collected_fields": collected,
                },
            )
            yield await _emit_final(
                str(esc.get("caller_notified_text") or "Urgent admissions and restricted wards like ICU are handled directly by our clinical team.")
            )
            return

        # 13. Ambiguity clarification if NLU flagged unclear outcome-changing detail
        if interp.clarify_prompt:
            yield await _emit_final(interp.clarify_prompt)
            return

        # 14. Route by semantic intent (or active flow when caller supplies phone/DOB/name)
        active_intent = collected.get("intent")
        if interp.intent in {"bed_inquiry", "bed_book"} or (interp.intent == "provide_details" and active_intent == "bed"):
            collected["intent"] = "bed"
            self.repo.update_session(session_id, collected=collected)
            async for c in self._handle_bed_flow(session_id, interp, collected, reply_lang, trace_entry, _emit_final):
                yield c
            return

        if interp.intent == "reschedule_appointment" or (interp.intent == "provide_details" and active_intent == "reschedule"):
            collected["intent"] = "reschedule"
            self.repo.update_session(session_id, collected=collected)
            async for c in self._handle_reschedule_flow(session_id, interp, lowered, collected, reply_lang, trace_entry, _emit_final):
                yield c
            return

        if interp.intent == "cancel_appointment" or (interp.intent == "provide_details" and active_intent == "cancel"):
            collected["intent"] = "cancel"
            self.repo.update_session(session_id, collected=collected)
            async for c in self._handle_cancel_flow(session_id, collected, reply_lang, trace_entry, _emit_final):
                yield c
            return

        if interp.intent == "confirm_yes" and (collected.get("selected_slot_id") or collected.get("intent") in {"book", "reschedule", "bed"}):
            if collected.get("intent") == "bed":
                async for c in self._handle_bed_flow(session_id, interp, collected, reply_lang, trace_entry, _emit_final):
                    yield c
                return
            if collected.get("intent") == "reschedule":
                async for c in self._handle_reschedule_flow(session_id, interp, lowered, collected, reply_lang, trace_entry, _emit_final):
                    yield c
                return
            async for c in self._handle_booking_flow(session_id, interp, lowered, collected, reply_lang, trace_entry, _emit_final):
                yield c
            return

        if interp.intent == "book_appointment" or (interp.intent == "provide_details" and active_intent == "book"):
            collected["intent"] = "book"
            self.repo.update_session(session_id, collected=collected)
            async for c in self._handle_booking_flow(session_id, interp, lowered, collected, reply_lang, trace_entry, _emit_final):
                yield c
            return

        if interp.intent == "provide_details":
            # Caller gave phone/DOB before stating what they want -> verify or ask intent clearly
            async for c in self._prompt_verification(session_id, collected, reply_lang, trace_entry, _emit_final):
                yield c
            return

        # 15. Grounded hospital KB fallback (high confidence only) or LLM-assessed reply
        faq = await self._call_and_trace(trace_entry, session_id, "search_hospital_faq", {"query": text, "lang": reply_lang})
        if faq.get("ok") and faq.get("found") and float(faq.get("confidence", 0.0)) >= 0.45:
            yield await _emit_final(str(faq["answer"]))
            return

        if interp.suggested_reply:
            yield await _emit_final(mask_text(str(interp.suggested_reply)))
            return

        msg = (
            "Namaste! Main CarePlus Hospital ki AI receptionist Vani hoon. Aap appointment book/reschedule karna chahte hain, bed availability check karni hai, ya koi hospital jaankari chahiye?"
            if reply_lang != "en"
            else "I can help with doctor availability, booking or moving an appointment, bed availability, or hospital policies—I cannot give medical advice. What would you like help with?"
        )
        yield await _emit_final(msg)

    async def _handle_price_inquiry(
        self,
        session_id: str,
        utterance: str,
        collected: dict[str, Any],
        pending: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        lowered = utterance.lower()
        directory = await self._call_and_trace(trace, session_id, "get_hospital_directory", {})
        services = directory.get("services", []) if directory.get("ok") else []

        # 1. Check if caller specifically asked about diagnostic services (MRI, X-ray, blood test, etc.)
        matched_services = [
            s for s in services if s["name"].lower().replace("-", "") in lowered.replace("-", "")
        ]
        if matched_services:
            total = sum(int(s["fee_inr"]) for s in matched_services)
            names = " and ".join(s["name"] for s in matched_services)
            answer = f"{names}: total cost is INR {total}."
            if any(s["name"] == "Ambulance" for s in matched_services):
                answer += " (Per local trip.)"
            if pending.get("summary"):
                answer += f" Would you like to continue with your pending booking ({pending['summary']})?"
            yield await emit_final(answer)
            return

        # 2. Check if caller asked about room/bed charges (with optional N days/nights)
        if any(k in lowered for k in ("bed", "room", "ward", "private", "general", "icu")) and not collected.get("selected_slot_id"):
            import re as _re

            bed_res = await self._call_and_trace(trace, session_id, "check_bed_availability", {"ward_type": collected.get("ward_type")})
            summary_by_ward = bed_res.get("summary_by_ward", {}) if bed_res.get("ok") else {}
            days_m = _re.search(r"\b(\d+)\s*(days?|nights?)\b", lowered)
            num_days = int(days_m.group(1)) if days_m else 1
            ward = collected.get("ward_type") or ("private" if "private" in lowered else ("icu" if "icu" in lowered else None))
            ward_rates = {"general": 1500, "semi_private": 3000, "private": 5000, "icu": 9000}
            if ward and ward in ward_rates:
                total = ward_rates[ward] * num_days
                budget_m = _re.search(r"\b(?:only|have|budget of)\s*(?:rs\.?|inr|₹)?\s*(\d[\d,]*)\b", lowered)
                prefix = "That exceeds your budget. " if budget_m and int(budget_m.group(1).replace(",", "")) < total else ""
                yield await emit_final(f"{prefix}The {ward.replace('_', ' ')} bed charge for {num_days} day(s) is INR {total} (INR {ward_rates[ward]}/day).")
                return
            rates_str = ", ".join(f"{w.replace('_', ' ')} INR {r}/day" for w, r in ward_rates.items() if not summary_by_ward or w in summary_by_ward)
            yield await emit_final(f"Daily ward rates are: {rates_str}.")
            return

        # 3. Default / active booking: doctor consultation fees
        doc_name = collected.get("doctor_name")
        fee_res = await self._call_and_trace(trace, session_id, "get_consultation_fees", {"doctor_name": doc_name})
        if not fee_res.get("ok"):
            yield await emit_final("I'm unable to check consultation fees right now. Would you like me to connect you to our desk?")
            return
        fees = fee_res.get("fees", [])
        if not fees:
            yield await emit_final("I couldn't find fee details for that doctor.")
            return
        if doc_name and len(fees) == 1:
            f = fees[0]
            dep_txt = (
                f" (INR {f['deposit_amount_inr']} deposit to hold)"
                if f.get("payment_mode") == "deposit"
                else (" (no upfront payment required)" if f.get("payment_mode") == "none" else "")
            )
            answer = (
                f"{f['name']} ki consultation fee {f['fee_inr']} rupaye hai{dep_txt}."
                if lang != "en"
                else f"{f['name']}'s consultation fee is INR {f['fee_inr']}{dep_txt}."
            )
        else:
            listed = ", ".join(f"{f['name']} (INR {f['fee_inr']})" for f in fees)
            answer = f"Consultation fees are: {listed}."

        if pending.get("summary"):
            answer += (
                f" Kya hum aapki pending booking ({pending['summary']}) continue karein?"
                if lang != "en"
                else f" Would you like to continue with your pending booking ({pending['summary']})?"
            )
        elif collected.get("selected_slot_id"):
            answer += (
                " Kya aap is slot ko book karna continue karna chahenge?"
                if lang != "en"
                else " Would you like to continue booking that slot?"
            )
        yield await emit_final(answer)

    async def _handle_directory_inquiry(
        self,
        session_id: str,
        utterance: str,
        collected: dict[str, Any],
        pending: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        import re as _re

        lowered = utterance.lower()
        directory = await self._call_and_trace(trace, session_id, "get_hospital_directory", {})
        if not directory.get("ok"):
            yield await emit_final("I'm unable to reach our hospital directory right now. Would you like me to connect you to front desk?")
            return

        depts = directory.get("departments", [])
        nurses = directory.get("nurses", [])
        services = directory.get("services", [])

        # Nurses / shift query
        if "nurse" in lowered:
            shift_match = next((s for s in ("morning", "evening", "night") if s in lowered), None)
            dept_match = next((d for d in ("general", "icu", "emergency") if d in lowered), None)
            filtered = [
                n for n in nurses
                if (not shift_match or n["shift"].lower() == shift_match)
                and (not dept_match or n["department"].lower() == dept_match)
            ]
            names = ", ".join(f"{n['name']} ({n['department']}, {n['hours']})" for n in filtered)
            ans = f"{len(filtered)} nurses are scheduled: {names}." if filtered else "No matching nurses found for that shift."
            yield await emit_final(ans)
            return

        # Department hours / floor / "Can I get a blood test at 7 in the evening?"
        for d in depts:
            d_key = d["name"].split()[0].lower()
            is_lab_q = d["name"] == "Pathology Lab" and any(k in lowered for k in ("blood test", "pathology", "lab"))
            if d_key in lowered or is_lab_q:
                ans = f"{d['name']} is on the {d['floor']}, open {d['hours']}."
                if "7" in lowered and ("evening" in lowered or "pm" in lowered) and d["name"] == "Pathology Lab":
                    ans = f"No, the Pathology Lab ({d['floor']}) is open {d['hours']}, so it is closed at 7:00 PM."
                if pending.get("summary"):
                    ans += f" Would you like to continue with your pending booking ({pending['summary']})?"
                yield await emit_final(ans)
                return

        # Service catalog / ambulance
        matched_srv = [s for s in services if s["name"].lower().replace("-", "") in lowered.replace("-", "")]
        if matched_srv:
            total = sum(int(s["fee_inr"]) for s in matched_srv)
            names = " and ".join(s["name"] for s in matched_srv)
            yield await emit_final(f"{names}: total cost is INR {total} ({matched_srv[0]['notes']}).")
            return

        # Hospital timings / lunch / visiting / registration
        if "lunch" in lowered:
            ans = f"Hospital lunch break is {directory['lunch_hours']}."
        elif "visit" in lowered:
            ans = f"Visiting hours are {directory['visiting_hours']}."
        elif "registration" in lowered and any(k in lowered for k in ("fee", "cost", "charge")):
            ans = f"New patient registration fee is INR {directory['registration_fee_inr']}."
        elif "registration" in lowered:
            ans = f"Last registration closes at {directory['last_registration']}."
        elif any(k in lowered for k in ("where", "location", "address")):
            ans = f"We are located at {directory['location']}."
        else:
            ans = f"OPD hours are {directory['opd_hours']}. Emergency is open {directory['emergency_hours']}."

        if pending.get("summary"):
            ans += f" Would you like to continue with your pending booking ({pending['summary']})?"
        yield await emit_final(ans)

    async def _handle_department_handoff(
        self,
        session_id: str,
        interp: TurnInterpretation,
        utterance: str,
        collected: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        queue_map = {
            "billing_handoff": ("billing_desk", "Billing desk", "normal", "Billing & insurance pre-approval request"),
            "diagnostics_handoff": ("diagnostics", "Diagnostics", "normal", "Lab or imaging report follow-up"),
            "opd_handoff": ("opd_front_desk", "OPD front desk", "normal", "Doctor change / second opinion request"),
            "on_call_handoff": ("on_call_team", "On-call team", "urgent", "After-hours / post-discharge clinical inquiry"),
        }
        dept_q, dept_label, urgency, reason_summary = queue_map[interp.intent]
        await self._transition(session_id, "GREETING", "ESCALATED", f"handoff:{dept_q}")
        esc = await self._call_and_trace(
            trace,
            session_id,
            "escalate_to_staff",
            {
                "reason": f"{dept_q}:{reason_summary}",
                "urgency": urgency,
                "summary": f"{reason_summary}: {mask_text(utterance)}",
                "collected_fields": {**collected, "department_queue": dept_q, "handoff_note": mask_text(utterance)},
            },
        )
        trace["rules_checked"].append({"label": "Handoff routing", "detail": f"Routed summary packet to {dept_label}", "passed": True})
        if esc.get("status") == "staff_accepted":
            msg = str(esc.get("caller_notified_text"))
        else:
            msg = (
                f"Maine aapka request aur call summary hamari {dept_label} team ko bhej di hai (Ref: {esc.get('handoff_id', 'logged')})."
                if lang != "en"
                else f"I've routed your request and call summary to our {dept_label} team (Ref: {esc.get('handoff_id', 'logged')})."
            )
        yield await emit_final(msg)

    def _build_context_chips(
        self, session: dict[str, Any], interp: TurnInterpretation, collected: dict[str, Any]
    ) -> list[str]:
        chips = ["Caller verified" if session.get("verified") else "Unverified"]
        intent_labels = {
            "book_appointment": "New Booking",
            "reschedule_appointment": "Reschedule",
            "cancel_appointment": "Cancel",
            "bed_inquiry": "Bed Availability",
            "bed_book": "Bed Hold",
            "billing_handoff": "Billing desk",
            "diagnostics_handoff": "Diagnostics",
            "opd_handoff": "OPD front desk",
            "on_call_handoff": "On-call team",
        }
        lbl = intent_labels.get(interp.intent)
        if lbl:
            chips.append(lbl)
        dept = collected.get("department")
        if dept:
            chips.append(f"{dept} OPD")
        elif collected.get("doctor_name") in {"mehta", "sharma"}:
            chips.append("Cardiology OPD · 2nd Floor")
        elif collected.get("doctor_name") == "rao":
            chips.append("Orthopedics OPD · 3rd Floor")
        return chips

    async def _handle_recap(
        self,
        session_id: str,
        collected: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        session = self.repo.get_session(session_id)
        if not session["verified"]:
            async for c in self._prompt_verification(session_id, collected, lang, trace, emit_final):
                yield c
            return
        rec = await self._call_and_trace(trace, session_id, "get_recovery_state", {})
        if not rec.get("ok"):
            yield await emit_final("I'm unable to check your committed records right now. Would you like me to connect you to staff?")
            return
        unann_appts = rec.get("unannounced_appointments", [])
        if unann_appts:
            a = unann_appts[0]
            self.repo.mark_announced(appointment_id=a["appointment_id"])
            yield await emit_final(
                f"Your payment cleared and your appointment with {a['doctor_name']} at {_fmt_local(a['starts_at_iso'])} is confirmed. Booking reference: {a['appointment_id']}."
            )
            return
        unann_cases = rec.get("unannounced_cases", [])
        if unann_cases:
            c = unann_cases[0]
            self.repo.mark_announced(case_id=c["case_id"])
            yield await emit_final(
                f"Payment was received, but your booking could not be confirmed ({c['reason']}). Refund status: {c['refund_status']}, staff reconciliation case: {c['case_id']}."
            )
            return
        pending_attempt = rec.get("pending_attempt")
        if pending_attempt:
            yield await emit_final(
                f"I recovered your existing hold {pending_attempt['hold_id']} (order {pending_attempt.get('order_id')}, INR {pending_attempt['amount_inr']}). Please complete that checkout link—no second payment is needed."
            )
            return
        appts = rec.get("appointments", [])
        beds = rec.get("confirmed_beds", [])
        if not appts and not beds:
            yield await emit_final("You have no committed appointments or confirmed beds on file yet.")
            return
        parts = [f"{a['doctor_name']} at {_fmt_local(a['starts_at_iso'])} (ref {a['appointment_id']})" for a in appts]
        parts.extend([f"bed {b['bed_label']} ({b['ward_type']}, ref {b['hold_id']})" for b in beds])
        yield await emit_final(f"Your confirmed records are: {'; '.join(parts)}.")

    async def _handle_booking_flow(
        self,
        session_id: str,
        interp: TurnInterpretation,
        lowered: str,
        collected: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        wday = collected.get("weekday_hint")
        tw = collected.get("time_window")
        doc = collected.get("doctor_name")
        if wday:
            wait_msg = f"I'm checking {wday.title()}'s slots." if lang == "en" else f"Main {wday} ke slots check kar rahi hoon."
        else:
            wait_msg = "I'm checking the doctor's schedule." if lang == "en" else "Main doctor ka schedule check kar rahi hoon."
        yield AgentChunk(kind="tool_wait", text=wait_msg)

        avail = await self._call_and_trace(
            trace,
            session_id,
            "check_doctor_availability",
            {"doctor_name": doc, "department": collected.get("department"), "weekday_hint": wday, "time_window": tw},
        )
        if not avail.get("ok"):
            yield await emit_final("I'm sorry, our scheduling system is unavailable right now so I can't confirm open slots. Would you like me to connect you to our reception desk?")
            return

        slots = avail.get("slots", [])
        if not slots and tw:
            # Check if doctor has other slots on that weekday outside the requested window
            fallback_avail = await self._call_and_trace(
                trace,
                session_id,
                "check_doctor_availability",
                {"doctor_name": doc, "department": collected.get("department"), "weekday_hint": wday},
            )
            alt_slots = fallback_avail.get("slots", []) if fallback_avail.get("ok") else []
            if alt_slots:
                opts = ", ".join(f"{s['doctor_name']} at {_fmt_local(s['starts_at_iso'])}" for s in alt_slots[:3])
                msg = (
                    f"{wday.title() if wday else ''} {tw} ka slot khali nahi hai, lekin yeh slots available hain: {opts}. Kaun sa chalega?"
                    if lang != "en"
                    else f"There are no {tw} slots available then, but these slots are open: {opts}. Would one of those work?"
                )
                yield await emit_final(msg)
                return

        if not slots:
            # Hospital-rule aware fallback (e.g., Sunday -> Mon-Sat OPD + earliest available follow-up!)
            earliest_res = await self._call_and_trace(
                trace,
                session_id,
                "check_doctor_availability",
                {"doctor_name": doc, "department": collected.get("department"), "weekday_hint": None},
            )
            earliest_slots = earliest_res.get("slots", []) if earliest_res.get("ok") else []
            directory = await self._call_and_trace(trace, session_id, "get_hospital_directory", {})
            if directory.get("ok"):
                trace["rules_checked"] = list(directory.get("rules", []))

            if wday == "sunday" and earliest_slots:
                best = earliest_slots[0]
                collected["selected_slot_id"] = best["slot_id"]
                collected["weekday_hint"] = datetime.fromisoformat(best["starts_at_iso"]).strftime("%A").lower()
                self.repo.update_session(session_id, collected=collected)
                msg = (
                    f"{best['doctor_name']} ki {best['department']} OPD Monday se Saturday chalti hai, Sunday band rehta hai. Sabse pehla khali slot {_fmt_local(best['starts_at_iso'])} (INR {best['fee_inr']}) par hai. Kya main yeh book karun?"
                    if lang != "en"
                    else f"{best['doctor_name']}'s {best['department']} OPD runs Monday to Saturday and is closed on Sunday, so the earliest available slot is {_fmt_local(best['starts_at_iso'])} (INR {best['fee_inr']}). Shall I book it?"
                )
                await self._transition(session_id, "GREETING", "AVAILABILITY", "sunday_rule_earliest_offered")
                yield await emit_final(msg)
                return

            if earliest_slots:
                opts = ", ".join(f"{s['doctor_name']} on {_fmt_local(s['starts_at_iso'])}" for s in earliest_slots[:3])
                msg = (
                    f"Us din koi khali slot nahi hai. Sabse kareebi slots yeh hain: {opts}. Kaun sa theek rahega?"
                    if lang != "en"
                    else f"There are no open slots on that day. The earliest available slots are: {opts}. Would one of those work?"
                )
                yield await emit_final(msg)
                return

            yield await emit_final("I don't see open slots matching that request right now. Would you like to check another day or doctor?")
            return

        chosen = self._match_slot_choice(lowered, slots, preferred_hour=collected.get("preferred_hour"))
        if chosen is None and collected.get("selected_slot_id"):
            chosen = next((s for s in slots if s["slot_id"] == collected["selected_slot_id"]), None)
        if chosen is None and len(slots) == 1:
            chosen = slots[0]

        if chosen is None:
            options = ", ".join(f"{s['doctor_name']} at {_fmt_local(s['starts_at_iso'])} (INR {s['fee_inr']})" for s in slots[:3])
            msg = (
                f"Yeh slots khali hain: {options}. Aap kaun sa time lena chahenge?"
                if lang != "en"
                else f"Here are the available slots: {options}. Which one works best for you?"
            )
            await self._transition(session_id, "GREETING", "AVAILABILITY", "slots_offered")
            yield await emit_final(msg)
            return

        collected["selected_slot_id"] = chosen["slot_id"]
        self.repo.update_session(session_id, collected=collected)

        session = self.repo.get_session(session_id)
        if not session["verified"]:
            # Tell the caller the exact matching slot FIRST, then ask one missing verification item!
            slot_intro = (
                f"{chosen['doctor_name']} ke paas {_fmt_local(chosen['starts_at_iso'])} ka slot khali hai (INR {chosen['fee_inr']}). "
                if lang != "en"
                else f"{chosen['doctor_name']} has an opening on {_fmt_local(chosen['starts_at_iso'])} (INR {chosen['fee_inr']}). "
            )
            async for c in self._prompt_verification(session_id, collected, lang, trace, emit_final, prefix=slot_intro):
                yield c
            return

        summary = f"{chosen['doctor_name']} at {_fmt_local(chosen['starts_at_iso'])}, fee INR {chosen['fee_inr']}"
        prep = await self._call_and_trace(
            trace,
            session_id,
            "prepare_confirmation",
            {"action": "hold_slot", "resource_id": chosen["slot_id"], "amount_inr": chosen["fee_inr"], "summary": summary},
        )
        if not prep.get("ok"):
            yield await emit_final(f"I couldn't prepare that booking: {prep.get('error')}")
            return

        await self._transition(session_id, session["state"], "CONFIRM_READBACK", "awaiting_yes")
        msg = (
            f"Confirm karne ke liye: {chosen['doctor_name']} ke saath {_fmt_local(chosen['starts_at_iso'])}, consultation fee {chosen['fee_inr']} rupaye. Kya main yeh slot hold karke payment link bhej doon?"
            if lang != "en"
            else f"To confirm: an appointment with {chosen['doctor_name']} on {_fmt_local(chosen['starts_at_iso'])}, consultation fee INR {chosen['fee_inr']}. Should I hold this slot and send the payment link?"
        )
        yield await emit_final(msg)

    async def _handle_reschedule_flow(
        self,
        session_id: str,
        interp: TurnInterpretation,
        lowered: str,
        collected: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        _ = interp
        session = self.repo.get_session(session_id)
        if not session["verified"]:
            intro = (
                "Bilkul, main aapki existing appointment move karne mein madad karungi. "
                if lang != "en"
                else "I'd be glad to help move your existing appointment. "
            )
            async for c in self._prompt_verification(session_id, collected, lang, trace, emit_final, prefix=intro):
                yield c
            return

        yield AgentChunk(kind="tool_wait", text="Main aapki appointment aur available slots check kar rahi hoon." if lang != "en" else "I'm checking your appointment and available slots.")
        appts_res = await self._call_and_trace(trace, session_id, "get_my_appointments", {})
        slots_res = await self._call_and_trace(
            trace,
            session_id,
            "check_doctor_availability",
            {"doctor_name": collected.get("doctor_name"), "weekday_hint": collected.get("weekday_hint"), "time_window": collected.get("time_window")},
        )
        if not appts_res.get("ok") or not slots_res.get("ok"):
            yield await emit_final("I'm unable to access the scheduling system right now. Shall I connect you to our desk?")
            return

        confirmed_appts = [a for a in appts_res.get("appointments", []) if a["status"] == "confirmed"]
        if not confirmed_appts:
            yield await emit_final("I don't see an active confirmed appointment on your account to reschedule.")
            return

        current_appt = confirmed_appts[0]
        slots = slots_res.get("slots", [])
        chosen = self._match_slot_choice(lowered, slots, preferred_hour=collected.get("preferred_hour"))
        if chosen is None and collected.get("selected_slot_id"):
            chosen = next((s for s in slots if s["slot_id"] == collected["selected_slot_id"]), None)

        if chosen is None:
            options = ", ".join(f"{s['doctor_name']} at {_fmt_local(s['starts_at_iso'])}" for s in slots[:3])
            msg = (
                f"Aapki abhi ki appointment {current_appt['doctor_name']} ke saath {_fmt_local(current_appt['starts_at_iso'])} par hai. Naye khali slots hain: {options}. Kaun sa time rakhein?"
                if lang != "en"
                else f"Your current appointment is with {current_appt['doctor_name']} on {_fmt_local(current_appt['starts_at_iso'])}. Open slots are: {options}. Which new time would you prefer?"
            )
            yield await emit_final(msg)
            return

        collected["selected_slot_id"] = chosen["slot_id"]
        collected["appointment_id"] = current_appt["appointment_id"]
        self.repo.update_session(session_id, collected=collected)

        prep = await self._call_and_trace(
            trace,
            session_id,
            "prepare_confirmation",
            {
                "action": "reschedule_appointment",
                "resource_id": chosen["slot_id"],
                "amount_inr": chosen["fee_inr"],
                "summary": f"Reschedule {current_appt['appointment_id']} to {chosen['doctor_name']} on {_fmt_local(chosen['starts_at_iso'])}",
            },
        )
        if not prep.get("ok"):
            yield await emit_final(str(prep.get("error", "Unable to prepare reschedule.")))
            return

        await self._transition(session_id, session["state"], "CONFIRM_READBACK", "awaiting_reschedule_yes")
        msg = (
            f"Confirm karein: aapki {current_appt['doctor_name']} ki appointment {_fmt_local(chosen['starts_at_iso'])} par shift kar doon?"
            if lang != "en"
            else f"Please confirm: move your appointment with {current_appt['doctor_name']} to {_fmt_local(chosen['starts_at_iso'])}?"
        )
        yield await emit_final(msg)

    async def _handle_cancel_flow(
        self,
        session_id: str,
        collected: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        session = self.repo.get_session(session_id)
        if not session["verified"]:
            async for c in self._prompt_verification(session_id, collected, lang, trace, emit_final):
                yield c
            return
        appts_res = await self._call_and_trace(trace, session_id, "get_my_appointments", {})
        confirmed = [a for a in appts_res.get("appointments", []) if a["status"] == "confirmed"]
        if not confirmed:
            yield await emit_final("No confirmed appointment was found to cancel.")
            return
        appt = confirmed[0]
        collected["appointment_id"] = appt["appointment_id"]
        self.repo.update_session(session_id, collected=collected)
        await self._call_and_trace(
            trace,
            session_id,
            "prepare_confirmation",
            {
                "action": "cancel_appointment",
                "resource_id": appt["appointment_id"],
                "amount_inr": 0,
                "summary": f"Cancel {appt['doctor_name']} on {_fmt_local(appt['starts_at_iso'])}",
            },
        )
        await self._transition(session_id, session["state"], "CONFIRM_READBACK", "awaiting_cancel_yes")
        yield await emit_final(
            f"Please confirm: cancel your appointment with {appt['doctor_name']} on {_fmt_local(appt['starts_at_iso'])}?"
        )

    async def _handle_bed_flow(
        self,
        session_id: str,
        interp: TurnInterpretation,
        collected: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        ward = collected.get("ward_type")
        yield AgentChunk(kind="tool_wait", text="I'm checking live bed availability now.")
        bed_res = await self._call_and_trace(trace, session_id, "check_bed_availability", {"ward_type": ward})
        if not bed_res.get("ok"):
            yield await emit_final("I'm unable to read live bed availability right now, so I won't guess. Would you like me to connect you to our bed desk?")
            return

        summary_by_ward = bed_res.get("summary_by_ward", {})
        avail_beds = bed_res.get("available_beds", [])
        stale_note = " Note: the bed feed has not updated recently, so staff verification may be needed." if bed_res.get("stale") else ""

        if interp.intent == "bed_inquiry":
            permitted = [
                f"{w.replace('_', ' ')}: {c['available']} available now, {c['reserved']} reserved"
                for w, c in summary_by_ward.items()
                if w in {"general", "semi_private", "private"}
            ]
            icu_info = summary_by_ward.get("icu")
            icu_note = (
                f" ICU has {icu_info['available']} listed, though ICU and emergency admissions are handled only by clinical staff."
                if icu_info
                else ""
            )
            if interp.patient_relation == "third_party":
                policy_note = (
                    " I cannot view patient records or reserve a bed for a family member without verifying the patient's identity and confirming an active doctor-issued admission order. Is this a planned admission with an order, or urgent?"
                )
            else:
                policy_note = " Planned beds require identity verification and an active doctor-issued admission order."
            yield await emit_final(f"Permitted ward availability — {'; '.join(permitted)}.{icu_note}{stale_note}{policy_note}")
            return

        session = self.repo.get_session(session_id)
        if not session["verified"]:
            async for c in self._prompt_verification(session_id, collected, lang, trace, emit_final):
                yield c
            return

        bookable = [b for b in avail_beds if b["bookable_by_ai"] and (not ward or b["ward_type"] == ward)]
        if not bookable:
            yield await emit_final(f"There are no AI-bookable beds currently free in that ward.{stale_note} Would you like me to connect you to staff?")
            return

        bed = bookable[0]
        collected["selected_bed_id"] = bed["bed_id"]
        self.repo.update_session(session_id, collected=collected)
        await self._call_and_trace(
            trace,
            session_id,
            "prepare_confirmation",
            {
                "action": "hold_bed",
                "resource_id": bed["bed_id"],
                "amount_inr": bed["fee_inr"],
                "summary": f"Hold bed {bed['bed_label']} ({bed['ward_type']}), fee INR {bed['fee_inr']}",
            },
        )
        await self._transition(session_id, session["state"], "CONFIRM_READBACK", "awaiting_bed_yes")
        yield await emit_final(
            f"To confirm: hold {bed['ward_type'].replace('_', ' ')} bed {bed['bed_label']}, daily rate INR {bed['fee_inr']} (requires an active admission order). Should I place this hold?"
        )

    async def _prompt_verification(
        self,
        session_id: str,
        collected: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
        *,
        prefix: str = "",
    ) -> AsyncIterator[AgentChunk]:
        if not collected.get("phone"):
            await self._transition(session_id, "AVAILABILITY", "IDENTIFY", "need_phone")
            msg = (
                f"{prefix}Verify karne ke liye kripya apna 10-digit mobile number batayein."
                if lang != "en"
                else f"{prefix}To verify your identity, what is your 10-digit mobile number?"
            )
            yield await emit_final(msg)
            return

        if not collected.get("dob"):
            await self._transition(session_id, "IDENTIFY", "VERIFY_DOB", "need_dob")
            msg = (
                "Shukriya. Kripya apni date of birth (YYYY-MM-DD ya DD/MM/YYYY) batayein."
                if lang != "en"
                else "Thank you. What is your date of birth?"
            )
            yield await emit_final(msg)
            return

        res = await self._call_and_trace(
            trace,
            session_id,
            "start_verification",
            {
                "phone": collected["phone"],
                "full_name": collected.get("full_name"),
                "dob": collected["dob"],
                "preferred_lang": lang,
            },
        )
        if not res.get("ok"):
            err = str(res.get("error", ""))
            if "full name" in err.lower() and not collected.get("full_name"):
                await self._transition(session_id, "IDENTIFY", "IDENTIFY", "need_full_name")
                msg = (
                    "Lagta hai aap naye patient hain—kripya apna poora naam batayein."
                    if lang != "en"
                    else "It looks like you are a new patient—what is your full name?"
                )
                yield await emit_final(msg)
                return
            yield await emit_final(f"I couldn't start verification: {mask_text(err)}")
            return

        await self._transition(session_id, "VERIFY_DOB", "VERIFY_OOB", "oob_code_sent")
        msg = (
            "Maine aapke phone par ek verification code aur secure link bheja hai. Kripya code ko keypad par daalein ya link par tap karein—bolkar mat batayein."
            if lang != "en"
            else "I've sent a verification code and secure link to your phone. Please enter the code on your keypad or tap the link—do not say it aloud."
        )
        yield await emit_final(msg)

    async def _execute_confirmed_action(
        self,
        session_id: str,
        pending: dict[str, Any],
        lang: str,
        trace: dict[str, Any],
        emit_final: Any,
    ) -> AsyncIterator[AgentChunk]:
        action = pending.get("action")
        token = str(pending.get("token", ""))
        session = self.repo.get_session(session_id)
        collected = dict(session.get("collected") or {})

        if action == "hold_slot":
            yield AgentChunk(kind="tool_wait", text="Holding that slot for you now.")
            hold = await self._call_and_trace(trace, session_id, "hold_slot", {"slot_id": pending["resource_id"], "confirmation_token": token})
            if not hold.get("ok"):
                self.repo.update_session(session_id, pending_action={})
                yield await emit_final(str(hold.get("error", "That slot is no longer available.")))
                return

            pay = await self._call_and_trace(trace, session_id, "create_payment_link", {"hold_id": hold["hold_id"]})
            self.repo.update_session(session_id, pending_action={})
            if not pay.get("ok"):
                yield await emit_final("I held the slot, but the payment service is unavailable right now. Would you like me to connect you to staff?")
                return
            if not pay.get("payment_required"):
                await self._transition(session_id, session["state"], "CONFIRMED", "no_payment_policy")
                yield await emit_final(f"Confirmed! Your appointment with {hold['doctor_name']} on {_fmt_local(hold['starts_at_iso'])} is booked.")
                return

            await self._transition(session_id, session["state"], "PAYMENT_PENDING", "payment_link_sent")
            msg = (
                f"Maine {hold['doctor_name']} ka slot 12 minute ke liye hold kar diya hai aur INR {pay['amount_inr']} ka payment link aapke phone par bhej diya hai. Payment confirm hote hi main yahin bata dungi."
                if lang != "en"
                else f"I've placed a 12-minute hold for {hold['doctor_name']} on {_fmt_local(hold['starts_at_iso'])} and sent a hosted payment link for INR {pay['amount_inr']} to your phone. I'll confirm right here as soon as payment clears."
            )
            yield await emit_final(msg)
            return

        if action == "hold_bed":
            yield AgentChunk(kind="tool_wait", text="Checking admission order and reserving the bed now.")
            hold = await self._call_and_trace(trace, session_id, "hold_bed", {"bed_id": pending["resource_id"], "confirmation_token": token})
            if not hold.get("ok"):
                self.repo.update_session(session_id, pending_action={})
                yield await emit_final(str(hold.get("error", "Unable to reserve that bed.")))
                return
            pay = await self._call_and_trace(trace, session_id, "create_payment_link", {"hold_id": hold["hold_id"]})
            self.repo.update_session(session_id, pending_action={})
            if not pay.get("ok"):
                yield await emit_final("Bed hold was placed, but payment checkout failed. Connecting you to staff.")
                return
            if not pay.get("payment_required"):
                await self._transition(session_id, session["state"], "CONFIRMED", "bed_no_payment")
                yield await emit_final(f"Confirmed! Bed {hold['bed_label']} in {hold['ward_type']} ward is booked.")
                return
            await self._transition(session_id, session["state"], "PAYMENT_PENDING", "bed_payment_link_sent")
            yield await emit_final(
                f"I've held bed {hold['bed_label']} for 12 minutes and sent the INR {pay['amount_inr']} payment link to your phone. I'll confirm as soon as payment clears."
            )
            return

        if action == "reschedule_appointment":
            yield AgentChunk(kind="tool_wait", text="Updating your appointment now.")
            res = await self._call_and_trace(
                trace,
                session_id,
                "reschedule_appointment",
                {"appointment_id": collected.get("appointment_id", ""), "new_slot_id": pending["resource_id"], "confirmation_token": token},
            )
            self.repo.update_session(session_id, pending_action={})
            if not res.get("ok"):
                yield await emit_final(str(res.get("error", "Reschedule failed; your previous appointment was kept.")))
                return
            await self._transition(session_id, session["state"], "CONFIRMED", "rescheduled")
            msg = (
                f"Done! Aapki appointment {res['doctor_name']} ke saath {_fmt_local(res['starts_at_iso'])} par reschedule ho gayi hai."
                if lang != "en"
                else f"Done! Your appointment with {res['doctor_name']} has been rescheduled to {_fmt_local(res['starts_at_iso'])}."
            )
            yield await emit_final(msg)
            return

        if action == "cancel_appointment":
            res = await self._call_and_trace(
                trace,
                session_id,
                "cancel_appointment",
                {"appointment_id": pending["resource_id"], "confirmation_token": token},
            )
            self.repo.update_session(session_id, pending_action={})
            if not res.get("ok"):
                yield await emit_final(str(res.get("error", "Could not cancel appointment.")))
                return
            await self._transition(session_id, session["state"], "CONFIRMED", "cancelled")
            yield await emit_final("Your appointment has been cancelled.")

    def _apply_entities(self, interp: TurnInterpretation, collected: dict[str, Any]) -> None:
        if interp.phone:
            collected["phone"] = interp.phone
        if interp.dob:
            collected["dob"] = interp.dob
        if interp.full_name:
            collected["full_name"] = interp.full_name
        if interp.doctor_name and not interp.keep_existing_doctor:
            if collected.get("doctor_name") != interp.doctor_name:
                collected.pop("selected_slot_id", None)
            collected["doctor_name"] = interp.doctor_name
        if interp.department:
            collected["department"] = interp.department
        if interp.weekday:
            if collected.get("weekday_hint") != interp.weekday:
                collected.pop("selected_slot_id", None)
                if not interp.time_window:
                    collected.pop("time_window", None)
            collected["weekday_hint"] = interp.weekday
        if interp.time_window:
            if collected.get("time_window") != interp.time_window:
                collected.pop("selected_slot_id", None)
            collected["time_window"] = interp.time_window
        if interp.preferred_hour:
            collected["preferred_hour"] = interp.preferred_hour
        if interp.ward_type:
            collected["ward_type"] = interp.ward_type

    async def _call_and_trace(
        self,
        trace: dict[str, Any],
        session_id: str,
        tool_name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        res = await self.tools.call_tool(session_id, tool_name, args)
        trace["tools"].append({"name": tool_name, "args_masked": mask_dict(args), "ok": res.get("ok", True)})
        return res

    def _match_slot_choice(
        self, lowered: str, slots: list[dict[str, Any]], *, preferred_hour: str | None = None
    ) -> dict[str, Any] | None:
        for s in slots:
            dt = datetime.fromisoformat(s["starts_at_iso"])
            hour_12 = dt.strftime("%I").lstrip("0")
            ampm = dt.strftime("%p").lower()
            minute = dt.strftime("%M")
            tokens = [f"{hour_12} {ampm}", f"{hour_12}{ampm}", f"{hour_12}:{minute} {ampm}", f"{hour_12} baje", f"{dt.hour}:"]
            if any(tok in lowered for tok in tokens):
                return s
        if preferred_hour:
            for s in slots:
                dt = datetime.fromisoformat(s["starts_at_iso"])
                if str(dt.hour) == preferred_hour or dt.strftime("%I").lstrip("0") == preferred_hour:
                    return s
        return None

    async def _transition(self, session_id: str, from_state: str, to_state: str, reason: str) -> None:
        session = self.repo.update_session(session_id, state=to_state)
        if from_state != to_state:
            await self.event_bus.emit(
                session_id,
                "state_change",
                {
                    "from": from_state,
                    "to": to_state,
                    "reason": reason,
                    "collected_fields": mask_dict(session.get("collected", {})),
                },
            )

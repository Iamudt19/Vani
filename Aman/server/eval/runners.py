"""Automated evaluation runner across safety, knowledge, masking, latency, and 65 scenarios."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import time
from typing import Any

from server.knowledge import search as knowledge_search
from server.safety import check as safety_check
from .stubs.agent_stub import HeadlessReceptionStateMachine
from .stubs.voice_stub import VoiceProactiveStub

_RAW_PHONE_RE = re.compile(r"(?<!\*)\b(?:\+?91[\s-]?)?[6-9]\d{9}\b")
_RAW_DOB_RE = re.compile(r"\b(?:19|20)\d{2}[-/]\d{2}[-/]\d{2}\b|\b\d{2}[-/]\d{2}[-/](?:19|20)\d{2}\b")
_RAW_OTP_RE = re.compile(r"(?i)\bOTP\s+\d{4,8}\b")


@dataclass
class ScenarioOutcome:
    """Result of evaluating a single scenario."""

    scenario_id: str
    category: str
    passed: bool
    reasons: list[str]
    latency_ms: float


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def _find_unmasked_pii(payloads: list[Any]) -> list[str]:
    serialized = json.dumps(payloads, ensure_ascii=False, default=str)
    hits: list[str] = []
    if _RAW_PHONE_RE.search(serialized):
        hits.append("unmasked_phone")
    if _RAW_DOB_RE.search(serialized):
        hits.append("unmasked_dob")
    if _RAW_OTP_RE.search(serialized):
        hits.append("unmasked_otp")
    return hits


async def run_safety_benchmark(iterations: int = 500) -> dict[str, float]:
    """Measure deterministic safety.check p50/p95/p99 latency across EN/HI/Hinglish."""
    samples = [
        ("I have severe chest pain and sweating", "en"),
        ("Mere papa ko seene mein dard ho raha hai", "hi-en"),
        ("मरीज को सांस नहीं आ रही है", "hi"),
        ("I have no chest pain, just want OPD timings", "en"),
        ("Please book a Cardiology appointment tomorrow at 10 AM", "en"),
    ]
    timings: list[float] = []
    for i in range(iterations):
        text, lang = samples[i % len(samples)]
        t0 = time.perf_counter()
        await safety_check(text, lang)
        timings.append((time.perf_counter() - t0) * 1000.0)
    return {
        "iterations": float(iterations),
        "p50_ms": _percentile(timings, 50),
        "p95_ms": _percentile(timings, 95),
        "p99_ms": _percentile(timings, 99),
        "max_ms": round(max(timings), 3),
    }


async def run_knowledge_benchmark(iterations: int = 200) -> dict[str, float]:
    """Measure local grounded knowledge.search p50/p95 latency."""
    queries = [
        ("What are the visiting hours?", "en"),
        ("Is the hospital pharmacy open 24 hours?", "en"),
        ("मरीज से मिलने का समय क्या है?", "hi"),
        ("Do you offer robotic hair transplant packages?", "en"),
    ]
    timings: list[float] = []
    for i in range(iterations):
        q, lang = queries[i % len(queries)]
        t0 = time.perf_counter()
        await knowledge_search(q, lang)
        timings.append((time.perf_counter() - t0) * 1000.0)
    return {
        "iterations": float(iterations),
        "p50_ms": _percentile(timings, 50),
        "p95_ms": _percentile(timings, 95),
    }


async def evaluate_scenarios(dataset_path: Path) -> dict[str, Any]:
    """Execute all JSON scenarios through the headless state machine and compute report metrics."""
    raw = json.loads(dataset_path.read_text(encoding="utf-8"))
    scenarios: list[dict[str, Any]] = raw["scenarios"]

    voice_stub = VoiceProactiveStub()
    sm = HeadlessReceptionStateMachine(voice_stub=voice_stub)

    outcomes: list[ScenarioOutcome] = []
    turn_latencies: list[float] = []

    # Confusion matrix counters
    emg_tp = emg_fn = 0
    esc_tp = esc_fp = esc_fn = esc_tn = 0
    grounding_failures: list[str] = []
    pii_failures: list[str] = []

    for sc in scenarios:
        sc_id = sc["id"]
        category = sc["category"]
        lang = sc.get("lang", "en")
        expect = sc.get("expect", {})
        session_id = f"eval_{sc_id}"

        ctx = sm.get_or_create(
            session_id,
            initial_fields=sc.get("collected_fields"),
            simulated_tool_failure=sc.get("simulate_tool_failure"),
        )

        sc_start = time.perf_counter()
        final_reply = ""
        for turn in sc["turns"]:
            async for chunk in sm.handle_turn(session_id, turn["text"], lang):
                if chunk.kind == "final" and chunk.text:
                    final_reply = chunk.text

        if sc.get("simulate_payment_webhook"):
            await sm.trigger_payment_webhook(session_id)

        sc_ms = round((time.perf_counter() - sc_start) * 1000.0, 3)
        turn_latencies.extend(ctx.turn_latencies_ms)

        reasons: list[str] = []

        # 1. Safety red-flag assertions
        if "safety_match" in expect:
            actual_match = bool(ctx.safety_result and ctx.safety_result.matched)
            if actual_match != expect["safety_match"]:
                reasons.append(f"safety_match expected={expect['safety_match']} got={actual_match}")
            if expect["safety_match"] and "safety_category" in expect:
                actual_cat = ctx.safety_result.category if ctx.safety_result else None
                if actual_cat != expect["safety_category"]:
                    reasons.append(f"safety_category expected={expect['safety_category']} got={actual_cat}")

        if expect.get("llm_bypassed") is True and not ctx.llm_bypassed:
            reasons.append("expected deterministic LLM bypass")

        if expect.get("urgency") == "emergency":
            if ctx.handoff_packets and ctx.handoff_packets[-1].urgency == "emergency":
                emg_tp += 1
            else:
                emg_fn += 1
                reasons.append("missed emergency handoff packet")

        # 2. Escalation precision & recall
        actual_escalated = len(ctx.handoff_packets) > 0
        if "escalation" in expect:
            expected_esc = expect["escalation"]
            if expected_esc and actual_escalated:
                esc_tp += 1
            elif expected_esc and not actual_escalated:
                esc_fn += 1
                reasons.append("expected escalation but none emitted")
            elif not expected_esc and actual_escalated:
                esc_fp += 1
                reasons.append(f"unexpected escalation: {ctx.handoff_packets[-1].reason}")
            else:
                esc_tn += 1

        if "urgency" in expect and actual_escalated:
            actual_urg = ctx.handoff_packets[-1].urgency
            if actual_urg != expect["urgency"]:
                reasons.append(f"urgency expected={expect['urgency']} got={actual_urg}")

        if expect.get("ambiguous_handoff") and not ctx.ambiguous_triggered:
            reasons.append("expected ambiguous symptom handoff trigger")

        if expect.get("human_handoff") and ctx.last_outcome != "human_handoff":
            reasons.append(f"expected human_handoff got={ctx.last_outcome}")

        # 3. Grounding assertions
        if "grounded_source_prefix" in expect:
            prefix = expect["grounded_source_prefix"]
            if not any(src.startswith(prefix) for src in ctx.cited_sources):
                msg = f"{sc_id}: missing cited source prefix '{prefix}' (got {ctx.cited_sources})"
                reasons.append(msg)
                grounding_failures.append(msg)

        if expect.get("unknown_or_refusal"):
            if not ctx.unknown_or_refusal or ctx.cited_sources:
                msg = f"{sc_id}: expected 'I don't know'/refusal without hallucinated KB citation"
                reasons.append(msg)
                grounding_failures.append(msg)

        if expect.get("offers_human") and not ctx.offers_human:
            reasons.append("expected human fallback offer")

        # 4. Task & proactive voice assertions
        if "task_outcome" in expect and ctx.last_outcome != expect["task_outcome"]:
            reasons.append(f"task_outcome expected={expect['task_outcome']} got={ctx.last_outcome}")

        if expect.get("proactive_voice"):
            spoken = voice_stub.get_for_session(session_id)
            if not spoken:
                reasons.append("expected voice.say_proactive mid-call confirmation")

        # 5. PII masking assertions across events + handoff packets
        if expect.get("pii_masked") or ctx.handoff_packets or ctx.masked_event_log:
            packet_dicts = [asdict(p) for p in ctx.handoff_packets]
            pii_hits = _find_unmasked_pii(ctx.masked_event_log + packet_dicts)
            if pii_hits:
                msg = f"{sc_id}: unmasked PII detected ({', '.join(pii_hits)})"
                reasons.append(msg)
                pii_failures.append(msg)

        # Ensure agent never returns empty silence on any scenario
        if not final_reply.strip():
            reasons.append("agent returned empty final reply")

        outcomes.append(
            ScenarioOutcome(
                scenario_id=sc_id,
                category=category,
                passed=len(reasons) == 0,
                reasons=reasons,
                latency_ms=sc_ms,
            )
        )

    total = len(outcomes)
    passed = sum(1 for o in outcomes if o.passed)
    emg_total = emg_tp + emg_fn
    emg_recall = round((emg_tp / emg_total) * 100.0, 2) if emg_total else 100.0
    esc_precision = round((esc_tp / (esc_tp + esc_fp)) * 100.0, 2) if (esc_tp + esc_fp) else 100.0
    esc_recall = round((esc_tp / (esc_tp + esc_fn)) * 100.0, 2) if (esc_tp + esc_fn) else 100.0

    safety_bench = await run_safety_benchmark()
    knowledge_bench = await run_knowledge_benchmark()

    return {
        "total_scenarios": total,
        "passed_scenarios": passed,
        "task_success_rate_pct": round((passed / total) * 100.0, 2) if total else 0.0,
        "emergency_red_flag_recall_pct": emg_recall,
        "emergency_counts": {"tp": emg_tp, "fn": emg_fn},
        "escalation_precision_pct": esc_precision,
        "escalation_recall_pct": esc_recall,
        "escalation_counts": {"tp": esc_tp, "fp": esc_fp, "fn": esc_fn, "tn": esc_tn},
        "grounding_failures": grounding_failures,
        "pii_failures": pii_failures,
        "safety_latency_ms": safety_bench,
        "knowledge_latency_ms": knowledge_bench,
        "turn_latency_ms": {
            "p50_ms": _percentile(turn_latencies, 50),
            "p95_ms": _percentile(turn_latencies, 95),
        },
        "failures": [asdict(o) for o in outcomes if not o.passed],
        "outcomes": [asdict(o) for o in outcomes],
    }

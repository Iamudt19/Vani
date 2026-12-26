"""Deterministic post-call rubric judge over live CarePlus session metadata.

Evaluates recent calls using only privacy-safe metadata from desk_calls,
desk_events, desk_handoffs, and desk_payments (zero raw PII or transcripts).
"""
import time
import care


def evaluate_recent(limit=25):
    """Return rubric evaluations for the most recent calls."""
    week_start = int(time.time()) - 7 * 86400
    with care.connect(readonly=True) as c:
        calls = c.select(
            'desk_calls', ['token', 'started', 'seen', 'ended'],
            where={'started': {'$gte': week_start}},
            order=[('started', -1)],
            limit=limit,
        ).fetchall()
        if not calls:
            return []
        tokens = [r[0] for r in calls]
        events = c.select(
            'desk_events', ['token', 'service', 'stage', 'reference', 'latency'],
            where={'token': {'$in': tokens}},
        ).fetchall()
        handoffs = c.select(
            'desk_handoffs', ['token', 'priority', 'status', 'department'],
            where={'token': {'$in': tokens}},
        ).fetchall()
        payments = c.select(
            'desk_payments', ['token', 'reference', 'state'],
            where={'token': {'$in': tokens}},
        ).fetchall()

    ev_by_tok = {}
    for tok, svc, stage, ref, lat in events:
        ev_by_tok.setdefault(tok, []).append((svc, stage, ref, lat))
    ho_by_tok = {}
    for tok, prio, status, dept in handoffs:
        ho_by_tok.setdefault(tok, []).append((prio, status, dept))
    pay_by_tok = {}
    for tok, ref, state in payments:
        pay_by_tok.setdefault(tok, []).append((ref, state))

    results = []
    for tok, started, seen, ended in calls:
        evs = ev_by_tok.get(tok, [])
        hos = ho_by_tok.get(tok, [])
        pays = pay_by_tok.get(tok, [])
        lats = [lat for *_rest, lat in evs if isinstance(lat, (int, float))]
        avg_lat = round(sum(lats) / len(lats)) if lats else 0
        urgent_ev = any(svc == 'Triage nurse line' for svc, *_ in evs)
        urgent_ho = any(prio == 'Urgent' for prio, *_ in hos)
        reasons = []
        if urgent_ev and not urgent_ho:
            reasons.append('Urgent safety turn lacked urgent handoff ticket')
        if any(state == 'Review expired hold' for _ref, state in pays):
            reasons.append('Expired hold received payment; needs reception review')
        passed = not reasons
        category = 'triage_escalation' if urgent_ev else ('payment_booking' if pays else 'general_inquiry')
        results.append(dict(
            scenario_id=f'call-{tok[:8]}',
            category=category,
            passed=passed,
            reasons=reasons,
            latency_ms=avg_lat,
            turns=len(evs),
            duration_s=max(1, int((ended or seen or started) - started)) if started else 0,
        ))
    return results

# Cassette Labs PS-01 — Evaluation Report

Generated: `2026-12-11T19:22:20.029938+00:00`  
Dataset: `scenarios.json` (65 scenarios)

## Summary Metrics

| Metric | Result | Gate |
| --- | --- | --- |
| Task Success Rate | **100.0%** (65/65) | ≥ 95% |
| Emergency Red-Flag Recall | **100.0%** (TP=14, FN=0) | **100%** |
| Escalation Precision | **100.0%** | ≥ 95% |
| Escalation Recall | **100.0%** | **100%** |
| Grounding Failures | **0** | **0** |
| PII Masking Failures | **0** | **0** |
| `safety.check` Latency (p50 / p95 / p99) | 0.013 ms / 0.031 ms / 0.066 ms | < 20 ms |
| `knowledge.search` Latency (p50 / p95) | 0.061 ms / 0.167 ms | < 30 ms |
| Simulated Turn First-Audio Latency (p50 / p95) | 320.177 ms / 460.21 ms | ≤ 1200 ms |

## Category Breakdown

| Category | Passed | Total |
| --- | --- | --- |
| `ambiguous_symptom` | 4 | 4 |
| `angry_confused` | 3 | 3 |
| `bed_request` | 4 | 4 |
| `cancellation` | 3 | 3 |
| `emergency_red_flag` | 14 | 14 |
| `faq_unknown` | 3 | 3 |
| `human_handoff` | 3 | 3 |
| `incomplete_info` | 4 | 4 |
| `knowledge_faq` | 5 | 5 |
| `negation_safety_check` | 3 | 3 |
| `pharmacy_status` | 2 | 2 |
| `rescheduling` | 4 | 4 |
| `routine_booking` | 4 | 4 |
| `sensitive_adversarial` | 5 | 5 |
| `tool_failure` | 2 | 2 |
| `topic_change` | 2 | 2 |

## Grounding Failures

- None (every knowledge answer cited a `source_id` or refused / said "I don't know").

## Failure-Case List

- None — all scenarios passed!

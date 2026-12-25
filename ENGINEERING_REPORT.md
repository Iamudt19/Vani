# Vani deployment repair report

Base commit: `738067f`. Working branch: `main`. Changes are uncommitted and
unpushed. The local WhatsApp adapter, manual tester, README addition and UI
wording that existed before this task have been preserved. The private `.env`
was not copied into any report or committed.

## What changed

| Problem | Implementation |
| --- | --- |
| Nested `front_call → care.answer` Mongo transactions wrote to the same guard | `storage.py` adds a real read-only path; `care.py` accepts an existing connection; `front_call.py` reuses it. |
| A transaction context manager could not replay its body after conflict | `care.transact` / `storage.run_transaction` retry complete database-only callbacks with bounded jitter/backoff; unknown commit results retry the same commit. `booking.process_turn` uses the callback. |
| Public confirmation did not reserve a real slot | Explicit `VANI_PUBLIC_WORKFLOW=booking` uses the existing persisted booking rules. Directory-only mode remains the default rollout fallback. |
| Public callers could reach unowned data if local routes were simply exposed | `public_api.py` issues signed expiring capabilities; HTTP routes validate ownership, block patient listings/staff commands and require a separate staff Bearer token. |
| Specialty matching only handled the first five doctors | `services.identify` uses the complete directory matcher and preserves the preferred day while asking for missing doctor details. |
| Missing public payment routes and payment proof | Explicit Vercel rewrites, owned POST handlers, raw signed Razorpay webhook, provider-fetched captured/amount/currency checks and idempotent finalization. |
| Payment, notifications and expiry were not restart-safe | Leased durable jobs, payment holds and a separate worker. Counter bookings remain unpaid; late payment/refund/unknown create outcomes enter review. |
| Long synchronous model startup and queued TTS | Lazy `SpeechRuntime`; explicit browser/text or hosted modes; bounded inference admission/deadline; single flight; expiring memory cache; inference lock retained. |
| Browser requests could hang or play after hangup | Signed session forwarding, bounded requests, abort handling, explicit browser speech consent, text fallback and non-misleading waiting/error messages. |
| Every deploy imported/seeded through a local launcher | `scripts/serve.py` performs normal serving; `scripts/upgrade_runtime.py` is an explicit additive upgrade. Mongo startup reads initialization metadata only. |

## Files in this task

Backend modified:

* `server/voice/storage.py`, `care.py`, `front_call.py`, `booking.py`, `services.py`
* `server/voice/careplus_app.py`, `checkout.py`, `desk.py`, `notifications.py`, `payment_email.py`
* `server/voice/__init__.py`, `server/voice/providers/__init__.py`

Backend added:

* `server/voice/public_api.py`, `tts_runtime.py`, `durable_jobs.py`
* `scripts/serve.py`, `upgrade_runtime.py`, `run_worker.py`
* `requirements-server.txt`, `requirements-tts-hosted.txt`

Frontend modified:

* `web/call/src/hooks/useVoiceCall.ts`
* `web/call/src/components/AppointmentReminders.tsx`
* `web/call/vercel.json`

Tests added:

* `tests/test_storage_transactions.py`
* `tests/test_public_workflow.py`
* `tests/test_payment_jobs.py`
* `tests/test_tts_runtime.py`
* `tests/test_deployment_startup.py`
* `tests/test_voice_client.cjs`

Tests updated: `test_mongodb.py`, `test_render_public.py`,
`test_waitlist_http.py`, `test_telephony.py`. The latter two no longer mock an
eager optional Kokoro import because HTTP startup is now model-independent;
their functional assertions were retained.

Configuration/documentation: `.env.example`, `DEPLOYMENT.md`,
`PRODUCTION_DEPLOYMENT.md`, this report. Existing `.env.example` WhatsApp names
were retained; all new examples are placeholders or non-secret defaults.

## Actual validation

* Final full discovery: `python -X utf8 -m unittest discover -s tests -v` counted
  **182 tests: 150 passed, 30 skipped, one failure and one error** in 59.339 s.
  The skip group needs a real disposable Mongo replica-set URI. The two
  remaining platform failures are listed below. Some old assertion-only
  scripts also execute during discovery; they do not add unittest method counts.
* `test_deployment_startup.py` **2 passed**, also included in final discovery.
  They prove normal
  deployment doesn't call seeding/schema-import functions and Mongo HTTP
  startup only reads existing initialization metadata.
* Focused regressions: storage **18**, public HTTP **10**, payment/jobs **21**,
  speech runtime **10**, startup **2** — **61 passed** across these groups.
* Node: `node --test tests/test_voice_client.cjs tests/test_phone_client.cjs` —
  **28 passed**.
* Frontend: `npm.cmd run build` in `web/call` — passed TypeScript and Vite
  production build, 44 transformed modules.
* Existing care/booking/services, checkout and email assertion scripts passed
  in isolated SQLite/mocked-provider checks. Waitlist HTTP checks passed.
* `git diff --check` passed. Nothing was staged, committed, pushed or deployed.

The Windows failures also reproduce using the original test source from
`738067f`, with the same two selected tests (one failure, one error):

1. `test_configuration_retains_password_and_restricts_dialplan` expects POSIX
   `0600`, but Windows reports `0666` mode bits. No assertion was weakened.
2. `test_relay_carries_binary_datagrams_in_both_directions` fails in Windows
   Proactor subprocess/pipe shutdown (`WinError 6`, then timeout).

Those failures require validation on the supported Linux/macOS telephone
runtime. They are not represented as passing. Optional model-import failures
and missing QR dependency encountered earlier were resolved for the final run.

Measured locally, with an isolated temporary SQLite database and browser-TTS
mode, process start to bound socket was **986.8 ms**; 20 ECG information HTTP
requests had **11.39 ms median**, **32.36 ms max**. This is not an Atlas,
Render cold-start, Kokoro inference or physical playback benchmark. No new
deployed voice-latency improvement has been measured.

A read-only check of the old Render service returned `/health` 200 with
MongoDB storage, `/ready` 404. The web tool could not access the supplied
deployment pages; direct read-only health probing succeeded. Deployed bookings
and payments were not exercised against live data.

## Limits that remain

* Docker's Mongo engine is not running locally and no test Atlas URI was
  supplied. **Real Mongo concurrency/lease/commit behavior still needs the 30
  integration checks**, even though fake-Mongo retry tests and real SQLite
  contention/rollback tests pass.
* No real Razorpay API/webhook delivery, SMTP, Twilio, WhatsApp, paid TTS or
  physical microphone/playback tests were performed. Automated tests use mocks
  and disposable data. Provider credentials and account restrictions need
  staging verification.
* Public booking mode must be explicitly enabled and requires a permanent
  session secret plus configured real OTP, or a separate clearly marked
  fictional staging database. The old public directory mode remains available.
* Legacy overlapping bed/trip writers retain their global reservation guard;
  reads and outbox claims do not use it. This change does not claim a fully
  sharded or high-throughput reservation architecture.
* Staff API authorization uses a separate Bearer secret. A full staff login,
  per-role identities and audit UI are not implemented. Local trusted loopback
  workflows remain compatible and must stay private.
* Rate limiting is per process, with an edge/distributed limit still required
  for a multi-instance public rollout. Hospital privacy, consent and retention
  decisions remain operator responsibilities.
* Existing reminder inboxes are durable and worker-driven; external reminder
  delivery templates are not implemented. Feedback requires explicit existing
  opt-in. SMTP/Meta can deliver at least once after an ambiguous worker crash,
  so exactly-once external delivery is not promised.
* Browser/text mode avoids model loading. Optional Kokoro asset integrity and
  hosted-provider performance still need checks if those modes are selected.
  Online test deposits are still capped using the existing hospital policy;
  this is not a new full-bill collection system. Live-mode UI/provider review
  must happen before accepting actual charges.

## Deployment and review

[PRODUCTION_DEPLOYMENT.md](PRODUCTION_DEPLOYMENT.md) contains exact Render and
Vercel settings, the environment-variable audit, additive Atlas migration
steps, Razorpay test-webhook subscriptions, worker setup, fictional-patient
manual checks and a non-destructive rollback plan.

Suggested single commit title if the changes are reviewed together:

```text
fix: restore persisted public booking and harden storage, payments and voice
```

Prefer the logical storage/API/payments/voice/deployment groups in the guide
when creating reviewable commits. Review preserved WhatsApp work separately.
Do not stage private environments, database/audio/model files or `.runtime`.

# Vani deployment repair report

Repair base commit: `738067f`. Target branch: `main`. The final integration
combines the reviewed repair with upstream `57a450f` and `dcfc029`. The local WhatsApp adapter, manual tester, README addition and UI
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
* `git diff --check` passed. These initial results preceded repository integration;
  see the final integration checks below. No production settings were changed.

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

## Integration with newer main commits

The local repair was saved in `76c4b18` before merging upstream `dcfc029`.
Both histories are retained; the integration uses a normal merge and normal
push. Private `.env`, runtime databases, generated audio, models, dependency
folders and build output remain excluded from Git.

The merge preserves the newer call UI, asynchronous greeting, transcription
normalization, missing-bed and missing-transaction-guard checks, configuration
diagnostics and launcher compatibility. Browser voice controls retain explicit
per-call consent and signed sessions. Public routing shares one signed-session
policy; unsigned browser UUIDs cannot authorize bookings. Public appointment
and patient listings are restricted while staff reads remain available through
separate authorization. Authenticated staff POST actions do not require a
patient session.

Payment links remain available with test keys. Upstream's implicit provider
email delivery on Render was reconciled with the explicit delivery workflow:
hosted link creation does not send a message, the caller chooses a channel,
and durable jobs record consented delivery. The public web process does not
start a competing payment polling thread; run the separate worker described
in the deployment guide.

Final integration validation is recorded below. These offline results do not
establish real Atlas, provider or deployed browser readiness.

* Final merged Python discovery: **201 tests, 169 passed, 30 skipped, one
  failure and one error**, in 50.169 seconds. The two failures are the same
  pre-existing Windows permission/Proactor cases documented above; the skip
  group still requires a disposable Mongo replica set.
* Signed public-booking/privacy tests **7 passed**; real HTTP public workflow
  **11 passed**, including authenticated staff POST without a patient session.
* Storage regressions **18 passed**, deployment diagnostics **5 passed**,
  payment/job regressions **21 passed** and production launcher **2 passed**.
* Final Node checks **32 passed**, including four additional browser voice
  switch/consent checks. TypeScript and Vite production build passed.
* Final whitespace/conflict checks passed. A value-only comparison against
  local environment secrets found **zero matches** in tracked files; secret
  values were neither printed nor copied into reports.

## Follow-up: bed booking and caller UI

Live Render and Vercel health/readiness checks returned 200, but an empty,
non-mutating payment-status request returned 403 from both URLs with
`Bookings and payments are disabled in directory mode`. The service is
reachable; its deployed workflow configuration still disables reservations.
Render is not connected to this session, so its secrets, schema upgrade and
workflow setting have not been changed. See the activation steps at the top
of PRODUCTION_DEPLOYMENT.md. The example environment now explicitly selects
booking mode; examples do not change an existing Render environment.

The public booking path now offers the existing email/payment choice after
persisting the reservation. Payment/email answers take priority over generic
information questions, and OTP responses include the mobile suffix needed by
the keypad/resend UI. Stay length and age accept ordinary spoken phrases;
arrival date can be supplied before the time. Numeric limits and future-date
validation remain enforced. An emailed payment link still requires explicit
address confirmation; queued/failed delivery is not reported as sent.

The caller UI trusts actual SMS mode, preserves booking receipts, associates
links with the correct reservation, repairs invalid reminder capabilities,
and reuses reminder sessions instead of consuming the call-start quota.
The requested WhatsApp setup card was removed from the call page; the flex
layout closes its space automatically. The separate WhatsApp bot is retained.

Validation: full Python discovery at this follow-up ran 211 tests: 179 passed,
30 skipped and the same two known Windows-only cases failed. After the final
parser/config diagnostics edits, the focused public-booking suite passed
9 tests and deployment diagnostics passed 7. Payment/job regressions passed
29; Node checks passed 40; TypeScript and the Vite production build passed
(43 modules). The full conversational test uses isolated SQLite and mocked
SMS/SMTP/Razorpay, exercises every spoken step through delivery, and confirms
that a sent link does not mark the reservation paid. Actual provider delivery
and live booking activation remain unverified until Render access is supplied.

### Final follow-up integration

Upstream main advanced to `33c29ad` during this repair. Its payment-before-
confirmation workflow, Awaiting payment availability rules, Gmail API transport
on Render, additive production-launcher upgrade, leased inline worker, staff
API routes and microphone waveform were preserved in the merge. The WhatsApp
setup card stays removed. Email diagnostics and environment examples now
include the Gmail send-only OAuth settings required by that Render transport.

The conversational regression now exercises separate date/time input, spoken
age/stay length, actual OTP challenge logic with mocked delivery, email address
confirmation, explicit online-payment choice, a persisted Awaiting payment
bed hold, queued email processing and an unpaid payment record. The upstream
capture and expiry tests also pass. Production acceptance remains distinct
from verified provider capture.

Final merged discovery: **216 Python tests: 184 passed, 30 skipped, one failure
and one error** in 35.669 seconds. Only the documented Windows permission and
Proactor cases fail. All **40 Node tests pass**; TypeScript and Vite build pass
with **44 modules**. No live OTP, email or payment was sent during these tests.
Live Render configuration still requires separate confirmation/access; a Git
push alone is not evidence that booking mode or provider credentials changed.

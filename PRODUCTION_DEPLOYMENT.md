# Vani: Render, Vercel and Atlas deployment

## Doctor directory wording

The default deployment runs without a GPU. For simple fee and availability
questions, the server checks the directory and appointment schedule first.
Only exact matches against reviewed English or Hindi V8 responses receive
the **Vani v8 (cached)** label. If no match exists, the server uses current
facts without a model label. No patient transcripts enter the phrase file.
To refresh it, run `python scripts/export_v8_phrases.py` with the private
V8 service on loopback port 8788, inspect the diff and run the directory tests.

Optional live generation needs a separately provisioned authenticated HTTPS
gateway. Leave both `VANI_V8_HOST` and `VANI_V8_TOKEN` unset for cached mode.
For live inference, configure a hostname only and a separate bearer token of
at least 32 characters on the backend. The gateway must verify the token
before forwarding POST requests to the private model's /fee or /slots route.
The backend sends a directory name, language and verified fee or time.
With a gateway configured, the default is fast mode. Each request reads
current facts before matching the wording. If a verified phrase exists, it
gets the **Vani v8 (cached)** label. Otherwise the caller receives the checked
facts immediately without a model label. A single background worker refreshes
wording on demand, at most once per matching combination every five minutes.
Only an exact match enters the in-memory cache. Failed refreshes can retry
after 30 seconds. The queue holds at most eight distinct jobs including the
running job. No session, booking or transcript enters this cache.

For diagnostics, set `VANI_V8_MODE=live` to wait for the model on each
eligible turn. Only an exact reply from that request gets the **Vani v8**
label. Remove this override to restore fast mode.

Staff requests require a private `VANI_ADMIN_TOKEN` of at least 32 characters.
Without it public staff endpoints deny access. Keep secrets out of the browser.

This change targets the CarePlus runtime, starting from `738067f` and integrating
upstream `57a450f` and `dcfc029`. It is **not a
production-readiness certification**. Code and offline checks are available;
real Atlas contention, provider delivery, browser audio and deployed latency
still need the staging checks below. No deployment settings, live data or
provider accounts have been changed as part of the repair. Publishing these
commits may trigger the repository's existing automatic deployment pipeline.

## Enable the bed, OTP, email and payment flow

If the live API responds `Bookings and payments are disabled in directory mode`,
the server is still configured for information only. A frontend redeploy cannot
enable reservations. In the existing Render service:

1. Preserve the Atlas connection and database name. Run the explicit additive
   `python scripts/upgrade_runtime.py` once against the existing database, using
   the backup/staging procedure below. Do not seed or reimport patient data.
2. Set `VANI_PUBLIC_WORKFLOW=booking`, a random `VANI_SESSION_SECRET` of at least
   32 characters, and `VANI_DEMO_MODE=false`. Configure `TWILIO_ACCOUNT_SID`,
   `TWILIO_AUTH_TOKEN` and either `TWILIO_VERIFY_SERVICE_SID` or
   `TWILIO_PHONE_NUMBER`. Configure `GMAIL_ADDRESS`, `GMAIL_CLIENT_ID`,
   `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` for Render's Gmail API transport, matching
   Razorpay test keys and the webhook secret. Keep all values server-side.
3. Run `python scripts/check_deployment_config.py --feature booking --feature
   payments --feature email` in that environment. Redeploy and run the separate
   durable-job worker. `/ready` now reports `workflow`, `bookingEnabled`,
   `smsConfigured`, `emailConfigured` and `paymentsConfigured` without secrets.

Validate in staging: book a General bed, give the date and time (together or
separately), stay length, patient name, age and mobile number. Enter the actual
SMS OTP, confirm, choose email, provide and confirm the address, then open the
payment link. The booking remains unpaid until capture is verified. A link on
screen does not mean an email was delivered; the response reports that state.

## Runtime and diagnosis

The old Render start command was:

```sh
python scripts/seed_demo.py --demo && python scripts/run_local.py
```

`run_local.py` may start local MongoDB and run the initial importer. It then
executes `server/voice/app.py`, whose direct-run path delegates to
`careplus_app.py`. It does **not** launch the separate FastAPI/frontdesk app.
The FastAPI modules use a separate repository/state-machine stack and are not
substituted for CarePlus by this change.

The confirmed code defects were:

* `front_call.answer` held a guarded Mongo transaction and called `care.answer`,
  which opened another transaction against the same guard. Even information
  reads wrote to the guard. Read-only stores now start no write transaction;
  nested directory queries reuse their connection.
* Public `/api/ask` used an in-memory, non-persisting appointment simulation and
  rejected booking/payment endpoints. `VANI_PUBLIC_WORKFLOW=booking` now uses
  the existing persisted reservation rules with caller capabilities and OTP.
  `directory` remains a safe opt-in rollout fallback with no public payments.
* Kokoro loaded before the socket bound, and serialized 21–24-second inference
  accumulated an unlimited wait. Public browser/text mode loads no model;
  server inference has bounded admission, single flight, deadlines and a TTL
  cache while retaining the inference lock. A timed-out CPU inference still
  finishes in its one worker; it is not declared interruptible.
* Payment endpoints lacked frontend rewrites, no signed webhook was wired to
  this HTTP runtime, and public reminders/reconciliation workers were disabled.
  Explicit caller routes, durable payment events and a separately run worker
  now handle these paths.

Git history was reviewed from Piyush's `ade7985` backend implementation through
the deployment/directory (`c0d0ade`, `63a7802`), natural-call (`792c98a`) and
notification (`d441bd5`) changes. The history includes a deployment PR revert;
the actual checked-out CarePlus entry point is authoritative. Existing local
WhatsApp changes were preserved. The integration targets `origin/main`. The
`scripts/run_production.py` applies the additive runtime schema upgrade before
delegating to `scripts/serve.py`. Direct `serve.py` startup only validates and
reads existing schema metadata; neither launcher seeds or imports patient data.

## Render web service

| Setting | Value |
| --- | --- |
| Runtime | Python 3.12, pin the Python version in Render |
| Root directory | repository root (empty) |
| Build command | `python -m pip install -r requirements-server.txt` |
| Start command | `python scripts/serve.py` |
| Health check path | `/ready` |
| Bind address | `0.0.0.0`, Render's `PORT` |

Do not seed or run the initial importer in the normal start command. The
server checks the existing import marker and, in booking mode, the durable
jobs collection. Missing initialization fails startup with a non-secret
message. `/health` is a lightweight liveness check; `/ready` makes a read-only
directory query and reports optional voice configuration without exposing
records, keys or connection strings.

Start in `VANI_PUBLIC_WORKFLOW=directory`. Enable `booking` only in staging
after the explicit database upgrade and OTP/provider checks. Live production
booking mode fails closed if verification is missing; it does not silently
use demo codes. The original trusted local launcher remains available.

The default public TTS mode is `browser`. The browser asks for consent before
device speech synthesis because a device/browser voice may process text via
its provider. Declining keeps text replies. Browser speech recognition already
has its own browser/microphone privacy behavior. No hosted AI/TTS provider is
enabled merely because a key exists.

For explicit hosted TTS, use `requirements-tts-hosted.txt`, choose `cartesia`
or `elevenlabs` and set `VANI_ALLOW_EXTERNAL_TTS=true` after the hospital's
privacy/cost decision. This buffers a bounded response; it does not claim
end-to-end streaming. For `kokoro`, install the existing Kokoro requirements and
provide `server/voice/voice.onnx` and `voices.bin` outside Git. Pin the upstream
release and verify its trusted published digest before use. This change has
not downloaded or measured those assets. Browser/text mode needs neither.

## Durable worker

Booking mode starts a leased worker inside the web process by default while
that process is awake (`VANI_INLINE_WORKER=true`). The leases coordinate it
with a separate worker. Sleeping web instances cannot process queued jobs.

Run a separate worker with the same private database/payment/channel settings:

```sh
python scripts/run_worker.py
```

Or schedule `python scripts/run_worker.py --once` at least every minute using
an external scheduler that reliably runs while the web service sleeps. This is
not provided automatically by the free web-service tier; an always-on worker
may require paid hosting. Do not call a public admin/debug endpoint as a cron.

MongoDB/SQLite jobs use deterministic IDs, atomic claims, a 120-second lease,
bounded exponential retries and dead-letter state after 12 attempts. The worker
catches up on pending payments, expired online holds, local reminder inboxes,
receipts and opted-in feedback after restart. Expiry is delayed while no worker
runs, but reservations remain blocked rather than being allocated twice.
Counter bookings also receive a durable unpaid confirmation when the caller
has explicitly saved an email address; no destination is inferred from records.
Monitor `dead` jobs and unknown payment outcomes through authenticated operator
tools; there is no public outbox viewer.

SMTP and WhatsApp cannot guarantee exactly-once delivery across a crash after
provider acceptance and before acknowledgement. Stable job IDs prevent duplicate
webhooks from scheduling duplicate receipts; deterministic email Message-ID
helps, but provider-side deduplication is not assumed. Never describe API
acceptance as delivery or a queued job as sent.

## Vercel

| Setting | Value |
| --- | --- |
| Root directory | `web/call` |
| Framework preset | Vite |
| Install command | `npm ci` |
| Build command | `npm run build` |
| Output directory | `dist` |
| Backend | `https://vani-rfih.onrender.com` |

`web/call/vercel.json` explicitly proxies session, call, question, voice,
payment, reminder and consented notification endpoints. Staff/database routes
are not proxied. Webhooks go directly to Render. Keep the current Vercel URL;
if either hostname changes, update both rewrites and the backend origin list.
There is no secret frontend environment variable. Optional
`VITE_WHATSAPP_NUMBER` is the public hospital contact number only.

## Backend environment

All values below belong on **Render**, including the worker where relevant.
Use `.env.example` as a names-only/placeholder reference; never upload the
developer's `.env`. There are no backend secrets to configure on Vercel.

| Variable | Required / format | Purpose and missing behavior |
| --- | --- | --- |
| `VANI_STORAGE` | Required: `mongodb` | Authoritative booking store; public launcher rejects unintended SQLite outside explicit demo mode. |
| `MONGODB_URI` | Required: private Atlas `mongodb+srv://...` URI | Server-only connection; missing prevents startup; failed readiness returns 503 without URI. |
| `MONGODB_DATABASE` | Required: existing database name | Never silently reset or replace it. |
| `VANI_PUBLIC_WORKFLOW` | `directory` or `booking`; default directory | Explicit rollout gate; directory disables public payment/mutation workflows. |
| `VANI_SESSION_SECRET` | Required for booking: random secret, at least 32 characters | HMAC signs two-hour caller capabilities; preserve across instances/restarts. Rotation invalidates sessions. |
| `VANI_ADMIN_TOKEN` | Optional random secret, at least 32 characters | Staff API Bearer auth; missing denies every public staff request. No UI sign-in flow was added. |
| `VANI_ALLOWED_ORIGINS` | Comma-separated exact HTTPS origins | Default existing Vercel origin; other browser POST origins rejected. No wildcard credentials. |
| `VANI_DEMO_MODE` | `false`; `true` only on fictional staging | Demo OTP must use a `vani_demo_` or `vani_test_` Mongo database. Never enable against patient records. |
| `PORT` | Render-provided integer | Bind server; do not configure a local-only port instead. |
| `VANI_TTS_MODE` | Optional `browser`, `text`, `kokoro`, `cartesia`, `elevenlabs` | Public defaults browser; failed voice retains usable text. |
| `VANI_TTS_DEADLINE_SECONDS` | Optional positive seconds; default 15 | HTTP synthesis deadline; actual device playback is separate. |
| `VANI_TTS_QUEUE_SECONDS` | Optional positive seconds; default 1.5 | Reject queued work instead of waiting behind long inference. |
| `VANI_TTS_MAX_PENDING` | Optional positive integer; default 2 | Bounded admitted speech jobs. |
| `VANI_ALLOW_EXTERNAL_TTS` | Optional `false` / explicit `true` | Required in addition to selected hosted mode; missing blocks paid/external TTS. |
| `CARTESIA_API_KEY`, `CARTESIA_VOICE_ID` | Only selected Cartesia mode | Server-only provider credential/voice; missing produces controlled text fallback. |
| `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` | Only selected ElevenLabs mode | Same explicit gate; not automatically used. |
| `RAZORPAY_MODE` | Default `test`; deliberate `live` only after separate verification | Must match `rzp_test_...` / `rzp_live_...` key; prevents accidental mode mixing. |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | Required only for online payments | Server-owned prices; missing returns unavailable, never a fabricated link/payment. Public checkout returns public key only. |
| `RAZORPAY_WEBHOOK_SECRET` | Separate server-only signing secret | Missing webhook returns 503; invalid raw-body signature returns 401. |
| `PAYMENT_HOLD_SECONDS` | Optional 960–3600; default 1800 | Online hold expiry, allowing a buffer beyond Razorpay's 15-minute link minimum; counter payment remains unpaid. |
| `GMAIL_ADDRESS`, `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` | Sender and Gmail send-only OAuth credentials on Render | Gmail API over HTTPS; missing email channel unavailable; failed jobs retry. |
| `GMAIL_APP_PASSWORD` | Local SMTP app password | Used locally when Gmail API mode is not selected. |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` | SID/token required for public non-demo OTP; E.164 sender required for Messaging | Verify service can issue OTP without a Messaging sender; otherwise missing sender fails booking closed. Indian +91 validation and trial recipient rules still apply. |
| `TWILIO_VERIFY_SERVICE_SID` | Optional `VA...` service SID | Uses Verify when configured; otherwise configured Messaging sends Vani's server-side challenge. |
| `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` | Optional private token / numeric Meta ID | Needed for WhatsApp notification channel, not an ordinary SMS sender. |
| `WHATSAPP_PAYMENT_TEMPLATE`, `WHATSAPP_GRAPH_VERSION` | Required if WhatsApp notifications enabled: approved name / `vN.N` | Both are required by the implemented template sender; incomplete setup stays unavailable. |
| `WHATSAPP_TEMPLATE_LANGUAGE` | Optional approved language code; default `en_US` | Must match the approved template and two body parameters: amount and hosted link. |
| `GROQ_API_KEY`, `DEEPGRAM_API_KEY` | Not required by this CarePlus HTTP runtime | Belong to the separate optional provider stack; do not add paid calls implicitly. |
| `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_PORT`, `WHATSAPP_HOSPITAL_URL` | Optional standalone inbound WhatsApp adapter only | See `WHATSAPP.md`; not a dependency of Render's HTTP booking workflow. |

The current implementation validates Indian booking numbers; international
patient number workflows are not claimed. Send links only after explicit
channel consent. SMS/WhatsApp destinations must match the verified booking
mobile; email is validated and entered by its owner. Staff keys, tokens and
records are never sent through `VITE_*` or `NEXT_PUBLIC_*`.

## Atlas initialization and upgrade

1. Take a verified backup/snapshot before applying any change. Use an account
   scoped to the intended database and restrict Atlas network access to the
   deployment's approved outbound addresses. Do not use a production URI in
   tests. The application requires a replica set/Atlas transactions.
2. For an existing initialized CarePlus database, **do not import again**.
   The Render production launcher runs `python scripts/upgrade_runtime.py`
   before serving. It adds needed collections/indexes/fields without deleting
   or replacing documents, so Render Shell is not required. A failed
   unique-index build needs operator investigation; do not delete conflicting
   records automatically. The worker launcher applies the same additive upgrade.
3. For a genuinely new empty database, run
   `python scripts/migrate_mongodb.py --source /path/to/approved-source.sqlite`.
   It copies a consistent snapshot, records an import marker and refuses a
   nonempty unmarked target. The source is never edited. A nonexistent source
   creates fictional seed data, so confirm the source path first. Do not use
   that behavior to initialize a real hospital dataset.
4. Run the additive upgrade, then start the web service and worker. Repeating
   the upgrade is safe; ordinary web/worker startup must not seed or import.
5. Explicit `scripts/seed_demo.py --demo` is for a separate fictional dataset
   only. It is never part of the new normal start command.

The existing global guard is retained for legacy bed/trip interval allocation
and count-based IDs until every competing writer is audited. Read-only queries
and independent outbox claims bypass it. Resource guard APIs are available, but
removing the legacy booking guard now would weaken cross-resource safety.
Unique doctor/lab slot indexes remain in place. This is a correctness-first
implementation, not a demonstrated high-throughput booking architecture.

## Payments and webhooks

Configure Razorpay **Test Mode** webhook URL:

```text
https://vani-rfih.onrender.com/api/razorpay/webhook
```

Choose a new `RAZORPAY_WEBHOOK_SECRET`, separate from the API key secret. Subscribe
to `payment.captured`, `order.paid`, `payment_link.paid`, `payment.failed`,
`refund.created` and `refund.processed`. Test Mode and Live Mode dashboards,
secrets and records must remain separate. The handler verifies the exact raw
bytes before parsing, durably queues accepted events and makes no provider
calls in the request transaction. The worker fetches provider state and checks
captured status, amount, INR currency and order/link association. Browser
redirects never mark a booking paid.

Existing service reservations hold availability. The payment overlay begins
`pay_at_counter` (unpaid) and becomes `held` / `awaiting_payment` for online
checkout, then `confirmed`, `expired`, `cancelled` or `payment_failed`. An
online hold expires after its deadline; the worker releases it atomically.
Payment after expiry/cancellation enters manual reconciliation, not automatic
reallocation. Refunds enter review; this patch never issues refunds or charges
automatically. An ambiguous provider-create timeout freezes the request for
operator reconciliation rather than creating another order/link blindly.
For scheduled doctor/lab/transport services, holds end before the service
starts, leaving a cancellation buffer. A hosted link is unavailable when the
service starts too soon to satisfy Razorpay's minimum expiry; offer reception
payment instead. Immediate bed reservations keep their existing workflow.

`POST /api/payment` accepts authenticated caller actions `link`, `counter`,
`order`, `verify`, `status`. `POST /api/notify` requires `consent:true`, an owned
reference and the chosen channel. Its response says **queued**, not sent.
Old GET probes of create-order/status prove nothing about these POST routes.

## Manual staging verification (fictional details only)

1. Use a disposable `vani_demo_...` Atlas database, import fictional records,
   upgrade runtime schema and configure test provider accounts. Keep the live
   database and credentials separate. Use consenting, permitted test recipients.
2. Verify `/health` 200 and `/ready` 200. Try unauthorized GET `/api/records`
   and POST `/api/staff`: both must be denied. Public queue count must not show
   private queue size. Reject an unapproved browser Origin and invalid session.
3. Open Vercel and start a call. Decline browser speech: text remains usable.
   Repeat allowing speech; test microphone refusal, blocked autoplay, a slow
   reply, ending during pending synthesis and reconnecting after network loss.
4. Say hello, ask visiting hours, pharmacy location, cardiology Monday hours,
   lab price and private-bed availability. Verify answers against the database.
   Unknown doctor/time asks clarification; no diagnosis or prescribing.
5. Book a doctor tomorrow. Supply Example Patient and a permitted test mobile.
   Complete real OTP (or clearly labeled staging-only demo OTP). Review IST
   date/time/fee and explicitly confirm. Check persisted appointment after
   restarting only the application process.
6. In a second session compete for the same slot. At most one may allocate it;
   the other must offer availability or ask the user to retry. Repeat beds,
   lab and scheduled transport. Test expiry, cancellation and verified changes.
7. Choose counter payment: confirm `paid:false` and `pay_at_counter`. Choose
   online payment on a different booking; verify the server-priced hold/link.
   No public `sandbox` action may fake a paid booking.
8. Complete Razorpay's test checkout. Verify provider capture, correct INR
   amount, one final payment state and one receipt job. Replay the same signed
   event and reorder failed/captured events; no duplicate booking or receipt job.
   Tamper with the raw body/signature and expect rejection.
9. Let a payment hold expire, then deliver a late captured test event. Confirm
   manual review and no second allocation. Review refunds/unknown outcomes with
   staff rather than treating them as paid/available automatically.
10. Explicitly request email/SMS/WhatsApp only to allowed recipients. Disable a
    provider temporarily; observe retry state, restart worker and observe
    recovery without losing the payment. Inspect dead-letter jobs without
    publishing payloads. Verify actual delivery on the recipient device.
11. Verify doctor/lab reminder inboxes, restart the worker and check catch-up.
    Browser mailbox is an unguessable capability bound into renewed caller
    sessions. Keep it private; clearing browser storage requires verified
    reattachment through a booking-management flow. Reminders are local inbox
    messages; external reminder templates are not implemented.
12. Measure cold process readiness, information/booking response time,
    `Server-Timing` TTS queue/synthesis, browser HTTP/playback metrics and network
    conditions. The browser's network/overhead figure is explicitly an estimate.
    Do not infer a Render sleep diagnosis from elapsed time alone.

## Security and remaining validation

The public application uses unguessable signed caller capabilities with expiry;
the reminder UUID is also a private bearer capability. Losing one can grant
access to that caller's workflow. Deploy over HTTPS, do not log them, and use
permanent session secrets shared across instances. Staff HTTP routes require a
separate Bearer token, with no secret embedded in the frontend. A full staff
identity/role/login product and audit UI are still future work. Trusted local
loopback operation remains compatible and must not be exposed directly.

Per-process rate limits are a backstop. Configure distributed edge limits for
multiple instances; no Redis/distributed rate limiter was added. OTP attempts
and SMS rate limits retain their existing stored protections. Public patient
records/list queries and free-form staff commands are blocked. No medical
record text should be sent to external AI/TTS without an approved privacy
configuration. Existing optional local Ollama fallback only classifies lookup
intent; database actions stay deterministic.

Real Atlas transaction behavior, live providers, refunds, physical voice
playback, accessibility and production throughput have not been certified.
The supplied Render logs are baseline evidence, not new performance results.
An observed read-only check found old `/health` returning 200 and `/ready`
returning 404; it does not verify any changed code is deployed.

## Rollback and review

Record the currently deployed commit and private environment before rollout.
Drain new calls, stop the worker, and redeploy the previous backend/frontend
commits if staging checks fail. Restore the old environment/start command only
with seeding removed; never include demo seeding in a rollback to real data.
Leave additive fields/jobs in place, keep backups and provider event history,
and reconcile any outstanding payments before resuming. Do not roll the live
database backward merely to undo application code. Do not issue refunds or
delete records as an automated rollback step.

Suggested review/commit groups (no commits have been created):

1. `fix(storage): separate reads and retry complete booking transactions`
2. `fix(api): persist public bookings behind signed caller capabilities`
3. `fix(payments): add verified webhooks and durable reconciliation outbox`
4. `fix(voice): bound synthesis work and preserve consented text fallback`
5. `docs(deploy): separate initialization from Render startup`

Existing uncommitted WhatsApp files/UI wording are separate preserved work.
Review `git diff --check`, `git diff`, and untracked files before staging.
Never stage `.env`, `.runtime`, databases, generated audio, model assets or
provider keys. Nothing in this guide authorizes a push or production change.

References: [MongoDB transaction retry semantics](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/crud/transactions/),
[Razorpay webhooks](https://razorpay.com/docs/webhooks),
[Render health checks](https://render.com/docs/health-checks).

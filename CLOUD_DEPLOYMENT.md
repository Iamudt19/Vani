# Render, Vercel and Atlas deployment

This guide covers the CarePlus web-call service. The separate LAN/Android and
frontdesk stacks have different entry points. Use fictional data for testing.
The cloud launcher does not seed, migrate, create indexes or initialize tables.
It expects an already-compatible MongoDB database. It does not establish that
all booking, payment or notification features are enabled in public mode.

## Preserve the existing Atlas database

1. In Atlas, identify the existing project, cluster and database name. Confirm
   the collections and counts in Data Explorer with the database owner. Take a
   backup or export before any schema work.
2. Create or select a database user with the minimum permissions needed for
   the application database. Allow the Render service's outbound IP ranges in
   Atlas Network Access. Avoid a permanent `0.0.0.0/0` rule where possible.
3. Set `MONGODB_URI` to the Atlas connection string and `MONGODB_DATABASE` to
   the **existing** database name in Render. Set `VANI_STORAGE=mongodb`.
   Keep credentials in Render's secret environment settings.
4. Confirm the existing collection shapes, required indexes, IDs and application
   metadata against `server/voice/storage.py` in a staging copy. Check the
   `_vani_meta` documents `migration:careplus`, `transaction_guard` and the
   per-collection sequences. The old initializer expects the migration marker.
   The transaction guard update does not upsert a missing guard, so missing
   metadata can make concurrent writes unsafe. Existing data may use a different
   schema. Do not fabricate markers or run the SQLite migration or demo seed
   against an existing live database. Plan and test any necessary migration
   with the owner first.

The launcher sets `VANI_SKIP_STARTUP_SETUP=1`. It does not validate or create
collections, indexes, markers or the guard. Normal application operations may
still write to MongoDB. Use a separate staging database for validation. The
current storage adapter expects a replica set or sharded cluster with transaction
support. Do not enable writes until the database compatibility checks pass.

## Render web service

Connect the repository and the intended branch. Set **Root Directory** to the
repository root (leave it blank). Use Python, and set `PYTHON_VERSION` to
`3.12.12` if matching the previously deployed environment.

Build command, for the existing local Kokoro voice mode on Linux

```sh
pip install -r requirements.txt && curl -fL https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx -o server/voice/voice.onnx && curl -fL https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin -o server/voice/voices.bin
```

Start command

```sh
python scripts/run_production.py
```

Health check path `/health`. Render supplies `PORT`. Do not use
`python scripts/seed_demo.py --demo && python scripts/run_local.py` on the
existing Atlas database. The local launcher can start local MongoDB and invoke
the migration, and the seed inserts fictional records.

The build downloads model assets needed by the current Kokoro runtime. Review
the release artifacts and pin verified checksums in your release pipeline.
The free instance can spin down and CPU synthesis may remain slow after startup.
Check startup logs and `/health`, then test a voice response through Vercel.
Health success alone does not verify bookings, delivery or audio playback.

### Environment settings

Set these in Render's Environment page. Enter raw values without surrounding
quotes. Never commit real values or place secrets in `VITE_*` variables.

| Variable | Value or purpose |
| --- | --- |
| `VANI_STORAGE` | `mongodb` |
| `MONGODB_URI` | Atlas `mongodb+srv://...` connection string |
| `MONGODB_DATABASE` | Name of the existing Atlas database |
| `GMAIL_ADDRESS` | Optional Gmail sender for email delivery |
| `GMAIL_APP_PASSWORD` | Optional Gmail app password for SMTP |
| `RAZORPAY_KEY_ID` | Optional Razorpay test key ID beginning `rzp_test_` |
| `RAZORPAY_KEY_SECRET` | Matching test key secret |
| `TWILIO_ACCOUNT_SID` | Optional Twilio account SID |
| `TWILIO_AUTH_TOKEN` | Twilio auth token |
| `TWILIO_PHONE_NUMBER` | SMS sender in E.164 format |
| `TWILIO_VERIFY_SERVICE_SID` | Optional Twilio Verify service SID |
| `WHATSAPP_ACCESS_TOKEN` | Optional Meta WhatsApp access token |
| `WHATSAPP_PHONE_NUMBER_ID` | Meta phone-number ID |
| `WHATSAPP_PAYMENT_TEMPLATE` | Approved payment template name |
| `WHATSAPP_GRAPH_VERSION` | Supported Graph API version, including `v` |
| `WHATSAPP_TEMPLATE_LANGUAGE` | Optional template locale, defaults to `en_US` |

These integrations are conditional on the corresponding routes and workflow
being enabled. The CarePlus public runtime does not automatically use Groq,
Deepgram, Cartesia or ElevenLabs keys merely because they are set. The existing
Razorpay checkout code supports test keys; test payments do not transfer money.
Rotate any credentials previously pasted into a chat or committed to Git.

## Vercel frontend

Import the same repository and branch. Set Root Directory to `web/call`, preset
to **Vite**, install command to `npm ci`, build command to `npm run build`, and
output directory to `dist`. The tracked `web/call/vercel.json` rewrites the
call, ask, voice, end and queue-count API paths to the Render URL. If your
Render service has a different URL, update those destinations and redeploy
the frontend. A separate frontend secret is not needed for these rewrites.

Check the deployed site's text interaction first, then permit microphone and
audio playback and check a second voice turn. Check Render logs for response
codes and queue/synthesis timings. Verify any payment or messaging integration
only in a test environment with consenting test recipients.

## Rollback

Record the previous Render and Vercel deployment revisions before deploying.
If verification fails, redeploy the previous compatible revisions. Preserve
Atlas data and secrets. A code rollback does not undo database writes. Restore
or migrate data only under an explicit, reviewed recovery plan.

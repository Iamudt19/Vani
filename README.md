# Vani

## Simple calling app

Use the [Vani Call dialer](telephony/WEBPHONE.md) to send microphone audio
directly to local Whisper and hear Vani's replies, without entering a SIP
account. Start Vani and Vani Phone, then open **http://localhost:8772/** on
the Mac and call **100**. For a phone on the same Wi-Fi, use
**Start Vani Call.command** and follow the one-time local HTTPS certificate
setup in the guide. The app includes a keypad, mute, repeat, hangup and
typed messages. Only the internal Vani number is connected.

## Optional Linphone calling

Call Vani from Linphone over local Wi-Fi using the new Asterisk AudioSocket
adapter. See [the telephone setup guide](telephony/README.md), then use
[Start Vani Phone.command](Start%20Vani%20Phone.command). It requires a running
Docker engine (Docker Desktop or Colima) and a restarted CarePlus server. Local Whisper handles
recognition and existing Kokoro handles speech. Dial extension **100**;
telephone bookings share Reception and staff activity with browser calls.
This is a single-call, half-duplex demo with fictional records, spoken demo
codes, SMS/payment delivery disabled and payment at reception. A live SIP
call still needs validation on your Linphone device. Container startup, local
speech recognition, SIP reachability and an internal Asterisk call with
hangup cleanup have been checked on this Mac's Colima engine.

The React call client uses the CarePlus database with MongoDB or SQLite, Chrome speech recognition, local Kokoro and optional Ollama Qwen3 1.7B lookup routing. Use fictional data only. Chrome may send microphone audio online. This is a single-user demo. Mock OTP does not authenticate callers. Browser staff requests create queue entries; SIP calls support local reception transfers. Billing and emergency triage remain simulated. Real SMS requires explicit opt-in.

## Live staff transfer

On a Linphone call, say **“Connect me to reception”** or **“Transfer me.”**
Vani rings the local reception account **6002** for up to 25 seconds. After
staff answer, they hear a private summary before the caller is connected.
The summary uses collected booking details, language, the pending step and
recent booking references. Verification codes and full mobile numbers are
excluded. Staff can also open **Front Desk Console → Handoffs & callbacks →
Caller summary**, where the transfer outcome appears alongside the request.

Restart Vani and regenerate the phone configuration with the same Mac address
using the [telephone setup guide](telephony/README.md#live-reception-transfers).
Existing caller credentials are retained. Register reception on a second
device or softphone with the separate generated reception credentials.
An unanswered, busy or unavailable reception line leaves the request and
summary in the queue and plays an explanation to the caller before ending.
Confirmed bookings remain; unconfirmed holds are released when the AI session
ends. Browser calls and callback requests create staff queue entries with
summaries. Emergency guidance still takes precedence over reception routing.

Run `.venv/bin/python -m unittest discover -s tests -p 'test_t*.py' -v` for
telephone and transfer checks. Physical two-device Linphone audio still needs
validation in your local network.

## MongoDB storage

MongoDB mode persists the complete CarePlus runtime in native collections: hospital directory, staff, beds, patients, reservations, appointments, labs, trips, conversation state, handoffs, SMS consent and payments. The alternate FastAPI/Frontdesk runtime remains separate. No SQLite mirror or SQL query engine is used in MongoDB mode.

1. Install the Python requirements, including PyMongo. Install MongoDB Community (`mongod`), or extract the official macOS ARM64 Community tarball into the ignored `.runtime/` directory. MongoDB Compass is an optional database browser.
2. Add the settings from [.env.example](.env.example) to your private `.env`:

   ```dotenv
   VANI_STORAGE=mongodb
   MONGODB_URI=mongodb://127.0.0.1:27017/?replicaSet=vani
   MONGODB_DATABASE=vani
   ```

3. Stop Vani while making the first migration. Run `.venv/bin/python scripts/start_mongodb.py`, followed by `.venv/bin/python scripts/migrate_mongodb.py`. The importer copies a consistent SQLite snapshot, preserves IDs and record order, validates references, and commits all collections together. The original SQLite file is never modified. A repeated migration preserves existing MongoDB changes; an unmarked target containing documents is rejected.
4. Launch with `.venv/bin/python scripts/run_local.py` or **Start Vani.command**. The launcher starts the local replica set when needed and performs initialization once. Open http://127.0.0.1:8770/. Reception and Database show **MongoDB** after loading.
5. In Compass, connect using `mongodb://127.0.0.1:27017/?replicaSet=vani` and select **vani**. `/api/storage` reports the active engine, database name and collection counts without exposing credentials.

MongoDB transactions require a replica set or Atlas. The local helper creates a single-member replica set bound to loopback only; it does not reconfigure an unrelated MongoDB already using port 27017. Atlas works with its connection URI in `MONGODB_URI` and the same migration command. Keep credentials in `.env`.

Unique indexes protect confirmed doctor/lab slots and payment IDs. A transaction guard serializes CarePlus operations across processes before availability is read, preserving the demo's booking rules. This intentionally favors correctness over write throughput; it is not a claim of high-concurrency production readiness. Database errors never silently fall back to SQLite.

Set `VANI_STORAGE=sqlite` and restart to use the legacy offline database. This is a separate dataset: changes made in MongoDB are not copied back automatically. Existing isolated test scripts use SQLite by default. Run the real MongoDB integration checks with:

```sh
VANI_TEST_MONGODB_URI='mongodb://127.0.0.1:27017/?replicaSet=vani' .venv/bin/python tests/test_mongodb.py
```

These checks create and remove uniquely named `vani_test_*` databases and never use the application's `vani` database.

## Unified workspace

Open [Vani](http://127.0.0.1:8770/) in Chrome. You can switch to Reception, the staff console, call reviews or the database during a call. The default client in `web/call` uses the configured MongoDB database, or `server/voice/careplus.sqlite` in offline SQLite mode. Future reservations appear in Reception and count toward occupancy during their scheduled stay. The console and reviews use activity recorded since the unified workspace was installed.

Handovers create local queue entries with caller summaries; telephone calls can also connect local reception. Deposits simulate payment by default. Optional Razorpay test checkout requires the Python SDK and test credentials in `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET`. Keep this demo on localhost and use fictional records.

## Free WhatsApp contact

For automated replies, shared booking workflows and test payment links, see
the [WhatsApp chatbot setup](WHATSAPP.md). A saved chat number alone does not
activate the chatbot.

The call page includes a **Prefer WhatsApp?** card. Choose **Set up WhatsApp**, enter the hospital's WhatsApp number including its country code (for India, +91 followed by the ten-digit mobile number), then save. The number is saved only in this browser and can be changed from the card. **Chat on WhatsApp** opens a new tab with a generic appointment enquiry. The visitor reviews and sends it; staff reply manually. No transcript, patient details, OTP or payment information is added automatically. This uses a `wa.me` link and requires no messaging API or API fees.

To configure one hospital number for all visitors, copy [web/call/.env.example](web/call/.env.example) to `web/call/.env.local`, set `VITE_WHATSAPP_NUMBER` to the hospital number, and rebuild with `npm run build` from `web/call`. This is a public contact number, not a secret. The build setting takes precedence over browser settings. Leave it empty to use browser setup. This contact link does not send automated notifications or connect WhatsApp messages to Vani's booking engine.

## SMS and test checkout

Keep the server on localhost. Put `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` (E.164), `RAZORPAY_KEY_ID` (test) and `RAZORPAY_KEY_SECRET` in a private, ignored repo-root `.env`. Set `TWILIO_VERIFY_SERVICE_SID` to your six-digit Verify service (VA…) to let Twilio issue and validate booking codes. Without it Vani sends its own code via Messaging. Payment links still use Messaging and require separate sender permissions. Restart after changes. The public checkout key is returned with the order. No frontend secret is required.

1. For browser checkout leave **Send real SMS** off. Start a call, book a doctor, enter the mock code, confirm and select **Razorpay test checkout**.
2. For phone checkout enable **Send real SMS** before the call. Use a consenting Indian mobile number. [Twilio trial rules](https://www.twilio.com/docs/usage/tutorials/how-to-use-your-free-trial-account) can require verified recipients, country eligibility or a paid account for custom messages. If you reached the OTP step in demo mode, select **Send real SMS** beside the masked number or type “send real SMS” in the call. This replaces the demo code. Enter the SMS code on the keypad within five minutes. Five incorrect attempts invalidate it. Say “resend code” after a minute. SMS may incur charges.
3. Confirm the booking. Eligible bookings create a test deposit for the smaller of ₹500 and the booking fee. Staff approval requests are excluded. SMS mode uses one hosted Razorpay link for an hour. Use the same link in the caller panel if needed. Say “resend payment link” after a minute.
4. Say “check payment status” in that call. The server checks Razorpay and updates the configured database. Pending payments are also checked every 30 seconds while Vani is running. Check **Database → payments** or **Front Desk Console → Booking deposits**. A booking can be confirmed while its deposit is pending.

The local API accepts `session` and booking `reference` via JSON POST on `/api/create-order`, `/api/verify-payment` and `/api/payment-status`. Amounts are derived from stored booking records. Verification also takes the three [Razorpay Standard Checkout](https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/integration-steps/) callback fields. HMAC verification and provider capture checks run on the server. Hosted link payments are verified by fetching the link and payment directly. Run `.venv/bin/python tests/test_checkout.py` for offline tests.

## Gmail payment links

In the private repository-root `.env`, set `GMAIL_ADDRESS` to your sender address and `GMAIL_APP_PASSWORD` to a Google App Password. Enable 2-Step Verification and create one at [Google App Passwords](https://myaccount.google.com/apppasswords). Never use your regular Google password. Restart Vani after saving. Gmail uses SMTP over TLS on port 465.

With both settings present, Vani asks for the customer's email after confirming an eligible booking. Type it or say “demo dot user at gmail dot com”. Check the address on screen, then choose **Send email**, correct it, or choose **Skip email**. The address is kept temporarily in memory. A Gmail acceptance means the message was submitted, not that it arrived. Email replaces automatic payment-link SMS while Twilio still handles OTPs. Use “email payment link” to request a resend after one minute. Once a separate Standard Checkout order exists, continue with that order. Leave both Gmail settings empty to retain the previous delivery options.

## Local setup

Install Node 22, Python 3.12 and Ollama. From the repo root run

    python3.12 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    curl -fL https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx -o server/voice/voice.onnx
    curl -fL https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin -o server/voice/voices.bin
    ollama pull qwen3:1.7b
    (cd web/call && npm ci && npm run build)

Start Ollama before pulling the model. On macOS open **Start Vani.command** or run `.venv/bin/python scripts/run_local.py` and visit http://127.0.0.1:8770. Rebuild after frontend edits. Vite dev proxies /api to port 8770.

Click Start Voice Call. Try “When can I meet a heart specialist?” or “How many ICU beds are vacant?” Expand CarePlus records & voice settings for live tables, replay, voice and speed. Optimized mode caches recent audio. Naive mode regenerates every reply.

## Bed reservations

Use only fictional details. Say “Book a private bed”, “now” or “tomorrow at 10 AM”, then “two days”. The server assigns a 10-minute exclusive hold for the requested interval. Provide a name, age and fictional 10-digit Indian mobile number. Enter the simulated code from Caller Phone or say it. Confirm after reviewing the estimate. Payment is at reception. ICU and emergency requests await staff approval. SMS is simulated unless you opt in. Razorpay is in test mode.

Cancel a draft by saying “cancel” or ending the call. Say “cancel booking VAN-1001” in the same call to cancel a submitted reservation. Otherwise use Database → Bookings. Future bookings affect their own time interval. The Beds table shows current status. Admissions require the arrival time to have passed. To release an occupied bed use Beds → Discharge, then Cleaned. Staff controls have no authentication. Keep the demo local.

Booking calls and reservations live in the configured MongoDB database, or in `server/voice/careplus.sqlite` in SQLite mode. The MongoDB launcher imports the initial dataset once. Run `.venv/bin/python tests/test_booking.py` for isolated SQLite concurrent holds, verification, approval and admission checks; see the MongoDB section for the real MongoDB integration tests.

Run `.venv/bin/python tests/test_care.py` for isolated checks. Set `VANI_STORAGE=sqlite`, `VANI_DB` and `VANI_PORT` for a disposable SQLite server, or select a separate `MONGODB_DATABASE` for a MongoDB test server. Original staging documentation, Aman experiments and dashboard are separate from the current call runtime.

## Doctor visits, scheduled transport and changes

Start a browser call and choose Book an appointment or Book an ambulance. Doctor slots last 30 minutes within the sample doctor's working hours. Scheduled local rides use two fictional vehicles, one hour each, at ₹1,000 per trip. This simulation does not dispatch vehicles or handle emergencies. Use fictional data only.

Provide a name, demo mobile and the code displayed in Caller Phone. Say confirm after reviewing the estimate. Appointments and rides recheck availability on confirmation. Say “Cancel booking” or “Reschedule booking”, supply the reference (A05, TRIP-1001 or VAN-1001), verify the original mobile and confirm. Rescheduling changes the start time and retains the service duration. Say “stop” to abandon a change. Booking IDs are examples.

Open /?dashboard=reception for the combined schedule. Use /?dashboard and choose Bookings, Appointments or Trips for staff actions. The original seed appointments have no mobile and must be managed there. All dates use India time. Run `.venv/bin/python tests/test_services.py` for isolated service tests.

## Appointment reminders

Doctor and lab visits booked on the call page now get a local **Caller Phone →
Appointment reminders** inbox. Reminders appear 24 hours and 2 hours before the
visit while Vani is running. Late bookings receive the nearest reminder only;
restarting catches up on future visits without repeating the same reminder.
After **Confirm**, Reception shows **Attending** and further reminders for that
slot stop. **Reschedule** checks an IST date and time and saves only an available
slot. **Cancel** asks for confirmation and releases the slot.

In **Reception**, the **Reminder response** column shows Scheduled, Awaiting
response or Attending. Use **Send reminder** on a future doctor or lab visit to
make a reminder available immediately, including for a demo. Visits without a
linked browser show **No patient inbox**. New bookings and verified appointment
changes link the browser inbox; seed records without a mobile stay staff-managed.
Reloading the same browser retains the inbox; clearing browser data
removes access. Treat this browser profile as the patient's device and use only
fictional records. The local demo has no staff authentication.

Reminders and responses persist in SQLite or MongoDB. The server checks every
30 seconds; Caller Phone refreshes every 30 seconds and has a Refresh button.
This feature sends no SMS, WhatsApp or email and does not create operating-system
notifications. Existing SMS opt-in continues to cover verification and payment
flows. Run `.venv/bin/python tests/test_reminders.py` for isolated offline tests.

## Languages, reception and lab bookings

Select English, हिन्दी or Hinglish on the call page. Hindi and Hinglish use Chrome hi-IN recognition, Hindi Kokoro voices and a phrase dictionary for common requests. English fallback text can appear for unsupported phrases. Use fictional patient details. Chrome may process microphone audio online.

Try “Book a CBC tomorrow at 10 AM”, “मुझे लैब टेस्ट बुक करना है” or “Mujhe blood test book karna hai”. Slots last 30 minutes with one shared slot per department. Sample tests include CBC, blood sugar, thyroid, blood test, ECG, X-ray, MRI, ultrasound and CT scan. The demo uses the stored department hours. Confirm only after reviewing the test, time and fee. Use a LAB reference to move or cancel a future appointment.

Open /?dashboard=reception to search and manage all four services in one schedule. Run .venv/bin/python tests/test_labs.py for isolated checks.

## Waitlist and cancelled-slot alerts

Open **Reception** and scroll to **Waitlist & cancelled-slot alerts**. Add a fictional patient, their Indian mobile number, a doctor or lab test, and a preferred window in IST (earliest start through latest finish, within 90 days). Confirm the patient's agreement to join. The complete 30-minute appointment must fit inside that window.

Cancelling or moving a future doctor or lab appointment, from Reception, Database or a verified call, offers the freed slot to the first matching waiting patient. Lab tests share their department's calendar. Each local demo alert holds the slot for up to ten minutes, ending sooner if the appointment starts. Other calls and staff bookings respect the hold. Choose **Patient accepted · book** after the patient agrees, **Patient declined** to pass the slot to the next patient, or **Remove** to withdraw an entry. Declined and expired offers leave the patient waiting for other slots; the same slot is not repeatedly offered to that entry. Accepted bookings appear in the shared schedule with payment at reception.

Alerts, queue entries and freed slots persist in the configured SQLite or MongoDB store. Expiry and matching run during Reception's five-second refresh and booking/waitlist operations; there is no background delivery worker. Alerts are simulated inside Reception: **no SMS, email or WhatsApp message is sent**, and this waitlist does not inherit a call's SMS consent. Staff record responses in the local demo. **Show history** includes completed entries and previous alerts; mobile numbers stay masked in the waitlist response.

Restart the server and rebuild the call client after updating. Existing databases gain the new tables or collections at startup. Run `.venv/bin/python tests/test_waitlist.py` for isolated SQLite lifecycle and concurrency checks. The real MongoDB integration command above also runs the same waitlist flows against disposable test databases.

## Conversation controls

While in a call, speak over a reply or press Interrupt. Chrome speech-start events silence playback while Vani checks for likely echoes. Only final recognition results are sent. Recognition confidence, when reported, can trigger a request to repeat. If your speakers trigger interruptions, use headphones or disable Allow voice interruptions under CarePlus records & voice settings.

“Wait” stops the reply but keeps the microphone listening. “Repeat that”, “speak slower” and “speak faster” replay the last answer locally through the voice endpoint without sending a new booking request. “End call” disconnects. These controls also accept phrases such as “फिर से बोलो”, “dheere bolo”, and “कॉल बंद करो”. Interrupting playback does not reverse a confirmed action or stop a request already being processed.

## Alternate Frontdesk console

The FastAPI and WebSocket console from PR #5 is preserved separately. Its React source lives in web/frontdesk. Build with `(cd web/frontdesk && npm ci && npm run build)`. Install the optional stack in a separate Python 3.12 environment with `python -m pip install -r requirements-frontdesk.txt`. Launch it separately using `VANI_PORT=8772 python server/voice/app.py --frontdesk`. The imported ASGI entry point remains server.voice.app:app. The two consoles use separate databases. Start Vani.command and direct execution of server/voice/app.py continue to run CarePlus.

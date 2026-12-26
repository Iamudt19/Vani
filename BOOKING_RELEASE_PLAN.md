# Vani booking release plan

## Observed on main 04f82a5

The public Vercel API returned doctor, type and pickup steps for new appointment, bed and scheduled ambulance sessions. Render readiness reported MongoDB and browser speech. Two separate attempts at "Book appointment with Sharma" produced a timeout and a 503. An unsigned webhook check returned "Webhook is not configured." The staff desk URL on Vercel returned 404. No live OTP, reservation, payment or email was submitted.

## Release sequence

1. Stabilize availability before collecting contact details. In services.next_slot, skip closed dates and hours before checking holds. Fetch doctor schedule, occupied slots and waitlist holds in bounded queries. Keep the final availability check and write atomic. Record route, stage, duration and sanitized exception class with a request ID in careplus_app. Reproduce the Sharma failure and correlate with Render logs. Measure warm latency separately from cold start. Require 20 consecutive successful searches including closed days and simultaneous callers.

2. Make public_api.answer the tested entry point for web bookings. Keep emergency handling ahead of ordinary booking. Ask one question per turn. For appointments collect specialty or doctor and date, then offer available times and price. For beds collect type, arrival, duration and age. For scheduled transport collect pickup, destination and time. Read fees from Atlas. Ask for patient name, mobile, keypad OTP and email. Support typed and spoken addresses, masked readback, correction and explicit confirmation. Never repeat an OTP or include contact data in logs. If the input repeats multiple offered times, ask which one. Pause microphone recognition during playback and discard stale recognition events.

3. Separate a temporary hold from a confirmed reservation. Replace the early confirmation in services.apply, booking and checkout.prepare for new public bookings. Persist the draft, verified contact, payment choice, amount, expiry and an idempotency key. Require explicit consent to the summary. Protect held and confirmed inventory from duplicate allocation across staff, callers and waitlist. Preserve existing confirmed records, cancellations and reschedules.

   - Online. Atomically reserve a time-limited hold, generate one Razorpay test link per hold and queue delivery to the approved email. Say "Held pending payment" with the deadline. Show the link in the caller panel if delivery fails. Retry delivery using the same valid link. Verify provider capture, amount, currency, mode and exact link ownership. Atomically confirm once and enqueue one receipt. Reconcile before releasing expired inventory. Send late or conflicting payments for staff review.
   - Reception. Confirm after explicit selection, record unpaid at counter and queue one booking email without a payment link. Do not imply payment was collected.
   - Both. Include booking reference, service, date and time in IST, payment status and hospital contact in the email. Offer feedback after the call only with consent.

4. Replace Gmail SMTP on Render Free with Gmail API over HTTPS using send-only OAuth permission. Use the same transport for links, receipts and feedback. Keep credentials on Render. Distinguish queued, provider accepted, failed and delivered where observable. Retry temporary errors with backoff. Suppress stale jobs for expired or cancelled holds. See https://render.com/docs/free for SMTP restrictions.

5. Configure the Razorpay test webhook at https://vani-rfih.onrender.com/api/razorpay/webhook with a separate matching RAZORPAY_WEBHOOK_SECRET. Subscribe to payment_link.paid, payment.captured, order.paid, payment.failed, refund.created and refund.processed. Verify signatures on raw bytes. Run scripts/run_worker.py with the same database and provider settings or schedule its --once mode independently. Monitor last successful cycle, oldest pending job and dead jobs. Confirm completion with the browser closed and after a service restart.

6. Add explicit web/call/vercel.json rewrites for desk, manual, staff and waitlist. Keep bearer authorization on Render. Remove anonymous records fetches from caller views and use a public summary with approved hospital information only. Verify unauthorized staff calls return 403, valid staff access returns the requested view and no patient data appears in public responses.

## Release gates

Run isolated tests through signed HTTP sessions with simulated providers and disposable MongoDB. Cover invalid OTP, email corrections, repeated confirm, double booking, cancelled holds, missing credentials, provider timeouts, duplicate webhooks, rejected signatures, wrong amounts and restart recovery. Verify one confirmation per successful reservation and none for pending or failed online payments. Test counter and online for all three services.

Then use a consenting tester's phone and inbox with Razorpay test mode. Verify audible replies, the actual link email before payment, the Atlas state before and after capture, the final inbox receipt, the staff view and expiry. Record timestamps and redacted references. Keep real payments off until these gates pass.

# Vani WhatsApp chatbot

The browser's WhatsApp card opens a `wa.me` chat with the saved hospital number.
Automation runs separately through Meta's WhatsApp Business Platform Cloud API.
Typing a number into the card does not register it with Meta or activate a bot.

This implementation is a **fictional-data demo**. It reuses CarePlus's booking
rules, existing optional lookup model, reception queue and Razorpay **test**
deposits. It is not a general medical advice bot. Codes shown in chat are demo
codes, not authentication. Do not use real patient information. Voice models
are not needed for this text channel.

## Connect a hospital account

1. Set up a Meta business portfolio, WhatsApp Business Account and registered
   business phone number, or start with Meta's test number and permitted test
   recipients. Follow [Meta's Cloud API setup documentation](https://www.postman.com/meta/whatsapp-business-platform/documentation/wlk6lh4/whatsapp-cloud-api).
2. Install `python -m pip install -r requirements-whatsapp.txt` from the repo.
3. Copy the WhatsApp fields in `.env.example` into the private root `.env`.
   Set `WHATSAPP_PHONE_NUMBER_ID` to Meta's numeric **ID**, not the telephone
   number. Supply an access token with WhatsApp messaging permissions, the Meta
   app secret, a strong random verify token you choose, and a currently supported
   Graph API version from the app dashboard. Keep secrets off the frontend and
   out of Git and chat.
4. Select `VANI_STORAGE=sqlite` for the offline sample dataset, or configure
   the existing MongoDB storage and initialize it using the main README.
5. Run `python scripts/whatsapp.py`. This starts only the WhatsApp text service
   on `127.0.0.1:8780`; it does not require the voice server to be running.
6. Use a public HTTPS reverse proxy or development tunnel to forward **only**
   `/webhooks/whatsapp` to port 8780. Do not expose port 8770 or the staff API.
   Configure the request body limit and timeouts on the proxy. Meta needs a
   reachable HTTPS endpoint with a valid certificate.
7. In Meta's WhatsApp configuration, set the callback URL to
   `https://YOUR-HOST/webhooks/whatsapp`, enter the matching verify token, and
   subscribe to the `messages` webhook field and WhatsApp Business Account.
   [Meta's webhook guide](https://developers.facebook.com/docs/graph-api/webhooks/getting-started)
   explains verification and signed event requests.
8. Set the same registered hospital telephone number in Vani's WhatsApp card.
   Send `hello` to it from an allowed recipient. Saving the card alone does
   not test the API connection.

## Try it

Send `help`, `Book appointment with Sharma`, then follow the booking prompts.
Booking confirmation still needs an explicit confirmation. Demo codes are
included in the reply. A confirmed booking appears in the shared Reception
and staff console. `staff` records a reception request; it does not automatically
connect a human or suspend the bot.

Set `WHATSAPP_HOSPITAL_URL` to the hospital's public HTTPS website and send
`hospital link` to receive it. No patient-supplied URL is used for this command.

Configure the existing `RAZORPAY_KEY_ID=rzp_test_...` and
`RAZORPAY_KEY_SECRET` server settings, confirm a booking, then send
`payment link`. The amount comes from that sender's booking in the database.
Vani returns a hosted Razorpay test deposit link directly in WhatsApp; it does
not send an SMS or email. `payment status` checks the payment provider; a sent
link never implies a paid booking. Resending is limited by the existing
60-second payment-link cooldown. Existing checkout orders, cancelled bookings
or non-pending deposits cannot receive a new hosted link through this command.
Live charges are not implemented.

The chatbot uses English and text messages up to 400 characters in this first
version. Audio, images and longer messages receive a text-only prompt. It
responds to incoming messages, with a conservative 23-hour cutoff; it does
not initiate scheduled campaigns or send approved template messages outside
the service window. No messages have been sent by this setup process.

## Operations and limits

Run exactly one WhatsApp service process. The local durable queue is
`.runtime/whatsapp.sqlite`, independent of the configured booking database.
Keep it private: it contains incoming phone numbers, text and outgoing replies.
Back up and manage retention according to your deployment's data requirements;
there is no automatic retention policy in this demo. Do not remove recent
message IDs while Meta might retry them, as that would remove replay protection.

Signed events are deduplicated by incoming message ID, filtered to the
configured phone number, and processed serially. Mutations and sends are not
automatically replayed after ambiguous failures. A crash during processing or
sending marks that item `review` on restart. Inspect the booking/provider state
before manually resolving it. `accepted` means Meta accepted an outbound
request; delivery/read receipt tracking is not implemented. Provider errors
also require operator review. There is no production monitoring or automatic
failover in this demo. Changing the app secret changes sender session IDs.

Before real hospital use, replace demo verification, add authenticated staff
controls and a real human takeover flow, validate patient access boundaries,
add delivery monitoring and approved outbound templates, and review the AI's
permitted data access. Current CarePlus lookup and staff operations were built
for a private fictional-data demo, not public patient records.

Offline checks: `python -m unittest discover -s tests -p test_whatsapp.py -v`.
They cover signed webhooks, retry deduplication, restart behavior, expiry,
shared booking completion and payment isolation with mocked external sends.
Live inbound messages, actual Meta delivery and Razorpay test checkout still
need an end-to-end test with configured accounts.

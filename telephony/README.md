# Call Vani from Linphone

This optional setup adds a local SIP extension to the existing **CarePlus**
runtime. A phone running Linphone calls Asterisk, which streams audio to a
Python bridge. Local faster-whisper transcribes it; Vani's existing HTTP API
handles bookings and Kokoro generates the response. Telephone bookings appear
in the same Reception and Front Desk Console as browser bookings, using the
configured SQLite or MongoDB store.

The images have been built on this Mac's Colima engine. Protocol tests,
HTTP booking tests, a local Kokoro-to-Whisper speech check and a SIP challenge
through the Mac's Wi-Fi interface have been verified. An internal Asterisk
call also reached CarePlus and cleaned up after hangup. Telephone, transfer
and existing service, desk and payment-email checks passed. An isolated
Asterisk test verifies answered, busy and unanswered SIP transfers, private
summary audio and cleanup with a synthetic reception endpoint. A physical
Linphone phone call still needs testing on your device.

## Before starting

- Install and open [Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/).
  It is [free for personal use and eligible small businesses](https://www.docker.com/products/personal/).
  An existing Colima Docker engine also works with Docker Compose installed
  (`brew install docker-compose`). The launcher supports both Compose forms.
  Colima uses the included SSH relay for SIP/RTP UDP packets; the relay starts
  with `up` and stops with `down`. It needs only Python 3 in the existing VM.
- Install [Linphone](https://www.linphone.org/en/download/) on your phone or Mac.
- Put your phone and Mac on the same trusted Wi-Fi. No SIM, public phone number,
  paid telephony account or Linphone community account is required.
- Restart Vani with the updated source, using the existing `Start Vani.command`.
  The API must respond at `http://127.0.0.1:8770`. Telephone mode is only in the
  CarePlus app, not the alternate `--frontdesk` server.

## Start on this Mac

Double-click [Start Vani Phone.command](../Start%20Vani%20Phone.command).
On its first run it detects the Wi-Fi address and generates a private SIP
password. It then builds and starts two containers. The bridge checks Vani's
updated telephone API, records and voice output before loading Whisper. The
first start downloads the container images and the multilingual `base` model;
subsequent starts reuse the model volume. Leave Vani running.

The account settings and password are saved in
`.runtime/telephony/linphone-account.txt`. Open that file locally to configure
Linphone; do not publish it. The `.runtime` directory is ignored by Git and
excluded from the bridge image build context.

If automatic address detection chooses the wrong interface, run from the
repository root, replacing the example address with this Mac's Wi-Fi IPv4:

```sh
.venv/bin/python scripts/phone.py configure --address 192.168.1.42
.venv/bin/python scripts/phone.py up
```

For Linphone on this same Mac, use `--address 127.0.0.1`. The generated account
retains its password when you change the address or language. After switching
Wi-Fi networks, configure the new address, run `down`, then `up`, and update
the server address in Linphone.

## Linphone settings

Choose **Use a third-party SIP account** (wording varies by app version).
Use the values from the generated account file:

| Setting | Value |
| --- | --- |
| Username and authentication user | `6001` |
| Password | Generated password in the account file |
| Domain / SIP server | Your Mac's configured address, port `5060` |
| Transport | UDP |
| Media encryption | None, for this trusted local demo |
| Outbound proxy | Empty |
| STUN / ICE | Off |
| Number to dial | **100** |

If the number pad does not resolve `100`, dial the full address
`sip:100@YOUR_MAC_IP:5060`. Once registration succeeds, the account should show
as connected. Keep Linphone in the foreground during testing.

## Try a booking

1. Dial **100** and wait for Vani's introduction to finish.
2. Say “Book an appointment with Sharma.” Wait for each reply before speaking.
3. Provide a fictional name and mobile number. For numbers, you may use the
   keypad and press **#** to submit. **\*** clears unsubmitted digits.
4. Vani reads a **demo code** aloud. Enter those six digits and press **#**.
   This demonstrates the booking flow; it does not authenticate a patient.
5. Review the details and say “Confirm.” Check Reception for the booking.
6. Say “End call” or hang up. Confirmed bookings remain; unconfirmed bed holds
   are released by the existing session cleanup.

Appointments, beds, lab tests and scheduled transport use Vani's existing
conversation flows. “Repeat that” replays the previous response. Unsupported
or ambiguous speech may need repeating, especially for names and mixed Hindi
and English. Keypad input helps avoid transcription mistakes for numbers.

For Hindi or Hinglish, reconfigure and recreate the containers:

```sh
.venv/bin/python scripts/phone.py configure --address 192.168.1.42 --language hi
.venv/bin/python scripts/phone.py down
.venv/bin/python scripts/phone.py up
```

Use `--language hinglish` for Hinglish. This uses multilingual Whisper with
Hindi recognition and the existing Hindi Kokoro voice. The language applies
to all calls on extension 100.

## Live reception transfers

Restart the CarePlus server with the updated code. Regenerate the phone
configuration with your existing Mac address and language, then recreate the
containers so both the dialplan and the bridge are updated:

```sh
.venv/bin/python scripts/phone.py configure --address 192.168.1.42
.venv/bin/python scripts/phone.py down
.venv/bin/python scripts/phone.py up
```

Replace the example address with the address used for your current setup.
Both SIP passwords are retained on subsequent configurations. The private
`.runtime/telephony/linphone-account.txt` now includes a separate reception
account, **6002**. Register it on a second device or softphone using the same
server, UDP transport and other settings. Keep the caller on **6001**.

During a call to **100**, say “Connect me to reception”, “Talk to a person” or
“Transfer me”. Vani prepares the summary and rings **6002** for 25 seconds.
Staff hear the summary privately after answering; only then does Asterisk
connect caller and staff audio. A live local conversation can then continue
in both directions without the AI half-duplex restriction. Calls still have
the 15-minute absolute limit. Reception cannot dial out and no carrier trunk
is added.

The summary contains known booking fields, language, the pending step and
recent booking references. Staff can inspect it in **Front Desk Console →
Handoffs & callbacks → Caller summary**. Codes, full mobile numbers, payment
secrets and raw transcripts are excluded. Summaries persist with staff
requests in SQLite or MongoDB. The private Docker volume temporarily contains
two generated WAV files and a session/reference marker, removed by the hangup
handler. A container crash can leave temporary files in that volume; remove
the project's `handoffs` volume after stopping the telephone stack if needed.

Answered transfers show **Connected** and move the staff request to **In
progress**. Busy, unanswered and unavailable calls retain their queue entry,
play a clear message and end. An audio-preparation failure keeps the caller
with Vani. Confirmed bookings survive; unconfirmed holds are released when
the AI session ends, so staff must recheck availability before booking.
“Call back” creates a request without ringing, and emergency guidance keeps
its existing priority. Browser calls create queue requests with summaries.

Offline checks:

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_t*.py' -v
```

The isolated Asterisk check uses a synthetic SIP reception endpoint, no host
ports and no real calls:

```sh
docker build -t vani-reception-test telephony/asterisk
docker run --rm -v "$PWD:/source:ro" vani-reception-test python3 /source/tests/asterisk_transfer_smoke.py
```

Validate registration, the private summary and two-way audio with your two
physical Linphone devices before relying on this local demo.

## Check, inspect and stop

```sh
.venv/bin/python scripts/phone.py status
.venv/bin/python scripts/phone.py logs
.venv/bin/python scripts/phone.py check
.venv/bin/python scripts/phone.py down
```

`check` tests the API and voice connection **from inside the bridge container**.
It does not prove SIP registration, microphone capture or two-way RTP audio.
The bridge log reports `Telephone bridge ready ... dial extension 100` once
the model is loaded. The Asterisk container starts after that readiness check.

If the bridge exits immediately, restart Vani to load the new `/api/telephony`
capability endpoint. Docker Desktop reaches the loopback-only Vani API via
`host.docker.internal`; the API itself is not opened to the Wi-Fi network.
For a non-default Vani port, set `VANI_PHONE_API_URL` in your shell before `up`,
for example `http://host.docker.internal:8771`.

For registration failures, verify the password, UDP transport and current Mac
address. For silent or one-way calls, allow Docker's local-network access in
macOS, check Wi-Fi client isolation and confirm UDP ports **5060** and
**10000–10019** are available. Asterisk advertises the configured Mac address
in its SIP and audio negotiation. No router port forwarding is needed.

With Colima, inspect `.runtime/telephony/udp-relay.log` if Wi-Fi calls fail.
The relay binds the configured Mac address and forwards only these SIP/RTP
ports through Colima's existing SSH transport to the VM's loopback ports.
It does not open arbitrary destinations or change the VM network setup.
If the Mac changes Wi-Fi address, regenerate the configuration and restart
with `down` followed by `up`.

If the bridge is ready but Asterisk fails to build or start, inspect its logs.
The image checks that the packaged AudioSocket and shell-function modules exist.
The dialplan reads a call UUID from Linux's kernel UUID source because the
packaged Asterisk 20 predates the newer `UUID()` dialplan function.

## Scope and costs

Calls run over your local network with no carrier or speech-service charge.
The initial downloads require internet; runtime audio stays within this local
setup. Normal internet, electricity and computer costs still apply. Docker
Desktop licensing depends on your organization's eligibility.

This is one active call at a time. Speech is **half duplex**: audio received
while Vani is processing or speaking is discarded, so voice interruption is
not supported in this first adapter. Additional calls are disconnected. Calls
end after 15 minutes, or about two minutes without user input. If the bridge
crashes, existing holds expire automatically under Vani's booking rules.

Use fictional data. The SIP password authenticates the test extension, not a
patient. Telephone mode disables SMS and payment/email delivery even if the
browser app has provider credentials; payment is at reception. Audio is kept
in memory and no transcript or recording files are written by the bridge.
The existing booking database still stores fictional booking details and
staff activity as usual. Local reception transfers are supported as described
above; emergency dispatch remains simulated.

On Docker Desktop this configuration binds SIP/RTP to the selected Mac address.
With Colima the VM publishes its UDP ports internally and the Mac relay binds
the selected Mac address. No AudioSocket port is exposed to the host. There
are two separately password-protected SIP accounts, Vani extension 100 and a
fixed reception destination 6002; there is no outbound carrier trunk. It is intended for a
trusted local network, without SIP TLS or media encryption. Dialling Vani from
the normal mobile Phone app requires a separate carrier/phone-number setup.

## Native bridge development

The Docker setup installs dependencies inside its image. For local bridge
development only:

```sh
.venv/bin/python -m pip install -r requirements-telephony.txt
.venv/bin/python -m server.telephony.bridge --check
.venv/bin/python -m unittest discover -s tests -p test_telephony.py -v
```

To run native Asterisk too, change the dialplan's AudioSocket target from
`bridge:9092` to `127.0.0.1:9092` and run
`.venv/bin/python -m server.telephony.bridge`. Asterisk's application uses
8 kHz signed PCM16; the bridge resamples to Whisper's 16 kHz input and resamples
Kokoro WAV output back to 8 kHz, paced in 20 ms AudioSocket frames.

Protocol references: [AudioSocket](https://docs.asterisk.org/Configuration/Channel-Drivers/AudioSocket/),
[Asterisk application](https://docs.asterisk.org/Asterisk_20_Documentation/API_Documentation/Dialplan_Applications/AudioSocket/),
[faster-whisper](https://github.com/SYSTRAN/faster-whisper).

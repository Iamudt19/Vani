# Vani Call: direct microphone calling

The caller-only app recognizes speech locally. Choose English, हिन्दी or ಕನ್ನಡ
before dialing. The phone remembers the selection. Kokoro voices handle English
and Hindi; Kannada uses the Mac's installed Soumya voice. Use **Replay** on the
call screen to hear an answer without submitting another action. Replay
audio is held only in memory and cleared on hangup.
It has a number pad, Call, Mute,
an Android-style in-call screen, Sound, Hang up, keypad submission and
a live transcript sheet with a typed-message fallback. There is
no SIP account to enter. Only the internal number **100** is connected;
this does not call SIM/mobile numbers or emergency services.

## Start

1. Start Vani, then start/rebuild Vani Phone using the existing launcher.
   SIP keeps its configured language; web calls choose their own.
2. On the Mac, open **http://localhost:8772/**, allow the microphone and
   tap **Call**. An empty dial pad also calls 100.
3. Wait for Vani's reply to finish, then speak and pause. Partial transcription
   begins after 0.9 seconds of audio and refreshes about every 1.4 seconds,
   with at most one recognition request in flight. A finished turn is sent
   after 0.9 seconds of silence, allowing a short pause within a sentence;
   one turn is limited to 15 seconds. The microphone gate retains 0.3 seconds
   of leading audio and accepts quieter replies lasting at least 0.12 seconds.
   **Hearing you…** indicates detected speech. Tap **Speak now** to stop
   Vani's playback and answer; this does not interrupt a pending booking action.
4. During a call, enter numbers on the keypad and press **#** to submit.
   **\*** clears the entered digits. Verification codes are simulated and
   spoken aloud. Use fictional patient details.
5. Keep the laptop's Voice Call page open. It automatically shows the phone
   call, colored speaking indicator and full live conversation side by side.
   The transcript button on the phone opens the same conversation. Partial
   words are drafts; only finalized turns can submit booking actions.
   Check the existing Reception view on the Mac for bookings. Web calls
   create staff queue requests when reception is requested; live SIP
   reception transfers remain available through Linphone.

The app includes recent-call timestamps and duration, stored only on the
phone without transcripts. The install button uses Chrome's install prompt
when available, with home-screen instructions otherwise. The manifest has
192/512px icons and standalone display. A service worker caches only the app
shell; API, audio and transcript responses are never cached. Calls require
the laptop to be running. Sound mutes playback; the web app cannot select
Android's native call earpiece or become the system SIM dialer.

The app and Asterisk share one call slot. Hang up before starting another
call. Closing the page attempts hangup; abandoned calls expire after two
minutes without a turn. Calls have a 15-minute limit. A pending booking
mutation completes before hangup releases unconfirmed holds.

## Use a phone on the same Wi-Fi

Mobile browsers require a **trusted HTTPS connection** for microphone access.
Opening the Mac's Wi-Fi IP over plain HTTP cannot enable voice calling.

Double-click **Start Vani Call.command** after the phone bridge is running.
This creates an ignored local development CA and a certificate for the
configured Mac Wi-Fi address, then starts:

- `http://YOUR_MAC_IP:8774/`: setup instructions and the public CA certificate.
- `https://YOUR_MAC_IP:8773/`: the calling app, after certificate trust setup.

Open the setup page on the Mac and scan its QR code with the Android camera.
The QR opens the setup instructions on the phone, including the certificate
download and installation steps. If the certificate is already trusted, use
**Show the direct calling QR code** to open the dialer directly. QR images are
generated locally with `qrcode` from the main Python requirements; no external
QR service receives your local URL. Custom HTTPS/setup ports are included in
the generated codes.

On your own Android test phone, open the setup link, download the certificate
and install it as a trusted CA in system settings. Search Settings for
“Install a certificate” and choose “CA certificate”; exact menus vary by
manufacturer. Close/reopen the browser, open the HTTPS link and allow the
microphone. Certificate errors must be resolved before microphone access
will work. No browser security flags or certificate-check bypass is used.
You may add the page to your home screen. Keep it in the foreground.

Trust the certificate only for your own development Mac on a trusted network.
Remove **Vani Local Development CA** from your phone's trusted user
certificates when finished. The launcher does not change the Mac's trust
store. Private keys stay under `.runtime/webphone/`, excluded from Git and
Docker images. The CA lasts one year; server certificates last 30 days and
are refreshed when near expiry or when the configured address changes.

The launcher proxies only caller routes; it does not publish the hospital
staff/database API. The HTTP setup listener serves only setup instructions
and the public certificate. Calls use HTTPS. No router port forwarding,
public hosting or carrier account is added.

CLI alternative:

```sh
.venv/bin/python scripts/webphone.py --address YOUR_MAC_IP
```

Keep the launcher window open. Ctrl+C stops the phone's HTTPS/setup listeners;
the local app and SIP bridge remain available. Stop them with the existing
phone `down` command when finished.

## Checks

The web dialer uses multilingual Whisper base for English and as a fallback.
VANI_WEBPHONE_MODEL can override it with another multilingual model. Hindi
and Kannada use the OpenVoiceOS int8 ONNX exports of AI4Bharat IndicConformer
(downloaded once into the shared models volume). No caller audio is uploaded
to the model host. Kannada speech output requires the Mac backend and Soumya
voice. The language adapter covers hospital and booking vocabulary, not general
translation. Some names and database details may remain in English.

During a booking, “cancel” or **Stop request** stops the current draft. An
uncertain sound-alike asks for clarification. To manage an existing appointment,
say “cancel my appointment” and follow the verification and review prompts.
Browser tests use synthetic input; check the actual handset on Wi-Fi too.

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_webphone.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_t*.py' -v
```

These verify caller-only routes, bounded PCM and playable WAV, shared line
ownership, token isolation, cross-origin rejection, expiry, hangup ordering
and SIP regressions. Physical phone microphone/speaker behavior and certificate
installation still require a test on the actual device.

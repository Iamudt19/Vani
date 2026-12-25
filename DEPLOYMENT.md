# Vani deployment and rollback

For the CarePlus deployment on Render, Vercel and Atlas, use
[the production deployment guide](PRODUCTION_DEPLOYMENT.md). The instructions
below remain the original trusted LAN/Mac release workflow.

## Release target

Run the current single-call demo on a trusted Mac and private Wi-Fi. The
Android APK trusts the issuing Mac's CA. The web phone offers English, Hindi
and Kannada; the native client currently requests the server default. Kannada
output uses the installed macOS Soumya voice. Use fictional data only.

## Release sequence

1. Review the release branch against origin/main. Exclude credentials, model
   caches, database snapshots, signing keys and device-specific packages.
   Run the checks below, review the diff and merge to main.
2. On the Mac, fast-forward to the merged revision. Record the previous
   revision. Preserve the database, local environment, CA and signing keys.
   Follow the [setup guide](README.md) for Python, MongoDB and Kokoro assets.
3. Build the caller dashboard, then run the backend on the port configured
   by VANI_PHONE_API_URL in the local Compose environment (8771 on the demo
   Mac). Keep the staff API bound to loopback. Check /api/telephony.
4. With the phone line idle, rebuild the bridge using the existing Compose
   environment. Preserve the whisper-models and handoffs volumes. Wait for
   /api/status on 127.0.0.1:8772 to return ready. Initial startup may download
   models. Check the logs for recognition fallback.
5. For web calling, use [the HTTPS setup](telephony/WEBPHONE.md). For Android,
   run Start Vani Android.command and scan the Mac-only QR at
   http://127.0.0.1:8779/. Build via android/build.sh on the paired Mac with
   its existing JDK, Android 35 SDK/build tools and CA; distribute the signed
   APK privately. A new CA requires rebuilding the APK and re-pairing.
6. Check the caller page and trusted TLS, reject unauthenticated Android
   access, and test greeting, a second reply, cancel clarification and hangup
   with demo data. Verify microphone and speaker on the handset.

## Checks (from the project root)

    .venv/bin/python -m unittest discover -s tests -p 'test_webphone.py'
    .venv/bin/python -m unittest discover -s tests -p 'test_telephony.py'
    node --test tests/test_phone_client.cjs
    (cd web/call && npm ci && npm run build)

## Rollback

Drain the call, stop only the changed services, and rebuild the prior revision
in a clean checkout with the same private environment and preserved volumes.
Restore the prior signed package if needed. Repeat the health checks. Do not
delete database volumes or rotate signing keys as part of a code rollback.

## Internet rollout (separate from this LAN release)

Choose a host, domain and budget. Keep the Mac voice worker private or replace
the macOS-only speech dependency. Put only caller routes behind authenticated
HTTPS with rate limits, per-user sessions and isolation of call state. Replace
the shared LAN PIN, mock OTP and HTTP pairing flow before public access.
Keep staff, monitoring, MongoDB and SIP endpoints private. Validate backups,
access controls, consent, retention, concurrent calls, failure recovery and
latency in staging before directing real traffic to the service.

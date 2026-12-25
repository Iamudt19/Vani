# Deploy the Vani callback site

The cloud site accepts Indian mobile numbers and queues one pending appointment callback per verified number. Staff arrange the time by phone. This queue is separate from CarePlus. It has no automatic calendar integration, voice, payments or staff web login. Publish only public-site on Vercel and cloud on Render. Never publish the local demo server.

## 1. Prepare accounts

- Rotate previously shared secrets. Use a dedicated Twilio project with Verify, a six-digit SMS service, India-only delivery, fraud protection and spending alerts. Confirm local sender registration and SMS delivery on a test number.
- Pick a stable website hostname, for example appointments.example.org. In Cloudflare Turnstile create a managed widget for this hostname. Replace REPLACE_PUBLIC_SITE_KEY in public-site/index.html with the public site key. Keep the secret on Render.
- Create a dedicated Atlas cluster and database user restricted to readWrite on vani_public. Copy the Drivers SRV URI with the encoded password and no conflicting database path. Require MFA for operators. Use a separate staff identity with only the necessary queue permissions.
- Commit cloud/, public-site/, render.yaml and CLOUD.md to a deployment branch. Check git status and keep .env private. Push the branch to GitHub.

## 2. Deploy the API

1. In Render choose New → Blueprint, connect the repository and select the deployment branch with render.yaml at its root. Review the paid Starter instance and region before applying.
2. Supply MONGODB_URI (Atlas SRV), TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_VERIFY_SERVICE_SID, TURNSTILE_SECRET and SITE_HOST (hostname only, no scheme or slash). The database is fixed to vani_public. Render supplies PORT.
3. Open the service's Connect → Outbound page and add its listed ranges to Atlas Network Access. If the first build started before allowlisting, redeploy after the network change.
4. Check https://YOUR-RENDER-HOST/health for HTTP 200 and ready true. Check that /api/desk and /api/records return 404.
5. Replace vani-public.onrender.com in public-site/vercel.json with the assigned Render hostname. Commit and push before publishing.

## 3. Publish the website

1. Vercel → Add New → Project → import Vani. Select the deployment branch, root public-site and framework Other. Disable the build command and set output to the root of public-site (.). No installation or environment secrets are required.
2. Deploy. Under Settings → Domains add the exact SITE_HOST and apply the DNS records Vercel displays. For a Vercel-generated hostname, update both Turnstile and Render SITE_HOST after assignment and redeploy Render.
3. From the approved hostname test a wrong code then a correct one. Confirm one document in vani_public.requests. Restart Render and verify persistence. Recheck the queue after a network timeout before retrying. Use separate staging credentials for previews.

## 4. Handle requests

Assign reception staff to check Atlas Data Explorer → vani_public → requests with filter {"pending":{"$exists":true}} sorted by {"created":1}. Call the customer and confirm availability in the actual scheduling system. Delete the handled queue document by its specific _id once recorded. Unhandled requests expire after seven days plus MongoDB TTL cleanup delay. Backups have independent retention. No SMS confirmation is sent after verification.

Before accepting real data, publish the operator's contact and privacy terms, review retention and provider agreements, test restoration, configure downtime and SMS volume alerts, and verify the reception workflow. Limits are fixed windows of one send per minute and three per hour per number, 40 sends per hour across the site. Monitor for abuse and capacity. To roll back, pause intake, restore the previous compatible Vercel and Render deployments, and recheck health and pending records.

## Local checks

From cloud/ in a clean Python 3.12 virtual environment run:

    python -m pip install -r requirements.txt mongomock==4.3.0
    python -m unittest test_api
    node --check ../public-site/site.js

Provider references: [Render Blueprint](https://render.com/docs/blueprint-spec), [Render IPs](https://render.com/docs/outbound-ip-addresses), [Vercel rewrites](https://vercel.com/docs/rewrites), [Turnstile](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/), [Verify](https://www.twilio.com/docs/verify/api/verification-check).


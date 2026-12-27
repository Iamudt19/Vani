# Gemini conversation grounding

Gemini interprets incoming patient messages using up to six recent, eligible
conversation turns. Context expires after 30 minutes and is isolated by session.
It is held in process memory, so restarts and different workers do not share it.
Identity, verification and payment form steps are excluded; email addresses and
long numbers are not retained. This is limited conversational context, not a
durable medical record or comprehensive de-identification system.

Set `GEMINI_API_KEY` and optionally `GEMINI_MODEL` in the deployment environment.
Use a model available to your Gemini account. Restart the application after
changing environment settings. Missing keys, rejected requests and provider
timeouts retain existing deterministic handlers. No live provider call is
required by the automated tests.

Gemini returns a structured interpretation, never executable SQL or factual
answer text. Hospital information requests go to `care.answer` with read-only
public permissions against the configured SQLite or MongoDB backend. Bed counts
are read live through the existing availability logic. Count questions omit
unrequested bed IDs and directory names. Unknown lookups return an unavailable
message rather than model-supplied facts. Existing public privacy restrictions
and controlled booking actions remain enforced.

Symptom reports receive a care-navigation acknowledgement rather than the
hospital policy fallback. Existing emergency checks run first in the production
patient path; Gemini can also identify emergencies. This does not add diagnosis,
clinical triage certification, treatment recommendations, or emergency dispatch.

The same grounding helper is used by the HTTP chat paths for production,
directory and local use. Sensitive active booking steps bypass the new model
interpretation. Other booking actions continue through the existing booking
engine; this change does not allow Gemini to create arbitrary actions.

Verification: `python -m pytest tests/test_grounded_conversation.py tests/test_multilingual_replies.py -q`.
Live Gemini language understanding still requires evaluation with the deployment's
configured model and hospital-reviewed patient scenarios before release.

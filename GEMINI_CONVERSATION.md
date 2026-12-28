# Gemini conversation grounding

Gemini interprets incoming patient messages using up to six recent, eligible
conversation turns. Context expires after 30 minutes and is isolated by session.
It is held in process memory, so restarts and different workers do not share it.
Both initial interpretation and booking fallback use this session history.
Eligible booking steps also supply a restricted selection summary (service,
room type, dates, duration, offered time and doctor/lab resource ID). The whole
booking draft is never sent. Current explicit preferences take precedence;
ambiguous references must not be treated as consent or guessed selections.
Identity, verification and payment form steps are excluded; email addresses and
long numbers are not retained. This is limited conversational context, not a
durable medical record or comprehensive de-identification system.
When a sensitive answer advances the booking to another step, that answer is
still excluded from history based on the preceding step.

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

## Cancellation and concise replies

`request_control.cancel_request` handles stopping an active session before
payment, email or booking-field parsing. It commits and checks removal of the
draft and temporary bed holds before reporting cancellation. The same action
accepts a structured Gemini cancellation intent. Policy questions, negations
and explicit booking references do not trigger the generic draft action.
Confirmed bookings retain identity verification and explicit confirmation;
stopping an email request alone leaves its booking unchanged.

`reply_policy` compacts approved equivalent wording without an extra model call
or arbitrary truncation. Routine prompts ask one question, form-email replies
are brief, and safety instructions and full booking reviews can remain longer.
The Voice Call footer marker is green for this revision.

Run `python -m pytest tests/test_request_cancellation.py tests/test_grounded_conversation.py tests/test_multilingual_replies.py -q`
for the regression checks.

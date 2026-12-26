# Render, Vercel and Atlas deployment

Use [PRODUCTION_DEPLOYMENT.md](PRODUCTION_DEPLOYMENT.md) for the current commands,
environment settings, worker, additive schema upgrade, staging checks and rollback.
The local/LAN stack remains documented in [DEPLOYMENT.md](DEPLOYMENT.md).

The public entry point is `python scripts/serve.py`; `scripts/run_production.py`
is retained as a compatibility launcher and delegates to the same validated
entry point. Neither launcher seeds or imports patient data. The production
launcher applies the additive runtime schema upgrade before serving; direct
`serve.py` checks existing metadata only. Review upgrades against a backed-up,
compatible database as described in the production guide.

Browser speech or text is the default public voice mode. Kokoro and hosted speech
are explicit optional modes described in the production guide. Provider keys alone
do not enable paid speech, bookings or outgoing messages. Public booking mode needs
signed sessions, real mobile verification (or a separate fictional demo database),
and the durable-job worker. Email delivery is explicitly requested and queued;
Razorpay test keys do not implicitly enable provider email delivery.

`python scripts/check_deployment_config.py` remains available for offline variable
format checks. Passing those checks does not verify database compatibility or
provider access. Validate the full workflow in staging before enabling production.

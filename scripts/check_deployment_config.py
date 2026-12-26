"""Check deployment configuration locally without connecting to any service.

Values are never printed. An optional dotenv file is read without changing
the process environment; environment variables take precedence.
"""

import argparse
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


FEATURE_KEYS = {
    "payments": ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET"),
    "email": ("GMAIL_ADDRESS",),
    "sms": ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"),
    "booking": ("VANI_PUBLIC_WORKFLOW", "VANI_SESSION_SECRET", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"),
    "whatsapp": (
        "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID",
        "WHATSAPP_PAYMENT_TEMPLATE", "WHATSAPP_GRAPH_VERSION",
    ),
}


def check_config(values, features):
    """Return (errors, warnings) containing variable names only."""
    errors, warnings = [], []
    required = ["VANI_STORAGE", "MONGODB_URI", "MONGODB_DATABASE"]
    for feature in features:
        required.extend(FEATURE_KEYS[feature])
    if "email" in features:
        required.extend(("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN")
                        if values.get('RENDER') or values.get('GMAIL_REFRESH_TOKEN')
                        else ("GMAIL_APP_PASSWORD",))

    for key in dict.fromkeys(required):
        if not str(values.get(key) or "").strip():
            errors.append(f"{key} is missing")

    if "booking" in features:
        if values.get("VANI_PUBLIC_WORKFLOW") != "booking":
            errors.append("VANI_PUBLIC_WORKFLOW must be booking to allow reservations")
        if values.get("VANI_SESSION_SECRET") and len(values["VANI_SESSION_SECRET"]) < 32:
            errors.append("VANI_SESSION_SECRET must contain at least 32 characters")
    if set(features) & {"sms", "booking"} and not any(
            str(values.get(key) or "").strip() for key in ("TWILIO_VERIFY_SERVICE_SID", "TWILIO_PHONE_NUMBER")):
        errors.append("TWILIO_VERIFY_SERVICE_SID or TWILIO_PHONE_NUMBER is required for OTP delivery")

    storage = str(values.get("VANI_STORAGE") or "").strip().lower()
    if storage and storage != "mongodb":
        errors.append("VANI_STORAGE must be mongodb for the Atlas deployment")

    uri = str(values.get("MONGODB_URI") or "").strip()
    if uri:
        try:
            parsed = urlsplit(uri)
            valid = parsed.scheme in ("mongodb", "mongodb+srv") and bool(parsed.hostname)
            if not valid:
                errors.append("MONGODB_URI must be a MongoDB connection URI")
            elif parsed.hostname in ("localhost", "127.0.0.1", "::1"):
                warnings.append("MONGODB_URI points to localhost; Render cannot reach your local database")
        except ValueError:
            errors.append("MONGODB_URI has an invalid format")

    if "payments" in features:
        key = str(values.get("RAZORPAY_KEY_ID") or "").strip()
        if key and not key.startswith("rzp_test_"):
            warnings.append("RAZORPAY_KEY_ID is not a test key; current checkout may reject it")
    if "sms" in features and not values.get("TWILIO_VERIFY_SERVICE_SID"):
        warnings.append("TWILIO_VERIFY_SERVICE_SID is unset; Verify is unavailable")
    return errors, warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, help="Optional local dotenv file")
    parser.add_argument("--feature", action="append", choices=FEATURE_KEYS, default=[])
    args = parser.parse_args()
    values = {}
    if args.env_file:
        if not args.env_file.is_file():
            parser.error("The requested environment file does not exist")
        try:
            from dotenv import dotenv_values
        except ImportError:
            parser.error("Install python-dotenv to read an environment file")
        values.update(dotenv_values(args.env_file, interpolate=False))
    values.update(os.environ)
    errors, warnings = check_config(values, args.feature)
    for message in errors:
        print(f"ERROR: {message}")
    for message in warnings:
        print(f"WARNING: {message}")
    if not errors:
        print("Configuration format checks passed. No services were contacted.")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

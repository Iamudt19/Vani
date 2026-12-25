import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from flask import Flask, abort, request
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError


def create_app(db, config):
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 4096
    db.limits.create_index("expires", expireAfterSeconds=0)
    db.requests.create_index("expires", expireAfterSeconds=0)
    db.requests.create_index("pending", unique=True, sparse=True)

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(PyMongoError)
    @app.errorhandler(requests.RequestException)
    def unavailable(error):
        return {"error": "Service temporarily unavailable. Please try again later."}, 503

    @app.get("/health")
    def health():
        db.command("ping")
        return {"ready": True}

    def limit(key, seconds, maximum):
        bucket = int(time.time()) // seconds
        row = db.limits.find_one_and_update(
            {"_id": f"{key}:{bucket}"},
            {"$inc": {"count": 1}, "$setOnInsert": {
                "expires": datetime.now(timezone.utc) + timedelta(seconds=seconds * 2)}},
            upsert=True, return_document=ReturnDocument.AFTER)
        if row["count"] > maximum:
            abort(429)

    def phone_input():
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        phone = data.get("phone")
        if not isinstance(phone, str) or not re.fullmatch(r"\+91[6-9][0-9]{9}", phone):
            abort(400)
        return phone, data

    def verify(endpoint, fields):
        service = config["TWILIO_VERIFY_SERVICE_SID"]
        response = requests.post(
            f"https://verify.twilio.com/v2/Services/{service}/{endpoint}",
            auth=(config["TWILIO_ACCOUNT_SID"], config["TWILIO_AUTH_TOKEN"]),
            data=fields, timeout=8, allow_redirects=False)
        if response.status_code in (400, 404, 429):
            return False
        response.raise_for_status()
        return response.json().get("status") == (
            "approved" if endpoint == "VerificationCheck" else "pending")

    @app.post("/api/code")
    def send_code():
        phone, data = phone_input()
        token = data.get("challenge")
        if not isinstance(token, str) or not token:
            abort(400)
        limit("challenge", 60, 100)
        result = requests.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": config["TURNSTILE_SECRET"], "response": token},
            timeout=6).json()
        if not result.get("success") or result.get("hostname") != config["SITE_HOST"]:
            abort(403)
        limit(phone, 60, 1)
        limit(phone, 3600, 3)
        limit("sms", 3600, 40)
        if not verify("Verifications", {"To": phone, "Channel": "sms"}):
            abort(400)
        return {"sent": True}

    @app.post("/api/request")
    def submit():
        phone, data = phone_input()
        code = data.get("code")
        if not isinstance(code, str) or not re.fullmatch("[0-9]{6}", code):
            abort(400)
        limit("checks", 60, 100)
        limit("check" + phone, 600, 6)
        if not verify("VerificationCheck", {"To": phone, "Code": code}):
            abort(403)
        now = datetime.now(timezone.utc)
        try:
            db.requests.insert_one({"phone": phone, "pending": phone,
                                    "created": now, "expires": now + timedelta(days=7)})
        except DuplicateKeyError:
            pass
        return {"pending": True}

    return app


if __name__ == "__main__":
    from waitress import serve

    config = {key: os.environ[key].strip() for key in (
        "MONGODB_URI", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
        "TWILIO_VERIFY_SERVICE_SID", "TURNSTILE_SECRET", "SITE_HOST")}
    if not all(config.values()) or not config["MONGODB_URI"].startswith("mongodb+srv://"):
        raise SystemExit("Configure Atlas and all required cloud settings.")
    client = MongoClient(config["MONGODB_URI"], serverSelectionTimeoutMS=5000, timeoutMS=8000)
    serve(create_app(client.vani_public, config), host="0.0.0.0",
          port=int(os.getenv("PORT", "8000")), max_request_body_size=4096, threads=8)


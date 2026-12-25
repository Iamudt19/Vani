"""Caller-selected test deposit delivery and follow-up mail."""
import os
import re
from email.message import EmailMessage

import requests

import booking
import care
import services


def whatsapp_ready():
    return all(os.getenv(key) for key in (
        "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_PAYMENT_TEMPLATE",
        "WHATSAPP_GRAPH_VERSION"))


def whatsapp(number, amount, url):
    if not whatsapp_ready() or not re.fullmatch(r"[6-9][0-9]{9}", number):
        raise ValueError("WhatsApp destination unavailable")
    version = os.environ["WHATSAPP_GRAPH_VERSION"]
    sender = os.environ["WHATSAPP_PHONE_NUMBER_ID"]
    response = requests.post(
        f"https://graph.facebook.com/{version}/{sender}/messages",
        headers={"Authorization": "Bearer " + os.environ["WHATSAPP_ACCESS_TOKEN"]},
        json={"messaging_product": "whatsapp", "to": "91" + number, "type": "template",
              "template": {"name": os.environ["WHATSAPP_PAYMENT_TEMPLATE"],
                           "language": {"code": os.getenv("WHATSAPP_TEMPLATE_LANGUAGE", "en_US")},
                           "components": [{"type": "body", "parameters": [
                               {"type": "text", "text": str(amount)},
                               {"type": "text", "text": url}]}]}},
        timeout=10, allow_redirects=False)
    if response.status_code != 200 or not response.json().get("messages"):
        raise ValueError("WhatsApp delivery rejected")


def dispatch(ref, owner, event):
    import checkout
    import payment_email
    if not payment_email.configured():
        return
    with care.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        p = checkout.get(c, ref, owner)
        to = p.get("notify_email")
        if not to or p.get(event):
            return
        if event == "receipt":
            if p["state"] != "Test paid" or not p["payment_id"]:
                return
            active = services.existing(c, ref)
            if not active:
                return
            service = active["service"]
            when = booking.display(active["original"]) + " IST"
            detail = active["resource"]
            if service == "Doctor":
                doctor = c.select("doctors", ["name"], {"id": detail}).fetchone()
                if doctor:
                    detail = "Dr. " + doctor[0]
            state = active.get("status", "Confirmed")
            subject = f"Vani test payment received | {ref}"
            body = (f"Your INR {p['amount']} test deposit was verified. No money was charged.\n"
                    f"Booking: {ref}\nService: {service} — {detail}\nStatus: {state}\n"
                    f"Scheduled: {when}\nPayment ID: {p['payment_id']}")
        elif event == "feedback":
            if not p.get("survey_opt_in") or not c.select(
                    "desk_calls", ["ended"], {"token": owner, "ended": {"$ne": None}}).fetchone():
                return
            subject = "How was your Vani call?"
            body = ("Please reply with a rating from 1 to 5 and one thing we could improve. "
                    "Please leave out personal and medical details.")
        else:
            raise ValueError("Unknown notification")
        claimed = c.update("desk_payments", {event: "sending"},
                           {"reference": ref, "token": owner, event: p.get(event)}).rowcount
    if not claimed:
        return
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        payment_email.transmit(msg)
    except Exception:
        state = "failed"
    else:
        state = "sent"
    with care.connect() as c:
        c.update("desk_payments", {event: state}, {"reference": ref, "token": owner})


def poll():
    with care.connect() as c:
        rows = c.select("desk_payments", ["reference", "token"], where={
            "$and": [{"notify_email": {"$ne": None}}, {"$or": [
                {"state": "Test paid", "receipt": None},
                {"survey_opt_in": "yes", "feedback": None}]}]}).fetchall()
    for ref, owner in rows:
        for event in ("receipt", "feedback"):
            dispatch(ref, owner, event)


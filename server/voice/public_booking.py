"""Compatibility entry point for public callers using signed sessions.

Keep one patient policy and workflow implementation in public_api. Unsigned
browser UUIDs cannot authorize bookings or payment ownership.
"""
import public_api


def owner(session):
    return session if public_api.valid_session(session) else None


def answer(session, question, topic='', lang='en'):
    sid = owner(session)
    if sid is None:
        import booking
        return booking.result('Start a new call to book using a private session.')
    return public_api.answer(sid, question, topic, lang)

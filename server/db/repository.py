"""Thread-safe, transactional SQLite repository for Cassette Hospital."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from server.safety import mask_text

from .config import HospitalConfig, hash_phone, mask_phone
from .seed import seed_database


class AuthRequiredError(PermissionError):
    """Raised when an operation requires verified caller identity."""


class AccessDeniedError(PermissionError):
    """Raised on cross-patient, cross-hospital, or insufficient-role access."""


class ResourceUnavailableError(RuntimeError):
    """Raised when a slot or bed cannot be claimed atomically."""


class PolicyViolationError(ValueError):
    """Raised when hospital admission, confirmation, or billing policy forbids action."""


class ProviderOutageError(RuntimeError):
    """Raised when the authoritative hospital/DB provider is simulated down."""


ALLOWED_BOOKABLE_WARDS = frozenset({"general", "semi_private", "private"})
RESTRICTED_WARDS = frozenset({"icu", "nicu", "isolation"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat()


def _hash_secret(raw: str, salt: str) -> str:
    return hmac.new(salt.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()


class HospitalRepository:
    """Transactional SQLite store enforcing ownership, hospital scope, and atomic holds."""

    def __init__(self, config: HospitalConfig | None = None) -> None:
        self.config = config or HospitalConfig.from_env()
        self._lock = threading.RLock()
        self._outage_flags: dict[str, bool] = {
            "db": False,
            "beds": False,
            "payment": False,
        }
        db_target = self.config.db_path
        if db_target != ":memory:":
            Path(db_target).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.execute("PRAGMA busy_timeout = 5000;")
            if db_target != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
        self.apply_migrations()
        self.seed()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def set_outage(self, subsystem: str, down: bool) -> None:
        """Toggle fault injection for db / beds / payment outage tests."""
        self._outage_flags[subsystem] = down

    def _check_outage(self, subsystem: str = "db") -> None:
        if self._outage_flags.get("db") or self._outage_flags.get(subsystem):
            raise ProviderOutageError(f"Authoritative {subsystem} service is currently unavailable.")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def apply_migrations(self) -> None:
        migrations_dir = Path(__file__).resolve().with_name("migrations")
        files = sorted(migrations_dir.glob("*.sql"))
        with self._lock:
            # Ensure schema_migrations exists before querying it
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL);"
            )
            applied = {
                row["version"]
                for row in self._conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            for sql_file in files:
                if sql_file.name in applied:
                    continue
                script = sql_file.read_text(encoding="utf-8")
                self._conn.executescript(script)
                self._conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (sql_file.name, _utc_iso()),
                )
            self._conn.commit()

    def seed(self) -> None:
        with self._lock:
            seed_database(self._conn, self.config)

    # ------------------------------------------------------------------
    # Sessions & Audit
    # ------------------------------------------------------------------
    def get_or_create_session(
        self,
        session_id: str,
        *,
        hospital_id: str | None = None,
        lang: str = "en",
    ) -> dict[str, Any]:
        hosp = hospital_id or self.config.default_hospital_id
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO sessions (session_id, hospital_id, caller_role, verified, state, lang, updated_at)
                    VALUES (?, ?, 'public', 0, 'GREETING', ?, ?)
                    """,
                    (session_id, hosp, lang, _utc_iso()),
                )
                row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            return self._row_to_session(row)

    def get_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            if row is None:
                raise AccessDeniedError(f"Unknown session {session_id}")
            return self._row_to_session(row)

    def update_session(
        self,
        session_id: str,
        *,
        state: str | None = None,
        lang: str | None = None,
        collected: dict[str, Any] | None = None,
        pending_action: dict[str, Any] | None = None,
        stashed: list[dict[str, Any]] | None = None,
        active: bool | None = None,
    ) -> dict[str, Any]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            if row is None:
                raise AccessDeniedError(f"Unknown session {session_id}")
            new_state = state if state is not None else row["state"]
            new_lang = lang if lang is not None else row["lang"]
            new_collected = json.dumps(collected) if collected is not None else row["collected_json"]
            new_pending = json.dumps(pending_action) if pending_action is not None else row["pending_action_json"]
            new_stashed = json.dumps(stashed) if stashed is not None else row["stashed_json"]
            new_active = (1 if active else 0) if active is not None else row["active"]
            conn.execute(
                """
                UPDATE sessions
                SET state = ?, lang = ?, collected_json = ?, pending_action_json = ?, stashed_json = ?, active = ?, updated_at = ?
                WHERE session_id = ?
                """,
                (new_state, new_lang, new_collected, new_pending, new_stashed, new_active, _utc_iso(), session_id),
            )
            updated = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            return self._row_to_session(updated)

    def assign_staff_identity(
        self,
        session_id: str,
        *,
        staff_id: str,
        staff_role: str,
        hospital_id: str,
    ) -> dict[str, Any]:
        """Bind authenticated staff role & hospital scope via server/admin auth (never model-supplied)."""
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE sessions
                SET caller_role = 'staff', staff_id = ?, staff_role = ?, hospital_id = ?, verified = 1, auth_method = 'staff_token', updated_at = ?
                WHERE session_id = ?
                """,
                (staff_id, staff_role, hospital_id, _utc_iso(), session_id),
            )
            self._insert_audit(conn, session_id, hospital_id, staff_id, "staff_authenticated", f"role={staff_role}")
            row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            return self._row_to_session(row)

    def mark_call_disconnected(self, session_id: str) -> None:
        """Mark session inactive and clear verification so reconnect requires re-verification."""
        with self._tx() as conn:
            conn.execute(
                "UPDATE sessions SET active = 0, verified = 0, updated_at = ? WHERE session_id = ?",
                (_utc_iso(), session_id),
            )

    def _row_to_session(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": row["session_id"],
            "hospital_id": row["hospital_id"],
            "caller_role": row["caller_role"],
            "patient_id": row["patient_id"],
            "staff_id": row["staff_id"],
            "staff_role": row["staff_role"],
            "verified": bool(row["verified"]),
            "auth_method": row["auth_method"],
            "state": row["state"],
            "lang": row["lang"],
            "collected": json.loads(row["collected_json"] or "{}"),
            "pending_action": json.loads(row["pending_action_json"] or "{}"),
            "stashed": json.loads(row["stashed_json"] or "[]"),
            "active": bool(row["active"]),
        }

    def append_audit(self, session_id: str, hospital_id: str, actor: str, action: str, detail: str) -> None:
        with self._tx() as conn:
            self._insert_audit(conn, session_id, hospital_id, actor, action, detail)

    def _insert_audit(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        hospital_id: str,
        actor: str,
        action: str,
        detail: str,
    ) -> None:
        conn.execute(
            "INSERT INTO audit_log (ts, session_id, hospital_id, actor, action, detail_masked) VALUES (?, ?, ?, ?, ?, ?)",
            (_utc_iso(), session_id, hospital_id, actor, action, mask_text(detail)),
        )

    # ------------------------------------------------------------------
    # Patient Registration & Out-of-Band Verification (No OTP in transcript/LLM)
    # ------------------------------------------------------------------
    def start_patient_verification(
        self,
        session_id: str,
        *,
        phone: str,
        full_name: str | None = None,
        dob: str | None = None,
        preferred_lang: str = "en",
    ) -> dict[str, Any]:
        """Look up or create patient in session's hospital and generate out-of-band OTP + magic link.

        IMPORTANT: The returned `otp_for_oob_delivery` and `verify_url` must ONLY be sent
        to the out-of-band SMS/phone channel — NEVER into transcripts or LLM context!
        """
        self._check_outage("db")
        session = self.get_session(session_id)
        hosp = session["hospital_id"]
        phash = hash_phone(phone, self.config.pii_hash_salt)
        pmask = mask_phone(phone)

        with self._tx() as conn:
            pat = conn.execute(
                "SELECT * FROM patients WHERE hospital_id = ? AND phone_hash = ?",
                (hosp, phash),
            ).fetchone()
            is_new = False
            if pat is None:
                if not full_name or not dob:
                    raise PolicyViolationError("New patient registration requires full name and date of birth.")
                is_new = True
                patient_id = f"pat_{uuid.uuid4().hex[:10]}"
                conn.execute(
                    """
                    INSERT INTO patients (patient_id, hospital_id, full_name, phone_hash, phone_masked, dob, preferred_lang, verified, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (patient_id, hosp, full_name.strip(), phash, pmask, dob.strip(), preferred_lang, _utc_iso()),
                )
            else:
                patient_id = pat["patient_id"]
                if dob and pat["dob"] != dob.strip():
                    self._insert_audit(conn, session_id, hosp, "auth", "dob_mismatch", f"patient={patient_id}")
                    raise AccessDeniedError("Date of birth does not match our records.")

            otp_code = f"{secrets.randbelow(900000) + 100000}"
            link_token = secrets.token_urlsafe(24)
            challenge_id = f"chal_{uuid.uuid4().hex[:10]}"
            expires = (_utc_now() + timedelta(minutes=5)).isoformat()
            conn.execute(
                """
                INSERT INTO verification_challenges
                (challenge_id, session_id, hospital_id, patient_id, code_hash, token_hash, attempts, max_attempts, expires_at, consumed, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, 3, ?, 0, ?)
                """,
                (
                    challenge_id,
                    session_id,
                    hosp,
                    patient_id,
                    _hash_secret(otp_code, self.config.pii_hash_salt),
                    _hash_secret(link_token, self.config.pii_hash_salt),
                    expires,
                    _utc_iso(),
                ),
            )
            conn.execute(
                "UPDATE sessions SET patient_id = ?, caller_role = 'patient', verified = 0, updated_at = ? WHERE session_id = ?",
                (patient_id, _utc_iso(), session_id),
            )
            self._insert_audit(
                conn,
                session_id,
                hosp,
                "auth",
                "verification_challenge_created",
                f"challenge={challenge_id} phone={pmask} new={is_new}",
            )
            verify_url = f"{self.config.base_url}/verify/{link_token}?session_id={session_id}"
            return {
                "challenge_id": challenge_id,
                "patient_id": patient_id,
                "phone_masked": pmask,
                "is_new_patient": is_new,
                "otp_for_oob_delivery": otp_code,
                "link_token_for_oob_delivery": link_token,
                "verify_url": verify_url,
            }

    def verify_keypad_otp(self, session_id: str, code: str) -> dict[str, Any]:
        """Verify 6-digit keypad OTP out-of-band without exposing OTP to LLM."""
        self._check_outage("db")
        session = self.get_session(session_id)
        hosp = session["hospital_id"]
        with self._tx() as conn:
            chal = conn.execute(
                """
                SELECT * FROM verification_challenges
                WHERE session_id = ? AND hospital_id = ? AND consumed = 0
                ORDER BY created_at DESC LIMIT 1
                """,
                (session_id, hosp),
            ).fetchone()
            if chal is None:
                raise AuthRequiredError("No active verification challenge for this call.")
            if datetime.fromisoformat(chal["expires_at"]) <= _utc_now():
                raise AuthRequiredError("Verification code expired. Please request a new code.")
            if chal["attempts"] >= chal["max_attempts"]:
                raise AccessDeniedError("Maximum verification attempts exceeded.")

            expected = chal["code_hash"]
            actual = _hash_secret(code.strip(), self.config.pii_hash_salt)
            if not hmac.compare_digest(expected, actual):
                attempts = chal["attempts"] + 1
                conn.execute(
                    "UPDATE verification_challenges SET attempts = ? WHERE challenge_id = ?",
                    (attempts, chal["challenge_id"]),
                )
                self._insert_audit(conn, session_id, hosp, "auth", "otp_failed", f"attempts={attempts}")
                return {"verified": False, "attempts_remaining": max(0, chal["max_attempts"] - attempts)}

            conn.execute("UPDATE verification_challenges SET consumed = 1 WHERE challenge_id = ?", (chal["challenge_id"],))
            conn.execute("UPDATE patients SET verified = 1 WHERE patient_id = ?", (chal["patient_id"],))
            conn.execute(
                """
                UPDATE sessions
                SET patient_id = ?, caller_role = 'patient', verified = 1, auth_method = 'keypad_otp', updated_at = ?
                WHERE session_id = ?
                """,
                (chal["patient_id"], _utc_iso(), session_id),
            )
            self._insert_audit(conn, session_id, hosp, "auth", "session_verified", "method=keypad_otp")
            pat = conn.execute("SELECT full_name, preferred_lang FROM patients WHERE patient_id = ?", (chal["patient_id"],)).fetchone()
            return {
                "verified": True,
                "patient_id": chal["patient_id"],
                "patient_name": pat["full_name"] if pat else "",
                "preferred_lang": pat["preferred_lang"] if pat else "en",
            }

    def verify_magic_link(self, session_id: str, token: str) -> dict[str, Any]:
        """Verify out-of-band secure link token."""
        self._check_outage("db")
        session = self.get_session(session_id)
        hosp = session["hospital_id"]
        thash = _hash_secret(token.strip(), self.config.pii_hash_salt)
        with self._tx() as conn:
            chal = conn.execute(
                """
                SELECT * FROM verification_challenges
                WHERE session_id = ? AND hospital_id = ? AND token_hash = ? AND consumed = 0
                """,
                (session_id, hosp, thash),
            ).fetchone()
            if chal is None:
                raise AuthRequiredError("Invalid or already used verification link.")
            if datetime.fromisoformat(chal["expires_at"]) <= _utc_now():
                raise AuthRequiredError("Verification link expired.")
            conn.execute("UPDATE verification_challenges SET consumed = 1 WHERE challenge_id = ?", (chal["challenge_id"],))
            conn.execute("UPDATE patients SET verified = 1 WHERE patient_id = ?", (chal["patient_id"],))
            conn.execute(
                """
                UPDATE sessions
                SET patient_id = ?, caller_role = 'patient', verified = 1, auth_method = 'secure_link', updated_at = ?
                WHERE session_id = ?
                """,
                (chal["patient_id"], _utc_iso(), session_id),
            )
            self._insert_audit(conn, session_id, hosp, "auth", "session_verified", "method=secure_link")
            pat = conn.execute("SELECT full_name, preferred_lang FROM patients WHERE patient_id = ?", (chal["patient_id"],)).fetchone()
            return {
                "verified": True,
                "patient_id": chal["patient_id"],
                "patient_name": pat["full_name"] if pat else "",
                "preferred_lang": pat["preferred_lang"] if pat else "en",
            }

    # ------------------------------------------------------------------
    # Public Availability Queries (Non-identifying)
    # ------------------------------------------------------------------
    def query_doctor_availability(
        self,
        session_id: str,
        *,
        doctor_name: str | None = None,
        department: str | None = None,
        weekday_hint: str | None = None,
        time_window: str | None = None,
    ) -> list[dict[str, Any]]:
        self._check_outage("db")
        session = self.get_session(session_id)
        hosp = session["hospital_id"]
        sql = """
            SELECT s.slot_id, d.doctor_id, d.name AS doctor_name, d.department,
                   s.starts_at_iso, s.ends_at_iso, s.fee_inr, s.status
            FROM slots s
            JOIN doctors d ON s.doctor_id = d.doctor_id
            WHERE s.hospital_id = ? AND s.status = 'available'
        """
        params: list[Any] = [hosp]
        if doctor_name:
            sql += " AND LOWER(d.name) LIKE ?"
            params.append(f"%{doctor_name.strip().lower()}%")
        if department:
            sql += " AND LOWER(d.department) LIKE ?"
            params.append(f"%{department.strip().lower()}%")
        sql += " ORDER BY s.starts_at_iso ASC LIMIT 30"

        with self._lock:
            rows = [dict(r) for r in self._conn.execute(sql, params).fetchall()]

        if weekday_hint:
            target = weekday_hint.strip().lower()
            ist_now = _utc_now().astimezone(timezone(timedelta(hours=5, minutes=30)))
            if target == "today":
                target = ist_now.strftime("%A").lower()
            elif target == "tomorrow":
                target = (ist_now + timedelta(days=1)).strftime("%A").lower()
            rows = [
                r for r in rows
                if datetime.fromisoformat(r["starts_at_iso"]).strftime("%A").lower() == target
            ]

        if time_window and rows:
            tw = time_window.strip().lower()
            if tw == "morning":
                tw_rows = [r for r in rows if datetime.fromisoformat(r["starts_at_iso"]).hour < 12]
            elif tw == "afternoon":
                tw_rows = [r for r in rows if 12 <= datetime.fromisoformat(r["starts_at_iso"]).hour < 17]
            elif tw == "evening":
                tw_rows = [r for r in rows if datetime.fromisoformat(r["starts_at_iso"]).hour >= 17]
            else:
                tw_rows = rows
            if tw_rows:
                rows = tw_rows
            else:
                # Fallback gracefully only if caller didn't get an exact window match?
                # Better: return empty so agent truthfully tells caller no evening slots exist and offers other times!
                return []

        return rows[:10]

    def get_doctor_fees(self, session_id: str, *, doctor_name: str | None = None) -> list[dict[str, Any]]:
        """Return authoritative doctor consultation fees and hospital deposit policy."""
        self._check_outage("db")
        session = self.get_session(session_id)
        hosp = session["hospital_id"]
        with self._lock:
            hosp_row = self._conn.execute(
                "SELECT payment_mode, deposit_amount_inr, currency FROM hospitals WHERE hospital_id = ?",
                (hosp,),
            ).fetchone()
            sql = "SELECT doctor_id, name, department, fee_inr FROM doctors WHERE hospital_id = ?"
            params: list[Any] = [hosp]
            if doctor_name:
                sql += " AND LOWER(name) LIKE ?"
                params.append(f"%{doctor_name.strip().lower()}%")
            docs = [dict(r) for r in self._conn.execute(sql, params).fetchall()]
        for d in docs:
            d["payment_mode"] = hosp_row["payment_mode"] if hosp_row else "deposit"
            d["deposit_amount_inr"] = hosp_row["deposit_amount_inr"] if hosp_row else 500
            d["currency"] = hosp_row["currency"] if hosp_row else "INR"
        return docs

    def query_bed_availability(
        self,
        session_id: str,
        *,
        ward_type: str | None = None,
    ) -> dict[str, Any]:
        """Query live bed availability without occupant PII, distinguishing available vs reserved and flagging stale feeds."""
        self._check_outage("beds")
        session = self.get_session(session_id)
        hosp = session["hospital_id"]
        sql = """
            SELECT bed_id, ward_type, bed_label, status, fee_inr, updated_at
            FROM beds
            WHERE hospital_id = ?
        """
        params: list[Any] = [hosp]
        if ward_type:
            sql += " AND ward_type = ?"
            params.append(ward_type.strip().lower())

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        now = _utc_now()
        stale = False
        summary: dict[str, dict[str, int]] = {}
        available_beds: list[dict[str, Any]] = []

        for r in rows:
            wt = r["ward_type"]
            bucket = summary.setdefault(wt, {"available": 0, "reserved": 0, "occupied": 0})
            if r["status"] in bucket:
                bucket[r["status"]] += 1
            updated_at = datetime.fromisoformat(r["updated_at"])
            age_sec = (now - updated_at).total_seconds()
            if age_sec > self.config.bed_stale_threshold_seconds:
                stale = True
            if r["status"] == "available":
                available_beds.append(
                    {
                        "bed_id": r["bed_id"],
                        "ward_type": wt,
                        "bed_label": r["bed_label"],
                        "fee_inr": r["fee_inr"],
                        "bookable_by_ai": wt in ALLOWED_BOOKABLE_WARDS,
                    }
                )

        return {
            "hospital_id": hosp,
            "summary_by_ward": summary,
            "available_beds": available_beds,
            "stale": stale,
            "checked_at": now.isoformat(),
        }

    # ------------------------------------------------------------------
    # Verified Patient Records, Atomic Holds, Reschedule & Cancel
    # ------------------------------------------------------------------
    def _require_verified_patient(self, session_id: str) -> dict[str, Any]:
        session = self.get_session(session_id)
        if not session["verified"] or not session["patient_id"]:
            raise AuthRequiredError("Please complete patient verification before accessing records or booking.")
        return session

    def get_patient_appointments(self, session_id: str) -> list[dict[str, Any]]:
        self._check_outage("db")
        session = self._require_verified_patient(session_id)
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT a.appointment_id, a.hospital_id, a.patient_id, a.slot_id, a.status, a.amount_inr,
                       d.name AS doctor_name, d.department, s.starts_at_iso, s.ends_at_iso
                FROM appointments a
                JOIN doctors d ON a.doctor_id = d.doctor_id
                JOIN slots s ON a.slot_id = s.slot_id
                WHERE a.patient_id = ? AND a.hospital_id = ?
                ORDER BY s.starts_at_iso ASC
                """,
                (session["patient_id"], session["hospital_id"]),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_committed_recap(self, session_id: str) -> dict[str, Any]:
        """Return ONLY committed records (never speculative/unconfirmed holds) after reconnect/re-verify."""
        session = self._require_verified_patient(session_id)
        with self._lock:
            appts = self._conn.execute(
                """
                SELECT a.appointment_id, d.name AS doctor_name, s.starts_at_iso, a.status, a.amount_inr
                FROM appointments a
                JOIN doctors d ON a.doctor_id = d.doctor_id
                JOIN slots s ON a.slot_id = s.slot_id
                WHERE a.patient_id = ? AND a.hospital_id = ? AND a.status = 'confirmed'
                ORDER BY a.updated_at DESC
                """,
                (session["patient_id"], session["hospital_id"]),
            ).fetchall()
            beds = self._conn.execute(
                """
                SELECT h.hold_id, h.resource_id AS bed_id, b.ward_type, b.bed_label, h.status
                FROM holds h
                JOIN beds b ON h.resource_id = b.bed_id
                WHERE h.patient_id = ? AND h.hospital_id = ? AND h.resource_type = 'bed' AND h.status = 'confirmed'
                ORDER BY h.created_at DESC
                """,
                (session["patient_id"], session["hospital_id"]),
            ).fetchall()
            return {
                "appointments": [dict(a) for a in appts],
                "confirmed_beds": [dict(b) for b in beds],
            }

    def claim_slot_hold(self, session_id: str, slot_id: str) -> dict[str, Any]:
        """Atomically claim an expiring hold on an appointment slot."""
        self._check_outage("db")
        session = self._require_verified_patient(session_id)
        hosp = session["hospital_id"]
        patient_id = session["patient_id"]

        with self._tx() as conn:
            slot = conn.execute(
                """
                SELECT s.*, d.name AS doctor_name, h.payment_mode, h.deposit_amount_inr, h.currency
                FROM slots s
                JOIN doctors d ON s.doctor_id = d.doctor_id
                JOIN hospitals h ON s.hospital_id = h.hospital_id
                WHERE s.slot_id = ?
                """,
                (slot_id,),
            ).fetchone()
            if slot is None:
                raise ResourceUnavailableError("That slot does not exist.")
            if slot["hospital_id"] != hosp:
                self._insert_audit(conn, session_id, hosp, patient_id, "cross_hospital_blocked", f"slot={slot_id}")
                raise AccessDeniedError("Slot belongs to a different hospital.")

            cur = conn.execute(
                "UPDATE slots SET status = 'held' WHERE slot_id = ? AND hospital_id = ? AND status = 'available'",
                (slot_id, hosp),
            )
            if cur.rowcount != 1:
                raise ResourceUnavailableError("Sorry, that slot was just claimed or booked by another caller.")

            amount = (
                0
                if slot["payment_mode"] == "none"
                else (slot["deposit_amount_inr"] if slot["payment_mode"] == "deposit" else slot["fee_inr"])
            )
            hold_id = f"hold_{uuid.uuid4().hex[:10]}"
            expires_at = (_utc_now() + timedelta(seconds=self.config.hold_ttl_seconds)).isoformat()
            conn.execute(
                """
                INSERT INTO holds (hold_id, hospital_id, session_id, patient_id, resource_type, resource_id, status, expires_at, amount_inr, currency, created_at)
                VALUES (?, ?, ?, ?, 'appointment', ?, 'held', ?, ?, ?, ?)
                """,
                (hold_id, hosp, session_id, patient_id, slot_id, expires_at, amount, slot["currency"], _utc_iso()),
            )
            self._insert_audit(conn, session_id, hosp, patient_id, "hold_claimed", f"hold={hold_id} slot={slot_id}")
            return {
                "hold_id": hold_id,
                "resource_type": "appointment",
                "resource_id": slot_id,
                "doctor_name": slot["doctor_name"],
                "starts_at_iso": slot["starts_at_iso"],
                "amount_inr": amount,
                "currency": slot["currency"],
                "payment_mode": slot["payment_mode"],
                "expires_at": expires_at,
                "status": "held",
            }

    def claim_bed_hold(self, session_id: str, bed_id: str) -> dict[str, Any]:
        """Atomically claim a planned bed hold after verifying admission order and ward rules."""
        self._check_outage("beds")
        session = self._require_verified_patient(session_id)
        hosp = session["hospital_id"]
        patient_id = session["patient_id"]

        with self._tx() as conn:
            bed = conn.execute(
                """
                SELECT b.*, h.payment_mode, h.deposit_amount_inr, h.currency
                FROM beds b
                JOIN hospitals h ON b.hospital_id = h.hospital_id
                WHERE b.bed_id = ?
                """,
                (bed_id,),
            ).fetchone()
            if bed is None:
                raise ResourceUnavailableError("That bed was not found.")
            if bed["hospital_id"] != hosp:
                self._insert_audit(conn, session_id, hosp, patient_id, "cross_hospital_blocked", f"bed={bed_id}")
                raise AccessDeniedError("Bed belongs to a different hospital.")
            if bed["ward_type"] in RESTRICTED_WARDS or bed["ward_type"] not in ALLOWED_BOOKABLE_WARDS:
                self._insert_audit(conn, session_id, hosp, patient_id, "restricted_ward_blocked", f"ward={bed['ward_type']}")
                raise PolicyViolationError(f"Ward '{bed['ward_type']}' requires direct hospital staff admission.")

            # Freshness check: refuse automatic booking on stale bed feed
            age = (_utc_now() - datetime.fromisoformat(bed["updated_at"])).total_seconds()
            if age > self.config.bed_stale_threshold_seconds:
                raise PolicyViolationError("Bed availability data is stale; please let staff confirm live bed status.")

            adm = conn.execute(
                """
                SELECT * FROM admission_orders
                WHERE hospital_id = ? AND patient_id = ? AND ward_type = ? AND status = 'active'
                LIMIT 1
                """,
                (hosp, patient_id, bed["ward_type"]),
            ).fetchone()
            if adm is None:
                self._insert_audit(conn, session_id, hosp, patient_id, "missing_admission_order", f"ward={bed['ward_type']}")
                raise PolicyViolationError("An active doctor-issued admission order is required to book a bed.")

            cur = conn.execute(
                "UPDATE beds SET status = 'reserved', updated_at = ? WHERE bed_id = ? AND hospital_id = ? AND status = 'available'",
                (_utc_iso(), bed_id, hosp),
            )
            if cur.rowcount != 1:
                raise ResourceUnavailableError("That bed is no longer available.")

            amount = (
                0
                if bed["payment_mode"] == "none"
                else (bed["deposit_amount_inr"] if bed["payment_mode"] == "deposit" else bed["fee_inr"])
            )
            hold_id = f"hold_{uuid.uuid4().hex[:10]}"
            expires_at = (_utc_now() + timedelta(seconds=self.config.hold_ttl_seconds)).isoformat()
            conn.execute(
                """
                INSERT INTO holds (hold_id, hospital_id, session_id, patient_id, resource_type, resource_id, status, expires_at, amount_inr, currency, created_at)
                VALUES (?, ?, ?, ?, 'bed', ?, 'held', ?, ?, ?, ?)
                """,
                (hold_id, hosp, session_id, patient_id, bed_id, expires_at, amount, bed["currency"], _utc_iso()),
            )
            self._insert_audit(conn, session_id, hosp, patient_id, "bed_hold_claimed", f"hold={hold_id} bed={bed_id}")
            return {
                "hold_id": hold_id,
                "resource_type": "bed",
                "resource_id": bed_id,
                "ward_type": bed["ward_type"],
                "bed_label": bed["bed_label"],
                "amount_inr": amount,
                "currency": bed["currency"],
                "payment_mode": bed["payment_mode"],
                "expires_at": expires_at,
                "status": "held",
            }

    def reschedule_appointment(
        self,
        session_id: str,
        appointment_id: str,
        new_slot_id: str,
    ) -> dict[str, Any]:
        """Atomically reschedule a verified patient's own appointment; preserves old slot on any failure."""
        self._check_outage("db")
        session = self._require_verified_patient(session_id)
        hosp = session["hospital_id"]
        patient_id = session["patient_id"]

        with self._tx() as conn:
            appt = conn.execute("SELECT * FROM appointments WHERE appointment_id = ?", (appointment_id,)).fetchone()
            if appt is None:
                raise ResourceUnavailableError("Appointment not found.")
            if appt["hospital_id"] != hosp or appt["patient_id"] != patient_id:
                self._insert_audit(conn, session_id, hosp, patient_id, "cross_access_blocked", f"appt={appointment_id}")
                raise AccessDeniedError("You are not authorized to modify that appointment.")
            if appt["status"] != "confirmed":
                raise PolicyViolationError("Only confirmed appointments can be rescheduled.")

            new_slot = conn.execute(
                "SELECT s.*, d.name AS doctor_name FROM slots s JOIN doctors d ON s.doctor_id = d.doctor_id WHERE s.slot_id = ?",
                (new_slot_id,),
            ).fetchone()
            if new_slot is None:
                raise ResourceUnavailableError("Requested new slot was not found.")
            if new_slot["hospital_id"] != hosp:
                raise AccessDeniedError("Cannot reschedule to a slot in a different hospital.")

            cur = conn.execute(
                "UPDATE slots SET status = 'booked' WHERE slot_id = ? AND hospital_id = ? AND status = 'available'",
                (new_slot_id, hosp),
            )
            if cur.rowcount != 1:
                # Transaction rolls back -> old appointment stays confirmed on old slot!
                raise ResourceUnavailableError("That new slot is no longer available. Your existing appointment has been kept.")

            old_slot_id = appt["slot_id"]
            conn.execute("UPDATE slots SET status = 'available' WHERE slot_id = ?", (old_slot_id,))
            conn.execute(
                "UPDATE appointments SET slot_id = ?, doctor_id = ?, updated_at = ? WHERE appointment_id = ?",
                (new_slot_id, new_slot["doctor_id"], _utc_iso(), appointment_id),
            )
            self._insert_audit(
                conn,
                session_id,
                hosp,
                patient_id,
                "appointment_rescheduled",
                f"appt={appointment_id} old={old_slot_id} new={new_slot_id}",
            )
            return {
                "appointment_id": appointment_id,
                "doctor_name": new_slot["doctor_name"],
                "starts_at_iso": new_slot["starts_at_iso"],
                "old_slot_id": old_slot_id,
                "new_slot_id": new_slot_id,
                "status": "confirmed",
            }

    def cancel_appointment(self, session_id: str, appointment_id: str, reason: str = "") -> dict[str, Any]:
        self._check_outage("db")
        session = self._require_verified_patient(session_id)
        hosp = session["hospital_id"]
        patient_id = session["patient_id"]

        with self._tx() as conn:
            appt = conn.execute("SELECT * FROM appointments WHERE appointment_id = ?", (appointment_id,)).fetchone()
            if appt is None:
                raise ResourceUnavailableError("Appointment not found.")
            if appt["hospital_id"] != hosp or appt["patient_id"] != patient_id:
                self._insert_audit(conn, session_id, hosp, patient_id, "cross_access_blocked", f"cancel_appt={appointment_id}")
                raise AccessDeniedError("You are not authorized to cancel that appointment.")
            if appt["status"] != "confirmed":
                raise PolicyViolationError("Appointment is already cancelled or inactive.")

            conn.execute("UPDATE appointments SET status = 'cancelled', updated_at = ? WHERE appointment_id = ?", (_utc_iso(), appointment_id))
            conn.execute("UPDATE slots SET status = 'available' WHERE slot_id = ?", (appt["slot_id"],))
            self._insert_audit(conn, session_id, hosp, patient_id, "appointment_cancelled", f"appt={appointment_id} reason={reason}")
            return {"appointment_id": appointment_id, "status": "cancelled"}

    # ------------------------------------------------------------------
    # Payments & Webhook Reconciliation
    # ------------------------------------------------------------------
    def create_payment_order(self, session_id: str, hold_id: str) -> dict[str, Any]:
        """Create a hosted payment link for a held resource, or commit directly if payment_mode == 'none'."""
        self._check_outage("payment")
        session = self._require_verified_patient(session_id)
        hosp = session["hospital_id"]
        patient_id = session["patient_id"]

        with self._tx() as conn:
            hold = conn.execute("SELECT * FROM holds WHERE hold_id = ?", (hold_id,)).fetchone()
            if hold is None:
                raise ResourceUnavailableError("Hold not found.")
            if hold["hospital_id"] != hosp or hold["patient_id"] != patient_id:
                raise AccessDeniedError("Cannot create payment for another patient or hospital hold.")
            if hold["status"] != "held":
                raise PolicyViolationError(f"Hold is in '{hold['status']}' state and cannot be paid.")

            # Check if hospital skips payment
            hosp_row = conn.execute("SELECT payment_mode FROM hospitals WHERE hospital_id = ?", (hosp,)).fetchone()
            if hosp_row and hosp_row["payment_mode"] == "none" or hold["amount_inr"] == 0:
                committed = self._commit_hold_in_tx(conn, hold, payment_id=None)
                return {"payment_required": False, "status": "confirmed", **committed}

            existing = conn.execute("SELECT * FROM payments WHERE hold_id = ?", (hold_id,)).fetchone()
            if existing is not None:
                return {
                    "payment_required": True,
                    "payment_id": existing["payment_id"],
                    "order_id": existing["order_id"],
                    "hold_id": hold_id,
                    "amount_inr": existing["amount_inr"],
                    "currency": existing["currency"],
                    "checkout_url": existing["checkout_url"],
                    "status": existing["status"],
                }

            payment_id = f"pay_{uuid.uuid4().hex[:10]}"
            order_id = f"order_{uuid.uuid4().hex[:12]}"
            checkout_url = f"{self.config.base_url}/checkout/{order_id}"
            now_iso = _utc_iso()
            conn.execute(
                """
                INSERT INTO payments (payment_id, hospital_id, session_id, hold_id, order_id, amount_inr, currency, status, checkout_url, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'link_sent', ?, ?, ?)
                """,
                (payment_id, hosp, session_id, hold_id, order_id, hold["amount_inr"], hold["currency"], checkout_url, now_iso, now_iso),
            )
            self._insert_audit(conn, session_id, hosp, "payment_service", "payment_link_created", f"order={order_id} hold={hold_id}")
            return {
                "payment_required": True,
                "payment_id": payment_id,
                "order_id": order_id,
                "hold_id": hold_id,
                "amount_inr": hold["amount_inr"],
                "currency": hold["currency"],
                "checkout_url": checkout_url,
                "status": "link_sent",
            }

    def process_payment_webhook(
        self,
        *,
        provider_event_id: str,
        event_type: str,
        order_id: str,
        amount_inr: int,
        currency: str,
        status: str,
        provider_ref: str = "",
    ) -> dict[str, Any]:
        """Idempotently verify order/amount/currency and commit booking or reconcile+refund."""
        self._check_outage("db")
        with self._tx() as conn:
            dup = conn.execute(
                "SELECT * FROM webhook_events WHERE provider_event_id = ?",
                (provider_event_id,),
            ).fetchone()
            if dup is not None:
                return {"ok": True, "duplicate": True, "outcome": dup["outcome"], "order_id": order_id}

            payment = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            if payment is None:
                conn.execute(
                    "INSERT INTO webhook_events (provider_event_id, order_id, event_type, received_at, outcome) VALUES (?, ?, ?, ?, ?)",
                    (provider_event_id, order_id, event_type, _utc_iso(), "unknown_order"),
                )
                return {"ok": False, "reason": "unknown_order", "order_id": order_id}

            hold = conn.execute("SELECT * FROM holds WHERE hold_id = ?", (payment["hold_id"],)).fetchone()
            hosp = payment["hospital_id"]
            session_id = payment["session_id"]

            # Out-of-order guard: never downgrade an already paid/committed order
            if payment["status"] == "paid":
                conn.execute(
                    "INSERT INTO webhook_events (provider_event_id, order_id, event_type, received_at, outcome) VALUES (?, ?, ?, ?, ?)",
                    (provider_event_id, order_id, event_type, _utc_iso(), "already_paid_out_of_order"),
                )
                return {
                    "ok": True,
                    "duplicate": True,
                    "outcome": "already_paid_out_of_order",
                    "session_id": session_id,
                    "hold_id": hold["hold_id"] if hold else None,
                }

            # Ignore late/non-terminal authorization if already handled, or mark failed if genuinely failed
            if status in {"failed", "cancelled"}:
                conn.execute("UPDATE payments SET status = 'failed', updated_at = ? WHERE payment_id = ?", (_utc_iso(), payment["payment_id"]))
                conn.execute(
                    "INSERT INTO webhook_events (provider_event_id, order_id, event_type, received_at, outcome) VALUES (?, ?, ?, ?, ?)",
                    (provider_event_id, order_id, event_type, _utc_iso(), "payment_failed"),
                )
                self._insert_audit(conn, session_id, hosp, "payment_webhook", "payment_failed", f"order={order_id}")
                return {"ok": True, "outcome": "payment_failed", "session_id": session_id, "hold_id": payment["hold_id"]}

            if status not in {"captured", "paid"}:
                conn.execute(
                    "INSERT INTO webhook_events (provider_event_id, order_id, event_type, received_at, outcome) VALUES (?, ?, ?, ?, ?)",
                    (provider_event_id, order_id, event_type, _utc_iso(), f"ignored_{status}"),
                )
                return {"ok": True, "outcome": f"ignored_{status}", "session_id": session_id}

            # Validate amount & currency
            if int(amount_inr) != int(payment["amount_inr"]) or currency.upper() != payment["currency"].upper():
                conn.execute(
                    "INSERT INTO webhook_events (provider_event_id, order_id, event_type, received_at, outcome) VALUES (?, ?, ?, ?, ?)",
                    (provider_event_id, order_id, event_type, _utc_iso(), "amount_or_currency_mismatch"),
                )
                self._insert_audit(
                    conn,
                    session_id,
                    hosp,
                    "payment_webhook",
                    "payment_mismatch",
                    f"order={order_id} got={amount_inr}{currency} expected={payment['amount_inr']}{payment['currency']}",
                )
                return {"ok": False, "reason": "amount_or_currency_mismatch", "session_id": session_id}

            # Check if hold is still held & unexpired
            now = _utc_now()
            hold_expired = hold is None or hold["status"] != "held" or datetime.fromisoformat(hold["expires_at"]) <= now
            if hold_expired:
                # Payment succeeded, but booking cannot commit -> reconciliation case + sandbox refund
                if hold is not None and hold["status"] == "held":
                    self._release_hold_in_tx(conn, hold, new_status="reconcile_required")
                conn.execute(
                    "UPDATE payments SET status = 'refunded', provider_ref = ?, updated_at = ? WHERE payment_id = ?",
                    (provider_ref, _utc_iso(), payment["payment_id"]),
                )
                case_id = f"rec_{uuid.uuid4().hex[:10]}"
                conn.execute(
                    """
                    INSERT INTO reconciliation_cases (case_id, hospital_id, session_id, hold_id, payment_id, reason, refund_status, created_at)
                    VALUES (?, ?, ?, ?, ?, 'hold_expired_or_unavailable', 'refunded_sandbox', ?)
                    """,
                    (case_id, hosp, session_id, payment["hold_id"], payment["payment_id"], _utc_iso()),
                )
                conn.execute(
                    "INSERT INTO webhook_events (provider_event_id, order_id, event_type, received_at, outcome) VALUES (?, ?, ?, ?, ?)",
                    (provider_event_id, order_id, event_type, _utc_iso(), "reconcile_and_refunded"),
                )
                self._insert_audit(
                    conn,
                    session_id,
                    hosp,
                    "payment_webhook",
                    "reconciliation_created",
                    f"case={case_id} hold={payment['hold_id']} refund=refunded_sandbox",
                )
                return {
                    "ok": True,
                    "outcome": "reconcile_and_refunded",
                    "case_id": case_id,
                    "session_id": session_id,
                    "hold_id": payment["hold_id"],
                }

            # Commit payment + hold + appointment/bed atomically
            try:
                committed = self._commit_hold_in_tx(conn, hold, payment_id=payment["payment_id"])
            except Exception as exc:
                conn.execute(
                    "UPDATE payments SET status = 'refunded', provider_ref = ?, updated_at = ? WHERE payment_id = ?",
                    (provider_ref, _utc_iso(), payment["payment_id"]),
                )
                case_id = f"rec_{uuid.uuid4().hex[:10]}"
                conn.execute(
                    """
                    INSERT INTO reconciliation_cases (case_id, hospital_id, session_id, hold_id, payment_id, reason, refund_status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'refunded_sandbox', ?)
                    """,
                    (case_id, hosp, session_id, hold["hold_id"], payment["payment_id"], f"commit_failed:{exc}", _utc_iso()),
                )
                conn.execute(
                    "INSERT INTO webhook_events (provider_event_id, order_id, event_type, received_at, outcome) VALUES (?, ?, ?, ?, ?)",
                    (provider_event_id, order_id, event_type, _utc_iso(), "reconcile_and_refunded"),
                )
                return {"ok": True, "outcome": "reconcile_and_refunded", "case_id": case_id, "session_id": session_id, "hold_id": hold["hold_id"]}

            conn.execute(
                "UPDATE payments SET status = 'paid', provider_ref = ?, updated_at = ? WHERE payment_id = ?",
                (provider_ref, _utc_iso(), payment["payment_id"]),
            )
            conn.execute(
                "INSERT INTO webhook_events (provider_event_id, order_id, event_type, received_at, outcome) VALUES (?, ?, ?, ?, ?)",
                (provider_event_id, order_id, event_type, _utc_iso(), "confirmed"),
            )
            self._insert_audit(
                conn,
                session_id,
                hosp,
                "payment_webhook",
                "payment_captured_and_committed",
                f"order={order_id} hold={hold['hold_id']}",
            )
            return {
                "ok": True,
                "outcome": "confirmed",
                "session_id": session_id,
                "hold_id": hold["hold_id"],
                "hospital_id": hosp,
                **committed,
            }

    def _commit_hold_in_tx(
        self,
        conn: sqlite3.Connection,
        hold: sqlite3.Row,
        *,
        payment_id: str | None,
    ) -> dict[str, Any]:
        now_iso = _utc_iso()
        hold_id = hold["hold_id"]
        hosp = hold["hospital_id"]
        patient_id = hold["patient_id"]
        resource_id = hold["resource_id"]
        conn.execute("UPDATE holds SET status = 'confirmed' WHERE hold_id = ?", (hold_id,))

        if hold["resource_type"] == "appointment":
            slot = conn.execute(
                "SELECT s.*, d.name AS doctor_name FROM slots s JOIN doctors d ON s.doctor_id = d.doctor_id WHERE s.slot_id = ?",
                (resource_id,),
            ).fetchone()
            conn.execute("UPDATE slots SET status = 'booked' WHERE slot_id = ?", (resource_id,))
            appt_id = f"apt_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO appointments (appointment_id, hospital_id, patient_id, doctor_id, slot_id, hold_id, status, amount_inr, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?)
                """,
                (appt_id, hosp, patient_id, slot["doctor_id"], resource_id, hold_id, hold["amount_inr"], now_iso, now_iso),
            )
            return {
                "resource_type": "appointment",
                "appointment_id": appt_id,
                "doctor_name": slot["doctor_name"],
                "starts_at_iso": slot["starts_at_iso"],
                "payment_id": payment_id,
            }

        bed = conn.execute("SELECT * FROM beds WHERE bed_id = ?", (resource_id,)).fetchone()
        conn.execute("UPDATE beds SET status = 'occupied', updated_at = ? WHERE bed_id = ?", (now_iso, resource_id))
        conn.execute(
            "UPDATE admission_orders SET status = 'fulfilled' WHERE hospital_id = ? AND patient_id = ? AND ward_type = ? AND status = 'active'",
            (hosp, patient_id, bed["ward_type"]),
        )
        return {
            "resource_type": "bed",
            "bed_id": resource_id,
            "ward_type": bed["ward_type"],
            "bed_label": bed["bed_label"],
            "payment_id": payment_id,
        }

    def _release_hold_in_tx(self, conn: sqlite3.Connection, hold: sqlite3.Row, *, new_status: str = "expired") -> None:
        conn.execute("UPDATE holds SET status = ? WHERE hold_id = ?", (new_status, hold["hold_id"]))
        if hold["resource_type"] == "appointment":
            conn.execute("UPDATE slots SET status = 'available' WHERE slot_id = ? AND status = 'held'", (hold["resource_id"],))
        else:
            conn.execute(
                "UPDATE beds SET status = 'available', updated_at = ? WHERE bed_id = ? AND status = 'reserved'",
                (_utc_iso(), hold["resource_id"]),
            )

    def release_expired_holds(self) -> list[dict[str, Any]]:
        now_iso = _utc_iso()
        released: list[dict[str, Any]] = []
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM holds WHERE status = 'held' AND expires_at <= ?",
                (now_iso,),
            ).fetchall()
            for hold in rows:
                self._release_hold_in_tx(conn, hold, new_status="expired")
                released.append(
                    {
                        "hold_id": hold["hold_id"],
                        "session_id": hold["session_id"],
                        "resource_type": hold["resource_type"],
                        "expires_at": hold["expires_at"],
                        "status": "expired",
                    }
                )
        return released

    # ------------------------------------------------------------------
    # Staff Actions, Handoffs & Notifications
    # ------------------------------------------------------------------
    def staff_override_bed(self, session_id: str, hold_id: str, reason: str) -> dict[str, Any]:
        """Authorized bed coordinator/admin override in matching hospital."""
        self._check_outage("db")
        session = self.get_session(session_id)
        if session["caller_role"] != "staff" or session["staff_role"] not in {"bed_coordinator", "admin"}:
            raise AccessDeniedError("Staff bed coordinator or admin role required.")
        if not reason.strip():
            raise PolicyViolationError("Override reason is required for audit.")

        with self._tx() as conn:
            hold = conn.execute("SELECT * FROM holds WHERE hold_id = ?", (hold_id,)).fetchone()
            if hold is None:
                raise ResourceUnavailableError("Hold not found.")
            if hold["hospital_id"] != session["hospital_id"]:
                raise AccessDeniedError("Staff override denied across hospitals.")
            if hold["resource_type"] != "bed":
                raise PolicyViolationError("Override applies only to bed holds.")

            self._release_hold_in_tx(conn, hold, new_status="overridden")
            self._insert_audit(
                conn,
                session_id,
                session["hospital_id"],
                session["staff_id"] or "staff",
                "staff_bed_override",
                f"hold={hold_id} reason={reason}",
            )
            return {"hold_id": hold_id, "status": "overridden", "staff_id": session["staff_id"]}

    def get_recovery_state(self, session_id: str) -> dict[str, Any]:
        """Recover committed or pending booking attempts for the verified patient across dropped calls."""
        session = self._require_verified_patient(session_id)
        pid = session["patient_id"]
        hosp = session["hospital_id"]
        with self._lock:
            unannounced_appts = [
                dict(r)
                for r in self._conn.execute(
                    """
                    SELECT a.appointment_id, d.name AS doctor_name, s.starts_at_iso, a.amount_inr, a.status, a.hold_id
                    FROM appointments a
                    JOIN doctors d ON a.doctor_id = d.doctor_id
                    JOIN slots s ON a.slot_id = s.slot_id
                    WHERE a.patient_id = ? AND a.hospital_id = ? AND a.status = 'confirmed' AND a.announced_at IS NULL
                    ORDER BY a.updated_at DESC
                    """,
                    (pid, hosp),
                ).fetchall()
            ]
            unannounced_cases = [
                dict(r)
                for r in self._conn.execute(
                    """
                    SELECT rc.case_id, rc.hold_id, rc.payment_id, rc.reason, rc.refund_status
                    FROM reconciliation_cases rc
                    JOIN holds h ON rc.hold_id = h.hold_id
                    WHERE h.patient_id = ? AND rc.hospital_id = ? AND rc.announced_at IS NULL
                    ORDER BY rc.created_at DESC
                    """,
                    (pid, hosp),
                ).fetchall()
            ]
            pending_holds = [
                dict(r)
                for r in self._conn.execute(
                    """
                    SELECT h.hold_id, h.resource_type, h.resource_id, h.expires_at, h.amount_inr,
                           p.order_id, p.checkout_url, p.status AS payment_status
                    FROM holds h
                    LEFT JOIN payments p ON p.hold_id = h.hold_id
                    WHERE h.patient_id = ? AND h.hospital_id = ? AND h.status = 'held'
                    ORDER BY h.created_at DESC LIMIT 1
                    """,
                    (pid, hosp),
                ).fetchall()
            ]
            committed = self.get_committed_recap(session_id)
        return {
            "unannounced_appointments": unannounced_appts,
            "unannounced_cases": unannounced_cases,
            "pending_attempt": pending_holds[0] if pending_holds else None,
            **committed,
        }

    def mark_announced(self, *, appointment_id: str | None = None, case_id: str | None = None) -> None:
        now_iso = _utc_iso()
        with self._tx() as conn:
            if appointment_id:
                conn.execute("UPDATE appointments SET announced_at = ? WHERE appointment_id = ? AND announced_at IS NULL", (now_iso, appointment_id))
            if case_id:
                conn.execute("UPDATE reconciliation_cases SET announced_at = ? WHERE case_id = ? AND announced_at IS NULL", (now_iso, case_id))

    def create_handoff_ringing(
        self,
        *,
        session_id: str,
        reason: str,
        urgency: str,
        summary: str,
        queue: str,
        assigned_owner: str,
    ) -> dict[str, Any]:
        session = self.get_session(session_id)
        handoff_id = f"hoff_{uuid.uuid4().hex[:10]}"
        now_iso = _utc_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO handoffs (handoff_id, hospital_id, session_id, reason, urgency, summary, status, queue, assigned_owner, ring_started_at)
                VALUES (?, ?, ?, ?, ?, ?, 'ringing', ?, ?, ?)
                """,
                (handoff_id, session["hospital_id"], session_id, reason, urgency, mask_text(summary), queue, assigned_owner, now_iso),
            )
            self._insert_audit(conn, session_id, session["hospital_id"], "handoff", "handoff_ringing", f"id={handoff_id} queue={queue}")
            return {"handoff_id": handoff_id, "status": "ringing", "queue": queue, "assigned_owner": assigned_owner}

    def finalize_handoff(
        self,
        handoff_id: str,
        *,
        status: str,
        staff_id: str | None,
        queue: str,
        assigned_owner: str,
        caller_notified_text: str,
    ) -> dict[str, Any]:
        now_iso = _utc_iso()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM handoffs WHERE handoff_id = ?", (handoff_id,)).fetchone()
            if row is None:
                raise ResourceUnavailableError("Handoff not found.")
            conn.execute(
                """
                UPDATE handoffs
                SET status = ?, staff_id = ?, queue = ?, assigned_owner = ?, caller_notified_text = ?, resolved_at = ?
                WHERE handoff_id = ?
                """,
                (status, staff_id, queue, assigned_owner, caller_notified_text, now_iso, handoff_id),
            )
            self._insert_audit(
                conn,
                row["session_id"],
                row["hospital_id"],
                staff_id or "handoff_router",
                f"handoff_{status}",
                f"id={handoff_id} owner={assigned_owner} queue={queue}",
            )
            return {
                "handoff_id": handoff_id,
                "status": status,
                "staff_id": staff_id,
                "queue": queue,
                "assigned_owner": assigned_owner,
                "caller_notified_text": caller_notified_text,
            }

    def create_handoff(
        self,
        *,
        session_id: str,
        reason: str,
        urgency: str,
        summary: str,
        status: str = "no_answer",
        staff_id: str | None = None,
        queue: str = "urgent_triage_escalation",
        assigned_owner: str = "triage_charge_nurse",
        caller_notified_text: str = "",
    ) -> dict[str, Any]:
        ring = self.create_handoff_ringing(
            session_id=session_id,
            reason=reason,
            urgency=urgency,
            summary=summary,
            queue=queue,
            assigned_owner=assigned_owner,
        )
        mapped = "staff_accepted" if status in {"connected", "staff_accepted"} else "no_answer"
        return self.finalize_handoff(
            ring["handoff_id"],
            status=mapped,
            staff_id=staff_id,
            queue=queue,
            assigned_owner=assigned_owner,
            caller_notified_text=caller_notified_text,
        )

    def list_handoffs(self, session_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if session_id:
                rows = self._conn.execute("SELECT * FROM handoffs WHERE session_id = ? ORDER BY ring_started_at DESC", (session_id,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM handoffs ORDER BY ring_started_at DESC").fetchall()
            return [dict(r) for r in rows]

    def record_judge_event(self, session_id: str, stage: str, detail: dict[str, Any]) -> None:
        session = self.get_session(session_id)
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO judge_timeline (ts, hospital_id, session_id, patient_id, stage, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
                (_utc_iso(), session["hospital_id"], session_id, session.get("patient_id"), stage, json.dumps(detail, default=str)),
            )

    def get_judge_proof(self, session_id: str) -> dict[str, Any]:
        """Return staging-only judge proof timeline, booking ref, handoff, and masked patient summary."""
        session = self.get_session(session_id)
        pid = session.get("patient_id")
        hosp = session["hospital_id"]
        with self._lock:
            if pid:
                events = [
                    {
                        "ts": r["ts"],
                        "session_id": r["session_id"],
                        "stage": r["stage"],
                        "detail": json.loads(r["detail_json"]),
                    }
                    for r in self._conn.execute(
                        "SELECT * FROM judge_timeline WHERE hospital_id = ? AND (patient_id = ? OR session_id = ?) ORDER BY id ASC",
                        (hosp, pid, session_id),
                    ).fetchall()
                ]
                pat = self._conn.execute("SELECT full_name, phone_masked FROM patients WHERE patient_id = ?", (pid,)).fetchone()
                appts = [
                    dict(r)
                    for r in self._conn.execute(
                        """
                        SELECT a.appointment_id, d.name AS doctor_name, s.starts_at_iso, a.status, a.amount_inr
                        FROM appointments a
                        JOIN doctors d ON a.doctor_id = d.doctor_id
                        JOIN slots s ON a.slot_id = s.slot_id
                        WHERE a.patient_id = ? AND a.hospital_id = ?
                        ORDER BY a.updated_at DESC
                        """,
                        (pid, hosp),
                    ).fetchall()
                ]
                cases = [
                    dict(r)
                    for r in self._conn.execute(
                        """
                        SELECT rc.case_id, rc.reason, rc.refund_status, rc.hold_id, rc.payment_id
                        FROM reconciliation_cases rc
                        JOIN holds h ON rc.hold_id = h.hold_id
                        WHERE h.patient_id = ? AND rc.hospital_id = ?
                        ORDER BY rc.created_at DESC
                        """,
                        (pid, hosp),
                    ).fetchall()
                ]
                pays = [
                    dict(r)
                    for r in self._conn.execute(
                        """
                        SELECT p.order_id, p.status, p.amount_inr, p.currency, p.hold_id
                        FROM payments p
                        JOIN holds h ON p.hold_id = h.hold_id
                        WHERE h.patient_id = ? AND p.hospital_id = ?
                        ORDER BY p.updated_at DESC
                        """,
                        (pid, hosp),
                    ).fetchall()
                ]
            else:
                events = [
                    {
                        "ts": r["ts"],
                        "session_id": r["session_id"],
                        "stage": r["stage"],
                        "detail": json.loads(r["detail_json"]),
                    }
                    for r in self._conn.execute(
                        "SELECT * FROM judge_timeline WHERE session_id = ? ORDER BY id ASC",
                        (session_id,),
                    ).fetchall()
                ]
                pat = None
                appts = []
                cases = []
                pays = []
            handoffs = self.list_handoffs(session_id)

        booking_ref = appts[0]["appointment_id"] if appts else (cases[0]["case_id"] if cases else None)
        return {
            "staging_only": True,
            "scheduling_adapter": "SIMULATED (Local SQLite Sandbox)",
            "session_id": session_id,
            "hospital_id": hosp,
            "verified": session["verified"],
            "patient_masked": {
                "full_name": pat["full_name"] if pat else None,
                "phone_masked": pat["phone_masked"] if pat else None,
            },
            "booking_ref": booking_ref,
            "appointments": appts,
            "reconciliation_cases": cases,
            "payments": pays,
            "handoffs": handoffs,
            "timeline": events,
        }

    def queue_notification(self, session_id: str, channel: str, message: str) -> dict[str, Any]:
        session = self.get_session(session_id)
        notif_id = f"ntf_{uuid.uuid4().hex[:10]}"
        with self._tx() as conn:
            pmask = "***"
            if session["patient_id"]:
                pat = conn.execute("SELECT phone_masked FROM patients WHERE patient_id = ?", (session["patient_id"],)).fetchone()
                if pat:
                    pmask = pat["phone_masked"]
            conn.execute(
                """
                INSERT INTO notifications (notif_id, hospital_id, session_id, channel, recipient_masked, message, delivered, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (notif_id, session["hospital_id"], session_id, channel, pmask, mask_text(message), _utc_iso()),
            )
            return {"notif_id": notif_id, "recipient_masked": pmask, "channel": channel, "message": message}

    def list_notifications(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notifications WHERE session_id = ? ORDER BY created_at DESC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_reconciliation_cases(self, session_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if session_id:
                rows = self._conn.execute("SELECT * FROM reconciliation_cases WHERE session_id = ?", (session_id,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM reconciliation_cases").fetchall()
            return [dict(r) for r in rows]

    def list_audits(self, session_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if session_id:
                rows = self._conn.execute("SELECT * FROM audit_log WHERE session_id = ? ORDER BY id ASC", (session_id,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM audit_log ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

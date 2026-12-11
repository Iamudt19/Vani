from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any
import uuid

from .config import BackendSettings
from .masking import mask_payload, mask_phone
from .models import (
    AdmissionOrder,
    Appointment,
    AuditEntry,
    Bed,
    Doctor,
    Hold,
    Patient,
    Payment,
    Prescription,
    ResourceType,
    SessionRecord,
    Slot,
)
from .seed import apply_seed_sqlite

_SQLITE_SCHEMA_PATH = Path(__file__).with_name("sqlite_schema.sql")


def _normalize_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10:
        return f"+91{digits}"
    if len(digits) == 12 and digits.startswith("91"):
        return f"+{digits}"
    if phone.startswith("+"):
        return f"+{digits}"
    return digits


class DatabaseRepository:
    """Async repository supporting local SQLite (default) and optional Postgres/Supabase."""

    def __init__(
        self,
        settings: BackendSettings | None = None,
        *,
        reference_date: date | None = None,
    ) -> None:
        self.settings = settings or BackendSettings.from_env()
        self._reference_date = reference_date
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._conn = self._init_sqlite(self.settings.sqlite_path)

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def _init_sqlite(self, path: str) -> sqlite3.Connection:
        conn = sqlite3.connect(path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        schema_sql = _SQLITE_SCHEMA_PATH.read_text(encoding="utf-8")
        conn.executescript(schema_sql)
        apply_seed_sqlite(conn, reference_date=self._reference_date)
        return conn

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------
    # Sessions & Audit
    # ------------------------------------------------------------------

    async def get_or_create_session(self, session_id: str, lang: str = "en") -> SessionRecord:
        async with self._get_lock():
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is not None:
                return self._row_to_session(row)

            now = time.time()
            self._conn.execute(
                """
                INSERT INTO sessions (
                    session_id, state, lang, patient_id, verified,
                    dob_attempts, otp_attempts, pending_otp, otp_expires_at,
                    active_hold_id, collected_fields_json, stashed_tasks_json,
                    turns_json, updated_at
                ) VALUES (?, 'GREETING', ?, NULL, 0, 0, 0, NULL, NULL, NULL, '{}', '[]', '[]', ?)
                """,
                (session_id, lang, now),
            )
            self._conn.commit()
            return SessionRecord(session_id=session_id, state="GREETING", lang=lang, updated_at=now)

    async def get_session(self, session_id: str) -> SessionRecord | None:
        async with self._get_lock():
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            return self._row_to_session(row) if row is not None else None

    async def save_session(self, session: SessionRecord) -> None:
        async with self._get_lock():
            session.updated_at = time.time()
            self._conn.execute(
                """
                UPDATE sessions SET
                    state = ?,
                    lang = ?,
                    patient_id = ?,
                    verified = ?,
                    dob_attempts = ?,
                    otp_attempts = ?,
                    pending_otp = ?,
                    otp_expires_at = ?,
                    active_hold_id = ?,
                    collected_fields_json = ?,
                    stashed_tasks_json = ?,
                    turns_json = ?,
                    updated_at = ?
                WHERE session_id = ?
                """,
                (
                    session.state,
                    session.lang,
                    session.patient_id,
                    1 if session.verified else 0,
                    session.dob_attempts,
                    session.otp_attempts,
                    session.pending_otp,
                    session.otp_expires_at,
                    session.active_hold_id,
                    json.dumps(session.collected_fields),
                    json.dumps(session.stashed_tasks),
                    json.dumps(session.turns[-20:]),
                    session.updated_at,
                    session.session_id,
                ),
            )
            self._conn.commit()

    async def add_audit(self, session_id: str, actor: str, action: str, detail: Any) -> AuditEntry:
        async with self._get_lock():
            entry = AuditEntry(
                id=f"aud_{uuid.uuid4().hex[:12]}",
                session_id=session_id,
                actor=actor,
                action=action,
                detail_masked=str(mask_payload(detail)) if not isinstance(detail, str) else str(mask_payload({"detail": detail})["detail"]),
                created_at=time.time(),
            )
            self._conn.execute(
                "INSERT INTO audit_log (id, session_id, actor, action, detail_masked, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (entry.id, entry.session_id, entry.actor, entry.action, entry.detail_masked, entry.created_at),
            )
            self._conn.commit()
            return entry

    async def list_audit(self, session_id: str | None = None) -> list[AuditEntry]:
        async with self._get_lock():
            if session_id:
                rows = self._conn.execute(
                    "SELECT * FROM audit_log WHERE session_id = ? ORDER BY created_at ASC", (session_id,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM audit_log ORDER BY created_at ASC").fetchall()
            return [
                AuditEntry(
                    id=r["id"],
                    session_id=r["session_id"],
                    actor=r["actor"],
                    action=r["action"],
                    detail_masked=r["detail_masked"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    async def add_mock_message(self, session_id: str, channel: str, recipient: str, body: str) -> dict[str, Any]:
        async with self._get_lock():
            msg_id = f"msg_{uuid.uuid4().hex[:10]}"
            ts = time.time()
            masked = mask_phone(recipient) if "@" not in recipient else str(mask_payload({"email": recipient})["email"])
            self._conn.execute(
                "INSERT INTO mock_messages (id, session_id, channel, recipient_masked, body, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (msg_id, session_id, channel, masked, body, ts),
            )
            self._conn.commit()
            return {
                "id": msg_id,
                "session_id": session_id,
                "channel": channel,
                "recipient_masked": masked,
                "body": body,
                "created_at": ts,
            }

    async def list_mock_messages(self, session_id: str, channel: str | None = None) -> list[dict[str, Any]]:
        async with self._get_lock():
            if channel:
                rows = self._conn.execute(
                    "SELECT * FROM mock_messages WHERE session_id = ? AND channel = ? ORDER BY created_at ASC",
                    (session_id, channel),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM mock_messages WHERE session_id = ? ORDER BY created_at ASC",
                    (session_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Patients, Doctors, Availability, Admission Orders, Pharmacy
    # ------------------------------------------------------------------

    async def find_patient_by_phone(self, phone: str) -> Patient | None:
        norm = _normalize_phone(phone)
        async with self._get_lock():
            row = self._conn.execute(
                "SELECT * FROM patients WHERE phone = ?", (norm,)
            ).fetchone()
            return self._row_to_patient(row) if row is not None else None

    async def get_patient_by_id(self, patient_id: str) -> Patient | None:
        async with self._get_lock():
            row = self._conn.execute(
                "SELECT * FROM patients WHERE id = ?", (patient_id,)
            ).fetchone()
            return self._row_to_patient(row) if row is not None else None

    async def create_patient(
        self,
        *,
        full_name: str,
        phone: str,
        dob: str,
        email: str = "",
        preferred_lang: str = "en",
    ) -> Patient:
        norm_phone = _normalize_phone(phone)
        async with self._get_lock():
            existing = self._conn.execute(
                "SELECT * FROM patients WHERE phone = ?", (norm_phone,)
            ).fetchone()
            if existing is not None:
                return self._row_to_patient(existing)

            pat = Patient(
                id=f"pat_{uuid.uuid4().hex[:10]}",
                full_name=full_name.strip(),
                phone=norm_phone,
                dob=dob.strip(),
                email=email.strip(),
                preferred_lang=preferred_lang,
                mrn=f"MRN-{uuid.uuid4().hex[:5].upper()}",
                is_new_registration=True,
                created_at=time.time(),
            )
            self._conn.execute(
                """
                INSERT INTO patients (id, full_name, phone, dob, email, preferred_lang, mrn, is_new_registration, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    pat.id,
                    pat.full_name,
                    pat.phone,
                    pat.dob,
                    pat.email,
                    pat.preferred_lang,
                    pat.mrn,
                    pat.created_at,
                ),
            )
            self._conn.commit()
            return pat

    async def list_doctors(self, department: str | None = None) -> list[Doctor]:
        async with self._get_lock():
            sql = """
                SELECT d.* FROM doctors d
                JOIN departments dep ON d.department_id = dep.id
            """
            params: tuple[Any, ...] = ()
            if department:
                sql += " WHERE LOWER(dep.name) LIKE ? OR LOWER(d.specialization) LIKE ?"
                like = f"%{department.strip().lower()}%"
                params = (like, like)
            rows = self._conn.execute(sql, params).fetchall()
            return [
                Doctor(
                    id=r["id"],
                    name=r["name"],
                    department_id=r["department_id"],
                    specialization=r["specialization"],
                    consultation_fee_inr=r["consultation_fee_inr"],
                    languages=tuple(json.loads(r["languages_json"])),
                )
                for r in rows
            ]

    async def check_doctor_availability(
        self,
        *,
        department: str | None = None,
        doctor_name: str | None = None,
        slot_date: str | None = None,
        only_available: bool = True,
    ) -> list[Slot]:
        async with self._get_lock():
            sql = """
                SELECT s.*, d.name AS doctor_name, d.consultation_fee_inr AS fee_inr, dep.name AS department_name
                FROM slots s
                JOIN doctors d ON s.doctor_id = d.id
                JOIN departments dep ON s.department_id = dep.id
                WHERE 1=1
            """
            params: list[Any] = []
            if only_available:
                sql += " AND s.status = 'available'"
            if department:
                sql += " AND (LOWER(dep.name) LIKE ? OR LOWER(d.specialization) LIKE ?)"
                like = f"%{department.strip().lower()}%"
                params.extend([like, like])
            if doctor_name:
                sql += " AND LOWER(d.name) LIKE ?"
                params.append(f"%{doctor_name.strip().lower()}%")
            if slot_date:
                sql += " AND s.slot_date = ?"
                params.append(slot_date.strip())
            sql += " ORDER BY s.slot_date ASC, s.start_time ASC"
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_slot(r) for r in rows]

    async def get_slot(self, slot_id: str) -> Slot | None:
        async with self._get_lock():
            row = self._conn.execute(
                """
                SELECT s.*, d.name AS doctor_name, d.consultation_fee_inr AS fee_inr, dep.name AS department_name
                FROM slots s
                JOIN doctors d ON s.doctor_id = d.id
                JOIN departments dep ON s.department_id = dep.id
                WHERE s.id = ?
                """,
                (slot_id,),
            ).fetchone()
            return self._row_to_slot(row) if row is not None else None

    async def check_bed_availability(
        self,
        *,
        ward_type: str | None = None,
        include_human_only: bool = True,
    ) -> list[Bed]:
        async with self._get_lock():
            sql = """
                SELECT b.*, w.name AS ward_name, w.daily_rate_inr, w.human_only
                FROM beds b
                JOIN wards w ON b.ward_id = w.id
                WHERE b.status = 'available'
            """
            params: list[Any] = []
            if ward_type:
                sql += " AND LOWER(b.ward_type) = ?"
                params.append(ward_type.strip().lower().replace("-", "_").replace(" ", "_"))
            if not include_human_only:
                sql += " AND w.human_only = 0"
            sql += " ORDER BY w.daily_rate_inr ASC, b.bed_number ASC"
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_bed(r) for r in rows]

    async def get_bed(self, bed_id: str) -> Bed | None:
        async with self._get_lock():
            row = self._conn.execute(
                """
                SELECT b.*, w.name AS ward_name, w.daily_rate_inr, w.human_only
                FROM beds b
                JOIN wards w ON b.ward_id = w.id
                WHERE b.id = ?
                """,
                (bed_id,),
            ).fetchone()
            return self._row_to_bed(row) if row is not None else None

    async def get_active_admission_orders(self, patient_id: str) -> list[AdmissionOrder]:
        async with self._get_lock():
            rows = self._conn.execute(
                "SELECT * FROM admission_orders WHERE patient_id = ? AND status = 'active'",
                (patient_id,),
            ).fetchall()
            return [
                AdmissionOrder(
                    id=r["id"],
                    patient_id=r["patient_id"],
                    doctor_id=r["doctor_id"],
                    procedure_name=r["procedure_name"],
                    recommended_ward_type=r["recommended_ward_type"],
                    urgency=r["urgency"],
                    status=r["status"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    async def list_prescriptions(
        self,
        patient_id: str,
        *,
        prescription_id: str | None = None,
        medication_name: str | None = None,
    ) -> list[Prescription]:
        async with self._get_lock():
            sql = "SELECT * FROM prescriptions WHERE patient_id = ?"
            params: list[Any] = [patient_id]
            if prescription_id:
                sql += " AND id = ?"
                params.append(prescription_id)
            if medication_name:
                sql += " AND LOWER(medication_name) LIKE ?"
                params.append(f"%{medication_name.strip().lower()}%")
            rows = self._conn.execute(sql, params).fetchall()
            return [
                Prescription(
                    id=r["id"],
                    patient_id=r["patient_id"],
                    doctor_id=r["doctor_id"],
                    medication_name=r["medication_name"],
                    refill_status=r["refill_status"],
                    refills_remaining=r["refills_remaining"],
                    pharmacy_note=r["pharmacy_note"],
                )
                for r in rows
            ]

    async def list_appointments(self, patient_id: str, status: str | None = "confirmed") -> list[Appointment]:
        async with self._get_lock():
            sql = "SELECT * FROM appointments WHERE patient_id = ?"
            params: list[Any] = [patient_id]
            if status:
                sql += " AND status = ?"
                params.append(status)
            sql += " ORDER BY created_at DESC"
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_appointment(r) for r in rows]

    # ------------------------------------------------------------------
    # Atomic Holds, Payments, Reschedule, Cancel, Expiry
    # ------------------------------------------------------------------

    async def create_hold_atomic(
        self,
        *,
        session_id: str,
        patient_id: str,
        resource_type: ResourceType,
        resource_id: str,
        ttl_seconds: int,
    ) -> Hold:
        now = time.time()
        expires_at = now + ttl_seconds
        hold_id = f"hold_{uuid.uuid4().hex[:10]}"
        async with self._get_lock():
            table = "slots" if resource_type == "slot" else "beds"
            cur = self._conn.execute(
                f"UPDATE {table} SET status = 'held' WHERE id = ? AND status = 'available'",
                (resource_id,),
            )
            if cur.rowcount != 1:
                self._conn.rollback()
                raise ValueError(f"{resource_type}_unavailable:{resource_id}")

            self._conn.execute(
                """
                INSERT INTO holds (id, session_id, patient_id, resource_type, resource_id, status, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, 'held', ?, ?)
                """,
                (hold_id, session_id, patient_id, resource_type, resource_id, expires_at, now),
            )
            self._conn.execute(
                "UPDATE sessions SET active_hold_id = ?, updated_at = ? WHERE session_id = ?",
                (hold_id, now, session_id),
            )
            self._conn.commit()
            return Hold(
                id=hold_id,
                session_id=session_id,
                patient_id=patient_id,
                resource_type=resource_type,
                resource_id=resource_id,
                status="held",
                expires_at=expires_at,
                created_at=now,
            )

    async def get_hold(self, hold_id: str) -> Hold | None:
        async with self._get_lock():
            row = self._conn.execute("SELECT * FROM holds WHERE id = ?", (hold_id,)).fetchone()
            return self._row_to_hold(row) if row is not None else None

    async def create_payment_record(
        self,
        *,
        hold_id: str,
        session_id: str,
        patient_id: str,
        resource_type: ResourceType,
        amount_inr: int,
        mode: str,
        payment_link_id: str,
        payment_link_url: str,
    ) -> Payment:
        now = time.time()
        payment = Payment(
            id=f"pay_{uuid.uuid4().hex[:10]}",
            hold_id=hold_id,
            session_id=session_id,
            patient_id=patient_id,
            resource_type=resource_type,
            amount_inr=amount_inr,
            mode=mode,
            status="pending",
            payment_link_id=payment_link_id,
            payment_link_url=payment_link_url,
            created_at=now,
        )
        async with self._get_lock():
            self._conn.execute(
                """
                INSERT INTO payments (
                    id, hold_id, session_id, patient_id, resource_type,
                    amount_inr, mode, status, payment_link_id, payment_link_url,
                    provider_payment_id, created_at, paid_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, '', ?, NULL)
                """,
                (
                    payment.id,
                    payment.hold_id,
                    payment.session_id,
                    payment.patient_id,
                    payment.resource_type,
                    payment.amount_inr,
                    payment.mode,
                    payment.payment_link_id,
                    payment.payment_link_url,
                    payment.created_at,
                ),
            )
            self._conn.commit()
        return payment

    async def confirm_payment_atomic(
        self,
        *,
        session_id: str | None = None,
        hold_id: str | None = None,
        payment_id: str | None = None,
        payment_link_id: str | None = None,
        provider_payment_id: str = "sim_pay_001",
    ) -> tuple[Hold, Appointment, Payment | None]:
        now = time.time()
        async with self._get_lock():
            pay_row = None
            if payment_id:
                pay_row = self._conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
            elif payment_link_id:
                pay_row = self._conn.execute(
                    "SELECT * FROM payments WHERE payment_link_id = ?", (payment_link_id,)
                ).fetchone()
            elif hold_id:
                pay_row = self._conn.execute(
                    "SELECT * FROM payments WHERE hold_id = ? ORDER BY created_at DESC LIMIT 1", (hold_id,)
                ).fetchone()
            elif session_id:
                pay_row = self._conn.execute(
                    "SELECT * FROM payments WHERE session_id = ? ORDER BY created_at DESC LIMIT 1", (session_id,)
                ).fetchone()

            resolved_hold_id = hold_id or (pay_row["hold_id"] if pay_row is not None else None)
            if not resolved_hold_id and session_id:
                sess_row = self._conn.execute(
                    "SELECT active_hold_id FROM sessions WHERE session_id = ?", (session_id,)
                ).fetchone()
                resolved_hold_id = sess_row["active_hold_id"] if sess_row else None

            if not resolved_hold_id:
                raise ValueError("hold_not_found")

            hold_row = self._conn.execute("SELECT * FROM holds WHERE id = ?", (resolved_hold_id,)).fetchone()
            if hold_row is None:
                raise ValueError("hold_not_found")
            if hold_row["status"] == "confirmed":
                apt_row = self._conn.execute(
                    "SELECT * FROM appointments WHERE resource_type = ? AND resource_id = ? AND patient_id = ? ORDER BY created_at DESC LIMIT 1",
                    (hold_row["resource_type"], hold_row["resource_id"], hold_row["patient_id"]),
                ).fetchone()
                return (
                    self._row_to_hold(hold_row),
                    self._row_to_appointment(apt_row),
                    self._row_to_payment(pay_row) if pay_row is not None else None,
                )
            if hold_row["status"] != "held":
                raise ValueError(f"hold_not_active:{hold_row['status']}")
            if hold_row["expires_at"] < now:
                raise ValueError("hold_expired")

            self._conn.execute("UPDATE holds SET status = 'confirmed' WHERE id = ?", (resolved_hold_id,))
            if hold_row["resource_type"] == "slot":
                self._conn.execute(
                    "UPDATE slots SET status = 'booked' WHERE id = ?", (hold_row["resource_id"],)
                )
                slot_row = self._conn.execute(
                    "SELECT * FROM slots WHERE id = ?", (hold_row["resource_id"],)
                ).fetchone()
                doctor_id = slot_row["doctor_id"] if slot_row else None
                department_id = slot_row["department_id"] if slot_row else None
                scheduled_at = f"{slot_row['slot_date']} {slot_row['start_time']}" if slot_row else ""
            else:
                self._conn.execute(
                    "UPDATE beds SET status = 'occupied' WHERE id = ?", (hold_row["resource_id"],)
                )
                doctor_id = None
                department_id = None
                scheduled_at = "Inpatient Admission"

            apt_id = f"apt_{uuid.uuid4().hex[:10]}"
            self._conn.execute(
                """
                INSERT INTO appointments (
                    id, patient_id, resource_type, resource_id, doctor_id,
                    department_id, scheduled_at, status, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'confirmed', '', ?, ?)
                """,
                (
                    apt_id,
                    hold_row["patient_id"],
                    hold_row["resource_type"],
                    hold_row["resource_id"],
                    doctor_id,
                    department_id,
                    scheduled_at,
                    now,
                    now,
                ),
            )

            updated_payment: Payment | None = None
            if pay_row is not None:
                self._conn.execute(
                    "UPDATE payments SET status = 'paid', provider_payment_id = ?, paid_at = ? WHERE id = ?",
                    (provider_payment_id, now, pay_row["id"]),
                )
                refreshed_pay = self._conn.execute("SELECT * FROM payments WHERE id = ?", (pay_row["id"],)).fetchone()
                updated_payment = self._row_to_payment(refreshed_pay)

            self._conn.commit()
            refreshed_hold = self._conn.execute("SELECT * FROM holds WHERE id = ?", (resolved_hold_id,)).fetchone()
            refreshed_apt = self._conn.execute("SELECT * FROM appointments WHERE id = ?", (apt_id,)).fetchone()
            return (
                self._row_to_hold(refreshed_hold),
                self._row_to_appointment(refreshed_apt),
                updated_payment,
            )

    async def reschedule_appointment_atomic(
        self,
        *,
        appointment_id: str,
        patient_id: str,
        new_slot_id: str,
    ) -> Appointment:
        now = time.time()
        async with self._get_lock():
            apt = self._conn.execute(
                "SELECT * FROM appointments WHERE id = ? AND patient_id = ?",
                (appointment_id, patient_id),
            ).fetchone()
            if apt is None:
                raise ValueError("appointment_not_found")
            if apt["status"] == "cancelled":
                raise ValueError("appointment_cancelled")
            if apt["resource_type"] != "slot":
                raise ValueError("only_slot_appointments_can_reschedule")

            new_slot = self._conn.execute("SELECT * FROM slots WHERE id = ?", (new_slot_id,)).fetchone()
            if new_slot is None or new_slot["status"] != "available":
                raise ValueError(f"slot_unavailable:{new_slot_id}")

            old_slot_id = apt["resource_id"]
            self._conn.execute("UPDATE slots SET status = 'available' WHERE id = ?", (old_slot_id,))
            self._conn.execute("UPDATE slots SET status = 'booked' WHERE id = ?", (new_slot_id,))
            scheduled_at = f"{new_slot['slot_date']} {new_slot['start_time']}"
            self._conn.execute(
                """
                UPDATE appointments
                SET resource_id = ?, doctor_id = ?, department_id = ?, scheduled_at = ?, status = 'confirmed', updated_at = ?
                WHERE id = ?
                """,
                (new_slot_id, new_slot["doctor_id"], new_slot["department_id"], scheduled_at, now, appointment_id),
            )
            self._conn.commit()
            refreshed = self._conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
            return self._row_to_appointment(refreshed)

    async def cancel_appointment_atomic(
        self,
        *,
        appointment_id: str,
        patient_id: str,
        reason: str = "",
    ) -> Appointment:
        now = time.time()
        async with self._get_lock():
            apt = self._conn.execute(
                "SELECT * FROM appointments WHERE id = ? AND patient_id = ?",
                (appointment_id, patient_id),
            ).fetchone()
            if apt is None:
                raise ValueError("appointment_not_found")
            if apt["status"] == "cancelled":
                return self._row_to_appointment(apt)

            if apt["resource_type"] == "slot":
                self._conn.execute("UPDATE slots SET status = 'available' WHERE id = ?", (apt["resource_id"],))
            else:
                self._conn.execute("UPDATE beds SET status = 'available' WHERE id = ?", (apt["resource_id"],))

            self._conn.execute(
                "UPDATE appointments SET status = 'cancelled', notes = ?, updated_at = ? WHERE id = ?",
                (reason, now, appointment_id),
            )
            self._conn.commit()
            refreshed = self._conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
            return self._row_to_appointment(refreshed)

    async def release_expired_holds(self, now_ts: float | None = None) -> list[Hold]:
        now = now_ts if now_ts is not None else time.time()
        async with self._get_lock():
            rows = self._conn.execute(
                "SELECT * FROM holds WHERE status = 'held' AND expires_at <= ?",
                (now,),
            ).fetchall()
            if not rows:
                return []

            released: list[Hold] = []
            for r in rows:
                self._conn.execute("UPDATE holds SET status = 'expired' WHERE id = ?", (r["id"],))
                table = "slots" if r["resource_type"] == "slot" else "beds"
                self._conn.execute(
                    f"UPDATE {table} SET status = 'available' WHERE id = ? AND status = 'held'",
                    (r["resource_id"],),
                )
                released.append(
                    Hold(
                        id=r["id"],
                        session_id=r["session_id"],
                        patient_id=r["patient_id"],
                        resource_type=r["resource_type"],
                        resource_id=r["resource_id"],
                        status="expired",
                        expires_at=r["expires_at"],
                        created_at=r["created_at"],
                    )
                )
            self._conn.commit()
            return released

    async def override_bed_hold_atomic(self, *, hold_id: str) -> Hold:
        async with self._get_lock():
            row = self._conn.execute("SELECT * FROM holds WHERE id = ?", (hold_id,)).fetchone()
            if row is None:
                raise ValueError("hold_not_found")
            if row["resource_type"] != "bed":
                raise ValueError("not_a_bed_hold")
            self._conn.execute("UPDATE holds SET status = 'overridden' WHERE id = ?", (hold_id,))
            self._conn.execute("UPDATE beds SET status = 'available' WHERE id = ?", (row["resource_id"],))
            self._conn.execute(
                "UPDATE appointments SET status = 'cancelled', notes = 'Overridden by staff' WHERE resource_type = 'bed' AND resource_id = ? AND patient_id = ?",
                (row["resource_id"], row["patient_id"]),
            )
            self._conn.commit()
            refreshed = self._conn.execute("SELECT * FROM holds WHERE id = ?", (hold_id,)).fetchone()
            return self._row_to_hold(refreshed)

    # ------------------------------------------------------------------
    # Row mappers
    # ------------------------------------------------------------------

    def _row_to_session(self, r: sqlite3.Row) -> SessionRecord:
        return SessionRecord(
            session_id=r["session_id"],
            state=r["state"],
            lang=r["lang"],
            patient_id=r["patient_id"],
            verified=bool(r["verified"]),
            dob_attempts=r["dob_attempts"],
            otp_attempts=r["otp_attempts"],
            pending_otp=r["pending_otp"],
            otp_expires_at=r["otp_expires_at"],
            active_hold_id=r["active_hold_id"],
            collected_fields=json.loads(r["collected_fields_json"] or "{}"),
            stashed_tasks=json.loads(r["stashed_tasks_json"] or "[]"),
            turns=json.loads(r["turns_json"] or "[]"),
            updated_at=r["updated_at"],
        )

    def _row_to_patient(self, r: sqlite3.Row) -> Patient:
        return Patient(
            id=r["id"],
            full_name=r["full_name"],
            phone=r["phone"],
            dob=r["dob"],
            email=r["email"],
            preferred_lang=r["preferred_lang"],
            mrn=r["mrn"],
            is_new_registration=bool(r["is_new_registration"]),
            created_at=r["created_at"],
        )

    def _row_to_slot(self, r: sqlite3.Row) -> Slot:
        return Slot(
            id=r["id"],
            doctor_id=r["doctor_id"],
            department_id=r["department_id"],
            slot_date=r["slot_date"],
            start_time=r["start_time"],
            end_time=r["end_time"],
            status=r["status"],
            doctor_name=r["doctor_name"],
            department_name=r["department_name"],
            fee_inr=r["fee_inr"],
        )

    def _row_to_bed(self, r: sqlite3.Row) -> Bed:
        return Bed(
            id=r["id"],
            ward_id=r["ward_id"],
            bed_number=r["bed_number"],
            ward_type=r["ward_type"],
            status=r["status"],
            ward_name=r["ward_name"],
            daily_rate_inr=r["daily_rate_inr"],
            human_only=bool(r["human_only"]),
        )

    def _row_to_hold(self, r: sqlite3.Row) -> Hold:
        return Hold(
            id=r["id"],
            session_id=r["session_id"],
            patient_id=r["patient_id"],
            resource_type=r["resource_type"],
            resource_id=r["resource_id"],
            status=r["status"],
            expires_at=r["expires_at"],
            created_at=r["created_at"],
        )

    def _row_to_appointment(self, r: sqlite3.Row) -> Appointment:
        return Appointment(
            id=r["id"],
            patient_id=r["patient_id"],
            resource_type=r["resource_type"],
            resource_id=r["resource_id"],
            doctor_id=r["doctor_id"],
            department_id=r["department_id"],
            scheduled_at=r["scheduled_at"],
            status=r["status"],
            notes=r["notes"],
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def _row_to_payment(self, r: sqlite3.Row) -> Payment:
        return Payment(
            id=r["id"],
            hold_id=r["hold_id"],
            session_id=r["session_id"],
            patient_id=r["patient_id"],
            resource_type=r["resource_type"],
            amount_inr=r["amount_inr"],
            mode=r["mode"],
            status=r["status"],
            payment_link_id=r["payment_link_id"],
            payment_link_url=r["payment_link_url"],
            provider_payment_id=r["provider_payment_id"],
            created_at=r["created_at"],
            paid_at=r["paid_at"],
        )

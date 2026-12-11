"""Idempotent deterministic seed data for Cassette Hospital dev & E2E verification."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from .config import HospitalConfig, hash_phone, mask_phone


def _next_weekday(base: datetime, target_weekday: int) -> datetime:
    """Return the next calendar date >= tomorrow matching Python weekday (0=Mon..6=Sun)."""
    days_ahead = (target_weekday - base.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return base + timedelta(days=days_ahead)


def seed_database(conn: sqlite3.Connection, config: HospitalConfig) -> None:
    """Populate hospitals, doctors, slots (including Thursday & Friday), beds, patients, orders, and staff."""
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    ist_now = now.astimezone(timezone(timedelta(hours=5, minutes=30)))
    tomorrow = ist_now + timedelta(days=1)
    day_after = ist_now + timedelta(days=2)
    next_thu = _next_weekday(ist_now, 3)  # Thursday
    next_fri = _next_weekday(ist_now, 4)  # Friday
    next_sat = _next_weekday(ist_now, 5)  # Saturday

    def slot_iso(base_day: datetime, hour: int, minute: int = 0) -> tuple[str, str]:
        start = base_day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        end = start + timedelta(minutes=30)
        return start.isoformat(), end.isoformat()

    with conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO hospitals (hospital_id, name, timezone, payment_mode, deposit_amount_inr, currency)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                ("hosp_main", "Cassette Hospital Main", "Asia/Kolkata", config.payment_mode, config.deposit_amount_inr, "INR"),
                ("hosp_north", "Cassette Hospital North", "Asia/Kolkata", "full", 800, "INR"),
            ],
        )

        conn.executemany(
            """
            INSERT OR IGNORE INTO doctors (doctor_id, hospital_id, name, department, fee_inr)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                ("doc_sharma", "hosp_main", "Dr. Sharma", "Cardiology", 800),
                ("doc_patel", "hosp_main", "Dr. Patel", "General Medicine", 600),
                ("doc_verma", "hosp_main", "Dr. Verma", "Pediatrics", 700),
                ("doc_rao", "hosp_main", "Dr. Rao", "Orthopedics", 900),
                ("doc_rao_north", "hosp_north", "Dr. Rao", "Orthopedics", 900),
            ],
        )

        thu_10_s, thu_10_e = slot_iso(next_thu, 10, 0)
        fri_10_s, fri_10_e = slot_iso(next_fri, 10, 0)
        fri_16_s, fri_16_e = slot_iso(next_fri, 16, 0)
        rao_fri_17_s, rao_fri_17_e = slot_iso(next_fri, 17, 30)
        rao_sat_11_s, rao_sat_11_e = slot_iso(next_sat, 11, 0)
        rao_sat_17_s, rao_sat_17_e = slot_iso(next_sat, 17, 0)
        s3_start, s3_end = slot_iso(tomorrow, 11, 0)
        s4_start, s4_end = slot_iso(day_after, 10, 30)
        s5_start, s5_end = slot_iso(tomorrow, 15, 0)
        s_north_start, s_north_end = slot_iso(tomorrow, 12, 0)
        s_north2_start, s_north2_end = slot_iso(tomorrow, 14, 0)

        conn.executemany(
            """
            INSERT OR IGNORE INTO slots (slot_id, hospital_id, doctor_id, starts_at_iso, ends_at_iso, status, fee_inr)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("slot_sharma_10am", "hosp_main", "doc_sharma", thu_10_s, thu_10_e, "available", 800),
                ("slot_sharma_fri_10am", "hosp_main", "doc_sharma", fri_10_s, fri_10_e, "available", 800),
                ("slot_sharma_4pm", "hosp_main", "doc_sharma", fri_16_s, fri_16_e, "available", 800),
                ("slot_rao_fri_530pm", "hosp_main", "doc_rao", rao_fri_17_s, rao_fri_17_e, "available", 900),
                ("slot_rao_sat_11am", "hosp_main", "doc_rao", rao_sat_11_s, rao_sat_11_e, "available", 900),
                ("slot_rao_sat_5pm", "hosp_main", "doc_rao", rao_sat_17_s, rao_sat_17_e, "available", 900),
                ("slot_sharma_booked_rajesh", "hosp_main", "doc_sharma", s5_start, s5_end, "booked", 800),
                ("slot_patel_11am", "hosp_main", "doc_patel", s3_start, s3_end, "available", 600),
                ("slot_verma_1030am", "hosp_main", "doc_verma", s4_start, s4_end, "available", 700),
                ("slot_rao_north_12pm", "hosp_north", "doc_rao_north", s_north_start, s_north_end, "booked", 900),
                ("slot_rao_north_2pm", "hosp_north", "doc_rao_north", s_north2_start, s_north2_end, "available", 900),
            ],
        )

        conn.executemany(
            """
            INSERT OR IGNORE INTO beds (bed_id, hospital_id, ward_type, bed_label, status, fee_inr, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("bed_gen_101", "hosp_main", "general", "G-101", "available", 1500, now_iso),
                ("bed_gen_102", "hosp_main", "general", "G-102", "reserved", 1500, now_iso),
                ("bed_semi_201", "hosp_main", "semi_private", "SP-201", "available", 3000, now_iso),
                ("bed_priv_301", "hosp_main", "private", "P-301", "available", 5000, now_iso),
                ("bed_icu_401", "hosp_main", "icu", "ICU-401", "available", 9000, now_iso),
                ("bed_north_101", "hosp_north", "general", "NG-101", "available", 1600, now_iso),
            ],
        )

        salt = config.pii_hash_salt
        conn.executemany(
            """
            INSERT OR IGNORE INTO patients (patient_id, hospital_id, full_name, phone_hash, phone_masked, dob, preferred_lang, verified, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("pat_rajesh", "hosp_main", "Rajesh Sharma", hash_phone("9876543210", salt), mask_phone("9876543210"), "1985-04-12", "hi-en", 1, now_iso),
                ("pat_priya", "hosp_main", "Priya Nair", hash_phone("9811112222", salt), mask_phone("9811112222"), "1990-08-21", "en", 1, now_iso),
                ("pat_amit", "hosp_main", "Amit Verma", hash_phone("9833334444", salt), mask_phone("9833334444"), "1988-01-15", "en", 1, now_iso),
                ("pat_meera_north", "hosp_north", "Meera Rao", hash_phone("9855556666", salt), mask_phone("9855556666"), "1992-11-03", "en", 1, now_iso),
            ],
        )

        conn.executemany(
            """
            INSERT OR IGNORE INTO admission_orders (order_id, hospital_id, patient_id, ward_type, doctor_id, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("adm_priya_1", "hosp_main", "pat_priya", "semi_private", "doc_sharma", "active", now_iso),
            ],
        )

        conn.executemany(
            """
            INSERT OR IGNORE INTO appointments (appointment_id, hospital_id, patient_id, doctor_id, slot_id, hold_id, status, amount_inr, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("apt_rajesh_1", "hosp_main", "pat_rajesh", "doc_sharma", "slot_sharma_booked_rajesh", None, "confirmed", 800, now_iso, now_iso),
                ("apt_meera_north", "hosp_north", "pat_meera_north", "doc_rao_north", "slot_rao_north_12pm", None, "confirmed", 900, now_iso, now_iso),
            ],
        )

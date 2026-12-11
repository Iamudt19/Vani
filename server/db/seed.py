from __future__ import annotations

from datetime import date, timedelta
import json
import sqlite3
import time


def build_seed_data(reference_date: date | None = None) -> dict[str, list[tuple]]:
    """Return deterministic seed tuples for all hospital tables."""
    today = reference_date or date.today()
    d0 = today.isoformat()
    d1 = (today + timedelta(days=1)).isoformat()
    d2 = (today + timedelta(days=2)).isoformat()
    now = time.time()

    departments = [
        ("dept_cardio", "Cardiology", "2nd Floor", "Heart and vascular consultations"),
        ("dept_genmed", "General Medicine", "1st Floor", "Primary care and internal medicine"),
        ("dept_peds", "Pediatrics", "3rd Floor", "Child health and immunizations"),
        ("dept_ortho", "Orthopedics", "2nd Floor", "Joint, bone, and sports medicine"),
    ]

    doctors = [
        ("doc_rao", "Dr. Ananya Rao", "dept_cardio", "Cardiologist", 1000, json.dumps(["en", "hi"])),
        ("doc_mehta", "Dr. Vikram Mehta", "dept_genmed", "General Physician", 700, json.dumps(["en", "hi"])),
        ("doc_iyer", "Dr. Kavita Iyer", "dept_peds", "Pediatrician", 800, json.dumps(["en", "hi"])),
        ("doc_deshmukh", "Dr. Rohan Deshmukh", "dept_ortho", "Orthopedic Surgeon", 900, json.dumps(["en", "hi"])),
    ]

    patients = [
        (
            "pat_rajesh",
            "Rajesh Sharma",
            "+919876543210",
            "1985-06-15",
            "rajesh.sharma@example.com",
            "hi-en",
            "MRN-10041",
            0,
            now - 86400 * 30,
        ),
        (
            "pat_priya",
            "Priya Nair",
            "+919811112222",
            "1990-03-22",
            "priya.nair@example.com",
            "en",
            "MRN-10088",
            0,
            now - 86400 * 14,
        ),
        (
            "pat_amit",
            "Amit Verma",
            "+919822223333",
            "1978-11-04",
            "amit.verma@example.com",
            "en",
            "MRN-10105",
            0,
            now - 86400 * 7,
        ),
    ]

    slots = [
        # Cardiology - Dr. Ananya Rao
        ("slot_cardio_1", "doc_rao", "dept_cardio", d0, "10:00", "10:20", "available"),
        ("slot_cardio_2", "doc_rao", "dept_cardio", d0, "11:30", "11:50", "available"),
        ("slot_cardio_3", "doc_rao", "dept_cardio", d1, "09:30", "09:50", "available"),
        ("slot_cardio_4", "doc_rao", "dept_cardio", d1, "15:00", "15:20", "available"),
        # General Medicine - Dr. Vikram Mehta
        ("slot_genmed_1", "doc_mehta", "dept_genmed", d0, "10:30", "10:50", "booked"),
        ("slot_genmed_2", "doc_mehta", "dept_genmed", d0, "16:00", "16:20", "available"),
        ("slot_genmed_3", "doc_mehta", "dept_genmed", d1, "11:00", "11:20", "available"),
        ("slot_genmed_4", "doc_mehta", "dept_genmed", d2, "10:00", "10:20", "available"),
        # Pediatrics - Dr. Kavita Iyer
        ("slot_peds_1", "doc_iyer", "dept_peds", d0, "14:00", "14:20", "available"),
        ("slot_peds_2", "doc_iyer", "dept_peds", d1, "10:00", "10:20", "available"),
        # Orthopedics - Dr. Rohan Deshmukh
        ("slot_ortho_1", "doc_deshmukh", "dept_ortho", d0, "17:00", "17:20", "available"),
        ("slot_ortho_2", "doc_deshmukh", "dept_ortho", d1, "12:00", "12:20", "available"),
    ]

    wards = [
        ("ward_gen", "General Ward A", "general", "2nd Floor", 2500, 0),
        ("ward_semi", "Semi-Private Ward B", "semi_private", "3rd Floor", 5000, 0),
        ("ward_priv", "Private Suite C", "private", "4th Floor", 9000, 0),
        ("ward_icu", "Adult ICU", "icu", "1st Floor", 18000, 1),
        ("ward_nicu", "Neonatal ICU", "nicu", "3rd Floor", 20000, 1),
        ("ward_iso", "Isolation Unit", "isolation", "5th Floor", 15000, 1),
    ]

    beds = [
        ("bed_gen_101", "ward_gen", "G-101", "general", "available"),
        ("bed_gen_102", "ward_gen", "G-102", "general", "available"),
        ("bed_semi_201", "ward_semi", "SP-201", "semi_private", "available"),
        ("bed_semi_202", "ward_semi", "SP-202", "semi_private", "occupied"),
        ("bed_priv_301", "ward_priv", "P-301", "private", "available"),
        ("bed_icu_01", "ward_icu", "ICU-01", "icu", "available"),
        ("bed_nicu_01", "ward_nicu", "NICU-01", "nicu", "available"),
        ("bed_iso_01", "ward_iso", "ISO-01", "isolation", "available"),
    ]

    admission_orders = [
        (
            "ord_priya_1",
            "pat_priya",
            "doc_deshmukh",
            "Elective Knee Arthroscopy",
            "semi_private",
            "planned",
            "active",
            now - 86400 * 2,
        ),
    ]

    prescriptions = [
        (
            "rx_rajesh_1",
            "pat_rajesh",
            "doc_mehta",
            "Metformin 500mg",
            "ready",
            2,
            "Ready for pickup at Ground Floor Pharmacy Counter 2.",
        ),
        (
            "rx_rajesh_2",
            "pat_rajesh",
            "doc_rao",
            "Atorvastatin 10mg",
            "refill_pending",
            1,
            "Refill request queued; ready in ~45 minutes.",
        ),
        (
            "rx_priya_1",
            "pat_priya",
            "doc_deshmukh",
            "Amoxicillin 500mg",
            "out_of_stock",
            0,
            "Currently out of stock at inpatient pharmacy; restock expected tomorrow morning.",
        ),
    ]

    appointments = [
        (
            "apt_rajesh_1",
            "pat_rajesh",
            "slot",
            "slot_genmed_1",
            "doc_mehta",
            "dept_genmed",
            f"{d0} 10:30",
            "confirmed",
            "Follow-up consultation",
            now - 86400,
            now - 86400,
        ),
    ]

    return {
        "departments": departments,
        "doctors": doctors,
        "patients": patients,
        "slots": slots,
        "wards": wards,
        "beds": beds,
        "admission_orders": admission_orders,
        "prescriptions": prescriptions,
        "appointments": appointments,
    }


def apply_seed_sqlite(conn: sqlite3.Connection, reference_date: date | None = None) -> None:
    """Idempotently populate SQLite database with seed records."""
    row = conn.execute("SELECT COUNT(*) FROM departments").fetchone()
    if row and row[0] > 0:
        return

    data = build_seed_data(reference_date=reference_date)
    conn.executemany("INSERT INTO departments VALUES (?, ?, ?, ?)", data["departments"])
    conn.executemany("INSERT INTO doctors VALUES (?, ?, ?, ?, ?, ?)", data["doctors"])
    conn.executemany("INSERT INTO patients VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", data["patients"])
    conn.executemany("INSERT INTO slots VALUES (?, ?, ?, ?, ?, ?, ?)", data["slots"])
    conn.executemany("INSERT INTO wards VALUES (?, ?, ?, ?, ?, ?)", data["wards"])
    conn.executemany("INSERT INTO beds VALUES (?, ?, ?, ?, ?)", data["beds"])
    conn.executemany("INSERT INTO admission_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?)", data["admission_orders"])
    conn.executemany("INSERT INTO prescriptions VALUES (?, ?, ?, ?, ?, ?, ?)", data["prescriptions"])
    conn.executemany("INSERT INTO appointments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", data["appointments"])
    conn.commit()

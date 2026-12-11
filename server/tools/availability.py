from __future__ import annotations

from typing import Any

from server.db.config import HospitalConfig
from server.db.repository import DatabaseRepository


def _matches_time_window(start_time: str, time_window: str | None) -> bool:
    if not time_window or time_window == "any":
        return True
    hour = int(start_time.split(":", 1)[0])
    if time_window == "morning":
        return hour < 12
    if time_window == "afternoon":
        return 12 <= hour < 17
    if time_window == "evening":
        return hour >= 17
    return True


async def check_doctor_availability(
    repo: DatabaseRepository,
    *,
    department: str | None = None,
    doctor_name: str | None = None,
    date: str | None = None,
    time_window: str | None = None,
) -> dict[str, Any]:
    """Search available doctor consultation slots."""
    slots = await repo.check_doctor_availability(
        department=department,
        doctor_name=doctor_name,
        slot_date=date,
        only_available=True,
    )
    filtered = [s for s in slots if _matches_time_window(s.start_time, time_window)]
    return {
        "ok": True,
        "count": len(filtered),
        "slots": [
            {
                "slot_id": s.id,
                "doctor_id": s.doctor_id,
                "doctor_name": s.doctor_name,
                "department": s.department_name,
                "date": s.slot_date,
                "start_time": s.start_time,
                "end_time": s.end_time,
                "fee_inr": s.fee_inr,
            }
            for s in filtered
        ],
    }


async def check_bed_availability(
    repo: DatabaseRepository,
    config: HospitalConfig,
    *,
    ward_type: str | None = None,
    date: str | None = None,
) -> dict[str, Any]:
    """Check available hospital beds; blocks human-only wards (ICU/NICU/isolation)."""
    del date
    norm_ward = (ward_type or "").strip().lower().replace("-", "_").replace(" ", "_") or None
    if norm_ward and norm_ward in config.human_only_wards:
        return {
            "ok": False,
            "human_only": True,
            "ward_type": norm_ward,
            "message": f"{norm_ward.upper()} beds are managed directly by clinical staff and require staff handoff.",
            "beds": [],
        }

    beds = await repo.check_bed_availability(
        ward_type=norm_ward,
        include_human_only=False,
    )
    return {
        "ok": True,
        "count": len(beds),
        "beds": [
            {
                "bed_id": b.id,
                "ward_name": b.ward_name,
                "ward_type": b.ward_type,
                "bed_number": b.bed_number,
                "daily_rate_inr": b.daily_rate_inr,
            }
            for b in beds
        ],
    }

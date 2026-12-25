"""Add fictional directory records to an initialized Vani demo database."""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "server" / "voice"))
import care


def seed():
    care.setup()
    with care.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        for number, (name, specialty, days, start, fee) in enumerate([
            ("Mehta", "Dermatologist", "024", 10, 650),
            ("Rao", "Ophthalmologist", "135", 9, 700),
            ("Bose", "ENT Specialist", "01234", 14, 550),
            ("Nair", "Dentist", "12345", 10, 450),
            ("Joshi", "Pulmonologist", "024", 15, 850),
            ("Das", "Gastroenterologist", "135", 10, 900),
            ("Iyer", "Endocrinologist", "014", 9, 750),
            ("Kapoor", "Urologist", "235", 14, 850),
            ("Patel", "Nephrologist", "035", 10, 950),
            ("Roy", "Gynecologist", "012345", 15, 700),
        ], 6):
            if c.select("doctors", ["id"], where={"name": {"$eq": name}}).fetchone():
                continue
            c.insert("doctors", dict(id=f"D{number:02}", name=name, specialty=specialty,
                                     weekdays=days, start=start, end=start+4, fee=fee), ignore=True)
        for name, price in [("Vitamin D", 900), ("Vitamin B12", 750), ("Lipid panel", 650),
                            ("Liver function test", 550), ("Kidney function test", 600),
                            ("Urine test", 180), ("Dengue test", 800), ("Malaria test", 350),
                            ("HbA1c", 500), ("Echocardiogram", 1800)]:
            c.insert("services", dict(name=name, rupees=price), ignore=True)
        for name, hours in [("Dental", "10 AM to 2 PM"), ("Ophthalmology", "9 AM to 1 PM"),
                            ("Dermatology", "10 AM to 2 PM"), ("Physiotherapy", "9 AM to 5 PM")]:
            c.insert("departments", dict(name=name, hours=hours), ignore=True)
        for detail, value in [
            ("Cafeteria", "Our demo cafeteria is beside reception. Breakfast runs from 7 to 10 AM, lunch from noon to 3 PM, and dinner from 7 to 9 PM."),
            ("Parking", "Demo visitor parking is beside Gate 2. The first hour is free, then it costs 20 rupees per hour."),
            ("Wheelchairs", "Ask the reception team at the main entrance for a free wheelchair in this demo."),
            ("Registration documents", "For this demo visit, bring a photo ID, your appointment reference and any previous reports."),
            ("Directions", "In this demo, enter through Gate 1 and go straight to the ground-floor reception in Patna."),
        ]:
            c.insert("hospital", dict(detail=detail, value=value), ignore=True)
        for table in ("doctors", "services", "departments"):
            print(table, c.select(table, ["count(*)"]).fetchone()[0])


if __name__ == "__main__":
    load_dotenv(root / ".env")
    if sys.argv[1:] != ["--demo"]:
        sys.exit("Use --demo only on a fictional dataset.")
    care.db = Path(os.getenv("VANI_DB", root / "server/voice/careplus.sqlite"))
    seed()


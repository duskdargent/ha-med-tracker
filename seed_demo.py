"""Fill a SEPARATE demo database with FICTIONAL sample data so you can click around.
Usage:  MED_DB=data/demo.db python seed_demo.py && MED_DB=data/demo.db uvicorn app.main:app --port 8099
These are common drugs used as placeholders only. They are not your list."""
from app import logic as L
from app.db import db, init_db

init_db()
with db() as c:
    am = c.execute("INSERT INTO groups(name,time) VALUES('Morning Meds','08:00')").lastrowid
    pm = c.execute("INSERT INTO groups(name,time) VALUES('Evening Meds','20:00')").lastrowid
    a = L.save_med(c, {"name": "Lisinopril", "generic_name": "ACE inhibitor", "strength": "10 mg", "form": "tablet",
                       "purpose": "Blood pressure", "initial_stock": 40, "slots": [{"qty": 1, "group_id": am}]})
    L.save_med(c, {"name": "Atorvastatin", "generic_name": "Statin", "strength": "20 mg", "form": "tablet",
                   "purpose": "Cholesterol", "initial_stock": 88, "slots": [{"qty": 1, "group_id": pm}]})
    L.save_med(c, {"name": "Vitamin D3", "kind": "supplement", "strength": "2000 IU", "purpose": "Bone health",
                   "initial_stock": 4, "low_days": 10, "slots": [{"qty": 1, "group_id": am}]})
    L.save_med(c, {"name": "Psyllium Fiber", "kind": "supplement", "purpose": "Digestive health",
                   "initial_stock": 60, "slots": [{"qty": 2}], "rules": [{"anchor_med_id": a, "min_minutes": 240}]})
    L.quick_add_temp(c, "Amoxicillin", qty=1, times_per_day=2, days=7, strength="500 mg", purpose="Infection")
print("demo data ready")

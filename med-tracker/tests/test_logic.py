import os
from datetime import datetime, timedelta

import pytest

from app import logic as L
from app.db import db, init_db

SAT = datetime(2026, 10, 31, 7, 50)  # a Saturday (weekday 5)


@pytest.fixture()
def c(tmp_path, monkeypatch):
    monkeypatch.setenv("MED_DB", str(tmp_path / "t.db"))
    init_db()
    L.set_now(SAT)
    with db() as conn:
        yield conn
    L.set_now(None)


def med(c, name, slots, stock, **kw):
    return L.save_med(c, {"name": name, "initial_stock": stock, "slots": slots, **kw})


def setup_morning(c):
    g = c.execute("INSERT INTO groups(name,time) VALUES('Morning Meds','08:00')").lastrowid
    a = med(c, "Med A", [{"qty": 1, "group_id": g}], 30)
    b = med(c, "Med B", [{"qty": 1, "group_id": g}], 90, low_days=7)
    fiber = med(c, "Fiber", [{"qty": 1}], 60,
                rules=[{"anchor_med_id": a, "min_minutes": 240}, {"anchor_med_id": b, "min_minutes": 240}])
    return g, a, b, fiber


def test_runout_unchanged_by_taking_todays_dose(c):
    a = med(c, "A", [{"time": "08:00", "qty": 1}], 30)
    d0 = L.today()
    before = L.med_view(c, L.need(c, "meds", a))
    assert before["days_left"] == 30
    assert before["run_out_date"] == (d0 + timedelta(days=30)).isoformat()
    slot = L.rows(c, "SELECT id FROM slots WHERE med_id=?", a)[0]["id"]
    L.take_slot(c, slot)
    after = L.med_view(c, L.need(c, "meds", a))
    assert after["stock"] == 29 and after["run_out_date"] == before["run_out_date"]


def test_two_pills_evening_and_weekday_only(c):
    e = med(c, "E", [{"time": "20:00", "qty": 2}], 10)
    assert L.med_view(c, L.need(c, "meds", e))["days_left"] == 5
    w = med(c, "Weekly", [{"time": "09:00", "qty": 1, "days": [0]}], 3)  # Mondays only
    v = L.med_view(c, L.need(c, "meds", w))
    # Mondays: Nov 2, 9, 16 covered, Nov 23 is the first dose without a pill
    assert v["run_out_date"] == "2026-11-23"


def test_refill_extends_runout_and_clears_low(c):
    a = med(c, "A", [{"time": "08:00", "qty": 1}], 5, low_days=7)
    assert L.med_view(c, L.need(c, "meds", a))["low"] is True
    L.refill(c, a, 90)
    v = L.med_view(c, L.need(c, "meds", a))
    assert v["stock"] == 95 and v["low"] is False and v["days_left"] == 95


def test_group_take_and_fiber_spacing(c):
    g, a, b, fiber = setup_morning(c)
    fslot = L.rows(c, "SELECT id FROM slots WHERE med_id=?", fiber)[0]["id"]
    items = {i["name"]: i for i in L.today_items(c)}
    assert items["Fiber"]["waiting_on"] and items["Fiber"]["blocked"]
    with pytest.raises(L.Conflict):
        L.take_slot(c, fslot)
    L.set_now(datetime(2026, 10, 31, 8, 5))
    res = L.take_bucket(c, g)
    assert {t["name"] for t in res["taken"]} == {"Med A", "Med B"}
    items = {i["name"]: i for i in L.today_items(c)}
    assert items["Fiber"]["eligible_at"] == "2026-10-31T12:05:00" and items["Fiber"]["blocked"]
    L.set_now(datetime(2026, 10, 31, 11, 0))
    with pytest.raises(L.Conflict) as e:
        L.take_slot(c, fslot)
    assert "12:05" in e.value.message
    L.set_now(datetime(2026, 10, 31, 12, 6))
    L.take_slot(c, fslot)
    assert L.stock(c, fiber) == 59


def test_undo_restores_stock(c):
    g, a, b, fiber = setup_morning(c)
    L.take_bucket(c, g)
    assert L.stock(c, a) == 29
    did = L.rows(c, "SELECT id FROM doses WHERE med_id=?", a)[0]["id"]
    L.undo_dose(c, did)
    assert L.stock(c, a) == 30


def test_rule_cycle_rejected(c):
    g, a, b, fiber = setup_morning(c)
    with pytest.raises(L.Conflict):
        L.save_med(c, {"rules": [{"anchor_med_id": fiber, "min_minutes": 60}]}, a)


def test_temp_course_math_and_lifecycle(c):
    t = L.quick_add_temp(c, "Antibiotic", qty=1, times_per_day=2, days=7)
    v = L.med_view(c, L.need(c, "meds", t))
    assert v["stock"] == 14 and v["end_date"] == "2026-11-06" and len(v["slots"]) == 2
    assert v["low"] is False and v["covers_course"] is True
    # pill count instead of days
    t2 = L.quick_add_temp(c, "Supp", qty=1, times_per_day=1, total_pills=10)
    assert L.need(c, "meds", t2)["end_date"] == "2026-11-09"
    # course ends -> removed, no refill nag
    L.set_now(datetime(2026, 11, 7, 9, 0))
    assert "Antibiotic" in L.sweep(c)
    assert L.need(c, "meds", t)["status"] == "completed"
    assert all(m["id"] != t for m in L.list_meds(c))
    assert not any("Antibiotic" in str(n) for n in L.pending_notifications(c))


def test_temp_finishes_when_pills_run_out_early(c):
    t = L.quick_add_temp(c, "Short", qty=1, times_per_day=1, days=1)
    s = L.rows(c, "SELECT id FROM slots WHERE med_id=?", t)[0]["id"]
    L.take_slot(c, s)
    assert L.stock(c, t) == 0
    assert L.sweep(c) == []  # still today, keep it visible as done
    L.set_now(datetime(2026, 11, 1, 6, 0))
    assert L.sweep(c) == ["Short"]


def test_notifications_dedupe_nag_and_snooze(c, monkeypatch):
    monkeypatch.setenv("NAG_MINUTES", "30")
    g, a, b, fiber = setup_morning(c)
    sent = []
    send = lambda p: sent.append(p) or True
    L.set_now(datetime(2026, 10, 31, 7, 59))
    assert L.run_notifier(c, send) == []
    L.set_now(datetime(2026, 10, 31, 8, 0))
    assert len(L.run_notifier(c, send)) == 1
    assert L.run_notifier(c, send) == []                      # no duplicate
    L.set_now(datetime(2026, 10, 31, 8, 31))
    assert len(L.run_notifier(c, send)) == 1                  # first nag
    L.set_now(datetime(2026, 10, 31, 9, 40))
    assert L.run_notifier(c, send) == []                      # past nag limit, stop
    # snooze path
    L.handle_action(c, f"MED_SNOOZE|g{g}")
    L.set_now(datetime(2026, 10, 31, 9, 50))
    assert L.run_notifier(c, send) == []                      # still snoozed (till 9:55)
    L.set_now(datetime(2026, 10, 31, 9, 56))
    assert len(L.run_notifier(c, send)) == 1                  # snooze fires
    # taking from the notification button clears everything
    L.handle_action(c, f"MED_TAKE|g{g}")
    L.set_now(datetime(2026, 10, 31, 14, 0))  # group taken 9:56, +4h = 13:56
    keys = L.run_notifier(c, send)
    assert keys and keys[0].startswith("due:s")               # fiber is now OK to take
    # privacy default: no drug names in payloads
    assert all("Med A" not in str(p) and "Fiber" not in str(p) for p in sent)


def test_low_stock_notice_and_summary(c):
    med(c, "A", [{"time": "08:00", "qty": 1}], 4, low_days=7)
    L.set_now(datetime(2026, 10, 31, 9, 30))
    sent = []
    L.run_notifier(c, lambda p: sent.append(p) or True)
    assert any(p["type"] == "low_stock" for p in sent)
    s = L.ha_summary(c)
    assert s["low_stock_count"] == 1 and s["lowest_days_left"] == 3 or s["lowest_days_left"] == 4


def _slot_ids(c, med_id):
    return [r["id"] for r in L.rows(c, "SELECT id FROM slots WHERE med_id=? ORDER BY id", med_id)]


def test_group_members_add_remove_and_move(c):
    g = c.execute("INSERT INTO groups(name,time) VALUES('Morning Meds','08:00')").lastrowid
    e = c.execute("INSERT INTO groups(name,time) VALUES('Evening','20:00')").lastrowid
    a = med(c, "Med A", [{"qty": 1, "group_id": g}], 30)
    b = med(c, "Med B", [{"qty": 1}], 30)
    d = med(c, "Med D", [{"qty": 1, "group_id": e}], 30)
    sa, sb, sd = _slot_ids(c, a)[0], _slot_ids(c, b)[0], _slot_ids(c, d)[0]
    r = L.set_group_members(c, g, [sb, sd])          # add B, move D out of Evening, drop A
    assert r["added"] == sorted([sb, sd]) and r["removed"] == [sa]
    got = {s["id"]: s["group_id"] for s in L.rows(c, "SELECT id,group_id FROM slots")}
    assert got == {sa: None, sb: g, sd: g}
    # A had no time of its own, so it keeps the group's 08:00 instead of becoming unscheduled
    assert L.one(c, "SELECT time FROM slots WHERE id=?", sa)["time"] == "08:00"


def test_group_members_keep_own_time_and_validate(c):
    g = c.execute("INSERT INTO groups(name,time) VALUES('Morning Meds','08:00')").lastrowid
    a = med(c, "Med A", [{"time": "09:30", "qty": 1}], 30)
    sa = _slot_ids(c, a)[0]
    L.set_group_members(c, g, [sa])
    assert L.one(c, "SELECT time,group_id FROM slots WHERE id=?", sa) == {"time": "09:30", "group_id": g}
    L.set_group_members(c, g, [])
    assert L.one(c, "SELECT time,group_id FROM slots WHERE id=?", sa) == {"time": "09:30", "group_id": None}
    with pytest.raises(L.NotFound):
        L.set_group_members(c, g, [9999])
    with pytest.raises(L.NotFound):
        L.set_group_members(c, 9999, [])


def test_group_members_ignores_stopped_meds(c):
    g = c.execute("INSERT INTO groups(name,time) VALUES('Morning Meds','08:00')").lastrowid
    a = med(c, "Med A", [{"qty": 1}], 30)
    sa = _slot_ids(c, a)[0]
    c.execute("UPDATE meds SET status='stopped' WHERE id=?", (a,))
    with pytest.raises(L.NotFound):
        L.set_group_members(c, g, [sa])


def test_http_api_roundtrip(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("MED_DB", str(tmp_path / "h.db"))
    monkeypatch.setenv("API_KEY", "k")
    monkeypatch.setenv("APP_PASSWORD", "pw")
    from app.main import app
    L.set_now(SAT)
    with TestClient(app) as cl:
        auth = ("u", "pw")
        assert cl.get("/api/today").status_code == 401
        g = cl.post("/api/groups", json={"name": "Morning Meds", "time": "08:00"}, auth=auth).json()
        m = cl.post("/api/meds", json={"name": "A", "initial_stock": 30,
                                       "slots": [{"qty": 1, "group_id": g["id"]}]}, auth=auth).json()
        assert m["days_left"] == 30
        assert cl.get("/api/ha/summary").status_code == 401
        h = {"x-api-key": "k"}
        r = cl.post("/api/ha/take-group", json={"group": "morning meds"}, headers=h)
        assert r.status_code == 200 and r.json()["taken"][0]["name"] == "A"
        assert cl.post(f"/api/meds/{m['id']}/refill", json={"qty": 90}, auth=auth).json()["stock"] == 119
        assert cl.get("/", auth=auth).status_code in (200, 404)
        sid = cl.get("/api/meds", auth=auth).json()[0]["slots"][0]["id"]
        r = cl.put(f"/api/groups/{g['id']}/members", json={"slot_ids": []}, auth=auth)
        assert r.status_code == 200 and r.json()["removed"] == [sid]
        assert cl.put("/api/groups/999/members", json={"slot_ids": []}, auth=auth).status_code == 404
    L.set_now(None)


def test_late_alert_offers_backdating_and_spacing_follows_it(c):
    g, a, b, fiber = setup_morning(c)
    sent = []
    L.set_now(datetime(2026, 10, 31, 9, 0))  # one hour late
    L.run_notifier(c, lambda p: sent.append(p) or True)
    p = sent[0]
    titles = [x["title"] for x in p["actions"]]
    assert "Took it at 8:00 AM" in titles and "Skip" in titles and "Snooze 15 min" in titles
    assert "1 h late" in p["message"] and p["nag"] == 2 and p["late_minutes"] == 60
    r = L.handle_action(c, f"MED_TAKEAT|g{g}")
    assert r["ok"] and "on time" in r["message"]
    taken = L.rows(c, "SELECT taken_at FROM doses WHERE med_id=?", a)[0]["taken_at"]
    assert taken == "2026-10-31T08:00:00"
    items = {i["name"]: i for i in L.today_items(c)}
    assert items["Fiber"]["eligible_at"] == "2026-10-31T12:00:00"  # 8:00 + 4h, not 9:00 + 4h
    with pytest.raises(L.Conflict):
        L.handle_action(c, f"MED_TAKE|g{g}")  # second press says already logged


def test_on_time_alert_has_no_backdate_button_and_skip_works(c):
    g, a, b, fiber = setup_morning(c)
    sent = []
    L.set_now(datetime(2026, 10, 31, 8, 2))
    L.run_notifier(c, lambda p: sent.append(p) or True)
    assert not any("MED_TAKEAT" in x["action"] for x in sent[0]["actions"])
    L.handle_action(c, f"MED_SKIP|g{g}")
    assert L.stock(c, a) == 30
    assert all(i["state"] == "skipped" for i in L.today_items(c) if i["group_id"] == g)


def test_addon_access_rules():
    from app.main import addon_allowed
    assert addon_allowed("/", "172.30.32.2") and addon_allowed("/api/today", "172.30.32.2")
    assert not addon_allowed("/api/today", "192.168.2.50")          # LAN device cannot reach the UI
    assert not addon_allowed("/api/today", "172.30.33.5")           # other add-ons cannot reach the UI
    assert addon_allowed("/api/ha/summary", "172.30.32.1")          # Home Assistant core
    assert addon_allowed("/api/ha/action", "172.30.33.5")           # internal network
    assert not addon_allowed("/api/ha/action", "192.168.2.50")
    assert not addon_allowed("/api/ha/action", "not-an-ip")
    assert addon_allowed("/healthz", "8.8.8.8")


def test_addon_mode_blocks_outside_callers(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("MED_DB", str(tmp_path / "a.db"))
    monkeypatch.setenv("SUPERVISOR_TOKEN", "x")
    from app.main import app
    with TestClient(app) as cl:     # test client's address is not an allowed one
        assert cl.get("/api/today").status_code == 403
        assert cl.get("/healthz").status_code == 200


def test_taken_at_scheduled_time_and_custom_time_via_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("MED_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    from app.main import app
    L.set_now(datetime(2026, 10, 31, 9, 30))
    with TestClient(app) as cl:
        g = cl.post("/api/groups", json={"name": "Morning Meds", "time": "08:00"}).json()
        cl.post("/api/meds", json={"name": "A", "initial_stock": 30, "slots": [{"qty": 1, "group_id": g["id"]}]})
        cl.post("/api/meds", json={"name": "B", "initial_stock": 30, "slots": [{"qty": 1, "time": "09:00"}]})
        meds = {m["name"]: m for m in cl.get("/api/meds").json()}
        b_slot = meds["B"]["slots"][0]["id"]
        # group, at the scheduled time (8:00, not now)
        r = cl.post(f"/api/groups/{g['id']}/take", json={"at_due": True}).json()
        assert r["at"] == "2026-10-31T08:00:00" and not r["held"]
        # single med, custom time
        r = cl.post(f"/api/slots/{b_slot}/take", json={"at_time": "09:10"})
        assert r.status_code == 200
        hist = {h["name"]: h["taken_at"] for h in cl.get("/api/history").json()}
        assert hist["A"] == "2026-10-31T08:00:00" and hist["B"] == "2026-10-31T09:10:00"
    L.set_now(None)


def test_taken_at_rejects_future_and_garbage_times(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("MED_DB", str(tmp_path / "t2.db"))
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    from app.main import app
    L.set_now(datetime(2026, 10, 31, 9, 30))
    with TestClient(app) as cl:
        cl.post("/api/meds", json={"name": "B", "initial_stock": 30, "slots": [{"qty": 1, "time": "09:00"}]})
        sid = cl.get("/api/meds").json()[0]["slots"][0]["id"]
        assert cl.post(f"/api/slots/{sid}/take", json={"at_time": "10:30"}).status_code == 409
        assert cl.post(f"/api/slots/{sid}/take", json={"at_time": "banana"}).status_code == 409
        assert cl.get("/api/history").json() == []   # nothing was logged by the rejected attempts
        # not yet due: "scheduled time" never logs a future moment
        L.set_now(datetime(2026, 10, 31, 8, 30))
        assert cl.post(f"/api/slots/{sid}/take", json={"at_due": True}).status_code == 200
        assert cl.get("/api/history").json()[0]["taken_at"] == "2026-10-31T08:30:00"
    L.set_now(None)


def test_backdated_group_take_holds_items_not_yet_eligible(c):
    g = c.execute("INSERT INTO groups(name,time) VALUES('Evening Meds','18:00')").lastrowid
    anchor = med(c, "Anchor", [{"qty": 1, "time": "08:00"}], 30)
    med(c, "Plain", [{"qty": 1, "group_id": g}], 30)
    med(c, "Spaced", [{"qty": 1, "group_id": g}], 30, rules=[{"anchor_med_id": anchor, "min_minutes": 240}])
    L.set_now(datetime(2026, 10, 31, 8, 5))
    L.take_slot(c, L.rows(c, "SELECT id FROM slots WHERE med_id=?", anchor)[0]["id"])   # anchor at 8:05
    L.set_now(datetime(2026, 10, 31, 13, 0))                    # Spaced is eligible now (12:05)...
    r = L.take_bucket(c, g, taken_at=datetime(2026, 10, 31, 11, 0))   # ...but was not at 11:00
    assert [t["name"] for t in r["taken"]] == ["Plain"] and r["held"] == ["Spaced"]


def test_backup_download_and_restore_roundtrip(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setenv("MED_DB", str(tmp_path / "live.db"))
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    from app.main import app
    L.set_now(datetime(2026, 10, 31, 9, 30))
    with TestClient(app) as cl:
        cl.post("/api/meds", json={"name": "Keep Me", "initial_stock": 30, "slots": [{"qty": 1, "time": "09:00"}]})
        r = cl.get("/api/backup/download")
        assert r.status_code == 200 and r.content[:15] == b"SQLite format 3"
        backup = r.content
        # a different, empty install restores the backup
        monkeypatch.setenv("MED_DB", str(tmp_path / "fresh.db"))
        from app.db import init_db
        init_db()
        assert cl.get("/api/meds").json() == []
        r = cl.post("/api/backup/restore", content=backup)
        assert r.status_code == 200 and r.json()["meds"] == 1
        meds = cl.get("/api/meds").json()
        assert [m["name"] for m in meds] == ["Keep Me"] and meds[0]["stock"] == 30
        assert (tmp_path / "fresh.db.before-restore").exists()
        # garbage is refused and nothing changes
        r = cl.post("/api/backup/restore", content=b"not a database")
        assert r.status_code == 400 and len(cl.get("/api/meds").json()) == 1
    L.set_now(None)


def test_untracked_med_has_no_stock_forecast_or_alerts(c):
    a = med(c, "Cream", [{"time": "08:00", "qty": 1}], 30, track_stock=False)
    v = L.med_view(c, L.need(c, "meds", a))
    assert v["stock"] is None and v["days_left"] is None and v["low"] is False
    assert L.stock(c, a) == 0  # no starting count is recorded
    slot = L.rows(c, "SELECT id FROM slots WHERE med_id=?", a)[0]["id"]
    L.take_slot(c, slot)
    assert L.stock(c, a) == 0  # logging a dose does not count down
    L.set_now(datetime(2026, 10, 31, 9, 30))
    assert not [n for n in L.pending_notifications(c) if n["payload"]["type"] == "low_stock"]


def test_turning_tracking_off_keeps_the_count_and_temp_course_running(c):
    a = med(c, "A", [{"time": "08:00", "qty": 1}], 1, is_temporary=True, end_date="2026-11-30")
    L.take_slot(c, L.rows(c, "SELECT id FROM slots WHERE med_id=?", a)[0]["id"])
    L.save_med(c, {"track_stock": False}, a)
    L.set_now(datetime(2026, 11, 2, 9, 0))
    assert L.sweep(c) == []  # an empty count must not end an untracked course
    L.save_med(c, {"track_stock": True}, a)
    assert L.stock(c, a) == 0


def test_older_database_gains_tracking_column_defaulting_to_yes(tmp_path, monkeypatch):
    import sqlite3
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE meds(id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
    old.execute("INSERT INTO meds(name) VALUES('Existing')")
    old.commit()
    old.close()
    monkeypatch.setenv("MED_DB", path)
    init_db()
    init_db()  # safe to run on every start
    with db() as conn:
        assert conn.execute("SELECT track_stock FROM meds").fetchone()[0] == 1

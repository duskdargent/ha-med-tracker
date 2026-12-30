"""All the medication math and rules. No web code in here, so it is easy to test.

Key ideas
- A medication has one or more SLOTS (a time of day, a pill count, which weekdays,
  and optionally a GROUP such as "Morning Meds").
- Stock is a ledger (stock_events). Refills add, doses subtract, counts adjust.
- Run-out date comes from simulating every future scheduled dose against the stock.
- RULES say "this med must be at least N minutes after that med" (the fiber case).
- Temporary meds finish themselves and never trigger refill alerts.
"""
import hashlib
import json
import math
import os
import urllib.request
import zoneinfo
from datetime import date, datetime, timedelta

# ---------------------------------------------------------------- clock

_fake_now = None


def set_now(dt):
    """Tests use this to control time. Pass None to go back to the real clock."""
    global _fake_now
    _fake_now = dt


def now():
    if _fake_now is not None:
        return _fake_now
    tz = zoneinfo.ZoneInfo(os.environ.get("TZ_NAME", "America/New_York"))
    return datetime.now(tz).replace(tzinfo=None, microsecond=0)


def today():
    return now().date()


def iso(dt):
    return dt.isoformat(timespec="seconds")


def hm(day, s):
    h, m = s.split(":")
    return datetime(day.year, day.month, day.day, int(h), int(m))


class Conflict(Exception):
    def __init__(self, message, code="conflict"):
        super().__init__(message)
        self.message = message
        self.code = code


class NotFound(Exception):
    pass


# ---------------------------------------------------------------- helpers

def rows(c, sql, *args):
    return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(c, sql, *args):
    r = c.execute(sql, args).fetchone()
    return dict(r) if r else None


def need(c, table, id_):
    r = one(c, f"SELECT * FROM {table} WHERE id=?", id_)
    if not r:
        raise NotFound(f"{table[:-1]} {id_} not found")
    return r


def slot_days(slot):
    return {int(x) for x in (slot["days"] or "").split(",") if x != ""}


def stock(c, med_id):
    r = one(c, "SELECT COALESCE(SUM(delta),0) AS s FROM stock_events WHERE med_id=?", med_id)
    return round(r["s"], 4)


PHOTO_MAX = 1024 * 1024  # the page sends a small square JPEG, normally well under 100 KB


def photo_info(c, med_id):
    """What the page needs to show a photo: a tag that changes with the picture, and its date."""
    return one(c, "SELECT tag, added_on FROM med_photos WHERE med_id=?", med_id)


def get_photo(c, med_id):
    r = one(c, "SELECT image, tag FROM med_photos WHERE med_id=?", med_id)
    if not r:
        raise NotFound("No photo for this medication")
    return r


def set_photo(c, med_id, data):
    need(c, "meds", med_id)
    if len(data) > PHOTO_MAX:
        raise Conflict("That photo is too large", "photo")
    if not data.startswith(b"\xff\xd8\xff"):
        raise Conflict("That file is not a JPEG photo", "photo")
    c.execute("""INSERT INTO med_photos(med_id,image,tag,added_on) VALUES(?,?,?,?)
                 ON CONFLICT(med_id) DO UPDATE SET image=excluded.image, tag=excluded.tag,
                 added_on=excluded.added_on""",
              (med_id, data, hashlib.sha256(data).hexdigest()[:12], today().isoformat()))
    return photo_info(c, med_id)


def delete_photo(c, med_id):
    need(c, "meds", med_id)
    c.execute("DELETE FROM med_photos WHERE med_id=?", (med_id,))


def groups_map(c):
    return {g["id"]: g for g in rows(c, "SELECT * FROM groups")}


def slot_time(slot, groups):
    if slot["time"]:
        return slot["time"]
    g = groups.get(slot["group_id"])
    return g["time"] if g and g["time"] else None


def fmt_clock(dt):
    return dt.strftime("%-I:%M %p")


def fmt_late(minutes):
    if minutes < 60:
        return f"{minutes} min"
    h, m = divmod(minutes, 60)
    return f"{h} h" + (f" {m} min" if m else "")


# ---------------------------------------------------------------- relative timing

def anchor_state(c, med_id, day):
    """Has the anchor med been taken today? ('taken', when) / ('pending', None) / ('none', None)"""
    ds = day.isoformat()
    r = one(c, "SELECT MAX(taken_at) AS t FROM doses WHERE med_id=? AND due_date=? AND status='taken'",
            med_id, ds)
    if r and r["t"]:
        return "taken", datetime.fromisoformat(r["t"])
    for s in rows(c, "SELECT * FROM slots WHERE med_id=?", med_id):
        if day.weekday() in slot_days(s):
            if not one(c, "SELECT 1 AS x FROM doses WHERE slot_id=? AND due_date=?", s["id"], ds):
                return "pending", None
    return "none", None


def eligibility(c, med_id, day):
    """Earliest time this med may be taken given its rules, plus anchors we are still waiting on."""
    earliest, waiting = None, []
    rules = rows(c, """SELECT r.*, m.name AS anchor_name FROM rules r
                       JOIN meds m ON m.id=r.anchor_med_id
                       WHERE r.med_id=? AND m.status='active'""", med_id)
    for r in rules:
        st, when = anchor_state(c, r["anchor_med_id"], day)
        if st == "taken":
            t = when + timedelta(minutes=r["min_minutes"])
            earliest = t if earliest is None else max(earliest, t)
        elif st == "pending":
            waiting.append(r["anchor_name"])
    return earliest, waiting


# ---------------------------------------------------------------- today

def today_items(c, day=None):
    n = now()
    day = day or n.date()
    ds = day.isoformat()
    g = groups_map(c)
    meds = rows(c, """SELECT * FROM meds WHERE status='active' AND as_needed=0
                      AND (start_date IS NULL OR start_date<=?)
                      AND (end_date IS NULL OR end_date>=?)""", ds, ds)
    doses = {d["slot_id"]: d for d in rows(c, "SELECT * FROM doses WHERE due_date=? ORDER BY id", ds)}
    items = []
    for m in meds:
        st = stock(c, m["id"])
        for s in rows(c, "SELECT * FROM slots WHERE med_id=? ORDER BY id", m["id"]):
            if day.weekday() not in slot_days(s):
                continue
            d = doses.get(s["id"])
            state = d["status"] if d else "pending"
            t = slot_time(s, g)
            base = hm(day, t) if t else None
            elig, waiting = (None, [])
            if state == "pending":
                elig, waiting = eligibility(c, m["id"], day)
            cands = [x for x in (base, elig) if x]
            due = None if waiting else (max(cands) if cands else None)
            blocked = state == "pending" and (bool(waiting) or (elig is not None and n < elig))
            items.append({
                "slot_id": s["id"], "med_id": m["id"], "name": m["name"],
                "generic_name": m["generic_name"], "strength": m["strength"],
                "qty": s["qty"], "group_id": s["group_id"],
                "group_name": g[s["group_id"]]["name"] if s["group_id"] in g else None,
                "state": state, "due_at": iso(due) if due else None,
                "scheduled": iso(base) if base else None,
                "eligible_at": iso(elig) if elig else None,
                "waiting_on": waiting, "blocked": blocked,
                "has_rules": bool(one(c, "SELECT 1 AS x FROM rules WHERE med_id=?", m["id"])),
                "dose_id": d["id"] if d else None,
                "taken_at": d["taken_at"] if d and d["status"] == "taken" else None,
                "stock": st, "is_temporary": bool(m["is_temporary"]),
            "photo": photo_info(c, m["id"]),
            })
    items.sort(key=lambda i: (i["due_at"] or "9999", i["name"]))
    return items


def today_view(c):
    n = now()
    buckets = {}
    for it in today_items(c):
        key = f"g{it['group_id']}" if it["group_id"] else f"s{it['slot_id']}"
        b = buckets.setdefault(key, {
            "key": key, "group_id": it["group_id"],
            "name": it["group_name"] or it["name"], "is_group": bool(it["group_id"]), "items": []})
        b["items"].append(it)
    out = []
    for b in buckets.values():
        its = b["items"]
        dues = [i["due_at"] for i in its if i["due_at"] and i["state"] == "pending"] or \
               [i["due_at"] for i in its if i["due_at"]]
        b["due_at"] = min(dues) if dues else None
        b["pending"] = sum(1 for i in its if i["state"] == "pending")
        b["ready"] = sum(1 for i in its if i["state"] == "pending" and not i["blocked"])
        b["held"] = sum(1 for i in its if i["state"] == "pending" and i["blocked"])
        b["done"] = b["pending"] == 0
        b["overdue"] = bool(b["due_at"] and b["pending"] and datetime.fromisoformat(b["due_at"]) < n
                            and b["ready"])
        out.append(b)
    out.sort(key=lambda b: (b["due_at"] or "9999", b["name"]))
    return {"now": iso(n), "date": n.date().isoformat(), "buckets": out}


# ---------------------------------------------------------------- stock forecast

def daily_usage(c, med):
    if med["as_needed"]:
        since = iso(now() - timedelta(days=30))
        r = one(c, """SELECT COALESCE(SUM(qty),0) AS q FROM doses
                      WHERE med_id=? AND status='taken' AND taken_at>=?""", med["id"], since)
        return r["q"] / 30.0
    return sum(s["qty"] * len(slot_days(s)) / 7.0
               for s in rows(c, "SELECT * FROM slots WHERE med_id=?", med["id"]))


def forecast(c, med):
    """Walk forward day by day, spending stock on each scheduled dose.
    The first dose we cannot fully cover is the run-out moment."""
    if not med["track_stock"]:
        return {"days_left": None, "run_out_date": None, "horizon": False}
    d0 = today()
    s = stock(c, med["id"])
    if med["as_needed"]:
        use = daily_usage(c, med)
        if use <= 0:
            return {"days_left": None, "run_out_date": None, "horizon": False}
        days = int(s / use)
        return {"days_left": days, "run_out_date": (d0 + timedelta(days=days)).isoformat(),
                "horizon": False}
    slots = rows(c, "SELECT * FROM slots WHERE med_id=?", med["id"])
    if not slots:
        return {"days_left": None, "run_out_date": None, "horizon": False}
    end = date.fromisoformat(med["end_date"]) if med["end_date"] else None
    done_today = {r["slot_id"] for r in rows(c, "SELECT slot_id FROM doses WHERE due_date=?", d0.isoformat())}
    g = groups_map(c)
    for i in range(0, 730):
        day = d0 + timedelta(days=i)
        if end and day > end:
            return {"days_left": None, "run_out_date": None, "horizon": False, "covers_course": True}
        todays = [x for x in slots if day.weekday() in slot_days(x)]
        todays.sort(key=lambda x: slot_time(x, g) or "99:99")
        for x in todays:
            if i == 0 and x["id"] in done_today:
                continue
            if s + 1e-9 < x["qty"]:
                return {"days_left": i, "run_out_date": day.isoformat(), "horizon": False}
            s -= x["qty"]
    return {"days_left": None, "run_out_date": None, "horizon": True}


def med_view(c, m):
    g = groups_map(c)
    slots = rows(c, "SELECT * FROM slots WHERE med_id=? ORDER BY id", m["id"])
    for s in slots:
        s["days_list"] = sorted(slot_days(s))
        s["group_name"] = g[s["group_id"]]["name"] if s["group_id"] in g else None
        s["effective_time"] = slot_time(s, g)
    rules = rows(c, """SELECT r.id, r.anchor_med_id, r.min_minutes, a.name AS anchor_name
                       FROM rules r JOIN meds a ON a.id=r.anchor_med_id WHERE r.med_id=?""", m["id"])
    f = forecast(c, m) if m["status"] == "active" else {"days_left": None, "run_out_date": None}
    st = stock(c, m["id"]) if m["track_stock"] else None
    low = (not m["is_temporary"] and m["status"] == "active" and f.get("days_left") is not None
           and f["days_left"] <= m["low_days"])
    last_refill = one(c, "SELECT MAX(at) AS t FROM stock_events WHERE med_id=? AND kind='refill'", m["id"])
    v = dict(m)
    v.update({"photo": photo_info(c, m["id"]), "slots": slots, "rules": rules, "stock": st, "daily_usage": round(daily_usage(c, m), 3),
              "days_left": f.get("days_left"), "run_out_date": f.get("run_out_date"),
              "covers_course": f.get("covers_course", False), "horizon": f.get("horizon", False),
              "low": low, "urgent": bool(low and f["days_left"] <= 2),
              "last_refill": last_refill["t"] if last_refill else None})
    return v


def list_meds(c, status="active"):
    ms = rows(c, "SELECT * FROM meds WHERE status=? ORDER BY is_temporary, name COLLATE NOCASE", status)
    return [med_view(c, m) for m in ms]


# ---------------------------------------------------------------- taking doses

def _insert_dose(c, med_id, slot_id, day, when, qty, status, override):
    cur = c.execute("""INSERT INTO doses(med_id,slot_id,due_date,taken_at,qty,status,override)
                       VALUES(?,?,?,?,?,?,?)""",
                    (med_id, slot_id, day.isoformat(), iso(when), qty, status, int(override)))
    did = cur.lastrowid
    tracked = one(c, "SELECT track_stock FROM meds WHERE id=?", med_id)["track_stock"]
    if status == "taken" and tracked:
        c.execute("INSERT INTO stock_events(med_id,at,delta,kind,dose_id) VALUES(?,?,?,?,?)",
                  (med_id, iso(when), -qty, "dose", did))
    return did


def take_slot(c, slot_id, taken_at=None, override=False, day=None):
    s = need(c, "slots", slot_id)
    m = need(c, "meds", s["med_id"])
    when = taken_at or now()
    day = day or when.date()
    if one(c, "SELECT 1 AS x FROM doses WHERE slot_id=? AND due_date=?", slot_id, day.isoformat()):
        raise Conflict(f"{m['name']} is already logged for today.", "already")
    earliest, waiting = eligibility(c, m["id"], day)
    if not override:
        if waiting:
            raise Conflict(f"{m['name']} should wait until {', '.join(waiting)} has been taken.", "blocked")
        if earliest and when < earliest:
            raise Conflict(f"{m['name']} is not eligible until {fmt_clock(earliest)}.", "blocked")
    return _insert_dose(c, m["id"], slot_id, day, when, s["qty"], "taken", override)


def skip_slot(c, slot_id, day=None):
    s = need(c, "slots", slot_id)
    day = day or today()
    if one(c, "SELECT 1 AS x FROM doses WHERE slot_id=? AND due_date=?", slot_id, day.isoformat()):
        raise Conflict("Already logged for today.", "already")
    return _insert_dose(c, s["med_id"], slot_id, day, now(), 0, "skipped", False)


def take_extra(c, med_id, qty=None, taken_at=None):
    """An unscheduled dose (as-needed meds, or a make-up dose)."""
    m = need(c, "meds", med_id)
    when = taken_at or now()
    if qty is None:
        first = one(c, "SELECT qty FROM slots WHERE med_id=? ORDER BY id LIMIT 1", med_id)
        qty = first["qty"] if first else 1
    return _insert_dose(c, m["id"], None, when.date(), when, qty, "taken", False)


def time_today(hhmm):
    """Today's date at an HH:MM clock time. A time that has not happened yet cannot be logged."""
    try:
        when = hm(today(), hhmm)
    except (ValueError, AttributeError):
        raise Conflict("Couldn't read that time. Try 8:00 AM or 14:30.", "bad_time")
    if when > now():
        raise Conflict("That time hasn't happened yet. Pick a time that is now or earlier.", "future")
    return when


def _when_for(it, at_due):
    """'I took it on time, I just forgot to log it' uses the moment it was due, never a future time."""
    n = now()
    if at_due:
        d = it["due_at"] or it["scheduled"]
        if d:
            return min(datetime.fromisoformat(d), n)
    return n


def take_bucket(c, group_id, taken_at=None, override=False, at_due=False):
    """The 'I took my morning meds' button."""
    g = need(c, "groups", group_id)
    taken, held, first = [], [], None
    for it in today_items(c):
        if it["group_id"] != group_id or it["state"] != "pending":
            continue
        if it["blocked"] and not override:
            held.append(it["name"])
            continue
        when = taken_at or _when_for(it, at_due)
        if not override and it["eligible_at"] and when < datetime.fromisoformat(it["eligible_at"]):
            held.append(it["name"])
            continue
        first = first or when
        taken.append({"name": it["name"], "dose_id": take_slot(c, it["slot_id"], when, override)})
    return {"group": g["name"], "taken": taken, "held": held, "at": iso(first) if first else None}


def skip_bucket(c, group_id):
    g = need(c, "groups", group_id)
    done = []
    for it in today_items(c):
        if it["group_id"] == group_id and it["state"] == "pending":
            skip_slot(c, it["slot_id"])
            done.append(it["name"])
    return {"group": g["name"], "skipped": done}


def set_group_members(c, gid, slot_ids):
    """Make exactly these dose times (slots) the members of a group.

    Slots listed are added (moved here if they were in another group). Slots currently in the group but not
    listed are removed. A removed slot with no time of its own keeps the group's time, so its schedule does
    not silently disappear. A slot that has its own time keeps it (its own time wins over the group's)."""
    g = need(c, "groups", gid)
    want = sorted({int(i) for i in slot_ids})
    valid = {r["id"] for r in rows(c, """SELECT s.id FROM slots s JOIN meds m ON m.id=s.med_id
                                         WHERE m.status='active'""")}
    for i in want:
        if i not in valid:
            raise NotFound(f"slot {i} not found")
    current = {r["id"]: r for r in rows(c, "SELECT * FROM slots WHERE group_id=?", gid)}
    removed = [i for i in current if i not in want]
    added = [i for i in want if i not in current]
    for i in removed:
        s = current[i]
        keep_time = None if s["time"] else g["time"]
        c.execute("UPDATE slots SET group_id=NULL, time=COALESCE(time, ?) WHERE id=?", (keep_time, i))
    for i in added:
        c.execute("UPDATE slots SET group_id=? WHERE id=?", (gid, i))
    return {"group_id": gid, "added": added, "removed": removed}


def take_group_by_name(c, name, **kw):
    g = one(c, "SELECT * FROM groups WHERE lower(name)=lower(?)", name.strip())
    if not g:
        raise NotFound(f"No group named '{name}'")
    return take_bucket(c, g["id"], **kw)


def undo_dose(c, dose_id):
    need(c, "doses", dose_id)
    c.execute("DELETE FROM stock_events WHERE dose_id=?", (dose_id,))
    c.execute("DELETE FROM doses WHERE id=?", (dose_id,))


# ---------------------------------------------------------------- inventory

def refill(c, med_id, qty, note="refill"):
    m = need(c, "meds", med_id)
    if qty <= 0:
        raise Conflict("Refill amount must be more than zero.", "bad")
    c.execute("INSERT INTO stock_events(med_id,at,delta,kind,note) VALUES(?,?,?,?,?)",
              (m["id"], iso(now()), qty, "refill", note))
    # A refilled med is no longer 'low', so clear today's low-stock nag for it
    return stock(c, med_id)


def set_count(c, med_id, count):
    m = need(c, "meds", med_id)
    delta = count - stock(c, med_id)
    if delta:
        c.execute("INSERT INTO stock_events(med_id,at,delta,kind,note) VALUES(?,?,?,?,?)",
                  (m["id"], iso(now()), delta, "adjust", f"counted {count}"))
    return stock(c, med_id)


# ---------------------------------------------------------------- create / update

MED_COLS = ["name", "generic_name", "strength", "form", "purpose", "kind", "notes", "is_temporary",
            "as_needed", "start_date", "end_date", "low_days", "refill_qty", "track_stock"]


def save_med(c, d, med_id=None):
    vals = {k: d[k] for k in MED_COLS if k in d and d[k] is not None}
    for k in ("is_temporary", "as_needed", "track_stock"):
        if k in vals:
            vals[k] = int(bool(vals[k]))
    if med_id is None:
        vals.setdefault("start_date", today().isoformat())
        vals["created_at"] = iso(now())
        cols = ",".join(vals)
        cur = c.execute(f"INSERT INTO meds({cols}) VALUES({','.join('?' * len(vals))})", list(vals.values()))
        med_id = cur.lastrowid
        if d.get("initial_stock") and vals.get("track_stock", 1):
            c.execute("INSERT INTO stock_events(med_id,at,delta,kind,note) VALUES(?,?,?,?,?)",
                      (med_id, iso(now()), d["initial_stock"], "refill", "initial count"))
    else:
        need(c, "meds", med_id)
        if vals:
            sets = ",".join(f"{k}=?" for k in vals)
            c.execute(f"UPDATE meds SET {sets} WHERE id=?", list(vals.values()) + [med_id])
    if d.get("slots") is not None:
        keep = set()
        for s in d["slots"]:
            days = ",".join(str(x) for x in sorted(s.get("days") or range(7)))
            t = s.get("time") or None
            if s.get("id"):
                c.execute("UPDATE slots SET time=?,qty=?,days=?,group_id=? WHERE id=? AND med_id=?",
                          (t, s.get("qty", 1), days, s.get("group_id"), s["id"], med_id))
                keep.add(s["id"])
            else:
                cur = c.execute("INSERT INTO slots(med_id,time,qty,days,group_id) VALUES(?,?,?,?,?)",
                                (med_id, t, s.get("qty", 1), days, s.get("group_id")))
                keep.add(cur.lastrowid)
        if keep:
            c.execute(f"DELETE FROM slots WHERE med_id=? AND id NOT IN ({','.join('?' * len(keep))})",
                      [med_id] + list(keep))
        else:
            c.execute("DELETE FROM slots WHERE med_id=?", (med_id,))
    if d.get("rules") is not None:
        c.execute("DELETE FROM rules WHERE med_id=?", (med_id,))
        for r in d["rules"]:
            if r["anchor_med_id"] == med_id:
                raise Conflict("A medication cannot wait on itself.", "bad")
            back = one(c, "SELECT 1 AS x FROM rules WHERE med_id=? AND anchor_med_id=?", r["anchor_med_id"], med_id)
            if back:
                raise Conflict("Those two meds would wait on each other.", "bad")
            c.execute("INSERT INTO rules(med_id,anchor_med_id,min_minutes) VALUES(?,?,?)",
                      (med_id, r["anchor_med_id"], int(r["min_minutes"])))
    return med_id


DEFAULT_TIMES = {1: ["08:00"], 2: ["08:00", "20:00"], 3: ["08:00", "14:00", "20:00"],
                 4: ["08:00", "12:00", "16:00", "20:00"]}


def quick_add_temp(c, name, qty=1, times_per_day=1, days=None, total_pills=None, times=None,
                   strength="", purpose="", generic_name="", group_id=None):
    """Antibiotic-style course: give it a length in days OR a pill count. It handles the rest."""
    per_day = qty * times_per_day
    if not days and not total_pills:
        raise Conflict("Give me either a number of days or a pill count.", "bad")
    if days and not total_pills:
        total_pills = per_day * days
    if total_pills and not days:
        days = math.ceil(total_pills / per_day)
    times = times or DEFAULT_TIMES.get(times_per_day) or DEFAULT_TIMES[4][:times_per_day]
    start = today()
    end = start + timedelta(days=days - 1)
    return save_med(c, {
        "name": name, "generic_name": generic_name, "strength": strength, "purpose": purpose,
        "kind": "temp", "is_temporary": True, "start_date": start.isoformat(),
        "end_date": end.isoformat(), "initial_stock": total_pills,
        "slots": [{"time": t, "qty": qty, "group_id": group_id} for t in times]})


def sweep(c):
    """Housekeeping: finish temporary courses so they vanish and stop asking for refills."""
    d0 = today()
    done = []
    for m in rows(c, "SELECT * FROM meds WHERE status='active' AND is_temporary=1"):
        ended = m["end_date"] and d0 > date.fromisoformat(m["end_date"])
        last = one(c, "SELECT MAX(due_date) AS d FROM doses WHERE med_id=? AND status='taken'", m["id"])
        emptied = m["track_stock"] and stock(c, m["id"]) <= 0 and last and last["d"] and date.fromisoformat(last["d"]) < d0
        if ended or emptied:
            c.execute("UPDATE meds SET status='completed', completed_at=? WHERE id=?", (iso(now()), m["id"]))
            done.append(m["name"])
    return done


# ---------------------------------------------------------------- Home Assistant summary

def ha_summary(c):
    sweep(c)
    n = now()
    v = today_view(c)
    due = [b for b in v["buckets"] if b["ready"] and b["due_at"] and datetime.fromisoformat(b["due_at"]) <= n]
    pending = [b for b in v["buckets"] if b["pending"]]
    nxt = next((b for b in v["buckets"] if b["pending"] and b["due_at"]
                and datetime.fromisoformat(b["due_at"]) > n), None)
    meds = list_meds(c)
    lows = sorted([m for m in meds if m["low"]], key=lambda m: m["days_left"])
    counted = sorted([m for m in meds if m["days_left"] is not None and not m["is_temporary"]],
                     key=lambda m: m["days_left"])
    return {
        "now": iso(n),
        "due_now_count": len(due), "due_now": [b["name"] for b in due],
        "pending_count": len(pending),
        "next_due": nxt["name"] if nxt else None, "next_due_at": nxt["due_at"] if nxt else None,
        "low_stock_count": len(lows),
        "low_stock": [{"name": m["name"], "days_left": m["days_left"], "run_out_date": m["run_out_date"]}
                      for m in lows],
        "lowest_days_left": counted[0]["days_left"] if counted else None,
        "lowest_med": counted[0]["name"] if counted else None,
        "buckets": [{"name": b["name"], "pending": b["pending"], "done": b["done"]} for b in v["buckets"]],
    }


# ---------------------------------------------------------------- notifications

def _detail():
    return os.environ.get("NOTIFY_DETAIL", "generic")  # 'generic' hides drug names on lock screens


def snooze(c, target, minutes=15):
    c.execute("DELETE FROM snoozes WHERE target=? AND fired=0", (target,))
    c.execute("INSERT INTO snoozes(target,until) VALUES(?,?)", (target, iso(now() + timedelta(minutes=minutes))))


def pending_notifications(c):
    n = now()
    day = n.date().isoformat()
    nag = int(os.environ.get("NAG_MINUTES", "30"))
    nag_max = int(os.environ.get("NAG_MAX", "2"))
    out = []
    view = today_view(c)
    snoozed = {r["target"]: r for r in rows(c, "SELECT * FROM snoozes WHERE fired=0")}
    for b in view["buckets"]:
        if not b["ready"] or not b["due_at"]:
            continue
        due = datetime.fromisoformat(b["due_at"])
        if due > n:
            continue
        target = b["key"]
        title = b["name"]
        names = [i["name"] for i in b["items"] if i["state"] == "pending" and not i["blocked"]]
        if _detail() == "full":
            msg = ("Time for: " + ", ".join(names)) if len(names) > 1 or b["is_group"] else f"Time for {names[0]}"
        else:
            msg = f"Time for your {b['name']}" if b["is_group"] else "A scheduled dose is ready"
        relative = any(i["has_rules"] for i in b["items"])
        if relative and _detail() == "full":
            msg = f"{names[0]} is OK to take now"
        elif relative:
            msg = "A timed dose is ready (spacing rule satisfied)"
        late = int((n - due).total_seconds() // 60)
        if late >= 10:
            msg += f". Due {fmt_clock(due)}, {fmt_late(late)} late."
        actions = [{"action": f"MED_TAKE|{target}", "title": "Taken now"}]
        if late >= 10:  # only offer backdating when it matters
            actions.append({"action": f"MED_TAKEAT|{target}", "title": f"Took it at {fmt_clock(due)}"})
        actions += [{"action": f"MED_SNOOZE|{target}", "title": "Snooze 15 min"},
                    {"action": f"MED_SKIP|{target}", "title": "Skip"}]
        payload = {"type": "dose", "title": title if _detail() == "full" or b["is_group"] else "Medication reminder",
                   "message": msg, "tag": f"med-{target}", "late_minutes": max(late, 0),
                   "nag": max(late, 0) // nag, "actions": actions}
        sz = snoozed.get(target)
        if sz:
            if datetime.fromisoformat(sz["until"]) <= n:
                out.append({"key": f"snooze:{sz['id']}", "payload": payload, "snooze_id": sz["id"]})
            continue
        k = int(((n - due).total_seconds() // 60) // nag)
        if k > nag_max:
            continue
        key = f"due:{target}:{day}:{k}"
        if not one(c, "SELECT 1 AS x FROM notif_log WHERE key=?", key):
            out.append({"key": key, "payload": payload})
    # a snooze whose reminders were all handled in the meantime just expires quietly
    live = {b["key"] for b in view["buckets"] if b["ready"]}
    for t, sz in snoozed.items():
        if t not in live and datetime.fromisoformat(sz["until"]) <= n:
            c.execute("UPDATE snoozes SET fired=1 WHERE id=?", (sz["id"],))
    # low stock: one combined nudge per day, from 9 AM
    if n.hour >= int(os.environ.get("LOW_STOCK_HOUR", "9")):
        lows = [m for m in list_meds(c) if m["low"]]
        key = f"low:{day}"
        if lows and not one(c, "SELECT 1 AS x FROM notif_log WHERE key=?", key):
            lows.sort(key=lambda m: m["days_left"])
            if _detail() == "full":
                msg = "; ".join(f"{m['name']}: {m['days_left']} days left" for m in lows)
            else:
                msg = f"{len(lows)} medication(s) are running low. Open the tracker to see which."
            out.append({"key": key, "payload": {
                "type": "low_stock", "title": "Refill needed soon", "message": msg, "tag": "med-low",
                "urgent": any(m["urgent"] for m in lows), "actions": []}})
    return out


def send_webhook(payload):
    """Standalone mode only: post the reminder to a Home Assistant webhook. (As an add-on, app/ha.py delivers.)"""
    url = os.environ.get("HA_WEBHOOK_URL")
    if not url:
        return False
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status < 300


def run_notifier(c, send=send_webhook):
    sweep(c)
    sent = []
    for note in pending_notifications(c):
        try:
            ok = send(note["payload"])
        except Exception:
            ok = False
        if ok:
            c.execute("INSERT OR REPLACE INTO notif_log(key,sent_at) VALUES(?,?)", (note["key"], iso(now())))
            if note.get("snooze_id"):
                c.execute("UPDATE snoozes SET fired=1 WHERE id=?", (note["snooze_id"],))
            sent.append(note["key"])
    return sent


def _count(n, word="medication"):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _names_if_full(names):
    """Drug names only when alerts are set to show them (the default hides them for lock screens)."""
    return " (" + ", ".join(names) + ")" if names and os.environ.get("NOTIFY_DETAIL", "generic") == "full" else ""


def handle_action(c, action):
    """Buttons on iPhone and Telegram alerts arrive as 'VERB|g3' (group) or 'VERB|s12' (single slot).
    MED_TAKE    = taken just now
    MED_TAKEAT  = took it when it was due, just forgot to log it
    MED_SNOOZE  = ask again in 15 minutes
    MED_SKIP    = skipped on purpose
    Always returns a short 'message' the button press can show back to you."""
    try:
        verb, target = action.split("|", 1)
        kind, num = target[0], int(target[1:])
    except (ValueError, IndexError):
        raise Conflict("Unrecognized action.", "bad")
    if verb == "MED_SNOOZE":
        snooze(c, target)
        return {"ok": True, "message": "Snoozed for 15 minutes",
                "confirm": "⏰ Snoozed for 15 minutes. I'll remind you again then."}
    if verb in ("MED_TAKE", "MED_TAKEAT"):
        at_due = verb == "MED_TAKEAT"
        if kind == "g":
            r = take_bucket(c, num, at_due=at_due)
            if not r["taken"] and not r["held"]:
                raise Conflict("Already logged.", "already")
            msg = f"Logged {len(r['taken'])} as taken" + (" (on time)" if at_due else "")
            if r["held"]:
                msg += f", {len(r['held'])} held for spacing"
            at = datetime.fromisoformat(r["at"]) if r["at"] else now()
            conf = (f"✅ {r['group']} marked as taken at {fmt_clock(at)}: "
                    f"{_count(len(r['taken']))}{_names_if_full([t['name'] for t in r['taken']])}.")
            if r["held"]:
                conf += (f"\n⏳ {_count(len(r['held']))} held back for your spacing rules"
                         f"{_names_if_full(r['held'])}.")
            return {"ok": True, "message": msg, "confirm": conf}
        it = next((i for i in today_items(c) if i["slot_id"] == num), None)
        if not it:
            raise Conflict("That dose is not on today's list.", "bad")
        when = _when_for(it, at_due)
        take_slot(c, num, when)
        label = it["name"] if os.environ.get("NOTIFY_DETAIL", "generic") == "full" else "Dose"
        return {"ok": True, "message": "Logged as taken" + (" (on time)" if at_due else ""),
                "confirm": f"✅ {label} marked as taken at {fmt_clock(when)}."}
    if verb == "MED_SKIP":
        if kind == "g":
            r = skip_bucket(c, num)
            if not r["skipped"]:
                raise Conflict("Already logged.", "already")
            conf = f"⏭ {r['group']} skipped for today: {_count(len(r['skipped']))}."
        else:
            skip_slot(c, num)
            conf = "⏭ Dose skipped."
        return {"ok": True, "message": "Skipped", "confirm": conf}
    raise Conflict("Unrecognized action.", "bad")

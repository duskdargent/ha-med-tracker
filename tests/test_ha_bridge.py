import asyncio
import json
from datetime import datetime

import pytest

from app import ha, logic as L
from app.db import db, init_db

SAT = datetime(2026, 10, 31, 8, 30)


@pytest.fixture(autouse=True)
def ha_env(monkeypatch):
    monkeypatch.setenv("NOTIFY_SERVICES", "notify.mobile_app_phone, mobile_app_pad")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "555")


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MED_DB", str(tmp_path / "t.db"))
    init_db()
    L.set_now(SAT)
    with db() as c:
        g = c.execute("INSERT INTO groups(name,time) VALUES('Morning Meds','08:00')").lastrowid
        a = L.save_med(c, {"name": "Med A", "initial_stock": 30, "slots": [{"qty": 1, "group_id": g}]})
    yield g, a
    L.set_now(None)


def states(**kw):
    """Fake GET for toggle states."""
    def get(method, path, payload=None, timeout=10):
        name = path.split("/states/")[1]
        return {"state": kw[name]} if name in kw else None
    return get


DOSE = {"type": "dose", "title": "Morning Meds", "message": "Time for your Morning Meds", "tag": "med-g1",
        "nag": 0, "actions": [{"action": "MED_TAKE|g1", "title": "Taken now"},
                              {"action": "MED_TAKEAT|g1", "title": "Took it at 8:00 AM"}]}


def test_deliver_to_phones_and_telegram(monkeypatch):
    calls = []
    ok = ha.deliver(DOSE, call=lambda d, s, data: calls.append((d, s, data)), get=states())
    assert ok
    assert [(d, s) for d, s, _ in calls] == [("notify", "mobile_app_phone"), ("notify", "mobile_app_pad"),
                                             ("telegram_bot", "send_message")]
    tg = calls[2][2]
    assert tg["chat_id"] == 555 and "target" not in tg and tg["title"] == "*Morning Meds*"
    assert tg["inline_keyboard"] == [[["Taken now", "/MED_TAKE|g1"]], [["Took it at 8:00 AM", "/MED_TAKEAT|g1"]]]
    phone = calls[0][2]
    assert phone["data"]["actions"][0] == {"action": "MED_TAKE|g1", "title": "Taken now"}
    assert phone["data"]["tag"] == "med-g1" and phone["message"] == "Time for your Morning Meds"


def test_toggles_and_telegram_escalation():
    calls = []
    rec = lambda d, s, data: calls.append(d)
    assert ha.deliver(DOSE, call=rec, get=states(**{ha.TOGGLE_PHONE: "off"}))
    assert calls == ["telegram_bot"]
    calls.clear()
    # Telegram only from the second reminder on
    ha.deliver(DOSE, call=rec, get=states(**{ha.TELEGRAM_AFTER: "1.0"}))
    assert "telegram_bot" not in calls
    calls.clear()
    ha.deliver({**DOSE, "nag": 1}, call=rec, get=states(**{ha.TELEGRAM_AFTER: "1.0"}))
    assert "telegram_bot" in calls
    # everything switched off: handled quietly, not retried forever
    calls.clear()
    assert ha.deliver(DOSE, call=rec, get=states(**{ha.TOGGLE_PHONE: "off", ha.TOGGLE_TELEGRAM: "off"}))
    assert calls == []


def test_failed_delivery_is_retried():
    def boom(*a):
        raise RuntimeError("down")
    assert ha.deliver(DOSE, call=boom, get=states()) is False


def test_low_stock_notice_has_no_buttons_and_ignores_escalation():
    calls = []
    note = {"type": "low_stock", "title": "Refill needed soon", "message": "1 medication(s) are running low.",
            "tag": "med-low", "actions": []}
    ha.deliver(note, call=lambda d, s, data: calls.append((d, data)), get=states(**{ha.TELEGRAM_AFTER: "2"}))
    assert [d for d, _ in calls] == ["notify", "notify", "telegram_bot"]
    assert "actions" not in calls[0][1]["data"] and "inline_keyboard" not in calls[2][1]


def test_iphone_button_logs_dose_and_clears_alerts(setup):
    g, a = setup
    calls = []
    ha.process_event("mobile_app_notification_action", {"action": f"MED_TAKE|g{g}"},
                     call=lambda d, s, data: calls.append((d, s, data)))
    with db() as c:
        assert L.stock(c, a) == 29
    assert ("notify", "mobile_app_phone", {"message": "clear_notification", "data": {"tag": f"med-g{g}"}}) in calls


def test_unrelated_button_is_ignored(setup):
    calls = []
    ha.process_event("mobile_app_notification_action", {"action": "SOMETHING_ELSE"}, call=lambda *a: calls.append(a))
    ha.process_event("telegram_callback", {"data": "/other"}, call=lambda *a: calls.append(a))
    assert calls == []


def test_telegram_button_answers_removes_keyboard_and_second_tap_says_already(setup):
    g, a = setup
    calls = []
    ev = {"data": f"/MED_TAKE|g{g}", "id": "cb1", "chat_id": 555, "message": {"message_id": 77}}
    ha.process_event("telegram_callback", ev, call=lambda d, s, data: calls.append((d, s, data)))
    names = [(d, s) for d, s, _ in calls]
    assert ("telegram_bot", "answer_callback_query") in names and ("telegram_bot", "edit_replymarkup") in names
    assert calls[0][2]["callback_query_id"] == "cb1" and "Logged 1" in calls[0][2]["message"]
    calls.clear()
    ha.process_event("telegram_callback", ev, call=lambda d, s, data: calls.append((d, s, data)))
    assert calls[0][2]["message"] == "Already logged."
    assert not any(s == "edit_replymarkup" for _, s, _ in calls)
    sent = [data for _, s, data in calls if s == "send_message"]
    assert len(sent) == 1 and sent[0]["message"].startswith("ℹ️") and "Already logged" in sent[0]["message"]
    with db() as c:
        assert L.stock(c, a) == 29       # not double counted


def test_telegram_tap_posts_confirmation_in_chat(setup):
    g, a = setup
    calls = []
    ev = {"data": f"/MED_TAKE|g{g}", "id": "cb1", "chat_id": 555, "message": {"message_id": 77}}
    ha.process_event("telegram_callback", ev, call=lambda d, s, data: calls.append((d, s, data)))
    sent = [data for d, s, data in calls if (d, s) == ("telegram_bot", "send_message")]
    assert len(sent) == 1
    m = sent[0]
    assert m["chat_id"] == 555 and m["reply_to_message_id"] == 77 and m["disable_notification"] is True
    assert m["message"] == "✅ Morning Meds marked as taken at 8:30 AM: 1 medication."   # no drug names by default
    assert "Med A" not in m["message"]


def test_confirmation_shows_names_only_when_alerts_are_full(setup, monkeypatch):
    g, a = setup
    monkeypatch.setenv("NOTIFY_DETAIL", "full")
    calls = []
    ev = {"data": f"/MED_TAKE|g{g}", "id": "cb1", "chat_id": 555, "message": {"message_id": 77}}
    ha.process_event("telegram_callback", ev, call=lambda d, s, data: calls.append((d, s, data)))
    sent = [data for _, s, data in calls if s == "send_message"][0]
    assert "Med A" in sent["message"]


def test_confirmation_survives_a_failed_answer_call(setup):
    g, a = setup
    calls = []

    def call(d, s, data):
        calls.append(s)
        if s == "answer_callback_query":
            raise RuntimeError("telegram said no")
    ev = {"data": f"/MED_TAKE|g{g}", "id": "cb1", "chat_id": 555, "message": {"message_id": 77}}
    ha.process_event("telegram_callback", ev, call=call)
    assert "send_message" in calls and "edit_replymarkup" in calls


def test_script_event_takes_group(setup):
    g, a = setup
    ha.process_event("med_tracker_take_group", {"group": "morning meds"}, call=lambda *a: None)
    with db() as c:
        assert L.stock(c, a) == 29


def test_script_event_unknown_group_reports_to_ha(setup):
    calls = []
    ha.process_event("med_tracker_take_group", {"group": "Nope"}, call=lambda d, s, data: calls.append((d, s)))
    assert calls == [("persistent_notification", "create")]


def test_push_states(setup):
    posted = {}
    ha.push_states(post=lambda m, path, payload=None, timeout=10: posted.update({path: payload}))
    assert set(posted) == {"/states/sensor.meds_due_now", "/states/sensor.meds_lowest_days_left",
                           "/states/sensor.meds_low_stock"}
    assert posted["/states/sensor.meds_due_now"]["state"] == 1       # 8:30 and Morning Meds were due at 8:00
    assert posted["/states/sensor.meds_lowest_days_left"]["state"] == 30


def test_listener_speaks_home_assistant_websocket_protocol(setup, monkeypatch):
    import websockets
    g, a = setup
    seen = {"subs": []}

    async def fake_ha(ws):
        await ws.send(json.dumps({"type": "auth_required"}))
        auth = json.loads(await ws.recv())
        seen["token"] = auth["access_token"]
        await ws.send(json.dumps({"type": "auth_ok"}))
        for _ in ha.EVENTS:
            m = json.loads(await ws.recv())
            seen["subs"].append(m["event_type"])
            await ws.send(json.dumps({"id": m["id"], "type": "result", "success": True}))
        await ws.send(json.dumps({"id": 1, "type": "event", "event": {
            "event_type": "med_tracker_take_group", "data": {"group": "Morning Meds"}}}))
        await asyncio.sleep(0.5)

    async def run():
        async with websockets.serve(fake_ha, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setattr(ha, "WS", f"ws://127.0.0.1:{port}")
            monkeypatch.setenv("SUPERVISOR_TOKEN", "tok")
            monkeypatch.setattr(ha, "push_states", lambda *a, **k: None)
            monkeypatch.setattr(ha, "call_service", lambda *a, **k: None)
            task = asyncio.create_task(ha.listen())
            await asyncio.sleep(0.4)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(run())
    assert seen["token"] == "tok" and seen["subs"] == ha.EVENTS
    with db() as c:
        assert L.stock(c, a) == 29

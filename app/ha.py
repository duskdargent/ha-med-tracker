"""Bridge to Home Assistant, used only when running as a Home Assistant app (add-on).

Why this exists: the app talks to Home Assistant itself, through the Supervisor proxy, so no
passwords, keys, or webhook secrets are needed.
- deliver(): sends a reminder to iPhone/iPad (notify.mobile_app_*) and Telegram (private chat only).
- listen(): subscribes to button taps (iPhone, Telegram) and the "Took Morning Meds" script events.
- push_states(): publishes three sensors for dashboards and automations.
"""
import asyncio
import json
import logging
import os
import urllib.error
import urllib.request

from . import logic as L
from .db import db

log = logging.getLogger("meds.ha")

API = "http://supervisor/core/api"
WS = "ws://supervisor/core/websocket"
EVENTS = ["mobile_app_notification_action", "telegram_callback", "med_tracker_take_group"]

TOGGLE_PHONE = "input_boolean.meds_alert_iphone_and_ipad"
TOGGLE_TELEGRAM = "input_boolean.meds_alert_telegram"
TELEGRAM_AFTER = "input_number.meds_telegram_starts_at_reminder"


def _token():
    return os.environ.get("SUPERVISOR_TOKEN", "")


def api(method, path, payload=None, timeout=10):
    """Call the Home Assistant REST API. Returns parsed JSON, or None on 404."""
    req = urllib.request.Request(
        API + path, method=method,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def call_service(domain, service, data):
    return api("POST", f"/services/{domain}/{service}", data)


def get_state(entity_id, get=api):
    s = get("GET", f"/states/{entity_id}")
    return s.get("state") if s else None


def _phone_services():
    out = []
    for s in os.environ.get("NOTIFY_SERVICES", "").split(","):
        s = s.strip()
        if s:
            out.append(s[len("notify."):] if s.startswith("notify.") else s)
    return out


def _chat_id():
    v = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    return int(v) if v.lstrip("-").isdigit() and int(v) != 0 else None


def keyboard_rows(actions):
    """Telegram inline keyboard, one button per row. Each button is a (label, callback) pair, which is the
    form Home Assistant's telegram_bot.send_message accepts for inline keyboards."""
    return [[[a["title"], "/" + a["action"]]] for a in actions]


def deliver(payload, call=call_service, get=api):
    """Send one reminder. Returns True when it was handled (even if both channels are switched off),
    False when every attempted channel failed, so the notifier tries again next minute."""
    is_dose = payload.get("type") == "dose"
    nag = int(payload.get("nag", 0)) if is_dose else 99     # non-dose notices skip the escalation delay
    attempted = ok = 0

    if get_state(TOGGLE_PHONE, get) != "off":
        data = {"tag": payload.get("tag"), "group": "meds",
                "push": {"interruption-level": "time-sensitive" if is_dose else "active"}}
        if payload.get("actions"):
            data["actions"] = [{"action": a["action"], "title": a["title"]} for a in payload["actions"]]
        for svc in _phone_services():
            attempted += 1
            try:
                call("notify", svc, {"title": payload["title"], "message": payload["message"], "data": data})
                ok += 1
            except Exception:
                log.exception("phone notify failed: %s", svc)

    chat = _chat_id()
    if chat and get_state(TOGGLE_TELEGRAM, get) != "off":
        after = get_state(TELEGRAM_AFTER, get)
        try:
            after = int(float(after))
        except (TypeError, ValueError):
            after = 0
        if nag >= after:
            attempted += 1
            data = {"chat_id": chat, "title": f"*{payload['title']}*", "message": payload["message"]}
            if payload.get("actions"):
                data["inline_keyboard"] = keyboard_rows(payload["actions"])
            try:
                call("telegram_bot", "send_message", data)
                ok += 1
            except Exception:
                log.exception("telegram send failed")

    return ok > 0 or attempted == 0


def _run_action(action):
    try:
        with db() as c:
            return L.handle_action(c, action)
    except L.Conflict as e:
        return {"ok": False, "message": e.message}
    except L.NotFound as e:
        return {"ok": False, "message": str(e)}


def _tg(call, service, data):
    """One Telegram call. A failure is logged and never blocks the steps after it."""
    try:
        call("telegram_bot", service, data)
        return True
    except Exception:
        log.exception("telegram %s failed", service)
        return False


def _clear_phone_alerts(tag, call):
    """After a dose is handled, remove the alert from every phone so it is not answered twice."""
    for svc in _phone_services():
        try:
            call("notify", svc, {"message": "clear_notification", "data": {"tag": tag}})
        except Exception:
            log.exception("clear notification failed: %s", svc)


def process_event(event_type, data, call=call_service):
    """Handle one Home Assistant event. Never raises."""
    try:
        if event_type == "mobile_app_notification_action":
            action = str(data.get("action", ""))
            if not action.startswith("MED_"):
                return
            res = _run_action(action)
            if res.get("ok"):
                _clear_phone_alerts("med-" + action.split("|", 1)[1], call)
        elif event_type == "telegram_callback":
            cmd = str(data.get("data", ""))
            if not cmd.startswith("/MED_"):
                return
            action = cmd[1:]
            res = _run_action(action)
            _tg(call, "answer_callback_query",
                {"callback_query_id": data.get("id"), "message": res.get("message", "Done")})
            msg = data.get("message") or {}
            mid = msg.get("message_id") if isinstance(msg, dict) else None
            chat = data.get("chat_id") or _chat_id()
            if res.get("ok"):
                if mid and chat:
                    _tg(call, "edit_replymarkup", {"chat_id": chat, "message_id": mid, "inline_keyboard": []})
            # Say what happened in the chat itself, so a tap is never left looking unanswered.
            text = res.get("confirm") if res.get("ok") else f"ℹ️ {res.get('message', 'Nothing was changed.')}"
            if text and chat:
                out = {"chat_id": chat, "message": text, "parse_mode": "plain_text", "disable_notification": True}
                if mid:
                    out["reply_to_message_id"] = mid
                _tg(call, "send_message", out)
            if res.get("ok"):
                _clear_phone_alerts("med-" + action.split("|", 1)[1], call)
        elif event_type == "med_tracker_take_group":
            group = str(data.get("group", ""))
            try:
                with db() as c:
                    r = L.take_group_by_name(c, group)
                log.info("took group %s: %s", group, [t["name"] for t in r["taken"]])
            except (L.Conflict, L.NotFound) as e:
                call("persistent_notification", "create",
                     {"title": "Med Tracker", "message": getattr(e, "message", str(e)),
                      "notification_id": "med_tracker_group"})
        else:
            return
        push_states()
    except Exception:
        log.exception("event handling failed: %s", event_type)


def push_states(post=api):
    """Publish sensors. They are re-published every minute, so they survive a Home Assistant restart."""
    with db() as c:
        s = L.ha_summary(c)
    post("POST", "/states/sensor.meds_due_now", {
        "state": s["due_now_count"],
        "attributes": {"friendly_name": "Meds Due Now", "icon": "mdi:pill", "due_now": s["due_now"],
                       "next_due": s["next_due"], "next_due_at": s["next_due_at"],
                       "pending_count": s["pending_count"]}})
    post("POST", "/states/sensor.meds_lowest_days_left", {
        "state": s["lowest_days_left"] if s["lowest_days_left"] is not None else "unknown",
        "attributes": {"friendly_name": "Meds Fewest Days Left", "icon": "mdi:calendar-alert",
                       "unit_of_measurement": "d", "lowest_med": s["lowest_med"]}})
    post("POST", "/states/sensor.meds_low_stock", {
        "state": s["low_stock_count"],
        "attributes": {"friendly_name": "Meds Running Low", "icon": "mdi:alert-circle-outline",
                       "low_stock": s["low_stock"]}})


async def listen():
    """Stay connected to Home Assistant and react to button taps. Reconnects forever."""
    import websockets
    delay = 2
    while True:
        try:
            async with websockets.connect(WS, max_size=None) as ws:
                await ws.recv()  # auth_required
                await ws.send(json.dumps({"type": "auth", "access_token": _token()}))
                reply = json.loads(await ws.recv())
                if reply.get("type") != "auth_ok":
                    raise RuntimeError(f"Home Assistant refused the connection: {reply}")
                for i, et in enumerate(EVENTS, 1):
                    await ws.send(json.dumps({"id": i, "type": "subscribe_events", "event_type": et}))
                log.info("listening for button taps")
                delay = 2
                async for raw in ws:
                    m = json.loads(raw)
                    if m.get("type") == "event":
                        ev = m["event"]
                        await asyncio.to_thread(process_event, ev["event_type"], ev.get("data") or {})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Home Assistant connection lost; retrying in %ss", delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)

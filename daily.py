"""Daily 14:00 job.

- Writes data/prices.json (today + tomorrow, hourly, all-in) for the price page.
- Once per day, after writeup_hour and when tomorrow's prices are out:
  sends the write-up for tomorrow and schedules the warnings with ntfy's delayed delivery.

Usage:
  python daily.py            normal scheduled run
  python daily.py --force    send tomorrow's write-up again even if already sent
  python daily.py --dry-run  print everything, send nothing, write nothing
  python daily.py --test     send one test notification
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import elpris as E

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
STATE = DATA / "state.json"
PRICES = DATA / "prices.json"

DOT = {"cheap": "🟢", "normal": "🟡", "expensive": "🔴"}
NAME = {"cheap": "Cheap", "normal": "Normal", "expensive": "Expensive"}


# ---------------------------------------------------------------- ntfy

def ntfy(title, message, priority=3, tags=None, at=None, dry=False):
    url = (os.environ.get("NTFY_URL") or "https://ntfy.sh").rstrip("/")
    topic = os.environ.get("NTFY_TOPIC", "")
    body = {"topic": topic, "title": title, "message": message, "priority": priority}
    if tags:
        body["tags"] = tags
    if at:
        body["delay"] = str(int(at.timestamp()))
    when = f" at {E.local(at):%a %H:%M}" if at else ""
    print(f"--- ntfy p{priority}{when}: {title}\n{message}\n")
    if dry:
        return
    if not topic:
        raise SystemExit("NTFY_TOPIC is not set")
    headers = {"Content-Type": "application/json"}
    if os.environ.get("NTFY_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["NTFY_TOKEN"]
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()


# ---------------------------------------------------------------- quiet hours

def in_quiet(cfg, t):
    h = E.local(t).hour
    qs, qe = cfg["quiet_start_hour"], cfg["quiet_end_hour"]
    return (h >= qs or h < qe) if qs > qe else (qs <= h < qe)


def after_quiet(cfg, t):
    """First moment after quiet hours end, from local time t."""
    loc = E.local(t)
    end = loc.replace(hour=cfg["quiet_end_hour"], minute=0, second=0, microsecond=0)
    if end <= loc:
        end += timedelta(days=1)
    return end.astimezone(timezone.utc)


def notify_time(cfg, start, end, minutes_before, loud):
    """When to send an alert for a window [start, end). None = skip."""
    t = start - timedelta(minutes=minutes_before)
    if loud or not in_quiet(cfg, t):
        return t
    t = after_quiet(cfg, t)
    return t if t < end - timedelta(minutes=30) else None


# ---------------------------------------------------------------- write-up

def kr(x):
    return f"{x:.2f}".replace(".", ",")


def build(cfg, slots, hours, day):
    """Return (title, body, alerts) for local date `day`."""
    dh = [h for h in hours if E.local(h["t"]).date() == day]
    ds = [s for s in slots if E.local(s["t"]).date() == day]
    lo = min(dh, key=lambda h: h["kr"])
    hi = max(dh, key=lambda h: h["kr"])
    avg = sum(h["kr"] for h in dh) / len(dh)

    lines = []
    for cat in ("cheap", "normal", "expensive"):
        rs = E.runs(dh, lambda h, c=cat: h["cat"] == c)
        if rs:
            parts = [f"{E.span(r)} ({kr(min(x['kr'] for x in r))}–{kr(max(x['kr'] for x in r))})"
                     if len(r) > 1 else f"{E.span(r)} ({kr(r[0]['kr'])})" for r in rs]
            lines.append(f"{DOT[cat]} {NAME[cat]}: " + ", ".join(parts))
    lines.append("")
    lines.append(f"Cheapest {E.span([lo])}: {kr(lo['kr'])} kr · Priciest {E.span([hi])}: {kr(hi['kr'])} kr · Avg {kr(avg)} kr")

    # warnings
    alerts = []
    warn = E.runs(dh, lambda h: h["kr"] >= cfg["warn_expensive_kr"])
    if warn:
        lines.append("")
        lines.append(f"⚠️ Warnings set ({cfg['warn_minutes_before'] // 60} h ahead):")
    for r in warn:
        start, end = r[0]["t"], r[-1]["t"] + timedelta(hours=1)
        peak = max(x["kr"] for x in r)
        extreme = peak >= cfg["warn_extreme_kr"]
        at = notify_time(cfg, start, end, cfg["warn_minutes_before"], loud=extreme)
        label = "EXTREME" if extreme else "Expensive"
        lines.append(f"{'🚨' if extreme else '🔴'} {E.span(r)} up to {kr(peak)} kr"
                     + ("" if at else " (in quiet hours, no ping)"))
        if at:
            alerts.append(dict(
                at=at,
                title=f"{'🚨' if extreme else '🔴'} {label} power {E.hhmm(start)}–{E.hhmm(end)}",
                message=f"Up to {kr(peak)} kr/kWh from {E.hhmm(start)} to {E.hhmm(end)}. "
                        f"Run washer, dryer and dishwasher before or after.",
                priority=5 if extreme else 4,
                tags=["rotating_light"] if extreme else ["warning"]))

    # very cheap power
    cheap = E.runs(dh, lambda h: h["kr"] <= cfg["cheap_alert_kr"] or h["spot"] <= 0)
    if cheap:
        lines.append("")
        lines.append("💸 Very cheap: " + ", ".join(
            f"{E.span(r)} (from {kr(min(x['kr'] for x in r))} kr)" for r in cheap))
    for r in cheap:
        start, end = r[0]["t"], r[-1]["t"] + timedelta(hours=1)
        at = notify_time(cfg, start, end, cfg["cheap_alert_minutes_before"], loud=False)
        if at:
            low = min(x["kr"] for x in r)
            when = f"{E.hhmm(start)}–{E.hhmm(end)}" if at < start else f"now until {E.hhmm(end)}"
            alerts.append(dict(
                at=at, title=f"💸 Very cheap power {when}",
                message=f"Down to {kr(low)} kr/kWh. Good time for laundry and the dishwasher.",
                priority=3, tags=["money_with_wings"]))

    # appliances
    if cfg.get("appliances"):
        lines.append("")
        lines.append("Best start times:")
        day_start = min(s["t"] for s in ds)
        day_end = max(s["t"] for s in ds) + timedelta(minutes=15)
        for a in cfg["appliances"]:
            b = E.best_start(ds, a["hours"], day_start, day_end)
            if not b:
                continue
            st, avg_b, wt, avg_w = b
            save = (avg_w - avg_b) * a["kwh"]
            lines.append(f"{a['emoji']} {a['name']}: {E.hhmm(st)} ({kr(avg_b)} kr/kWh"
                         + (f", ~{save:.0f} kr less than at {E.hhmm(wt)})" if save >= 0.5 else ")"))

    title = f"⚡ {E.local(lo['t']):%a %-d %b}: {kr(lo['kr'])}–{kr(hi['kr'])} kr/kWh"
    return title, "\n".join(lines), alerts


# ---------------------------------------------------------------- main

def main():
    args = set(sys.argv[1:])
    dry = "--dry-run" in args
    cfg = E.load_config()
    now = datetime.now(timezone.utc)
    today = E.local(now).date()
    tomorrow = today + timedelta(days=1)

    if "--test" in args:
        ntfy("⚡ Electricity alerts test", "If you see this, phone notifications work.", dry=dry)
        return

    spot = E.fetch_spot(cfg, today, tomorrow)
    tariffs = E.Tariffs(cfg)
    slots = E.all_in(cfg, spot, tariffs)
    hours = E.categorize(E.hourly(slots))
    have_tomorrow = sum(1 for h in hours if E.local(h["t"]).date() == tomorrow) >= 23
    print(f"{len(slots)} quarter-hours, {len(hours)} hours; tomorrow available: {have_tomorrow}")

    # price page data
    page = {
        "updated": now.isoformat(timespec="seconds"),
        "warn_expensive_kr": cfg["warn_expensive_kr"],
        "warn_extreme_kr": cfg["warn_extreme_kr"],
        "cheap_alert_kr": cfg["cheap_alert_kr"],
        "appliances": cfg.get("appliances", []),
        "hours": [{"t": h["t"].isoformat().replace("+00:00", "Z"),
                   "kr": round(h["kr"], 4), "spot": round(h["spot"], 4), "cat": h["cat"]} for h in hours],
    }
    if not dry:
        DATA.mkdir(exist_ok=True)
        PRICES.write_text(json.dumps(page, ensure_ascii=False, indent=1), encoding="utf-8")

    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if not have_tomorrow:
        print("Tomorrow's prices are not out yet.")
        return
    if E.local(now).hour < cfg["writeup_hour"] and "--force" not in args and not dry:
        print("Before write-up time, only refreshed the page data.")
        return
    if state.get("writeup_for") == tomorrow.isoformat() and "--force" not in args and not dry:
        print("Write-up for tomorrow already sent.")
        return

    title, body, alerts = build(cfg, slots, hours, tomorrow)
    ntfy(title, body, priority=3, tags=["zap"], dry=dry)
    for a in alerts:
        if a["at"] <= now:
            continue
        ntfy(a["title"], a["message"], a["priority"], a["tags"], at=a["at"], dry=dry)

    if not dry:
        state["writeup_for"] = tomorrow.isoformat()
        state["alerts"] = [{"at": a["at"].isoformat(), "title": a["title"]} for a in alerts]
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

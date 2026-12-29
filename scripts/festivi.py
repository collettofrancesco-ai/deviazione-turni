#!/usr/bin/env python3
"""Holidays on Monday-Saturday: the phone still runs its ordinary timetable.

So on those days this script (1) writes the holiday operators into the weekday
variables it reads and (2) switches the deviation itself at 08:00, 16:00 and 00:00.
"""
import re
import subprocess
import sys
import time as time_module
from datetime import datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import schedule_turni as core

STATE_FILE = core.ROOT / "festivi-state.json"
WAIT_WINDOW = timedelta(minutes=65)

def holiday_actions(plan, now):
    """Return (covers, slots) for the weekday holidays around `now`."""
    zone = now.tzinfo
    ops = {(e["data"], e["fascia"]): e["operatore"].strip() for e in plan.get("turni", [])}
    covers, slots = [], []
    for iso in plan.get("festivi", []):
        day = datetime.strptime(iso, "%Y-%m-%d").date()
        if day.weekday() == 6:
            continue
        nxt = day + timedelta(days=1)
        midnight = datetime.combine(day, time(0, 0), tzinfo=zone)
        morning = ops.get((iso, "dom_mattina"))
        evening = ops.get((iso, "dom_pom"))
        night = ops.get((nxt.isoformat(), "dom_notte"))
        # Write the holiday operators into the variables the phone's own timetable
        # will read: 09/15/22 on weekdays, 08/14/20 on Saturdays.
        if day.weekday() == 5:
            timetable = (("weekend", morning), ("we_pom", morning), ("we_notte", evening))
            last_start = 20
        else:
            timetable = (("mattina", morning), ("pomeriggio", morning), ("notte", evening))
            last_start = 22
        if midnight <= now < midnight + timedelta(hours=last_start):
            for key, name in timetable:
                if name:
                    covers.append((f"copertura|{iso}|{key}", key, name, iso))
        for label, start, hours, name in (
            ("dom_mattina", midnight + timedelta(hours=8), 8, morning),
            ("dom_pom", midnight + timedelta(hours=16), 8, evening),
            ("dom_notte", midnight + timedelta(hours=24), 8, night),
        ):
            if name:
                slots.append((f"cambio|{iso}|{label}", start, start + timedelta(hours=hours), name, iso))
    # A shift with "inizio" starts earlier than the phone's own timetable:
    # switch it here; the phone repeats the same operator at its usual time.
    for entry in plan.get("turni", []):
        early = entry.get("inizio")
        rule = core.SHIFT_RULES.get(entry.get("fascia"))
        if not early or not rule:
            continue
        day = datetime.strptime(entry["data"], "%Y-%m-%d").date()
        start = datetime.combine(day, time.fromisoformat(early), tzinfo=zone)
        usual = datetime.combine(day, rule[1], tzinfo=zone)
        if start < usual:
            slots.append((f"anticipo|{entry['data']}|{entry['fascia']}", start, usual, entry["operatore"].strip(), entry["data"]))
    return covers, slots

def load(zone):
    plan = core.load_json(core.PLAN_FILE, {})
    return plan, core.load_json(STATE_FILE, {"events": {}})

def done(state, key, name):
    return state["events"].get(key, {}).get("operatore") == name

def accepted(code):
    return 200 <= code < 300

def main():
    zone = ZoneInfo("Europe/Rome")
    plan, state = load(zone)
    people = core.load_people()
    now = datetime.now(zone)
    covers, slots = holiday_actions(plan, now)
    failed = False
    changed = False

    for key, fascia, name, iso in covers:
        if done(state, key, name):
            continue
        number = people.get(name)
        if not number:
            core.annotate("error", f"Operatore {name} non in rubrica ({key}).")
            failed = True
            continue
        code, _ = core.request_text(f"{core.SET_URL}?{urlencode({f'op_{fascia}': number, f'nome_{fascia}': name})}")
        if accepted(code):
            state["events"][key] = {"data": iso, "operatore": name, "alle": now.isoformat(timespec="seconds")}
            changed = True
            print(f"Copertura {fascia} = {name}.")
        else:
            core.annotate("error", f"MacroDroid ha rifiutato {key} (HTTP {code}).")
            failed = True

    due = [s for s in slots if s[1] <= now < s[2] and not done(state, s[0], s[3])]
    if not due:
        soon = [s for s in slots if now < s[1] <= now + WAIT_WINDOW and not done(state, s[0], s[3])]
        if soon:
            wake = min(s[1] for s in soon)
            print(f"Attendo le {wake:%H:%M} per il cambio.")
            time_module.sleep(max(0, (wake - datetime.now(zone)).total_seconds()) + 2)
            # The plan may have changed while waiting.
            subprocess.run(["git", "pull", "-q", "--rebase", "--autostash", "origin", "gh-pages"], cwd=core.ROOT, check=False)
            plan = core.load_json(core.PLAN_FILE, {})
            people = core.load_people()
            now = datetime.now(zone)
            _, slots = holiday_actions(plan, now)
            due = [s for s in slots if s[1] <= now < s[2] and not done(state, s[0], s[3])]

    for key, start, end, name, iso in due:
        number = people.get(name)
        if not number:
            core.annotate("error", f"Operatore {name} non in rubrica ({key}).")
            failed = True
            continue
        code, _ = core.request_text(f"{core.SET_URL}?{urlencode({'dial_now': number})}")
        if accepted(code):
            time_module.sleep(2)
            code, _ = core.request_text(core.DEVIA_URL)
        if accepted(code):
            state["events"][key] = {"data": iso, "operatore": name, "alle": datetime.now(zone).isoformat(timespec="seconds")}
            changed = True
            print(f"Deviazione immediata su {name} ({key}).")
        else:
            core.annotate("error", f"Cambio non accettato per {key} (HTTP {code}).")
            failed = True

    if changed:
        core.STATE_FILE, previous = STATE_FILE, core.STATE_FILE
        core.save_state(state)
        core.STATE_FILE = previous
    return 1 if failed else 0

if __name__ == "__main__":
    sys.exit(main())

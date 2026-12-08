import csv
import hashlib
import json
import os
import subprocess
import time
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tbilisi")
TOPIC = os.environ.get("NTFY_TOPIC", "")

BUS = "301"
HOME_STOP = os.environ.get("HOME_STOP") or "1029"
BACK_STOP = os.environ.get("BACK_STOP") or "1466"
UNI_STOP = "1386"

# ----- SETTINGS (you can change these numbers) -----
RIDE_MIN = 28          # minutes on the bus, home stop to university stop (safe maximum)
WALK_MIN = 7           # walk from the university stop to the classroom
LATE_OK_MIN = 5        # it is fine to arrive up to this many minutes late
LEAVE_ALERT_MIN = 4    # "leave now" fires when a live bus is 4 to 8 minutes away
LEAVE_ALERT_MAX = 8
TRIP_GAP_MIN = 60      # a class is a new trip if it starts 60+ min after the previous one ends
HOME_GAP_MIN = 90      # offer a "bus home" alert if the next class is 90+ min away
NIGHT_SUMMARY = 21 * 60
MORNING_SUMMARY = 7 * 60 + 30
WATCH_SECONDS = 280    # how long one run keeps checking buses
POLL_SECONDS = 30
# ---------------------------------------------------


def send(title, message, tag="", high=False):
    if not TOPIC:
        print("No topic set.")
        return
    headers = {"Title": title}
    if tag:
        headers["Tags"] = tag
    if high:
        headers["Priority"] = "high"
    req = urllib.request.Request(
        "https://ntfy.sh/" + TOPIC,
        data=message.encode("utf-8"),
        headers=headers,
    )
    urllib.request.urlopen(req, timeout=20)
    print("Sent:", title, "-", message.replace("\n", " | "))


def history(tag, since="10h"):
    # Times of earlier messages with this tag, so we never send the same alert twice.
    times = []
    try:
        url = f"https://ntfy.sh/{TOPIC}/json?poll=1&since={since}"
        with urllib.request.urlopen(url, timeout=20) as r:
            for line in r.read().decode("utf-8").splitlines():
                if not line.strip():
                    continue
                d = json.loads(line)
                if d.get("event") == "message" and tag in (d.get("tags") or []):
                    times.append(d.get("time", 0))
    except Exception as e:
        print("Could not check history:", e)
    return times


def make_tag(*parts):
    return "t" + hashlib.md5("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:10]


def to_min(t):
    h, m = t.strip().split(":")
    return int(h) * 60 + int(m)


def hhmm(m):
    m = int(round(m)) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def load_rows():
    try:
        with open("schedule.csv", newline="", encoding="utf-8") as f:
            return [r for r in csv.DictReader(f) if (r.get("start") or "").strip()]
    except Exception as e:
        print("Could not read schedule:", e)
        return []


def end_of(r):
    e = (r.get("end") or "").strip()
    return to_min(e) if e else to_min(r["start"]) + 60


def is_online(r):
    return (r.get("room") or "").strip().lower() == "online"


def where(r):
    room = (r.get("room") or "").strip()
    if not room:
        return "room not specified"
    return "online" if room.lower() == "online" else "room " + room


def describe(r):
    return f"{r['start'].strip()}-{hhmm(end_of(r))}  {r['class'].strip()}, {where(r)}"


def get_buses(stop):
    # Sorted list of LIVE arrival minutes for the bus, or None if the lookup failed.
    try:
        res = subprocess.run(["node", "arrivals.mjs", stop],
                             capture_output=True, text=True, timeout=40)
    except Exception as e:
        print("Bus lookup crashed:", e)
        return None
    if res.returncode != 0:
        print("Bus lookup failed:", res.stderr.strip()[:300])
        return None
    try:
        data = json.loads(res.stdout)
    except Exception:
        print("Bus data could not be read.")
        return None
    mins = []
    for a in data:
        if str(a.get("shortName", "")).strip() != BUS:
            continue
        m = a.get("realtimeArrivalMinutes")
        if a.get("realtime") and m is not None:
            mins.append(float(m))
    return sorted(mins)


def bus_cache(stop, cache):
    if stop not in cache:
        cache[stop] = get_buses(stop)
    return cache[stop]


def fmt_buses(buses, now_min):
    if buses is None:
        return "could not read bus data"
    if not buses:
        return "no live bus right now"
    return ", ".join(f"{int(round(m))} min ({hhmm(now_min + m)})" for m in buses[:3])


def plan(r):
    s = to_min(r["start"])
    latest = s + LATE_OK_MIN - WALK_MIN - RIDE_MIN   # last time you can be at the home stop
    return s, latest


def find_trips(in_person):
    trips, prev_end = [], None
    for r in in_person:
        s = to_min(r["start"])
        if prev_end is None or s - prev_end >= TRIP_GAP_MIN:
            trips.append(r)
        prev_end = end_of(r)
    return trips


def find_blocks(in_person):
    # (end of class, start of next class or None) where a bus home makes sense
    blocks = []
    for i, r in enumerate(in_person):
        nxt = to_min(in_person[i + 1]["start"]) if i + 1 < len(in_person) else None
        e = end_of(r)
        if nxt is None or nxt - e >= HOME_GAP_MIN:
            blocks.append((e, nxt))
    return blocks


def check_leave(r, now_min, cache, date):
    s, latest = plan(r)
    buses = bus_cache(HOME_STOP, cache)
    cand = [m for m in (buses or []) if LEAVE_ALERT_MIN <= m <= LEAVE_ALERT_MAX]
    if not cand:
        return
    m = cand[0]
    arr = now_min + m
    if arr < latest - 40 or arr > latest + 12:
        return
    tag = make_tag("leave", date, r["start"])
    past = history(tag, "6h")
    if len(past) >= 3:
        return
    if past and time.time() - max(past) < 600:
        return
    reach = arr + RIDE_MIN + WALK_MIN
    late = reach - s
    info = f"{r['class'].strip()} at {r['start'].strip()}, {where(r)}."
    if late <= LATE_OK_MIN:
        text = (f"Bus {BUS} arrives in {int(round(m))} min ({hhmm(arr)}).\n"
                f"Leave now. Get off at stop {UNI_STOP}.\n{info}")
        send("Leave now", text, tag, high=True)
    else:
        text = (f"Bus {BUS} arrives in {int(round(m))} min ({hhmm(arr)}).\n"
                f"You may be about {int(late)} min late. Go anyway! Get off at stop {UNI_STOP}.\n{info}")
        send("You may be late", text, tag, high=True)


def check_home(end, nxt, now_min, cache, date):
    buses = bus_cache(BACK_STOP, cache)
    cand = [m for m in (buses or []) if 3 <= m <= 8]
    if not cand:
        return
    tag = make_tag("home", date, end)
    past = history(tag, "6h")
    if len(past) >= 2:
        return
    if past and time.time() - max(past) < 600:
        return
    m = cand[0]
    text = f"Bus {BUS} arrives at stop {BACK_STOP} in {int(round(m))} min ({hhmm(now_min + m)})."
    if nxt is not None:
        text += f"\nYour next class starts at {hhmm(nxt)}."
    send("Bus 301 from university", text, tag)


def run_test(now, rows, todays, trips):
    now_min = now.hour * 60 + now.minute
    msg = "It works! Your class reminders are connected.\n"
    msg += f"Time now: {now.strftime('%A %H:%M')}\n"
    msg += f"Classes in schedule: {len(rows)}\nClasses today: {len(todays)}\n"
    for r in trips:
        s, latest = plan(r)
        msg += f"Trip for {r['start'].strip()}: last bus at your stop by {hhmm(latest)}\n"
    for stop in (HOME_STOP, BACK_STOP):
        b = get_buses(stop)
        msg += f"Stop {stop}: {fmt_buses(b, now_min)}\n"
    send("Test", msg.strip())


def main():
    now = datetime.now(TZ)
    date = now.date()
    now_min = now.hour * 60 + now.minute
    today_name = now.strftime("%A")
    tomorrow_name = (now + timedelta(days=1)).strftime("%A")

    rows = load_rows()

    def for_day(name):
        return sorted([r for r in rows if (r.get("day") or "").strip().lower() == name.lower()],
                      key=lambda r: to_min(r["start"]))

    todays = for_day(today_name)
    in_person = [r for r in todays if not is_online(r)]
    trips = find_trips(in_person)
    blocks = find_blocks(in_person)
    trip_ids = {id(r) for r in trips}
    print("Now:", now.strftime("%A %H:%M"), "| classes:", len(rows),
          "| today:", len(todays), "| trips:", len(trips))

    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        run_test(now, rows, todays, trips)
        return

    # 1) Night before: what is tomorrow
    if NIGHT_SUMMARY <= now_min <= 23 * 60 + 50:
        tomorrow = for_day(tomorrow_name)
        tag = make_tag("night", tomorrow_name, date)
        if tomorrow and not history(tag):
            n = len(tomorrow)
            send(f"Tomorrow: {tomorrow_name}, {n} class" + ("es" if n != 1 else ""),
                 "\n".join(describe(r) for r in tomorrow), tag)

    # 2) Morning: what is today
    if todays:
        first_start = to_min(todays[0]["start"])
        begin = max(5 * 60, min(MORNING_SUMMARY, first_start - 90))
        if begin <= now_min <= first_start - 20:
            tag = make_tag("morning", date)
            if not history(tag):
                n = len(todays)
                send(f"Today: {today_name}, {n} class" + ("es" if n != 1 else ""),
                     "\n".join(describe(r) for r in todays), tag)

    # 3) About 1 hour before every class (window: 15 to 75 minutes before)
    for r in todays:
        until = to_min(r["start"]) - now_min
        if not (15 <= until <= 75):
            continue
        tag = make_tag("hour", date, r["start"], r["class"])
        if history(tag):
            continue
        msg = (f"{r['class'].strip()}\nTime: {r['start'].strip()}\n"
               f"Classroom: {where(r)}\nStarts in {until} min.")
        if id(r) in trip_ids:
            s, latest = plan(r)
            home = get_buses(HOME_STOP)
            back = get_buses(BACK_STOP)
            msg += f"\n\nBus {BUS} at home stop {HOME_STOP}: {fmt_buses(home, now_min)}"
            msg += f"\nBus {BUS} at university stop {BACK_STOP}: {fmt_buses(back, now_min)}"
            msg += f"\nLast bus to catch from home: at your stop by {hhmm(latest)}."
            msg += f"\nGet off at stop {UNI_STOP}."
        title = "Class in 1 hour" if until >= 50 else f"Class in {until} min"
        send(title, msg, tag)

    # 4) About 30 minutes before each trip: the last bus to catch
    for r in trips:
        s, latest = plan(r)
        until = s - now_min
        if not (20 <= until <= 40):
            continue
        tag = make_tag("last", date, r["start"])
        if history(tag):
            continue
        buses = get_buses(HOME_STOP)
        text = (f"{r['class'].strip()} at {r['start'].strip()}, {where(r)}.\n"
                f"Last bus to catch: at your stop by {hhmm(latest)}.\n")
        if buses is None:
            text += "Could not read bus data. Check the Tbilisi app."
        elif not buses:
            text += f"No live bus {BUS} right now. Check the Tbilisi app."
        else:
            ok = [m for m in buses if now_min + m <= latest]
            if ok:
                text += f"Next {BUS}: in {int(round(ok[0]))} min ({hhmm(now_min + ok[0])})."
            else:
                late = now_min + buses[0] + RIDE_MIN + WALK_MIN - s
                text += (f"Next {BUS}: in {int(round(buses[0]))} min. "
                         f"You would be about {int(late)} min late. Go anyway!")
        send("Bus 301 - last chance", text, tag, high=True)

    # 5) Live watching:

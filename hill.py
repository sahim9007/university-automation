import json
import os
import re
import subprocess
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tbilisi")
TOPIC = os.environ.get("NTFY_TOPIC", "")

# ----- SETTINGS -----
BUS = "301"
UP_BUS = "331"
UNI_STOP = "1386"                                  # where you get off
UP_STOP = os.environ.get("BACK_STOP") or "1466"    # opposite stop where the 331 stops
RIDE_FAST = 20         # shortest ride from home stop to stop 1386
RIDE_SLOW = 28         # longest ride
ALERT_BEFORE = 1.5     # send when your 301 is this many minutes from stop 1386, or less
WATCH_SECONDS = 290
POLL_SECONDS = 20
# --------------------


def fetch(since="100m"):
    try:
        url = f"https://ntfy.sh/{TOPIC}/json?poll=1&since={since}"
        with urllib.request.urlopen(url, timeout=20) as r:
            out = []
            for line in r.read().decode("utf-8").splitlines():
                if line.strip():
                    d = json.loads(line)
                    if d.get("event") == "message":
                        out.append(d)
            return out
    except Exception as e:
        print("Could not read history:", e)
        return []


def send(title, message, tag):
    req = urllib.request.Request(
        "https://ntfy.sh/" + TOPIC,
        data=message.encode("utf-8"),
        headers={"Title": title, "Tags": tag, "Priority": "high"},
    )
    urllib.request.urlopen(req, timeout=20)
    print("Sent:", title, "-", message.replace("\n", " | "))


def hhmm(m):
    m = int(round(m)) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def get_live(stop, bus):
    # Sorted list of LIVE arrival minutes for this bus at this stop, or None if the lookup failed.
    try:
        res = subprocess.run(["node", "arrivals.mjs", stop],
                             capture_output=True, text=True, timeout=40)
        if res.returncode != 0:
            print("Bus lookup failed:", res.stderr.strip()[:200])
            return None
        data = json.loads(res.stdout)
    except Exception as e:
        print("Bus lookup error:", e)
        return None
    mins = []
    for a in data:
        if str(a.get("shortName", "")).strip() != bus:
            continue
        m = a.get("realtimeArrivalMinutes")
        if a.get("realtime") and m is not None:
            mins.append(float(m))
    return sorted(mins)


def boarded_times(msgs):
    # From each "Leave now" message, the time your bus reaches the home stop.
    times = []
    for d in msgs:
        if d.get("title") not in ("Leave now", "You may be late"):
            continue
        m = re.search(r"\((\d\d):(\d\d)\)", d.get("message", ""))
        if m:
            times.append(int(m.group(1)) * 60 + int(m.group(2)))
    return sorted(set(times))


def build_message(t, ups, now_min):
    if t < 0.5:
        head = f"Your bus {BUS} is reaching stop {UNI_STOP} now."
    else:
        head = f"Your bus {BUS} reaches stop {UNI_STOP} in about {int(round(t))} min."

    if ups is None:
        return head + f"\nCould not read live data for bus {UP_BUS}. Walk up, or check the Tbilisi app."
    if not ups:
        return head + f"\nNo live bus {UP_BUS} at stop {UP_STOP} right now. Walk up."

    after = [x for x in ups if x - t >= 1]
    if not after:
        return (head + f"\nBus {UP_BUS} reaches stop {UP_STOP} in {int(round(ups[0]))} min, "
                f"before you get off. You will miss it. Walk up.")
    x = after[0]
    wait = x - t
    when = f"at {hhmm(now_min + x)} (in {int(round(x))} min)"
    if wait <= 5:
        return (head + f"\nBus {UP_BUS} arrives at stop {UP_STOP} {when}.\n"
                f"Get off at {UNI_STOP}, cross the road and catch it up the hill.")
    return (head + f"\nNext bus {UP_BUS} at stop {UP_STOP} is {when}, about {int(round(wait))} min "
            f"after you get off. Probably quicker to walk up.")


def main():
    if not TOPIC:
        return
    deadline = time.time() + WATCH_SECONDS
    while True:
        msgs = fetch()
        now = datetime.now(TZ)
        now_min = now.hour * 60 + now.minute + now.second / 60
        done = {t for d in msgs for t in (d.get("tags") or [])}
        active = False
        for board in boarded_times(msgs):
            fast, slow = board + RIDE_FAST, board + RIDE_SLOW
            mid = (fast + slow) / 2
            tag = f"uni{board}"
            if tag in done or not (fast - 10 <= now_min <= slow + 4):
                continue
            active = True

            t, live = None, False
            at_uni = get_live(UNI_STOP, BUS)
            if at_uni:
                near = [m for m in at_uni if fast - 3 <= now_min + m <= slow + 3]
                if near:
                    t = min(near, key=lambda m: abs(now_min + m - mid))
                    live = True
            if t is None:
                t = max(mid - now_min, 0)
            print("Boarded", hhmm(board), "| arrival window", hhmm(fast), "-", hhmm(slow),
                  "| in", round(t, 1), "min | live:", live)
            if t > ALERT_BEFORE:
                continue

            ups = get_live(UP_STOP, UP_BUS)
            send("Bus 301 reaching stop " + UNI_STOP, build_message(t, ups, now_min), tag)
        if not active or time.time() + POLL_SECONDS > deadline:
            break
        time.sleep(POLL_SECONDS)


main()

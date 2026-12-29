"""Keep the published lineups close to the league's own while they can still change.

The hourly refresh can start late or be skipped, and then a trade, a drop or a bench swap right before tip-off
leaves the scoreboard counting the wrong players. This runs from two hours before the day's first game until its last
one tips off (lineups are locked by then), compares both lineups of my matchup with the published data/score.json, and
starts a quick refresh (deploy.yml) when they differ. Needs $LEAGUE_URL, and $GITHUB_TOKEN with "actions: write"."""
import datetime as dt, json, os, sys, time, urllib.request

from fetch_score import ET, SCORES, day_page

REPO = os.environ.get("GITHUB_REPOSITORY", "")
SITE = "https://{}.github.io/{}".format(*(REPO.split("/") if "/" in REPO else ("", "")))
API = f"https://api.github.com/repos/{REPO}/actions/workflows/deploy.yml"
EVERY = 150            # seconds between looks
LEAD = dt.timedelta(hours=2)
LAST = dt.timedelta(minutes=5)     # one more look after the last tip-off, for a change made just before it
LIMIT = dt.timedelta(hours=5, minutes=30)  # a job can't run longer than 6 hours: the next one takes over


def read(url, body=None, headers=None):
    req = urllib.request.Request(url, headers=headers or {}, data=json.dumps(body).encode() if body else None)
    with urllib.request.urlopen(req, timeout=30) as r:
        t = r.read()
    return json.loads(t) if t else None


def tips(day):
    """Tip-off times of that day's games, first to last."""
    events = read(f"{SCORES}?dates={day:%Y%m%d}").get("events", [])
    off = ("STATUS_POSTPONED", "STATUS_CANCELED")
    return sorted(dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00")) for e in events if e["status"]["type"].get("name") not in off)


def lineup(rows):
    return sorted((r["slot"], r["name"]) for r in rows)


def changed(day):
    """What differs between the league and the published lineups of my matchup, or None when they're the same."""
    pub = read(f"{SITE}/data/score.json?t={int(time.time())}")
    for tid in (pub["me"], pub["opp"]):
        now = lineup(day_page(tid, day))
        if not now:
            raise ValueError("no lineup on the team page")
        was = lineup(pub["teams"][str(tid)]["days"].get(day, []))
        if now != was:
            return f"{pub['teams'][str(tid)]['name']}: {[x for x in was if x not in now]} -> {[x for x in now if x not in was]}"
    return None


def refresh():
    """Start a quick refresh, unless one is already waiting to start: it will read the new lineups too."""
    h = {"authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "accept": "application/vnd.github+json"}
    runs = read(f"{API}/runs?per_page=10", headers=h)["workflow_runs"]
    if any(r["status"] in ("queued", "pending", "waiting", "requested") for r in runs):
        return print("  a refresh is already waiting to start")
    read(f"{API}/dispatches", {"ref": "main", "inputs": {"quick": "true"}}, h)
    print("  started a quick refresh")


def main():
    if not os.environ.get("LEAGUE_URL"):
        sys.exit("LEAGUE_URL is not set")
    began = dt.datetime.now(ET)
    day, times = began.date(), tips(began.date())
    if not times or not times[0] - LEAD <= began <= times[-1] + LAST:
        return print("no lineups to watch now, games tip off:", [f"{t.astimezone(ET):%H:%M}" for t in times])
    print(f"watching until {times[-1].astimezone(ET):%H:%M}")
    wait, hold = 5, None  # minutes until a refresh may be started again; longer each time one didn't help
    while (now := dt.datetime.now(ET)) <= times[-1] + LAST and now - began < LIMIT:
        try:
            diff = changed(day.isoformat())
            if not diff:
                wait, hold = 5, None
            elif not hold or now >= hold:
                print(f"{now:%H:%M}", diff)
                refresh()
                hold, wait = now + dt.timedelta(minutes=wait), min(wait * 2, 40)
        except Exception as e:  # one failed look isn't a reason to stop
            print(f"{now:%H:%M} couldn't compare:", e)
        sys.stdout.flush()
        time.sleep(EVERY)


if __name__ == "__main__":
    main()

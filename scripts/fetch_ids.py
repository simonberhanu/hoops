"""Write data/ids.json: the league site's player number for each player, so the app can link to him there.
Reads the public player list (URL in $LEAGUE_URL), at most once a day: numbers never change, only new players show up."""
import html, json, os, re, sys, time, urllib.request

BASE = os.environ["LEAGUE_URL"].rstrip("/")
OUT = sys.argv[1] if len(sys.argv) > 1 else "data/ids.json"
DAY = 20 * 3600

try:
    old = json.load(open(OUT))
except Exception:
    old = {"updated": 0, "ids": {}}
if old["ids"] and time.time() - old["updated"] / 1000 < DAY:
    sys.exit(print("Player numbers are fresh"))

def get(url):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if attempt == 2:
                raise
            time.sleep(3)

ids, seen = dict(old["ids"]), set()
for start in range(0, 1000, 25):
    page = get(f"{BASE}/players?status=ALL&pos=P&stat1=S_L30&sort=AR&sdir=1&count={start}")
    rows = {n: html.unescape(name).strip() for n, name in
            re.findall(r'href="[^"]*/nba/players/(\d+)[^"]*"[^>]*>([^<]{3,40})</a>', page.replace("&#x2F;", "/"))}
    if not set(rows) - seen:
        break  # past the last page
    seen |= set(rows)
    for n, name in rows.items():
        ids[name] = int(n)
if len(seen) < 300:
    sys.exit(f"Only {len(seen)} players found, keeping the old file")
json.dump({"updated": int(time.time() * 1000), "ids": dict(sorted(ids.items()))}, open(OUT, "w"), ensure_ascii=False, separators=(",", ":"))
print(len(ids), "players,", start // 25 + 1, "pages")

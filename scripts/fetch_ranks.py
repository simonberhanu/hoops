"""Pull DURANT H2H per-game ranks (all players) for the full season, past week
and past 2 weeks from the rankings page in $RANKINGS_URL, and write data/rankings.json."""
import html, http.cookiejar, json, os, re, sys, time, urllib.parse, urllib.request

URL = os.environ["RANKINGS_URL"]
OUT = sys.argv[1] if len(sys.argv) > 1 else "data/rankings.json"
RANGES = [("season", "FullSeason"), ("w1", "LastWeek"), ("w2", "LastTwoWeeks")]
WANT = {"ValueTransformationTypeControl": "duranth2h", "ValueDisplayType": "PerGame",
        "StatDisplayType": "PerGame", "PlayerFilterControl": "AllPlayers"}

opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
opener.addheaders = [("User-Agent", "Mozilla/5.0")]

def get(data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    with opener.open(URL, body, timeout=60) as r:
        return r.read().decode("utf-8", "replace")

def fields(h):
    form = re.search(r"<form[^>]*>(.*)</form>", h, re.S).group(1)
    f = {}
    for a in re.findall(r"<input([^>]*)>", form):
        n = re.search(r'name="([^"]*)"', a)
        if not n:
            continue
        t = (re.search(r'type="([^"]*)"', a) or [None, "text"])[1].lower()
        if t in ("submit", "button", "image", "file"):
            continue
        if t in ("checkbox", "radio") and "checked" not in a:
            continue
        v = re.search(r'value="([^"]*)"', a)
        f[html.unescape(n.group(1))] = html.unescape(v.group(1)) if v else ("on" if t == "checkbox" else "")
    for m in re.finditer(r"<select name=['\"]([^'\"]*)['\"].*?</select>", form, re.S):
        opts = [(a, (re.search(r'value="([^"]*)"', a) or [None, ""])[1]) for a in re.findall(r"<option([^>]*)>", m.group(0))]
        sel = [v for a, v in opts if "selected" in a] or [opts[0][1] if opts else ""]
        f[m.group(1)] = html.unescape(sel[0])
    return f

def post(h, target, changes):
    f = fields(h)
    f.update(changes)
    f["__EVENTTARGET"], f["__EVENTARGUMENT"] = target, ""
    return get(f)

def table(h):
    t = re.search(r"<table[^>]*>.*?Round.*?</table>", h, re.S).group(0)
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)
        rows.append([" ".join(html.unescape(re.sub(r"<[^>]+>", " ", c)).split()) for c in cells])
    return rows

def parse(h):
    rows = table(h)
    hdr = rows[0]
    ri, ni = hdr.index("Rank"), hdr.index("Name")
    vi = next(i for i, x in enumerate(hdr) if x.lower().startswith("value"))
    out = []
    for r in rows[1:]:
        if len(r) <= ni or not r[ri].isdigit():
            continue
        try:
            v = float(r[vi])
        except ValueError:
            v = None
        out.append({"name": r[ni], "rank": int(r[ri]), "value": v})
    return out

h = get()
h = post(h, "ValueTransformationTypeControl", {"ValueTransformationTypeControl": "duranth2h"})
h = post(h, "ValueDisplayType", WANT)
ranks = {}
for key, dv in RANGES:
    h = post(h, "DateFilterControl", dict(WANT, DateFilterControl=dv))
    f = fields(h)
    got = {k: f.get(k) for k in list(WANT) + ["DateFilterControl"]}
    if got != dict(WANT, DateFilterControl=dv):
        sys.exit(f"Ranking settings did not stick for {key}: {got}")
    ranks[key] = parse(h)
    if len(ranks[key]) < 100:
        sys.exit(f"Too few players for {key}: {len(ranks[key])}")
    print(key, len(ranks[key]), "players; #1", ranks[key][0]["name"])

with open(OUT, "w") as fh:
    json.dump({"updated": int(time.time() * 1000), "ranks": ranks}, fh, separators=(",", ":"))

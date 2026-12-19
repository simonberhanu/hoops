"""Pull DURANT H2H per-game ranks (all players) for the full season, past week
and past 2 weeks from the rankings page in $RANKINGS_URL, and write data/rankings.json."""
import html, http.cookiejar, json, os, re, sys, time, urllib.parse, urllib.request

URL = os.environ.get("RANKINGS_URL", "")
OUT = sys.argv[1] if len(sys.argv) > 1 else "data/rankings.json"
RANGES = [("season", "FullSeason"), ("m1", "LastMonth"), ("w2", "LastTwoWeeks"), ("w1", "LastWeek")]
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

CATS = ["pV", "3V", "rV", "aV", "sV", "bV", "fg%V", "ft%V", "toV"]
STATS = {"p/g": "pts", "3/g": "tpm", "r/g": "reb", "a/g": "ast", "s/g": "stl", "b/g": "blk",
         "fg%": "fgp", "ft%": "ftp", "to/g": "to", "m/g": "min",
         "fga/g": "fga", "fta/g": "fta"}

def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None

def parse(h):
    rows = table(h)
    hdr = rows[0]
    col = {name: i for i, name in enumerate(hdr)}
    vi = next(i for i, x in enumerate(hdr) if x.lower().startswith("value"))
    out = []
    for r in rows[1:]:
        if len(r) < len(hdr) or not r[col["Rank"]].isdigit():
            continue
        p = {"name": r[col["Name"]], "team": r[col["Team"]], "pos": r[col["Pos"]],
             "inj": r[col["Inj"]] if "Inj" in col else "", "g": int(num(r[col["g"]]) or 0),
             "rank": int(r[col["Rank"]]), "value": num(r[vi]),
             "cats": [num(r[col[c]]) if c in col else None for c in CATS]}
        p.update({short: num(r[col[k]]) for k, short in STATS.items() if k in col})
        out.append(p)
    return out

def session():
    """Open the rankings page set to DURANT H2H, per game, all players."""
    h = get()
    h = post(h, "ValueTransformationTypeControl", {"ValueTransformationTypeControl": "duranth2h"})
    return post(h, "ValueDisplayType", WANT)

def date_range(h, start, end):
    """Ranks for games between start and end (YYYY-MM-DD), both included. Returns (page, players)."""
    h = post(h, "DateFilterControl", dict(WANT, DateFilterControl="DateRange"))
    h = post(h, "DateFilterControlEND", dict(WANT, DateFilterControl="DateRange",
                                             DateFilterControlSTART=start, DateFilterControlEND=end))
    return h, parse(h)

def season_start(h):
    m = re.search(r"name='DateFilterControlSTART'[^>]*value=\"([\d-]+)\"", h)
    return m.group(1) if m else None

def main():
    h = session()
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

if __name__ == "__main__":
    main()

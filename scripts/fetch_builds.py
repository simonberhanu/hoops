"""Pull every player's DURANT H2H rank and value for each team build (one or two punted categories), for all four
time ranges, from the rankings page in $RANKINGS_URL. Writes data/builds.json (season) and data/builds_recent.json
(last month, 2 weeks, week), each {"updated": ms, "r": {range: {"names": [...], "rank": {build: [...]}, "value": {build: [...]}}}}.
Every list follows the order of that range's "names". Build "" is no punt, taken in the same pull so ranks compare fairly.
Turnovers are left out: DURANT H2H already ignores them. Runs once a day, after the night's games are over."""
import json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations

from fetch_ranks import RANGES, WANT, fields, num, post, session, table

OUT = sys.argv[1] if len(sys.argv) > 1 else "data"
FILES = {"builds.json": ["season"], "builds_recent.json": ["m1", "w2", "w1"]}
DAY_STARTS = 9  # UTC hour when the last late game is safely over
# category -> its number on the rankings page, in the order the build names use
CATS = {"FG%": 7, "FT%": 8, "3PM": 2, "PTS": 1, "REB": 3, "AST": 4, "STL": 5, "BLK": 6}
COMBOS = [(c,) for c in CATS] + list(combinations(CATS, 2))

def fresh():
    """True when both files were written since today's (or last night's) cut-off."""
    cut = (int(time.time()) - DAY_STARTS * 3600) // 86400 * 86400 + DAY_STARTS * 3600
    try:
        for f in FILES:
            with open(os.path.join(OUT, f)) as fh:
                d = json.load(fh)
            if d["updated"] / 1000 < cut or set(d["r"]) != set(FILES[f]):
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False

def read(h):
    """name -> (rank, value)"""
    rows = table(h)
    hdr = rows[0]
    rank, name = hdr.index("Rank"), hdr.index("Name")
    val = next(i for i, x in enumerate(hdr) if x.lower().startswith(("value", "puntv")))
    return {r[name]: (int(r[rank]), num(r[val])) for r in rows[1:] if len(r) >= len(hdr) and r[rank].isdigit()}

def pull(h, target, want):
    """One page with exactly these settings, or stop: a setting that didn't stick would give the wrong ranks."""
    page = post(h, target, want)
    got = {k: v for k, v in fields(page).items() if k.startswith("cat_") or k in want}
    if got != want:
        sys.exit(f"Ranking settings did not stick: wanted {want}, got {got}")
    return page

def one_range(h, days):
    want = dict(WANT, DateFilterControl=days)
    page = pull(h, "DateFilterControl", want)
    got = {"": read(page)}
    def build(cats):
        punt = {f"cat_{CATS[c]}": str(CATS[c]) for c in cats}
        return read(pull(page, list(punt)[-1], dict(want, **punt)))
    with ThreadPoolExecutor(2) as ex:
        got.update(zip(map("+".join, COMBOS), ex.map(build, COMBOS)))
    names = sorted(got[""], key=lambda n: got[""][n][0])
    if len(names) < 100:
        sys.exit(f"Too few players for {days}: {len(names)}")
    for k, v in got.items():
        if len(v) < len(names) * .95:
            sys.exit(f"Too few players for {days} {k}: {len(v)}")
    return {"names": names, **{part: {k: [v.get(n, (None, None))[i] for n in names] for k, v in got.items()}
                               for i, part in enumerate(("rank", "value"))}}

def main():
    if fresh():
        print("Builds already pulled today, skipping")
        return
    h = session()
    out = {}
    for key, days in RANGES:
        out[key] = one_range(h, days)
        print(key, len(COMBOS), "builds,", len(out[key]["names"]), "players")
    for f, keys in FILES.items():
        with open(os.path.join(OUT, f), "w") as fh:
            json.dump({"updated": int(time.time() * 1000), "r": {k: out[k] for k in keys}}, fh, separators=(",", ":"))

if __name__ == "__main__":
    main()

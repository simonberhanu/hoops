"""Save today's data files into the Postgres database in $DATABASE_URL, fill in any
missing past days of ranks, and export data/history.json (rank trends and movers).

  python scripts/save_history.py [--backfill]

--backfill also fetches season-to-date and two-week ranks for every past day, and month and
week ranks for the days their trends show, when the database doesn't have them yet
(needs $RANKINGS_URL). Safe to run any number of times."""
import datetime as dt, html, json, os, re, sys, time
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
ET = ZoneInfo("America/New_York")
TODAY = dt.datetime.now(ET).date()
SEASON = TODAY.year if TODAY.month >= 8 else TODAY.year - 1
STAT_KEYS = ["pts", "tpm", "reb", "ast", "stl", "blk", "fgp", "ftp", "to", "min", "fga", "fta"]


def load(name):
    try:
        with open(os.path.join(DATA, name)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def rank_rows(day, win, players):
    for p in players:
        yield (day, win, p["name"], p.get("team"), p.get("pos"), p["rank"], p.get("value"), p.get("g"),
               p.get("cats"), Jsonb({k: p[k] for k in STAT_KEYS if p.get(k) is not None}))


UPSERT_RANK = """insert into rank_daily (day, win, player, team, pos, rank, value, g, cats, stats)
values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
on conflict (day, win, player) do update set team=excluded.team, pos=excluded.pos, rank=excluded.rank,
  value=excluded.value, g=excluded.g, cats=excluded.cats, stats=excluded.stats"""


# The month and week trends only show their own window: the last 31 and 8 days.
TAIL = {"m1": 31, "w1": 8}


def save_today(cur):
    ranks = load("rankings.json")
    if ranks:
        day = dt.datetime.fromtimestamp(ranks["updated"] / 1000, ET).date()
        for win, players in ranks["ranks"].items():
            cur.executemany(UPSERT_RANK, list(rank_rows(day, win, players)))
        print("ranks saved for", day)

    league = load("league.json")
    if league and league.get("teams"):
        day = dt.datetime.fromtimestamp(league["updated"] / 1000, ET).date()
        cur.execute("delete from roster_daily where day=%s", (day,))
        cur.executemany(
            "insert into roster_daily (day, team_id, team_name, player, slot) values (%s,%s,%s,%s,%s) on conflict do nothing",
            [(day, t["id"], t["name"], p["name"], p.get("slot")) for t in league["teams"] for p in t.get("roster", [])])
        rows = []
        for t in league["teams"]:
            try:
                w, l, tie = (int(x) for x in (t.get("record") or "").split("-"))
            except ValueError:
                w = l = tie = None
            rows.append((day, t["id"], t["name"], t.get("place"), w, l, tie))
        cur.executemany("""insert into standings_daily (day, team_id, team_name, place, wins, losses, ties)
            values (%s,%s,%s,%s,%s,%s,%s) on conflict (day, team_id) do update set team_name=excluded.team_name,
            place=excluded.place, wins=excluded.wins, losses=excluded.losses, ties=excluded.ties""", rows)
        week = league.get("week")
        for m in league.get("matchups") or []:
            if week is None:
                break
            tot, games, score = m.get("totals") or {}, m.get("games") or {}, m.get("score") or [None, None]
            for me, opp, i in ((m["a"], m["b"], 0), (m["b"], m["a"], 1)):
                won, lost = score[i], score[1 - i]
                tied = 9 - won - lost if won is not None and lost is not None else None
                cur.execute("""insert into matchup_week (season, week, team_id, opp_id, cats, opp_cats, won, lost, tied,
                    games_played, updated_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                    on conflict (season, week, team_id) do update set opp_id=excluded.opp_id, cats=excluded.cats,
                    opp_cats=excluded.opp_cats, won=excluded.won, lost=excluded.lost, tied=excluded.tied,
                    games_played=excluded.games_played, updated_at=now()""",
                            (SEASON, week, me, opp, Jsonb(tot.get(str(me)) or {}), Jsonb(tot.get(str(opp)) or {}),
                             won, lost, tied, (games.get(str(me)) or {}).get("played")))
        # earlier weeks are over once a new week shows up
        cur.execute("update matchup_week set final=true where season=%s and week<%s and not final", (SEASON, week))
        print("league saved for", day, "week", week)

    inj = load("injuries.json")
    if inj and inj.get("list"):
        day = dt.datetime.fromtimestamp(inj["updated"] / 1000, ET).date()
        cur.executemany("""insert into injury_daily (day, player, team, code, status) values (%s,%s,%s,%s,%s)
            on conflict (day, player) do update set team=excluded.team, code=excluded.code, status=excluded.status""",
                        [(day, p["name"], p.get("team"), p.get("code"), p.get("status")) for p in inj["list"]])
        print("injuries saved for", day)


def backfill(cur, limit_days=200):
    """Fill in past days: season-to-date ranks as of each day, and the month,
    two weeks and week ending that day (month and week only for the days in TAIL)."""
    if not os.environ.get("RANKINGS_URL"):
        print("RANKINGS_URL not set, skipping backfill")
        return
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import fetch_ranks as fr
    h = fr.session()
    h = fr.post(h, "DateFilterControl", dict(fr.WANT, DateFilterControl="DateRange"))
    start = dt.date.fromisoformat(fr.season_start(h) or f"{SEASON}-10-20")
    cur.execute("select win, day from rank_daily group by win, day having count(*) > 100")
    have = set(cur.fetchall())
    first = start + dt.timedelta(days=6)  # a week of games before ranks mean much
    want = [first + dt.timedelta(days=i) for i in range((TODAY - first).days)]
    # days each window covers before its last day, the same as the site's own month and week filters
    back = {"season": None, "m1": 30, "w2": 13, "w1": 7}

    def missing(d):
        return [w for w in back if (w, d) not in have and (w not in TAIL or (TODAY - d).days < TAIL[w])]

    todo = [d for d in want if missing(d)][:limit_days]
    print(len(todo), "past days to backfill")
    for d in todo:
        for win in missing(d):
            s = start if back[win] is None else max(start, d - dt.timedelta(days=back[win]))
            h, players = fr.date_range(h, s.isoformat(), d.isoformat())
            if len(players) < 100:
                print("skip", d, win, len(players))
                continue
            cur.executemany(UPSERT_RANK, list(rank_rows(d, win, players)))
        cur.connection.commit()
        print("backfilled", d)


CAT_KEYS = ["fgp", "ftp", "tpm", "pts", "reb", "ast", "stl", "blk", "to"]


def num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def cat(tot, k):
    """A category total; percentages come from made/attempted when present, so rounding can't fake a tie."""
    if k in ("fgp", "ftp"):
        try:
            made, att = (float(x) for x in str(tot.get(k[:2] + "ma") or "").split("/"))
            return made / att if att else None
        except ValueError:
            pass
    return num(tot.get(k))


def score(mine, theirs):
    """Category wins, losses and ties from two totals dicts (TO: lower wins)."""
    w = l = t = 0
    for k in CAT_KEYS:
        a, b = cat(mine, k), cat(theirs, k)
        if a is None or b is None:
            continue
        if abs(a - b) < 1e-9:
            t += 1
        elif (a < b) == (k == "to"):
            w += 1
        else:
            l += 1
    return w, l, t


def week_totals(lines):
    tot = {k: 0 for k in ["fgm", "fga", "ftm", "fta", "tpm", "pts", "reb", "ast", "stl", "blk", "to"]}
    for ln in lines:
        for k in tot:
            tot[k] += ln.get(k) or 0
    return {"fgma": f"{tot['fgm']}/{tot['fga']}", "fgp": f"{tot['fgm'] / tot['fga']:.3f}" if tot["fga"] else "",
            "ftma": f"{tot['ftm']}/{tot['fta']}", "ftp": f"{tot['ftm'] / tot['fta']:.3f}" if tot["fta"] else "",
            **{k: str(tot[k]) for k in ["tpm", "pts", "reb", "ast", "stl", "blk", "to"]}}


def backfill_weeks(cur):
    """Past weekly results for my team, rebuilt from the public day-by-day team pages."""
    if not os.environ.get("LEAGUE_URL"):
        print("LEAGUE_URL not set, skipping week backfill")
        return
    league, roster = load("league.json"), load("roster.json")
    if not league or not roster or not league.get("week"):
        return
    me = next((t for t in league["teams"] if t["name"].lower() == (roster.get("team") or "").lower()), None)
    if not me:
        return
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import fetch_score as fs
    names = {t["name"].lower(): t["id"] for t in league["teams"]}
    week_now = league["week"]
    monday_now = TODAY - dt.timedelta(days=TODAY.weekday())
    cur.execute("select week from matchup_week where season=%s and team_id=%s and final", (SEASON, me["id"]))
    have = {r[0] for r in cur.fetchall()}
    if all(wk in have for wk in range(1, week_now)):
        return
    # Weeks aren't always 7 days (the first one, holiday weeks), so read each Monday's week label.
    weeks = {}
    monday = dt.date(SEASON, 10, 1)
    monday -= dt.timedelta(days=monday.weekday())
    while monday < monday_now:
        page = html.unescape(re.sub(r"<[^>]+>", " ", fs.get(f"{fs.BASE}/{me['id']}/team?date={(monday + dt.timedelta(days=2)).isoformat()}")))
        m = re.search(r"Week\s+(\d+)\s+vs\s+([^<\u2022]+)", page)
        if m and int(m.group(1)) < week_now:
            w = weeks.setdefault(int(m.group(1)), {"opp": names.get(m.group(2).strip().lower()), "mondays": []})
            w["mondays"].append(monday)
        monday += dt.timedelta(days=7)
    for wk, info in sorted(weeks.items()):
        opp = info["opp"]
        if wk in have:
            continue
        if not opp:
            print("week", wk, "opponent not found")
            continue
        totals = {}
        for tid in (me["id"], opp):
            lines = []
            for d in [mo + dt.timedelta(days=k) for mo in info["mondays"] for k in range(7)]:
                day = d.isoformat()
                for r in fs.day_page(tid, day):
                    if r["line"] and r["slot"] not in ("BN", "IL", "IL+"):
                        lines.append(r["line"])
            totals[tid] = week_totals(lines)
        for a, b in ((me["id"], opp), (opp, me["id"])):
            w, l, t = score(totals[a], totals[b])
            cur.execute("""insert into matchup_week (season, week, team_id, opp_id, cats, opp_cats, won, lost, tied, final)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s,true) on conflict (season, week, team_id) do update set
                opp_id=excluded.opp_id, cats=excluded.cats, opp_cats=excluded.opp_cats, won=excluded.won,
                lost=excluded.lost, tied=excluded.tied, final=true, updated_at=now()""",
                        (SEASON, wk, a, b, Jsonb(totals[a]), Jsonb(totals[b]), w, l, t))
        cur.connection.commit()
        w, l, t = score(totals[me["id"]], totals[opp])
        print(f"week {wk}: {w}-{l}-{t}")


def export_weeks(cur):
    """Every team's weekly results: [week, won, lost, tied, opp_id, final, category results]."""
    cur.execute("""select team_id, week, won, lost, tied, opp_id, final, cats, opp_cats from matchup_week
        where season=%s order by team_id, week""", (SEASON,))
    out = {}
    for tid, wk, w, l, t, opp, final, cats, opp_cats in cur.fetchall():
        res = []
        for k in CAT_KEYS:
            a, b = cat(cats or {}, k), cat(opp_cats or {}, k)
            res.append(None if a is None or b is None else 0 if abs(a - b) < 1e-9 else 1 if (a < b) == (k == "to") else -1)
        out.setdefault(str(tid), []).append([wk, w, l, t, opp, final, res])
    return out


def export(cur, out):
    """Daily rank series (season and two weeks in full, month and week for the days in TAIL)
    for every player ranked in the top 400 lately or on a roster, plus the biggest movers over the past 7 days."""
    cur.execute("""with recent as (
          select distinct player from rank_daily where day >= current_date - 14 and rank <= 400
          union select distinct player from roster_daily where day >= current_date - 3)
        select r.player, r.win, r.day, r.rank from rank_daily r join recent using (player)
        where r.win in ('season','m1','w2','w1') order by r.player, r.win, r.day""")
    days = set()
    series = {}
    for player, win, day, rank in cur.fetchall():
        days.add(day)
        series.setdefault(player, {}).setdefault(win, {})[day] = rank
    days = sorted(days)
    if not days:
        return
    idx = {d: i for i, d in enumerate(days)}
    players = {}
    for name, wins in series.items():
        entry = {}
        for win, pts in wins.items():
            arr = [None] * len(days)
            for d, r in pts.items():
                arr[idx[d]] = r
            entry[win] = arr[-TAIL[win]:] if win in TAIL else arr
        players[name] = entry

    def moved(win, back=7):
        out = []
        for name, e in players.items():
            arr = e.get(win) or []
            now = arr[-1] if arr else None
            then = next((x for x in reversed(arr[:-back]) if x is not None), None) if len(arr) > back else None
            if now is not None and then is not None and min(now, then) <= 250:
                out.append({"name": name, "now": now, "then": then, "delta": then - now})
        out.sort(key=lambda x: -x["delta"])
        return {"up": out[:15], "down": out[::-1][:15]}

    with open(out, "w") as fh:
        json.dump({"updated": int(time.time() * 1000), "days": [d.isoformat() for d in days],
                   "players": players, "movers": {"season": moved("season"), "w2": moved("w2")},
                   "weeks": export_weeks(cur)},
                  fh, separators=(",", ":"))
    print("history exported:", len(players), "players,", len(days), "days")


def main():
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL not set, skipping")
        return
    with psycopg.connect(url) as conn, conn.cursor() as cur:
        save_today(cur)
        conn.commit()
        if "--backfill" in sys.argv:
            backfill(cur)
            conn.commit()
            try:
                backfill_weeks(cur)
            except Exception as e:  # a page layout change shouldn't stop the rest
                conn.rollback()
                print("week backfill failed:", e)
        export(cur, os.path.join(DATA, "history.json"))


if __name__ == "__main__":
    main()

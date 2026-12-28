"""Find new alerts (injuries, minutes jumps, hot free agents, rank drops) for my team and
everyone's watchlist, and send them as web push notifications to the devices saved in
the database ($DATABASE_URL). The push keys are created on the first run and kept in the
database, so there's nothing to configure.

  python scripts/send_alerts.py"""
import base64, datetime as dt, json, os
from urllib.parse import quote

from zoneinfo import ZoneInfo

import psycopg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException, webpush

from names import norm

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
APP = "https://simonberhanu.github.io/hoops/"
MAX_PER_RUN = 6


def load(name):
    try:
        with open(os.path.join(DATA, name)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def keys(cur):
    cur.execute("select key, value from app_config where key in ('vapid_private','vapid_public')")
    k = dict(cur.fetchall())
    if "vapid_private" not in k:
        priv = ec.generate_private_key(ec.SECP256R1())
        der = priv.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption())
        pem = base64.urlsafe_b64encode(der).decode().rstrip("=")  # the form pywebpush reads
        pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        k = {"vapid_private": pem, "vapid_public": base64.urlsafe_b64encode(pub).decode().rstrip("=")}
        cur.executemany("insert into app_config (key, value) values (%s,%s) on conflict (key) do nothing", list(k.items()))
        cur.connection.commit()
        print("created push keys")
    return k



LABEL = {"O": "Out", "INJ": "Injured", "OFS": "Out for season", "D": "Doubtful", "Q": "Questionable", "P": "Probable"}
SIDELINED = ("O", "INJ", "OFS")


def official(league, report, ids):
    """name -> current official status code ("" = not on any injury list, None = unclear).

    Alerts only use statuses that were actually announced: the league site's own tag for rostered players,
    else the public NBA injury report. Games-out estimates and expected return dates never trigger one."""
    tags = {norm(r["name"]): r.get("st", "") for t in (league or {}).get("teams", []) for r in t.get("roster", [])}
    if not any(tags.values()):
        tags = {}  # no tags at all: the page didn't load properly
    rep = report.get("p", {})
    def status(name, pid=None):
        e = rep.get(str(pid or ids.get(norm(name)) or ""))
        listed = e.get("des") if e else ""
        tag = tags.get(norm(name))
        if tag in LABEL:
            return tag
        if tag == "":
            # no tag but the report has him out: the two disagree, so say nothing
            return None if listed in SIDELINED else ""
        return listed if rep else None
    return status


def short_name(p):
    """Lock-screen titles cut off near 30 characters: 'Collin Murray-Boyles' -> 'Murray-Boyles'."""
    w = p.split(" ")
    return p if len(p) <= 16 or len(w) < 2 else " ".join(w[1:])


def sgn(v, unit=""):
    return f"{'+' if v >= 0 else '−'}{abs(v):.0f}{unit}"


def absence(r):
    """(last game he played, first game he's missed since) from the report's last 8 team games. The report's own
    date can't tell when an absence began: it moves with every update. No first miss: he played the latest game.
    No last game played: he's been out for longer than the 8 games."""
    gp = r.get("gp") or []
    i = max((n for n, g in enumerate(gp) if g[1]), default=-1)
    return gp[i][0] if i >= 0 else None, gp[i + 1][0] if i + 1 < len(gp) else None


def teammates_out(U, report, status):
    """{player id: [why his minutes or usage are up]}: teammates officially out (or doubtful/questionable),
    from data/usage.json's with/without splits."""
    rep = report.get("p", {})
    out = {}
    for e in U.get("inj", []):
        r, code = rep.get(e["id"]), status(e["n"], e["id"])
        if not r or code not in ("O", "INJ", "OFS", "D", "Q"):
            continue
        if not r.get("ty"):
            continue  # listed with no injury named: a placeholder the report drops again within hours
        last_in, missed = absence(r)
        # a real absence, not a single missed game: ruled out, and not just day-to-day
        lasts = code == "OFS" or (code in ("O", "INJ") and r.get("fs") == "OUT")
        last = {"OFS": "He's out for the season.", "D": "Decided closer to tip-off.", "Q": "Decided closer to tip-off."}.get(code, "")
        parts = [x for x in e["n"].split(" ") if x.rstrip(".").lower() not in ("jr", "sr", "ii", "iii", "iv")]
        mate = " ".join(parts[1:]) or e["n"]
        stw = {"OFS": "out for the season", "D": "doubtful", "Q": "questionable"}.get(code, "out")
        for p, m in e["m"].items():
            g, mn, us, g0, mn0, us0 = m[:6]
            if mn - mn0 < 1.5 and us - us0 < 1.5:
                continue
            short = f"Why: {mate} is {stw} ({mn:.0f} min without him vs {mn0:.0f} with). {last}".strip()
            out.setdefault(p, []).append({"id": e["id"], "name": e["n"], "mate": mate, "st": stw, "code": code, "dm": mn - mn0, "du": us - us0, "min": mn,
                                          "usg": us, "min0": mn0, "usg0": us0, "g": g, "last": last, "short": short,
                                          "in": last_in, "missed": missed, "lasts": lasts, "team": e["t"]})
    for v in out.values():
        v.sort(key=lambda w: (w["lasts"], w["code"] in SIDELINED, w["dm"]), reverse=True)
    return out


# trigger thresholds: default, allowed values (the app offers exactly these)
THRESHOLDS = {"inj": ("all", ("all", "out")), "min": (3, (2, 3, 5)), "fa": (100, (50, 100, 150)), "rk": (25, (15, 25, 40))}
WINDOWS = {"g3": ("last 3 games", "last 3 games"), "w1": ("last week", "last 7 days"), "w2": ("last 2 weeks", "last 2 weeks")}


def last_games(box, ug, pid, n):
    """Average minutes and usage over a player's last n games (box score cache), if the latest is recent."""
    if not pid:
        return None
    rows = sorted(((day, eid, lines[pid][0]) for eid, (day, lines) in box.items() if pid in lines), reverse=True)[:n]
    if len(rows) < n or (dt.date.today() - dt.date.fromisoformat(rows[0][0])).days > 10:
        return None
    us = [ug.get(eid, {}).get(pid) for _, eid, _ in rows]
    us = [u for u in us if u is not None]
    return {"min": sum(r[2] for r in rows) / n, "g": n, "usg": sum(us) / len(us) if us else None}


def usual_min(box, pid, win):
    """His minutes in the 7 games right before the alert window, or None with fewer than 3 to go on."""
    rows = sorted(((day, lines[pid][0]) for day, lines in box.values() if pid in lines), reverse=True)
    if win == "g3":
        rows = rows[3:]
    else:
        start = (dt.date.today() - dt.timedelta(days=7 if win == "w1" else 14)).isoformat()
        rows = [r for r in rows if r[0] < start]
    rows = rows[:7]
    return sum(r[1] for r in rows) / len(rows) if len(rows) >= 3 else None


def told(cur, key, days=None):
    """(dedupe key, day) of the latest alert whose key starts with this, in the last so many days."""
    cur.execute("""select dedupe_key, created_at::date from alert where starts_with(dedupe_key, %s)
        and created_at > now() - make_interval(days => %s) order by created_at desc limit 1""", (key, days or 365))
    return cur.fetchone()


def find(cur):
    """Yield (kind, player, title, body, dedupe_key, push).

    An alert is for something that just changed. Whatever was already going on (a teammate who's been out for
    weeks, minutes he's been playing for a while, a free agent who's still hot) isn't news again because a
    week went by or the injury report was edited."""
    ranks, league, roster = load("rankings.json"), load("league.json"), load("roster.json")
    if not ranks:
        return
    R = {w: {norm(p["name"]): p for p in ranks["ranks"].get(w, [])} for w in ("season", "w2", "w1")}
    me = None
    if league and roster:
        me = next((t for t in league["teams"] if t["name"].lower() == (roster.get("team") or "").lower()), None)
    mine = [r["name"] for r in (me["roster"] if me else roster.get("roster", []) if roster else [])]
    taken = {norm(r["name"]) for t in (league or {}).get("teams", []) for r in t.get("roster", [])}
    # alert settings (one set per user, saved on each of their devices): window and trigger thresholds
    cur.execute("select prefs from push_subscription order by created_at desc nulls last")
    allp = [r[0] or {} for r in cur.fetchall()]
    th = next((p["th"] for p in allp if isinstance(p.get("th"), dict)), {})
    TH = {k: th.get(k) if th.get(k) in ok else d for k, (d, ok) in THRESHOLDS.items()}
    cur.execute("select distinct player from watchlist")
    watch = [r[0] for r in cur.fetchall()]
    follow = list(dict.fromkeys(mine + watch))

    # injuries: an official status that changed since the last run (kept in app_config). The first run only
    # records where everyone stands.
    players, U = load("players.json") or {}, load("usage.json") or {}
    report = load("injreport.json") or {}
    pid = {norm(k.lstrip("~").split("|")[0]): v.get("id") for k, v in players.items() if isinstance(v, dict)}
    status = official(league, report, pid)
    why = teammates_out(U, report, status)
    today = dt.date.today().isoformat()
    cur.execute("select value from app_config where key='injury_state'")
    row = cur.fetchone()
    was = json.loads(row[0]) if row else None
    before, mates = (was or {}).get("p", {}), (was or {}).get("m", {})
    now = {}
    for p in follow:
        new, old = status(p), before.get(p)
        now[p] = old if new is None else new
        if old is None or new is None or new == old or (new in ("O", "INJ") and old in ("O", "INJ")):
            continue
        whose = "Your player" if p in mine else "On your watchlist:"
        if new:
            if TH["inj"] == "out" and new not in SIDELINED:
                continue
            lab = LABEL[new]
            yield ("injury", p, f"{p}: {lab}", f"{whose} {p} is listed {lab}.", f"injury:{p}:{new}:{today}",
                   (f"🚑 {short_name(p)} · {lab}", "Your player" if p in mine else "Watchlist"))
        elif p in mine and old in SIDELINED + ("D", "Q"):
            yield ("injury", p, f"{p} is back", f"{p} is off the injury list.", f"injury:{p}:back:{today}",
                   (f"✅ {short_name(p)} · Back", "Off the injury list"))
    # out himself (or likely to be): no teammate's absence gives him minutes, so the minutes alerts below skip him.
    # One that's still news when he's cleared to play is sent then.
    sidelined = {p for p in follow if now[p] in SIDELINED + ("D",)}

    # a teammate who was out is cleared (probable, or off the list), which ends one of my players' minutes bump
    held = {}
    for p in mine:
        for w in why.get(str(pid.get(norm(p)) or ""), []):
            if w["code"] in SIDELINED and w["dm"] >= TH["min"]:
                held.setdefault(w["id"], {"n": w["name"], "last": w["mate"], "p": {}})["p"][p] = [round(w["min"]), round(w["min0"])]
    for i, m in mates.items():
        st = status(m["n"], i)
        if st in SIDELINED and U.get("inj"):
            continue  # still out: held has the players it matters to by today's numbers
        if st not in ("", "P"):
            held.setdefault(i, m)  # might play, or unclear: keep waiting
            continue
        for p, (wo, w) in m["p"].items():
            if p not in mine or p in sidelined:
                continue
            say = "is off the injury list" if st == "" else "is listed Probable"
            yield ("ret", p, f"{p}: {m['last']} cleared", f"{m['last']} {say}. {p}: {wo} min without him, {w} with him.",
                   f"cleared:{p}:{m['last']}:{today}",
                   (f"✅ {m['last']} is back" if st == "" else f"✅ {m['last']} · Probable", f"{short_name(p)}: ~{w} min with him ({wo} without)"))
    cur.execute("""insert into app_config (key, value) values ('injury_state', %s)
        on conflict (key) do update set value=excluded.value""", (json.dumps({"p": now, "m": held}),))

    # minutes + usage: the chosen window (last 3 games, last week or last 2 weeks) vs season, my players. It also has
    # to differ from the games right before the window, so a role he's had for a while isn't news, and the same change
    # is told once. The window is a setting on the alert preferences (any device; default last 3 games).
    usage = U.get("p", {})
    win = next((p["min_win"] for p in allp if p.get("min_win") in WINDOWS), "g3")
    label, short = WINDOWS[win]
    box, ug = (load("boxu.json") or {}), (load("usage_games.json") or {}).get("g", {})
    for p in mine:
        if p in sidelined:
            continue
        i = str(pid.get(norm(p)) or "")
        s = R["season"].get(norm(p))
        if win == "g3":
            t = last_games(box, ug, i, 3)
        else:
            t = R[win].get(norm(p))
            t = t and {"min": t.get("min"), "g": t.get("g") or 0, "usg": usage.get(i, {}).get(win)}
        if not s or not t or t["g"] < (3 if win == "g3" else 2) or s.get("min") is None or t.get("min") is None:
            continue
        d = t["min"] - s["min"]
        if abs(d) < TH["min"]:
            continue
        way = "up" if d > 0 else "dn"
        prior = usual_min(box, i, win)
        if prior is not None and (t["min"] - prior) * (1 if d > 0 else -1) < TH["min"]:
            continue
        ago = told(cur, f"minutes:{p}:", 21)
        if ago and ago[0].split(":")[3] == way:
            continue
        us, u1 = usage.get(i, {}).get("season"), t.get("usg")
        du = f" · {u1 - us:+.1f}% usage" if us is not None and u1 is not None else ""
        ub = (f" · {u1:.0f}% usage", f" · {us:.0f}%") if du else ("", "")
        # the teammate whose starting spot he has comes first
        r = U.get("role", {}).get(i, [])
        spot = r[4] if len(r) > 4 and r[4] and r[4]["why"] == "out" else {}
        # (someone out for longer than 8 games didn't cause a change that just happened)
        w = sorted((x for x in why.get(i, []) if x["in"]), key=lambda x: x["id"] != spot.get("id"))
        reason = f" {w[0]['short']}" if d > 0 and w else ""
        pb = f"{t['min']:.0f} min" + (f" · {u1:.0f}% USG ({sgn(u1 - us)})" if du else "") + f" · {short}"
        if reason:
            pb += f"\n🏀 Starting for {w[0]['mate']}" if w[0]["id"] == spot.get("id") else f"\n🚑 {w[0]['mate']} {w[0]['st']}"
        yield ("minutes", p, f"{p}: {d:+.1f} min{du}",
               f"{t['min']:.0f} min{ub[0]} {label} vs {s['min']:.0f} min{ub[1]} for the season.{reason}",
               f"minutes:{p}:{today}:{way}:{win}",
               (f"⏱ {short_name(p)} {'▲' if d > 0 else '▼'} {sgn(d, ' min')}", pb))

    # a teammate just went out: my players and watchlist who got more minutes or usage without him
    fresh = (dt.date.today() - dt.timedelta(days=2)).isoformat()
    for p in follow:
        if p in sidelined:
            continue
        # only a new absence (he hasn't missed a game yet, or only in the last 2 days), and only the biggest one per player
        for w in [w for w in why.get(str(pid.get(norm(p)) or ""), []) if w["lasts"] and w["in"]
                  and (not w["missed"] or w["missed"] >= fresh) and (w["dm"] >= TH["min"] or w["du"] >= 3)][:1]:
            if told(cur, f"mate:{p}:{w['mate']}:", 3):
                continue  # the same absence: his last game can still move while the box scores catch up
            yield ("minutes", p, f"{p}: {w['dm']:+.1f} min · {w['du']:+.1f}% usage",
                   f"{w['mate']} {w['st']}: {w['min']:.0f} min · {w['usg']:.0f}% usage without him vs "
                   f"{w['min0']:.0f} min · {w['usg0']:.0f}% with him ({w['g']} games). {w['last']}".strip(),
                   f"mate:{p}:{w['mate']}:{w['in']}",
                   (f"⏱ {short_name(p)} ▲ " + (sgn(w['dm'], ' min') if w['dm'] >= w['du'] else sgn(w['du'], '% USG')),
                    f"🚑 {w['mate']} out → {w['min']:.0f} min · {w['usg']:.0f}% USG"))

    # hot free agents: top 100 over 2 weeks, ranked far lower for the season
    hot = []
    for n, t in R["w2"].items():
        s, p = R["season"].get(n), t["name"]
        if n in taken or t["rank"] > TH["fa"] or (t.get("g") or 0) < 4 or not s or s["rank"] - t["rank"] < 60:
            continue
        hot.append((t["rank"], p, s["rank"]))
    for r, p, sr in sorted(hot)[:3]:
        ago = told(cur, f"hot_fa:{p}:")
        if ago:  # still the same hot stretch, unless he cooled off since
            cur.execute("select 1 from rank_daily where player=%s and win='w2' and day>%s and rank>%s limit 1", (p, ago[1], TH["fa"] * 1.5))
            if not cur.fetchone():
                continue
        yield ("hot_fa", p, f"{p} is heating up", f"Free agent: #{r} over the last 2 weeks (#{sr} for the season).", f"hot_fa:{p}:{today}",
               (f"🔥 {short_name(p)} · #{r}", f"Free agent · #{r} last 2 wks · #{sr} season"))

    # rank drops: my players down 25+ in season rank over 7 days (the history is saved under the rankings' names)
    listed = {R["season"][norm(p)]["name"]: p for p in mine if norm(p) in R["season"]}
    cur.execute("""select a.player, a.rank, b.rank from rank_daily a join rank_daily b
        on b.player=a.player and b.win='season' and b.day=a.day-7
        where a.win='season' and a.day=(select max(day) from rank_daily where win='season') and a.player = any(%s)""", (list(listed),))
    for p, now, then in cur.fetchall():
        p = listed[p]
        if now - then >= TH["rk"] and not told(cur, f"rank:{p}:", 7):  # a drop stays in the 7-day comparison for a week
            yield ("rank", p, f"{p} fell to #{now}", f"Down {now - then} spots in a week (#{then} → #{now}).", f"rank:{p}:{today}",
                   (f"📉 {short_name(p)} ▼ {now - then}", f"#{then} → #{now} season rank · 7 days"))


def recap_push(cur):
    """(title, body, day) for the daily recap, once per game day, from 8 AM to 2 PM Eastern the morning after."""
    now = dt.datetime.now(ZoneInfo("America/New_York"))
    days = (load("recap.json") or {}).get("days") or []
    if not days or not 8 <= now.hour < 14 or days[0]["d"] != (now.date() - dt.timedelta(days=1)).isoformat():
        return None
    r = days[0]
    cur.execute("select value from app_config where key='recap_sent'")
    row = cur.fetchone()
    if row and row[0] >= r["d"]:
        return None
    last = lambda x: short_name(x["n"]).split(" ")[-1]
    pts, reb, ast = (r["top"][0]["l"][i] for i in (6, 7, 8))
    line = [f"🔥 {last(r['top'][0])} {pts}/{reb}/{ast}"]
    if r["stream"]:
        line.append(f"➕ {last(r['stream'][0])}")
    hurt = [last(x) for x in r["inj"] if x["how"] != "out"][:2]
    if hurt:
        line.append("🚑 " + ", ".join(hurt))
    return "📰 Daily recap", " · ".join(line), r["d"]


def main():
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL not set, skipping")
        return
    with psycopg.connect(url) as conn, conn.cursor() as cur:
        k = keys(cur)
        new = []
        for kind, player, title, body, key, push in find(cur):
            cur.execute("""insert into alert (kind, player, title, body, dedupe_key) values (%s,%s,%s,%s,%s)
                on conflict (dedupe_key) do nothing returning id""", (kind, player, title, body, key))
            row = cur.fetchone()
            if row:
                new.append((row[0], kind, player) + push)
        conn.commit()
        print(len(new), "new alerts")
        cur.execute("select endpoint, keys, prefs from push_subscription")
        subs = cur.fetchall()
        if not subs:
            return
        sent = 0

        def push(endpoint, sk, data):
            try:
                webpush({"endpoint": endpoint, "keys": sk}, data, vapid_private_key=k["vapid_private"],
                        vapid_claims={"sub": "https://simonberhanu.github.io"}, ttl=6 * 3600)
                return 1
            except WebPushException as e:
                code = e.response.status_code if e.response is not None else None
                if code in (404, 410):  # the device unsubscribed
                    cur.execute("delete from push_subscription where endpoint=%s", (endpoint,))
                print("push failed:", code)
                return 0

        news = recap_push(cur)
        if news:
            data = json.dumps({"title": news[0], "body": news[1], "tag": "recap", "url": APP + "#news"})
            sent += sum(push(ep, sk, data) for ep, sk, prefs in subs if ((prefs or {}).get("th") or {}).get("ret") != 5)  # 5 = switched off
            cur.execute("""insert into app_config (key, value) values ('recap_sent', %s)
                on conflict (key) do update set value=excluded.value""", (news[2],))
            conn.commit()
        for aid, kind, player, title, body in new[:MAX_PER_RUN]:
            data = json.dumps({"title": title, "body": body, "tag": f"{kind}:{player}",
                               "url": APP + "#a/" + str(aid)})
            for endpoint, sk, prefs in subs:
                pr = prefs or {}
                # "ret" (teammate cleared) follows the injury switch until a device saves its own choice
                if not (pr.get(kind) if kind in pr or kind != "ret" else pr.get("injury")):
                    continue
                sent += push(endpoint, sk, data)
            cur.execute("update alert set sent_at=now() where id=%s", (aid,))
        conn.commit()
        print(sent, "notifications sent")


if __name__ == "__main__":
    main()

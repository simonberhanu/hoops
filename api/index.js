// hoops API: sign-in plus your own synced data (watchlist, notes, trade log, alert devices).
// Runs as a Neon Function. DATABASE_URL and NEON_AUTH_BASE_URL are injected by Neon.
//
// The browser can't keep the auth service's session cookie on iPhone (Safari blocks
// third-party cookies), so this function signs in on the browser's behalf and hands
// back the session token, which the app stores and sends as a Bearer token.

const AUTH = process.env.NEON_AUTH_BASE_URL;
const ORIGINS = ["https://simonberhanu.github.io", "http://localhost:8811"];
const COOKIE = "__Secure-neon-auth.session_token";
const DB = process.env.DATABASE_URL;
const DBHOST = new URL(DB).hostname;
// Postgres over HTTPS (Neon's SQL-over-HTTP endpoint). Every query is wrapped so rows come back
// as one JSON document, which keeps types (arrays, json, timestamps) predictable.
const param = (a) => Array.isArray(a)
  ? "{" + a.map((x) => '"' + String(x).replace(/[\\"]/g, "\\$&") + '"').join(",") + "}"
  : a && typeof a === "object" ? JSON.stringify(a) : a;
async function q(sql, args = []) {
  const wrapped = `select coalesce(json_agg(t), '[]')::text as j from (${sql}) t`;
  const isSelect = /^\s*(select|with)\b/i.test(sql);
  if (!isSelect && !/returning/i.test(sql)) sql += " returning 1";
  const query = isSelect ? wrapped : `with t as (${sql}) select coalesce(json_agg(t), '[]')::text as j from t`;
  const r = await fetch(`https://${DBHOST.replace(/^([^.]+?)(-pooler)?\./, "api.")}/sql`, {
    method: "POST",
    headers: { "content-type": "application/json", "neon-connection-string": DB },
    body: JSON.stringify({ query, params: args.map(param) }),
  });
  const data = await r.json();
  if (!r.ok) throw new Error(data.message || "SQL error");
  const row = data.rows && data.rows[0];
  return row ? JSON.parse(row.j) : [];
}

const users = new Map(); // session token -> { user, until }

function cors(req) {
  const o = req.headers.get("origin");
  return {
    "access-control-allow-origin": ORIGINS.includes(o) ? o : ORIGINS[0],
    "access-control-allow-methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
    "access-control-allow-headers": "authorization,content-type",
    "access-control-max-age": "86400",
    vary: "origin",
  };
}

const json = (req, data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json", ...cors(req) } });

async function auth(path, { body, token, method = body ? "POST" : "GET" } = {}) {
  const headers = { origin: ORIGINS[0] };
  if (body) headers["content-type"] = "application/json";
  if (token) headers.cookie = `${COOKIE}=${token}`;
  const r = await fetch(AUTH + path, { method, headers, body: body ? JSON.stringify(body) : undefined, redirect: "manual" });
  const cookie = (r.headers.getSetCookie?.() || []).find((c) => c.startsWith(COOKIE + "="));
  const data = await r.json().catch(() => null);
  return { status: r.status, data, token: cookie ? cookie.slice(COOKIE.length + 1).split(";")[0] : null };
}

async function whoami(req) {
  const h = req.headers.get("authorization") || "";
  const token = h.startsWith("Bearer ") ? h.slice(7) : "";
  if (!token) return null;
  const hit = users.get(token);
  if (hit && hit.until > Date.now()) return hit.user;
  const { data } = await auth("/get-session", { token });
  const user = data && data.user ? { id: data.user.id, email: data.user.email, name: data.user.name } : null;
  if (user) users.set(token, { user, until: Date.now() + 5 * 60 * 1000 });
  else users.delete(token);
  return user;
}

const signupOpen = async () => (await q('select count(*)::int n from neon_auth."user"'))[0].n === 0;
const clean = (s, n = 80) => String(s ?? "").trim().slice(0, n);
const names = (a) => (Array.isArray(a) ? a.map((x) => clean(x)).filter(Boolean).slice(0, 8) : []);

async function route(req) {
  const url = new URL(req.url);
  const path = url.pathname.replace(/\/+$/, "") || "/";
  const m = req.method;
  const body = m === "GET" || m === "DELETE" ? null : await req.json().catch(() => ({}));

  if (path === "/") return json(req, { ok: (await q("select 1 as one"))[0].one === 1 });
  if (path === "/auth/status") return json(req, { signupOpen: await signupOpen() });

  if (path === "/auth/sign-in" || path === "/auth/sign-up") {
    const email = clean(body.email, 200).toLowerCase(), password = String(body.password || "");
    if (!email || password.length < 8) return json(req, { error: "Enter your email and a password of 8+ characters." }, 400);
    if (path === "/auth/sign-up" && !(await signupOpen())) return json(req, { error: "Sign-up is closed." }, 403);
    const r = path === "/auth/sign-up"
      ? await auth("/sign-up/email", { body: { email, password, name: clean(body.name || email.split("@")[0], 60) } })
      : await auth("/sign-in/email", { body: { email, password } });
    if (r.status !== 200 || !r.token) return json(req, { error: (r.data && r.data.message) || "Sign-in failed." }, r.status === 200 ? 500 : r.status);
    const u = r.data.user;
    users.set(r.token, { user: { id: u.id, email: u.email, name: u.name }, until: Date.now() + 5 * 60 * 1000 });
    return json(req, { token: r.token, user: { email: u.email, name: u.name } });
  }

  if (path === "/push/key") {
    const k = await q("select value from app_config where key='vapid_public'");
    return json(req, { key: k[0] ? k[0].value : null });
  }

  const user = await whoami(req);
  if (!user) return json(req, { error: "Signed out" }, 401);
  const uid = user.id;

  if (path === "/auth/sign-out") {
    const h = req.headers.get("authorization").slice(7);
    users.delete(h);
    await auth("/sign-out", { body: {}, token: h }).catch(() => {});
    return json(req, { ok: true });
  }

  if (path === "/me" && m === "GET") {
    const [watch, notes, trades, links] = await Promise.all([
      q("select player, added_at from watchlist where user_id=$1 order by added_at desc", [uid]),
      q("select player, body, updated_at from player_note where user_id=$1", [uid]),
      q("select id, partner_team_id, give, get, direction, status, verdict, note, created_at, updated_at from trade_log where user_id=$1 order by created_at desc limit 100", [uid]),
      q("select value from app_config where key='links'"),
    ]);
    // addresses of the league's own app, kept out of the public code: {"lineup": "https://…", "player": "https://…{id}"}
    let L = null;
    try { L = links[0] ? JSON.parse(links[0].value) : null; } catch { /* no buttons */ }
    return json(req, { user: { email: user.email, name: user.name }, watch, notes, trades, links: L });
  }

  if (path === "/alerts" && m === "GET") {
    const alerts = await q(`select a.id, a.kind, a.player, a.title, a.body, a.created_at, (r.alert_id is not null) as read
      from alert a left join alert_read r on r.alert_id=a.id and r.user_id=$1 order by a.id desc limit 200`, [uid]);
    return json(req, { alerts });
  }
  if (path === "/alerts/read" && m === "POST") {
    const ids = Array.isArray(body && body.ids) ? body.ids.map(Number).filter((n) => Number.isInteger(n) && n > 0).slice(0, 500) : [];
    if (body && body.all) await q("insert into alert_read (user_id, alert_id) select $1, id from alert on conflict do nothing", [uid]);
    else if (ids.length) await q("insert into alert_read (user_id, alert_id) select $1, unnest($2::bigint[]) on conflict do nothing", [uid, ids]);
    return json(req, { ok: true });
  }

  let mm;
  if ((mm = path.match(/^\/watch\/(.+)$/))) {
    const player = clean(decodeURIComponent(mm[1]));
    if (m === "PUT") await q("insert into watchlist (user_id, player) values ($1,$2) on conflict do nothing", [uid, player]);
    else if (m === "DELETE") await q("delete from watchlist where user_id=$1 and player=$2", [uid, player]);
    else return json(req, { error: "Method" }, 405);
    return json(req, { ok: true });
  }

  if ((mm = path.match(/^\/note\/(.+)$/))) {
    const player = clean(decodeURIComponent(mm[1]));
    const text = String((body && body.body) || "").trim().slice(0, 2000);
    if (m === "PUT" && text) {
      const r = await q(`insert into player_note (user_id, player, body) values ($1,$2,$3)
        on conflict (user_id, player) do update set body=excluded.body, updated_at=now() returning player, body, updated_at`, [uid, player, text]);
      return json(req, r[0]);
    }
    if (m === "DELETE" || (m === "PUT" && !text)) {
      await q("delete from player_note where user_id=$1 and player=$2", [uid, player]);
      return json(req, { ok: true });
    }
    return json(req, { error: "Method" }, 405);
  }

  const DIR = ["offered", "received", "idea"], ST = ["pending", "accepted", "declined", "countered", "withdrawn"];
  if (path === "/trades" && m === "POST") {
    const r = await q(`insert into trade_log (user_id, partner_team_id, give, get, direction, status, verdict, note)
      values ($1,$2,$3,$4,$5,$6,$7,$8) returning *`, [uid, Number.isInteger(body.partner) ? body.partner : null, names(body.give), names(body.get),
      DIR.includes(body.direction) ? body.direction : "idea", ST.includes(body.status) ? body.status : "pending",
      clean(body.verdict, 40) || null, clean(body.note, 500) || null]);
    return json(req, r[0]);
  }
  if ((mm = path.match(/^\/trades\/(\d+)$/))) {
    const id = Number(mm[1]);
    if (m === "PATCH") {
      const r = await q(`update trade_log set status=coalesce($3,status), note=coalesce($4,note), updated_at=now()
        where id=$1 and user_id=$2 returning *`, [id, uid, ST.includes(body.status) ? body.status : null, body.note == null ? null : clean(body.note, 500)]);
      return r[0] ? json(req, r[0]) : json(req, { error: "Not found" }, 404);
    }
    if (m === "DELETE") {
      await q("delete from trade_log where id=$1 and user_id=$2", [id, uid]);
      return json(req, { ok: true });
    }
  }

  if (path === "/push") {
    if (m === "POST") {
      const ep = String(body.endpoint || "");
      if (!/^https:\/\//.test(ep) || !body.keys || !body.keys.p256dh || !body.keys.auth) return json(req, { error: "Bad subscription" }, 400);
      const prefs = {};
      for (const k of ["injury", "ret", "minutes", "hot_fa", "rank"]) prefs[k] = !!(body.prefs || {})[k];
      // window for minutes & usage alerts: last 3 games, last week or last 2 weeks (one setting per user)
      const win = (body.prefs || {}).min_win;
      if (["g3", "w1", "w2"].includes(win)) prefs.min_win = win;
      // trigger thresholds, only the values the app offers
      // (ret is the daily recap switch: 5 = off, anything else = on)
      const T = { ret: [1, 3, 5], inj: ["all", "out"], min: [2, 3, 5], fa: [50, 100, 150], rk: [15, 25, 40] }, th = (body.prefs || {}).th || {}, t = {};
      for (const k in T) if (T[k].includes(th[k])) t[k] = th[k];
      if (Object.keys(t).length) prefs.th = t;
      await q(`insert into push_subscription (endpoint, user_id, keys, prefs) values ($1,$2,$3,$4)
        on conflict (endpoint) do update set user_id=excluded.user_id, keys=excluded.keys, prefs=excluded.prefs`,
      [ep, uid, { p256dh: String(body.keys.p256dh), auth: String(body.keys.auth) }, prefs]);
      // one set of settings per user: copy them to the user's other devices
      const shared = {};
      if (prefs.min_win) shared.min_win = prefs.min_win;
      if (prefs.th) shared.th = prefs.th;
      if (Object.keys(shared).length) await q(`update push_subscription set prefs = prefs || $2::jsonb where user_id=$1`, [uid, shared]);
      return json(req, { ok: true, prefs });
    }
    if (m === "GET") {
      const ep = url.searchParams.get("endpoint") || "";
      const r = await q("select prefs from push_subscription where endpoint=$1 and user_id=$2", [ep, uid]);
      return json(req, { subscribed: !!r[0], prefs: r[0] ? r[0].prefs : null });
    }
    if (m === "DELETE") {
      await q("delete from push_subscription where endpoint=$1 and user_id=$2", [url.searchParams.get("endpoint") || "", uid]);
      return json(req, { ok: true });
    }
  }

  return json(req, { error: "Not found" }, 404);
}

export default {
  async fetch(req) {
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors(req) });
    try {
      return await route(req);
    } catch (e) {
      console.error(e);
      return json(req, { error: "Server error" }, 500);
    }
  },
};

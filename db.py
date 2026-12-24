"""
Member records: who has finished the Anthem and how far each member has read in the portal.

Uses a free Neon Postgres database when DATABASE_URL is set. Without it (or without the
`asyncpg` package) the bot keeps working exactly as before: the portal falls back to
Telegram's own storage, and nothing is saved on our side.
"""
import os
import asyncio
import logging
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

log = logging.getLogger("repellano.db")

TOTAL_SECTIONS = 6

try:
    import asyncpg
except Exception:  # package not installed
    asyncpg = None


def _clean_dsn(dsn: str) -> str:
    """Neon adds channel_binding=require, which asyncpg does not understand; drop it."""
    parts = urlsplit(dsn)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "channel_binding"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS members (
        telegram_id BIGINT PRIMARY KEY,
        first_name TEXT,
        anthem_lang TEXT,
        anthem_completed_at TIMESTAMPTZ,
        portal_completed SMALLINT NOT NULL DEFAULT 0,
        portal_completed_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS events (
        id BIGSERIAL PRIMARY KEY,
        telegram_id BIGINT NOT NULL,
        event TEXT NOT NULL,
        detail TEXT,
        at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS events_member_idx ON events (telegram_id, at)",
    """CREATE TABLE IF NOT EXISTS overrides (
        id BIGSERIAL PRIMARY KEY,
        rule_key TEXT NOT NULL,
        target_type TEXT NOT NULL,
        target_id BIGINT NOT NULL,
        value TEXT,
        reason TEXT NOT NULL,
        granted_by BIGINT NOT NULL,
        approved_by BIGINT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        expires_at TIMESTAMPTZ,
        revoked_at TIMESTAMPTZ,
        revoked_by BIGINT
    )""",
    "CREATE INDEX IF NOT EXISTS overrides_target_idx ON overrides (target_id, rule_key)",
    """CREATE TABLE IF NOT EXISTS checkins (
        telegram_id BIGINT NOT NULL,
        week_start DATE NOT NULL,
        at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (telegram_id, week_start)
    )""",
    """CREATE TABLE IF NOT EXISTS flow_msgs (
        telegram_id BIGINT NOT NULL,
        kind TEXT NOT NULL,
        msg_id BIGINT NOT NULL,
        at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (telegram_id, kind)
    )""",
    """CREATE TABLE IF NOT EXISTS denylist (
        id BIGSERIAL PRIMARY KEY,
        username TEXT,
        telegram_id BIGINT,
        first_name TEXT,
        surname TEXT,
        nin_hash TEXT,
        nin_last4 TEXT,
        note TEXT,
        created_by BIGINT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        active BOOLEAN NOT NULL DEFAULT TRUE,
        invalidated_by BIGINT,
        invalidated_at TIMESTAMPTZ,
        invalidation_reason TEXT
    )""",
    "ALTER TABLE denylist ADD COLUMN IF NOT EXISTS nin_hash TEXT",
    "ALTER TABLE denylist ADD COLUMN IF NOT EXISTS nin_last4 TEXT",
    """CREATE TABLE IF NOT EXISTS denylist_hits (
        id BIGSERIAL PRIMARY KEY,
        rule_id BIGINT NOT NULL,
        telegram_id BIGINT NOT NULL,
        matched TEXT NOT NULL,
        at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS terms_progress (
        telegram_id BIGINT PRIMARY KEY,
        blocks_read INT NOT NULL DEFAULT 0,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS terms_views (
        id BIGSERIAL PRIMARY KEY,
        telegram_id BIGINT NOT NULL,
        block_no INT NOT NULL,
        kind TEXT NOT NULL,
        seconds INT,
        scrolled_to_end BOOLEAN,
        at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS terms_views_member_idx ON terms_views (telegram_id, at)",
    """CREATE TABLE IF NOT EXISTS terms_acceptance (
        id BIGSERIAL PRIMARY KEY,
        telegram_id BIGINT NOT NULL,
        email TEXT NOT NULL,
        accepted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        version TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        blocks JSONB NOT NULL,
        ip TEXT,
        user_agent TEXT,
        UNIQUE (telegram_id, sha256)
    )""",
    """CREATE TABLE IF NOT EXISTS ledger (
        id BIGSERIAL PRIMARY KEY,
        telegram_id BIGINT NOT NULL,
        kind TEXT NOT NULL,
        amount_usd NUMERIC(14,2) NOT NULL,
        fsso_no INT,
        ref TEXT,
        at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS ledger_member_idx ON ledger (telegram_id, at)",
    """CREATE TABLE IF NOT EXISTS anthem_runs (
        telegram_id BIGINT PRIMARY KEY,
        lang TEXT,
        ends_at TIMESTAMPTZ NOT NULL,
        control_msg BIGINT
    )""",
    """CREATE TABLE IF NOT EXISTS jobs (
        key TEXT PRIMARY KEY,
        done_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS fraud_levels (
        telegram_id BIGINT PRIMARY KEY,
        level TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS counters (
        key TEXT PRIMARY KEY,
        n BIGINT NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS member_banks (
        telegram_id BIGINT PRIMARY KEY,
        bank TEXT NOT NULL,
        slot BIGINT NOT NULL,
        assigned_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        notified_at TIMESTAMPTZ
    )""",
    """CREATE TABLE IF NOT EXISTS docs (
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        data JSONB NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (kind, key)
    )""",
    """CREATE TABLE IF NOT EXISTS fsso2_loans (
        telegram_id BIGINT PRIMARY KEY,
        amount_ngn NUMERIC(14,2) NOT NULL,
        deposit_ngn NUMERIC(14,2) NOT NULL,
        state TEXT NOT NULL,
        requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
]


# ---------------------------------------------------------------- backends
class MemoryBackend:
    """Used when no database is configured (also handy for tests). Forgets everything on restart."""
    enabled = False

    def __init__(self):
        self.members: dict[int, dict] = {}
        self.events: list[tuple] = []

    def _m(self, tid):
        return self.members.setdefault(tid, {"first_name": None, "anthem_lang": None,
                                             "anthem_done": False, "portal_completed": 0})

    async def upsert_member(self, tid, first_name):
        self._m(tid)["first_name"] = first_name

    async def anthem_complete(self, tid, lang):
        from datetime import datetime, timezone
        m = self._m(tid); m["anthem_lang"] = lang; m["anthem_done"] = True
        m["anthem_at"] = datetime.now(timezone.utc)

    async def is_member(self, tid):
        return tid in self.members

    async def member_ids(self):
        return [tid for tid, m in self.members.items() if m.get("anthem_done")]

    # The bot's step messages (welcome, Terms step), so they can be removed even after a restart
    async def flow_set(self, tid, kind, msg_id):
        self.flow = getattr(self, "flow", {})
        self.flow[(tid, kind)] = msg_id

    async def flow_ids(self, tid):
        return {k: v for (t, k), v in getattr(self, "flow", {}).items() if t == tid}

    async def flow_clear(self, tid):
        for key in [k for k in getattr(self, "flow", {}) if k[0] == tid]:
            self.flow.pop(key)

    # Admission denylist (kept by the GMD only)
    async def deny_add(self, rule):
        self.deny = getattr(self, "deny", [])
        rule = dict(rule, id=len(self.deny) + 1, active=True, invalidated_by=None, invalidated_at=None, invalidation_reason=None)
        self.deny.append(rule)
        return rule["id"]

    async def deny_rules(self):
        return [dict(r) for r in sorted(getattr(self, "deny", []), key=lambda r: -r["id"])]

    async def deny_invalidate(self, rule_id, by, reason, at):
        for r in getattr(self, "deny", []):
            if r["id"] == rule_id and r["active"]:
                r.update(active=False, invalidated_by=by, invalidated_at=at, invalidation_reason=reason)
                return True
        return False

    async def deny_hit(self, rule_id, tid, matched, at):
        self.deny_h = getattr(self, "deny_h", [])
        self.deny_h.append({"rule_id": rule_id, "telegram_id": tid, "matched": matched, "at": at})

    async def deny_hit_counts(self):
        counts = {}
        for h in getattr(self, "deny_h", []):
            counts[h["rule_id"]] = counts.get(h["rule_id"], 0) + 1
        return counts

    # Terms and Conditions reader
    async def terms_get(self, tid):
        return getattr(self, "terms_p", {}).get(tid, 0)

    async def terms_advance(self, tid, block):
        self.terms_p = getattr(self, "terms_p", {})
        if block == self.terms_p.get(tid, 0):
            self.terms_p[tid] = block + 1
        return self.terms_p.get(tid, 0)

    async def terms_view(self, tid, block, kind, seconds, scrolled, at):
        self.terms_v = getattr(self, "terms_v", [])
        self.terms_v.append({"telegram_id": tid, "block_no": block, "kind": kind, "seconds": seconds,
                             "scrolled_to_end": scrolled, "at": at})

    async def terms_views(self, tid):
        return [dict(v) for v in getattr(self, "terms_v", []) if v["telegram_id"] == tid]

    async def terms_accept(self, tid, email, version, sha, blocks, ip, ua, at):
        self.terms_a = getattr(self, "terms_a", {})
        if (tid, sha) in self.terms_a:
            return False
        self.terms_a[(tid, sha)] = {"email": email, "accepted_at": at, "version": version, "sha256": sha,
                                    "blocks": blocks, "ip": ip, "user_agent": ua}
        return True

    async def terms_acceptance(self, tid, sha):
        return getattr(self, "terms_a", {}).get((tid, sha))

    async def terms_reset(self, tid):
        getattr(self, "terms_p", {}).pop(tid, None)
        self.terms_v = [v for v in getattr(self, "terms_v", []) if v["telegram_id"] != tid]
        for k in [k for k in getattr(self, "terms_a", {}) if k[0] == tid]:
            self.terms_a.pop(k)

    async def ledger_add(self, tid, kind, amount, fsso_no, ref, at):
        self.ledger = getattr(self, "ledger", [])
        self.ledger.append({"telegram_id": tid, "kind": kind, "amount_usd": amount, "fsso": fsso_no, "ref": ref, "at": at})

    async def ledger_entries(self, tid):
        return [dict(e) for e in getattr(self, "ledger", []) if e["telegram_id"] == tid]

    async def save_run(self, tid, lang, ends_at, control_msg):
        self.runs = getattr(self, "runs", {})
        self.runs[tid] = {"lang": lang, "ends_at": ends_at, "control_msg": control_msg}

    async def get_run(self, tid):
        return getattr(self, "runs", {}).get(tid)

    async def record_checkin(self, tid, week_start):
        self.checkins = getattr(self, "checkins", {})
        new = (tid, week_start) not in self.checkins
        self.checkins.setdefault((tid, week_start), True)
        return new

    async def missing_checkin_ids(self, week_start_dt, week_start):
        checkins = getattr(self, "checkins", {})
        return [tid for tid, m in self.members.items()
                if m.get("anthem_done") and m.get("anthem_at") and m["anthem_at"] < week_start_dt
                and (tid, week_start) not in checkins]

    async def mark_job(self, key):
        self.jobs = getattr(self, "jobs", set())
        if key in self.jobs:
            return False
        self.jobs.add(key)
        return True

    async def job_done(self, key):
        return key in getattr(self, "jobs", set())

    async def get_progress(self, tid):
        return self._m(tid)["portal_completed"]

    async def member_state(self, tid):
        m = self._m(tid)
        return bool(m["anthem_done"]), m["portal_completed"]

    async def advance(self, tid, section):
        m = self._m(tid)
        if m["portal_completed"] == section and section < TOTAL_SECTIONS:
            m["portal_completed"] += 1
        return m["portal_completed"]

    async def reset(self, tid):
        self.members[tid] = {"first_name": None, "anthem_lang": None, "anthem_done": False, "portal_completed": 0}

    async def log_event(self, tid, event, detail):
        self.events.append((tid, event, detail))
        self.timed = getattr(self, "timed", [])
        from datetime import datetime as _dt, timezone as _tz
        self.timed.append((tid, event, _dt.now(_tz.utc)))

    async def record_override(self, rule_key, target_type, target_id, value, reason, granted_by, approved_by, expires_at):
        self.overrides = getattr(self, "overrides", [])
        oid = len(self.overrides) + 1
        self.overrides.append(dict(id=oid, rule_key=rule_key, target_type=target_type, target_id=target_id, value=value,
                                   reason=reason, granted_by=granted_by, approved_by=approved_by, expires_at=expires_at,
                                   revoked_at=None, revoked_by=None))
        return oid

    async def active_overrides(self, target_id, rule_key):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        return [o for o in getattr(self, "overrides", [])
                if o["target_id"] == target_id and (rule_key is None or o["rule_key"] == rule_key)
                and o["revoked_at"] is None and (o["expires_at"] is None or o["expires_at"] > now)]

    async def revoke_override(self, oid, by):
        from datetime import datetime, timezone
        for o in getattr(self, "overrides", []):
            if o["id"] == oid and o["revoked_at"] is None:
                o["revoked_at"] = datetime.now(timezone.utc); o["revoked_by"] = by; return True
        return False

    # Fraud scanner and FSSO2 bank / loan storage
    async def timed_events(self, kinds, since):
        return [(t, e, at) for t, e, at in getattr(self, "timed", []) if e in kinds and at >= since]

    async def fraud_levels(self):
        return dict(getattr(self, "flevels", {}))

    async def fraud_set_level(self, tid, level):
        self.flevels = getattr(self, "flevels", {})
        self.flevels[tid] = level

    async def first_name(self, tid):
        return (self.members.get(tid) or {}).get("first_name")

    async def next_counter(self, key):
        self.counters = getattr(self, "counters", {})
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key] - 1

    async def bank_get(self, tid):
        return dict(getattr(self, "banks", {}).get(tid) or {}) or None

    async def bank_save(self, tid, bank, slot):
        self.banks = getattr(self, "banks", {})
        self.banks.setdefault(tid, {"bank": bank, "slot": slot, "notified_at": None})

    async def bank_notified(self, tid):
        if tid in getattr(self, "banks", {}):
            from datetime import datetime as _dt, timezone as _tz
            self.banks[tid]["notified_at"] = _dt.now(_tz.utc)

    async def loan_get(self, tid):
        return dict(getattr(self, "loans", {}).get(tid) or {}) or None

    async def loan_create(self, tid, amount, deposit):
        self.loans = getattr(self, "loans", {})
        if tid in self.loans:
            return False
        self.loans[tid] = {"amount_ngn": amount, "deposit_ngn": deposit, "state": "requested"}
        return True

    async def loan_set_state(self, tid, state):
        if tid in getattr(self, "loans", {}):
            self.loans[tid]["state"] = state

    # A small document store (profiles, guarantor links, executives, lead owners, email codes, receipts)
    async def doc_get(self, kind, key):
        import copy
        return copy.deepcopy(getattr(self, "docs", {}).get((kind, str(key))))

    async def doc_put(self, kind, key, data):
        import copy
        self.docs = getattr(self, "docs", {})
        self.docs[(kind, str(key))] = copy.deepcopy(data)

    async def doc_list(self, kind):
        import copy
        return [(k, copy.deepcopy(v)) for (kd, k), v in getattr(self, "docs", {}).items() if kd == kind]

    # Clean slate: erase one member, or all members (settings such as executives, denylist profiles, anchors and testers are kept)
    async def doc_delete(self, kind, key):
        getattr(self, "docs", {}).pop((kind, str(key)), None)

    async def erase_member(self, tid):
        tid = int(tid)
        self.members.pop(tid, None)
        self.events = [e for e in self.events if e[0] != tid]
        self.timed = [e for e in getattr(self, "timed", []) if e[0] != tid]
        for attr in ("checkins", "flow", "runs", "banks", "loans", "flevels", "terms_p", "terms_a"):
            dct = getattr(self, attr, None)
            if isinstance(dct, dict):
                for k in [k for k in dct if k == tid or (isinstance(k, tuple) and k and k[0] == tid)]:
                    dct.pop(k)
        for attr in ("ledger", "terms_v"):
            if isinstance(getattr(self, attr, None), list):
                setattr(self, attr, [r for r in getattr(self, attr) if not isinstance(r, dict) or r.get("telegram_id") != tid])
        t = str(tid)
        for (kind, key), data in list(getattr(self, "docs", {}).items()):
            if ((kind in ("profile", "owner", "collateral", "msla", "hub", "broker", "otp", "gmdcode") and key == t)
                    or (kind in ("receipt", "denyblock") and key.startswith(t + ":")) or (kind == "denyclear" and key.endswith(":" + t))
                    or (kind == "ninfp" and str(data.get("telegram_id")) == t) or (kind == "tguser" and str(data.get("tid")) == t)
                    or (kind in ("glink", "express") and str(data.get("member_id")) == t)):
                self.docs.pop((kind, key))
        self.jobs = {k: v for k, v in getattr(self, "jobs", {}).items()} if isinstance(getattr(self, "jobs", None), dict) else getattr(self, "jobs", None)
        if isinstance(self.jobs, dict):
            for k in [k for k in self.jobs if str(k).startswith(f"nic:{tid}:")]:
                self.jobs.pop(k)

    async def wipe_members(self):
        self.members, self.events, self.timed = {}, [], []
        for attr in ("checkins", "flow", "runs", "banks", "loans", "flevels", "terms_p", "terms_a", "counters"):
            if isinstance(getattr(self, attr, None), dict):
                setattr(self, attr, {})
        for attr in ("ledger", "terms_v"):
            if isinstance(getattr(self, attr, None), list):
                setattr(self, attr, [])
        keep = ("exec", "deny2", "anchor", "tester")
        self.docs = {k: v for k, v in getattr(self, "docs", {}).items() if k[0] in keep}
        if isinstance(getattr(self, "jobs", None), dict):
            self.jobs = {k: v for k, v in self.jobs.items() if not str(k).startswith("nic:")}


class PgBackend:
    enabled = True

    def __init__(self, pool):
        self.pool = pool

    async def _run(self, fn):
        """Run a query; retry when Neon has just woken up or dropped an idle connection."""
        last = None
        for attempt in range(3):
            try:
                async with self.pool.acquire() as con:
                    return await fn(con)
            except (asyncpg.PostgresConnectionError, asyncpg.InterfaceError, OSError, ConnectionError) as e:
                last = e
                await asyncio.sleep(0.6 * (attempt + 1))
        raise last

    async def upsert_member(self, tid, first_name):
        async def f(con):
            await con.execute(
                "INSERT INTO members (telegram_id, first_name) VALUES ($1, $2) "
                "ON CONFLICT (telegram_id) DO UPDATE SET first_name = EXCLUDED.first_name, updated_at = now()",
                tid, first_name)
        await self._run(f)

    async def anthem_complete(self, tid, lang):
        async def f(con):
            await con.execute(
                "INSERT INTO members (telegram_id, anthem_lang, anthem_completed_at) VALUES ($1, $2, now()) "
                "ON CONFLICT (telegram_id) DO UPDATE SET anthem_lang = EXCLUDED.anthem_lang, "
                "anthem_completed_at = now(), updated_at = now()", tid, lang)
        await self._run(f)

    async def get_progress(self, tid):
        async def f(con):
            v = await con.fetchval("SELECT portal_completed FROM members WHERE telegram_id = $1", tid)
            return int(v or 0)
        return await self._run(f)

    async def is_member(self, tid):
        async def f(con):
            return bool(await con.fetchval("SELECT 1 FROM members WHERE telegram_id = $1", tid))
        return await self._run(f)

    # The bot's step messages (welcome, Terms step), so they can be removed even after a restart
    async def flow_set(self, tid, kind, msg_id):
        async def f(con):
            await con.execute("INSERT INTO flow_msgs (telegram_id, kind, msg_id) VALUES ($1, $2, $3) "
                              "ON CONFLICT (telegram_id, kind) DO UPDATE SET msg_id = EXCLUDED.msg_id, at = now()", tid, kind, msg_id)
        await self._run(f)

    async def flow_ids(self, tid):
        async def f(con):
            rows = await con.fetch("SELECT kind, msg_id FROM flow_msgs WHERE telegram_id = $1", tid)
            return {r["kind"]: int(r["msg_id"]) for r in rows}
        return await self._run(f)

    async def flow_clear(self, tid):
        async def f(con):
            await con.execute("DELETE FROM flow_msgs WHERE telegram_id = $1", tid)
        await self._run(f)

    # Admission denylist (kept by the GMD only)
    async def deny_add(self, rule):
        async def f(con):
            return int(await con.fetchval(
                "INSERT INTO denylist (username, telegram_id, first_name, surname, nin_hash, nin_last4, note, created_by, created_at) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id",
                rule.get("username"), rule.get("telegram_id"), rule.get("first_name"), rule.get("surname"),
                rule.get("nin_hash"), rule.get("nin_last4"), rule.get("note"), rule["created_by"], rule["created_at"]))
        return await self._run(f)

    async def deny_rules(self):
        async def f(con):
            rows = await con.fetch("SELECT * FROM denylist ORDER BY id DESC")
            return [dict(r) for r in rows]
        return await self._run(f)

    async def deny_invalidate(self, rule_id, by, reason, at):
        async def f(con):
            r = await con.fetchval("UPDATE denylist SET active = FALSE, invalidated_by = $2, invalidated_at = $4, invalidation_reason = $3 "
                                   "WHERE id = $1 AND active RETURNING id", rule_id, by, reason, at)
            return r is not None
        return await self._run(f)

    async def deny_hit(self, rule_id, tid, matched, at):
        async def f(con):
            await con.execute("INSERT INTO denylist_hits (rule_id, telegram_id, matched, at) VALUES ($1, $2, $3, $4)", rule_id, tid, matched, at)
        await self._run(f)

    async def deny_hit_counts(self):
        async def f(con):
            rows = await con.fetch("SELECT rule_id, COUNT(*) AS n FROM denylist_hits GROUP BY rule_id")
            return {int(r["rule_id"]): int(r["n"]) for r in rows}
        return await self._run(f)

    # Terms and Conditions reader
    async def terms_get(self, tid):
        async def f(con):
            return int(await con.fetchval("SELECT blocks_read FROM terms_progress WHERE telegram_id = $1", tid) or 0)
        return await self._run(f)

    async def terms_advance(self, tid, block):
        async def f(con):
            await con.execute("INSERT INTO terms_progress (telegram_id, blocks_read) VALUES ($1, 0) ON CONFLICT DO NOTHING", tid)
            v = await con.fetchval("UPDATE terms_progress SET blocks_read = blocks_read + 1, updated_at = now() "
                                   "WHERE telegram_id = $1 AND blocks_read = $2 RETURNING blocks_read", tid, block)
            if v is None:
                v = await con.fetchval("SELECT blocks_read FROM terms_progress WHERE telegram_id = $1", tid)
            return int(v or 0)
        return await self._run(f)

    async def terms_view(self, tid, block, kind, seconds, scrolled, at):
        async def f(con):
            await con.execute("INSERT INTO terms_views (telegram_id, block_no, kind, seconds, scrolled_to_end, at) "
                              "VALUES ($1, $2, $3, $4, $5, $6)", tid, block, kind, seconds, scrolled, at)
        await self._run(f)

    async def terms_views(self, tid):
        async def f(con):
            rows = await con.fetch("SELECT block_no, kind, seconds, scrolled_to_end, at FROM terms_views "
                                   "WHERE telegram_id = $1 ORDER BY at, id", tid)
            return [dict(r) for r in rows]
        return await self._run(f)

    async def terms_accept(self, tid, email, version, sha, blocks, ip, ua, at):
        import json as _json
        async def f(con):
            r = await con.fetchval("INSERT INTO terms_acceptance (telegram_id, email, accepted_at, version, sha256, blocks, ip, user_agent) "
                                   "VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8) ON CONFLICT DO NOTHING RETURNING id",
                                   tid, email, at, version, sha, _json.dumps(blocks, default=str), ip, ua)
            return r is not None
        return await self._run(f)

    async def terms_acceptance(self, tid, sha):
        async def f(con):
            r = await con.fetchrow("SELECT email, accepted_at, version, sha256 FROM terms_acceptance "
                                   "WHERE telegram_id = $1 AND sha256 = $2", tid, sha)
            return dict(r) if r else None
        return await self._run(f)

    async def terms_reset(self, tid):
        async def f(con):
            for table in ("terms_progress", "terms_views", "terms_acceptance"):
                await con.execute(f"DELETE FROM {table} WHERE telegram_id = $1", tid)
        await self._run(f)

    async def member_ids(self):
        async def f(con):
            rows = await con.fetch("SELECT telegram_id FROM members WHERE anthem_completed_at IS NOT NULL")
            return [int(r["telegram_id"]) for r in rows]
        return await self._run(f)

    async def ledger_add(self, tid, kind, amount, fsso_no, ref, at):
        async def f(con):
            await con.execute("INSERT INTO ledger (telegram_id, kind, amount_usd, fsso_no, ref, at) VALUES ($1, $2, $3, $4, $5, $6)",
                              tid, kind, amount, fsso_no, ref, at)
        await self._run(f)

    async def ledger_entries(self, tid):
        async def f(con):
            rows = await con.fetch("SELECT kind, amount_usd, fsso_no, ref, at FROM ledger WHERE telegram_id = $1 ORDER BY at, id", tid)
            return [{"kind": r["kind"], "amount_usd": r["amount_usd"], "fsso": r["fsso_no"], "ref": r["ref"], "at": r["at"]} for r in rows]
        return await self._run(f)

    async def save_run(self, tid, lang, ends_at, control_msg):
        async def f(con):
            await con.execute(
                "INSERT INTO anthem_runs (telegram_id, lang, ends_at, control_msg) VALUES ($1, $2, $3, $4) "
                "ON CONFLICT (telegram_id) DO UPDATE SET lang = EXCLUDED.lang, ends_at = EXCLUDED.ends_at, "
                "control_msg = EXCLUDED.control_msg", tid, lang, ends_at, control_msg)
        await self._run(f)

    async def get_run(self, tid):
        async def f(con):
            r = await con.fetchrow("SELECT lang, ends_at, control_msg FROM anthem_runs WHERE telegram_id = $1", tid)
            return dict(r) if r else None
        return await self._run(f)

    async def record_checkin(self, tid, week_start):
        async def f(con):
            r = await con.fetchval(
                "INSERT INTO checkins (telegram_id, week_start) VALUES ($1, $2) "
                "ON CONFLICT DO NOTHING RETURNING telegram_id", tid, week_start)
            return r is not None
        return await self._run(f)

    async def missing_checkin_ids(self, week_start_dt, week_start):
        async def f(con):
            rows = await con.fetch(
                "SELECT m.telegram_id FROM members m WHERE m.anthem_completed_at IS NOT NULL "
                "AND m.anthem_completed_at < $1 AND NOT EXISTS "
                "(SELECT 1 FROM checkins c WHERE c.telegram_id = m.telegram_id AND c.week_start = $2)",
                week_start_dt, week_start)
            return [int(r["telegram_id"]) for r in rows]
        return await self._run(f)

    async def mark_job(self, key):
        async def f(con):
            r = await con.fetchval("INSERT INTO jobs (key) VALUES ($1) ON CONFLICT DO NOTHING RETURNING key", key)
            return r is not None
        return await self._run(f)

    async def job_done(self, key):
        async def f(con):
            return bool(await con.fetchval("SELECT 1 FROM jobs WHERE key = $1", key))
        return await self._run(f)

    async def member_state(self, tid):
        async def f(con):
            row = await con.fetchrow(
                "SELECT portal_completed, (anthem_completed_at IS NOT NULL) AS anthem_done "
                "FROM members WHERE telegram_id = $1", tid)
            if not row:
                return False, 0
            return bool(row["anthem_done"]), int(row["portal_completed"])
        return await self._run(f)

    async def advance(self, tid, section):
        async def f(con):
            await con.execute("INSERT INTO members (telegram_id) VALUES ($1) ON CONFLICT DO NOTHING", tid)
            row = await con.fetchrow(
                "UPDATE members SET portal_completed = portal_completed + 1, "
                "portal_completed_at = CASE WHEN portal_completed + 1 >= $3 THEN now() ELSE portal_completed_at END, "
                "updated_at = now() "
                "WHERE telegram_id = $1 AND portal_completed = $2 AND portal_completed < $3 "
                "RETURNING portal_completed", tid, section, TOTAL_SECTIONS)
            if row:
                return int(row["portal_completed"])
            v = await con.fetchval("SELECT portal_completed FROM members WHERE telegram_id = $1", tid)
            return int(v or 0)
        return await self._run(f)

    async def reset(self, tid):
        async def f(con):
            await con.execute(
                "UPDATE members SET portal_completed = 0, portal_completed_at = NULL, anthem_lang = NULL, "
                "anthem_completed_at = NULL, updated_at = now() WHERE telegram_id = $1", tid)
        await self._run(f)

    async def log_event(self, tid, event, detail):
        async def f(con):
            await con.execute("INSERT INTO events (telegram_id, event, detail) VALUES ($1, $2, $3)",
                              tid, event, detail)
        await self._run(f)

    async def record_override(self, rule_key, target_type, target_id, value, reason, granted_by, approved_by, expires_at):
        async def f(con):
            return await con.fetchval(
                "INSERT INTO overrides (rule_key, target_type, target_id, value, reason, granted_by, approved_by, expires_at) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id",
                rule_key, target_type, target_id, value, reason, granted_by, approved_by, expires_at)
        return await self._run(f)

    async def active_overrides(self, target_id, rule_key):
        async def f(con):
            rows = await con.fetch(
                "SELECT id, rule_key, target_type, target_id, value, reason, granted_by, approved_by, created_at, expires_at "
                "FROM overrides WHERE target_id = $1 AND ($2::text IS NULL OR rule_key = $2) "
                "AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now()) ORDER BY id", target_id, rule_key)
            return [dict(r) for r in rows]
        return await self._run(f)

    async def revoke_override(self, oid, by):
        async def f(con):
            r = await con.execute("UPDATE overrides SET revoked_at = now(), revoked_by = $2 "
                                  "WHERE id = $1 AND revoked_at IS NULL", oid, by)
            return r.endswith("1")
        return await self._run(f)

    # Fraud scanner and FSSO2 bank / loan storage
    async def timed_events(self, kinds, since):
        async def f(con):
            rows = await con.fetch("SELECT telegram_id, event, at FROM events WHERE event = ANY($1::text[]) AND at >= $2", list(kinds), since)
            return [(int(r["telegram_id"]), r["event"], r["at"]) for r in rows]
        return await self._run(f)

    async def fraud_levels(self):
        async def f(con):
            rows = await con.fetch("SELECT telegram_id, level FROM fraud_levels")
            return {int(r["telegram_id"]): r["level"] for r in rows}
        return await self._run(f)

    async def fraud_set_level(self, tid, level):
        async def f(con):
            await con.execute("INSERT INTO fraud_levels (telegram_id, level) VALUES ($1, $2) "
                              "ON CONFLICT (telegram_id) DO UPDATE SET level = EXCLUDED.level, updated_at = now()", tid, level)
        await self._run(f)

    async def first_name(self, tid):
        async def f(con):
            return await con.fetchval("SELECT first_name FROM members WHERE telegram_id = $1", tid)
        return await self._run(f)

    async def next_counter(self, key):
        """Atomic: two callers at the same moment never receive the same number. Counts from 0."""
        async def f(con):
            return int(await con.fetchval("INSERT INTO counters (key, n) VALUES ($1, 1) "
                                          "ON CONFLICT (key) DO UPDATE SET n = counters.n + 1 RETURNING n", key)) - 1
        return await self._run(f)

    async def bank_get(self, tid):
        async def f(con):
            r = await con.fetchrow("SELECT bank, slot, notified_at FROM member_banks WHERE telegram_id = $1", tid)
            return dict(r) if r else None
        return await self._run(f)

    async def bank_save(self, tid, bank, slot):
        async def f(con):
            await con.execute("INSERT INTO member_banks (telegram_id, bank, slot) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING", tid, bank, slot)
        await self._run(f)

    async def bank_notified(self, tid):
        async def f(con):
            await con.execute("UPDATE member_banks SET notified_at = now() WHERE telegram_id = $1", tid)
        await self._run(f)

    async def loan_get(self, tid):
        async def f(con):
            r = await con.fetchrow("SELECT amount_ngn, deposit_ngn, state FROM fsso2_loans WHERE telegram_id = $1", tid)
            return dict(r) if r else None
        return await self._run(f)

    async def loan_create(self, tid, amount, deposit):
        async def f(con):
            return await con.fetchval("INSERT INTO fsso2_loans (telegram_id, amount_ngn, deposit_ngn, state) VALUES ($1, $2, $3, 'requested') "
                                      "ON CONFLICT DO NOTHING RETURNING telegram_id", tid, amount, deposit) is not None
        return await self._run(f)

    async def loan_set_state(self, tid, state):
        async def f(con):
            await con.execute("UPDATE fsso2_loans SET state = $2, updated_at = now() WHERE telegram_id = $1", tid, state)
        await self._run(f)

    async def doc_get(self, kind, key):
        import json as _j
        async def f(con):
            v = await con.fetchval("SELECT data FROM docs WHERE kind = $1 AND key = $2", kind, str(key))
            return _j.loads(v) if isinstance(v, str) else v
        return await self._run(f)

    async def doc_put(self, kind, key, data):
        import json as _j
        async def f(con):
            await con.execute("INSERT INTO docs (kind, key, data) VALUES ($1, $2, $3::jsonb) "
                              "ON CONFLICT (kind, key) DO UPDATE SET data = EXCLUDED.data, updated_at = now()", kind, str(key), _j.dumps(data, default=str))
        await self._run(f)

    async def doc_list(self, kind):
        import json as _j
        async def f(con):
            rows = await con.fetch("SELECT key, data FROM docs WHERE kind = $1", kind)
            return [(r["key"], _j.loads(r["data"]) if isinstance(r["data"], str) else r["data"]) for r in rows]
        return await self._run(f)

    async def doc_delete(self, kind, key):
        async def f(con):
            await con.execute("DELETE FROM docs WHERE kind = $1 AND key = $2", kind, str(key))
        await self._run(f)

    async def erase_member(self, tid):
        tid, t = int(tid), str(int(tid))
        async def f(con):
            async with con.transaction():
                for table in ("members", "events", "checkins", "flow_msgs", "ledger", "anthem_runs", "fraud_levels", "member_banks", "fsso2_loans",
                              "terms_progress", "terms_views", "terms_acceptance"):
                    await con.execute(f"DELETE FROM {table} WHERE telegram_id = $1", tid)
                await con.execute("DELETE FROM docs WHERE kind = ANY($1::text[]) AND key = $2", ["profile", "owner", "collateral", "msla", "hub", "broker", "otp", "gmdcode"], t)
                await con.execute("DELETE FROM docs WHERE kind = ANY($1::text[]) AND key LIKE $2", ["receipt", "denyblock"], t + ":%")
                await con.execute("DELETE FROM docs WHERE kind = 'denyclear' AND key LIKE $1", "%:" + t)
                await con.execute("DELETE FROM docs WHERE kind = 'ninfp' AND data->>'telegram_id' = $1", t)
                await con.execute("DELETE FROM docs WHERE kind = 'tguser' AND data->>'tid' = $1", t)
                await con.execute("DELETE FROM docs WHERE kind = ANY($1::text[]) AND data->>'member_id' = $2", ["glink", "express"], t)
                await con.execute("DELETE FROM jobs WHERE key LIKE $1", f"nic:{t}:%")
        await self._run(f)

    async def wipe_members(self):
        async def f(con):
            async with con.transaction():
                for table in ("members", "events", "checkins", "flow_msgs", "ledger", "anthem_runs", "fraud_levels", "member_banks", "fsso2_loans",
                              "terms_progress", "terms_views", "terms_acceptance", "counters"):
                    await con.execute(f"DELETE FROM {table}")
                await con.execute("DELETE FROM docs WHERE kind <> ALL($1::text[])", list(("exec", "deny2", "anchor", "tester"))) 
                await con.execute("DELETE FROM jobs WHERE key LIKE 'nic:%'")
        await self._run(f)


_backend = MemoryBackend()


def enabled() -> bool:
    return _backend.enabled


class DatabaseUnavailable(RuntimeError):
    """DATABASE_URL is set but the database cannot be used. The bot must not run half-blind, so it stops with a clear message."""


CONNECT_TRIES, CONNECT_WAIT_SECONDS = 4, 5


async def init() -> None:
    """Connect to the database and create the tables.
    No DATABASE_URL at all: the bot runs in memory (testing only) and says so.
    DATABASE_URL set but the 'asyncpg' package missing, or the database unreachable after a few tries: raises DatabaseUnavailable,
    so the deploy fails loudly instead of running without member records (where steps such as 'Continue in the chat' cannot work)."""
    global _backend
    dsn = os.getenv("DATABASE_URL", "").strip()
    if not dsn:
        log.warning("DATABASE_URL not set: running in MEMORY-ONLY test mode. Nothing is saved and some steps will not work.")
        return
    if asyncpg is None:
        raise DatabaseUnavailable("DATABASE_URL is set but the 'asyncpg' package is not installed. Add the line 'asyncpg' to requirements.txt and redeploy.")
    last = None
    for attempt in range(1, CONNECT_TRIES + 1):
        try:
            pool = await asyncpg.create_pool(
                _clean_dsn(dsn), min_size=1, max_size=5, timeout=30, command_timeout=20,
                statement_cache_size=0,                 # works with Neon's pooled connections
                max_inactive_connection_lifetime=30,    # drop idle connections before Neon suspends
            )
            async with pool.acquire() as con:
                for statement in SCHEMA:
                    await con.execute(statement)
            _backend = PgBackend(pool)
            log.info("Database connected: member records are ON.")
            return
        except Exception as e:
            last = e
            log.warning("Database connection attempt %d of %d failed: %s", attempt, CONNECT_TRIES, e)
            if attempt < CONNECT_TRIES:
                await asyncio.sleep(CONNECT_WAIT_SECONDS)
    raise DatabaseUnavailable(f"DATABASE_URL is set but the database could not be reached or prepared after {CONNECT_TRIES} tries ({last}). Check the DATABASE_URL value and that the database is running.")


# ---------------------------------------------------------------- public helpers
async def upsert_member(tid: int, first_name: str | None) -> None:
    await _backend.upsert_member(tid, first_name)


async def record_anthem_complete(tid: int, lang: str | None) -> None:
    await _backend.anthem_complete(tid, lang)
    await _backend.log_event(tid, "anthem_completed", lang)


async def get_progress(tid: int) -> int:
    return await _backend.get_progress(tid)


async def member_state(tid: int) -> tuple[bool, int]:
    """(has the member finished the Anthem?, how many portal sections have they read?)"""
    return await _backend.member_state(tid)


async def advance_progress(tid: int, section: int) -> int:
    """The member has read section number `section` (0-based). Moves progress forward by one
    only if that is exactly the next section, so nobody can skip ahead. Returns the new count."""
    before = await _backend.get_progress(tid)
    after = await _backend.advance(tid, section)
    if after > before:
        await _backend.log_event(tid, "section_read", str(section + 1))
    return after


async def reset_member(tid: int) -> None:
    await _backend.reset(tid)
    await _backend.terms_reset(tid)
    await _backend.log_event(tid, "reset", None)


async def record_override(rule_key, target_type, target_id, value, reason, granted_by, approved_by, expires_at) -> int:
    new_id = await _backend.record_override(rule_key, target_type, target_id, value, reason, granted_by, approved_by, expires_at)
    await _backend.log_event(target_id, "override_granted", f"{rule_key} by {granted_by}")
    return new_id


async def active_overrides(target_id: int, rule_key: str | None = None) -> list:
    return await _backend.active_overrides(target_id, rule_key)


async def revoke_override(override_id: int, by: int) -> bool:
    return await _backend.revoke_override(override_id, by)


async def flow_set(tid: int, kind: str, msg_id: int) -> None:
    await _backend.flow_set(tid, kind, msg_id)


async def flow_ids(tid: int) -> dict:
    """The step messages the bot last sent this member, such as {"welcome": 101, "terms_step": 205}."""
    return await _backend.flow_ids(tid)


async def flow_clear(tid: int) -> None:
    await _backend.flow_clear(tid)


async def deny_add(rule: dict) -> int:
    """Lock in a new admission-denylist rule. Rules are never edited, only invalidated."""
    from datetime import datetime, timezone
    return await _backend.deny_add(dict(rule, created_at=datetime.now(timezone.utc)))


async def deny_rules() -> list:
    """Every rule, newest first (active and invalidated)."""
    return await _backend.deny_rules()


async def deny_invalidate(rule_id: int, by: int, reason: str) -> bool:
    from datetime import datetime, timezone
    return await _backend.deny_invalidate(rule_id, by, reason, datetime.now(timezone.utc))


async def deny_hit(rule_id: int, tid: int, matched: str) -> None:
    from datetime import datetime, timezone
    await _backend.deny_hit(rule_id, tid, matched, datetime.now(timezone.utc))


async def deny_hit_counts() -> dict:
    return await _backend.deny_hit_counts()


async def terms_state(tid: int) -> int:
    """How many blocks of the Terms and Conditions the member has finished reading."""
    return await _backend.terms_get(tid)


async def terms_advance(tid: int, block: int) -> int:
    """The member finished reading block `block` (0-based). Moves forward only if it is exactly the next block."""
    return await _backend.terms_advance(tid, block)


async def terms_log_view(tid: int, block: int, kind: str, seconds: int = 0, scrolled: bool = False) -> None:
    from datetime import datetime, timezone
    await _backend.terms_view(tid, block, kind, seconds, scrolled, datetime.now(timezone.utc))


async def terms_views(tid: int) -> list:
    return await _backend.terms_views(tid)


async def terms_accept(tid: int, email: str, version: str, sha: str, blocks: list, ip: str, ua: str) -> bool:
    """Save the signature. False if this member has already accepted this exact text."""
    from datetime import datetime, timezone
    return await _backend.terms_accept(tid, email, version, sha, blocks, ip, ua, datetime.now(timezone.utc))


async def terms_acceptance(tid: int, sha: str):
    return await _backend.terms_acceptance(tid, sha)


async def member_ids() -> list:
    """Every Telegram ID that has completed the Anthem, that is, every member of the RDS."""
    return await _backend.member_ids()


async def ledger_add(tid: int, kind: str, amount, fsso_no=None, ref=None, at=None) -> None:
    """Record one movement of gifted cash (gift_credit, deployed or returned)."""
    from datetime import datetime, timezone
    if kind not in ("gift_credit", "deployed", "returned") or float(amount) <= 0:
        raise ValueError("A ledger entry needs a known kind and a positive amount.")
    await _backend.ledger_add(tid, kind, amount, fsso_no, ref, at or datetime.now(timezone.utc))


async def ledger_entries(tid: int) -> list:
    return await _backend.ledger_entries(tid)


async def save_run(tid: int, lang, ends_at, control_msg) -> None:
    """Remember when a member's Anthem countdown ends, so a restart cannot lose the session."""
    await _backend.save_run(tid, lang, ends_at, control_msg)


async def get_run(tid: int):
    return await _backend.get_run(tid)


async def is_member(tid: int) -> bool:
    return await _backend.is_member(tid)


async def record_checkin(tid: int, week_start) -> bool:
    """True if this is the member's first check-in for that week (week_start is a date)."""
    return await _backend.record_checkin(tid, week_start)


async def missing_checkin_ids(week_start_dt, week_start) -> list:
    """Members who finished the Anthem before the week began and did not check in during it."""
    return await _backend.missing_checkin_ids(week_start_dt, week_start)


async def mark_job(key: str) -> bool:
    """True if this job had not been marked done before (so it runs once, even across restarts)."""
    return await _backend.mark_job(key)


async def job_done(key: str) -> bool:
    return await _backend.job_done(key)


async def safe(coro) -> None:
    """Run a database action in the background without ever breaking the bot."""
    try:
        await coro
    except Exception:
        log.exception("Database action failed (ignored)")


# ---------------------------------------------------------------- fraud scanner, FSSO2 bank and loan
async def log_event(tid: int, event: str, detail: str | None = None) -> None:
    """Record something that happened to a member. Names that match fraud.SIGNALS are counted by the daily fraud scan."""
    await _backend.log_event(tid, event, detail)


async def timed_events(kinds, since) -> list:
    return await _backend.timed_events(kinds, since)


async def fraud_levels() -> dict:
    return await _backend.fraud_levels()


async def fraud_set_level(tid: int, level: str) -> None:
    await _backend.fraud_set_level(tid, level)


async def first_name(tid: int):
    return await _backend.first_name(tid)


async def next_counter(key: str) -> int:
    return await _backend.next_counter(key)


async def bank_get(tid: int):
    return await _backend.bank_get(tid)


async def bank_save(tid: int, bank: str, slot: int) -> None:
    await _backend.bank_save(tid, bank, slot)


async def bank_notified(tid: int) -> None:
    await _backend.bank_notified(tid)


async def loan_get(tid: int):
    return await _backend.loan_get(tid)


async def loan_create(tid: int, amount, deposit) -> bool:
    return await _backend.loan_create(tid, amount, deposit)


async def loan_set_state(tid: int, state: str) -> None:
    await _backend.loan_set_state(tid, state)


async def doc_get(kind: str, key) -> dict | None:
    return await _backend.doc_get(kind, key)


async def doc_put(kind: str, key, data: dict) -> None:
    await _backend.doc_put(kind, key, data)


async def doc_list(kind: str) -> list:
    return await _backend.doc_list(kind)

# ---------------------------------------------------------------- the pre-launch gate and the clean slate
async def doc_delete(kind: str, key) -> None:
    await _backend.doc_delete(kind, key)


async def tester_ids() -> set[int]:
    """People the GMD has let in before launch (see launch.py)."""
    return {int(k) for k, _ in await _backend.doc_list("tester")}


async def tester_add(tid: int, by: int) -> None:
    await _backend.doc_put("tester", int(tid), {"by": by, "at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()})


async def tester_remove(tid: int) -> None:
    await _backend.doc_delete("tester", int(tid))


async def erase_member(tid: int) -> None:
    """Removes one member and everything saved about them. Used only before launch, to clean up test accounts."""
    await _backend.erase_member(tid)


async def wipe_members() -> None:
    """Removes every member and all member data, and keeps the settings: executives, denylist profiles, account-age anchors and testers.
    Used only before launch."""
    await _backend.wipe_members()


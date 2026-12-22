"""
Telegram account age from the numeric user ID (the Bot API never says when an account was created).

How it works: Telegram IDs grow with time, so a table of known (ID, creation date) points, called anchors, lets us estimate any ID's date by
linear interpolation between the two anchors on either side of it. The ID comes from Telegram's signed initData, so the member cannot fake it.

Anchors come from two places, merged:
  1. telegram_anchors.json   next to bot.py: the open-source dataset (see the README), a list like  [{"id": "135792", "date": "2025-01-10"}, ...]
  2. the database            added by the GMD with  /anchor USER_ID YYYY-MM-DD  to keep the table up to date.

It is an ESTIMATE (weeks to months of error). It never guesses beyond its data:
  - an ID older than the first anchor is certainly old enough;
  - an ID newer than the last anchor is judged only if the last anchor is itself less than 180 days old (then the account is certainly younger);
    otherwise the check says "not available yet", and the GMD adds a recent anchor;
  - fewer than 50 anchors means the table is not loaded, so the check is not available.
TELEGRAM_AGE_MARGIN_DAYS (default 0) is added to an interpolated age, to be lenient near the 180-day line.
"""
import bisect
import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import db
from providers import NotConnected

FILE = Path(os.getenv("TELEGRAM_ANCHORS_FILE", "") or Path(__file__).with_name("telegram_anchors.json"))
MIN_POINTS = 50
REQUIRED_DAYS = 180
LAUNCH = date(2013, 8, 14)                    # Telegram's launch: no account is older
DB_CACHE_SECONDS = 300


def _to_date(v) -> date | None:
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip().replace(".", "", 1).isdigit() and float(v) > 1e9):
            return datetime.fromtimestamp(float(v), timezone.utc).date()
        return datetime.fromisoformat(str(v).strip().replace("Z", "+00:00")).date()
    except (ValueError, OSError, OverflowError):
        return None


def parse_points(data) -> list[tuple[int, date]]:
    """Accepts [{"id":..,"date":..}, ...], [[id, date], ...] or {id: date}. Returns sorted (id, date) with noisy points removed."""
    raw = []
    items = data.items() if isinstance(data, dict) else data
    for it in items:
        try:
            if isinstance(it, dict):
                uid = it.get("id", it.get("user_id", it.get("uid")))
                when = it.get("date", it.get("created", it.get("ts", it.get("timestamp"))))
            else:
                uid, when = it[0], it[1]
            uid, when = int(str(uid)), _to_date(when)
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if uid > 0 and when and LAUNCH <= when <= date.today() + timedelta(days=1):
            raw.append((uid, when))
    raw.sort()
    kept = []
    for uid, when in raw:                     # IDs rise with time: drop a point whose date goes backwards (a data error)
        if kept and kept[-1][0] == uid:
            continue
        if kept and when < kept[-1][1]:
            continue
        kept.append((uid, when))
    return kept


def estimate(points: list, uid: int) -> tuple[date, str]:
    """(estimated date, kind) where kind is 'exact', 'older_than' (before the first anchor), 'newer_than' (after the last) or 'between'."""
    ids = [p[0] for p in points]
    i = bisect.bisect_left(ids, uid)
    if i < len(ids) and ids[i] == uid:
        return points[i][1], "exact"
    if i == 0:
        return points[0][1], "older_than"
    if i == len(ids):
        return points[-1][1], "newer_than"
    (id0, d0), (id1, d1) = points[i - 1], points[i]
    frac = (uid - id0) / (id1 - id0)
    return d0 + timedelta(days=round((d1 - d0).days * frac)), "between"


class TelegramIdAge:
    def __init__(self):
        self._file = (None, [])
        self._db = (0.0, [])

    def _file_points(self) -> list:
        try:
            mtime = FILE.stat().st_mtime
        except OSError:
            return []
        if self._file[0] != mtime:
            try:
                self._file = (mtime, parse_points(json.loads(FILE.read_text(encoding="utf-8"))))
            except (ValueError, OSError):
                self._file = (mtime, [])
        return self._file[1]

    async def points(self) -> list:
        if time.time() - self._db[0] > DB_CACHE_SECONDS:
            rows = await db.doc_list("anchor")
            self._db = (time.time(), [(int(k), d["date"]) for k, d in rows if d.get("date")])
        extra = parse_points([{"id": k, "date": d} for k, d in self._db[1]])
        return parse_points([{"id": i, "date": d} for i, d in self._file_points() + extra])

    def reset_cache(self) -> None:
        self._db = (0.0, [])

    async def status(self) -> tuple[bool, str]:
        pts = await self.points()
        if len(pts) < MIN_POINTS:
            return False, f"Telegram account-age check: only {len(pts)} anchors loaded (need {MIN_POINTS}+). Put the open-source dataset in telegram_anchors.json"
        last_id, last_date = pts[-1]
        gap = (date.today() - last_date).days
        if gap >= REQUIRED_DAYS:
            return False, f"Telegram account-age check: newest anchor is {last_date} ({gap} days old), so IDs above {last_id} cannot be judged. Add a recent one with /anchor"
        return True, f"Telegram account-age check: {len(pts)} anchors, newest {last_date} (IDs above {last_id} are judged as under {gap} days old)"

    async def days(self, telegram_id: int) -> int:
        pts = await self.points()
        if len(pts) < MIN_POINTS:
            raise NotConnected("the Telegram account-age check (its anchor table is not loaded)")
        when, kind = estimate(pts, int(telegram_id))
        age = (date.today() - when).days
        if kind == "newer_than":
            if age >= REQUIRED_DAYS:
                raise NotConnected("the Telegram account-age check (it needs a newer anchor)")
            return age                          # created after the newest anchor, which is under 180 days old: certainly too young
        if kind == "between":
            age += int(os.getenv("TELEGRAM_AGE_MARGIN_DAYS", "0") or 0)
        return age


async def add_anchor(uid: int, when: date) -> tuple[bool, str]:
    if uid <= 0 or not LAUNCH <= when <= date.today():
        return False, "Give a real Telegram ID and a date between Telegram's launch (Aug 2013) and today."
    await db.doc_put("anchor", uid, {"date": when.isoformat()})
    return True, f"Anchor saved: ID {uid} was created on {when.isoformat()}."


if __name__ == "__main__":
    import asyncio, tempfile

    # TEST DATA ONLY: made-up points that grow steadily, to test the arithmetic. Real anchors come from the open-source dataset.
    today = date.today()
    fake = [{"id": str(1000 * i), "date": (today - timedelta(days=2000 - 10 * i)).isoformat()} for i in range(1, 200)]      # ids 1000..199000, 2000 days ago .. 20 days ago
    fake.append({"id": "150000", "date": "2013-09-01"})                                                                      # a bad point (date goes backwards)
    pts = parse_points(fake)
    assert len(pts) == 199 and all(pts[i][1] <= pts[i + 1][1] for i in range(len(pts) - 1))
    assert parse_points([[5, "2020-01-01"], [7, 1700000000], {"x": 1}]) == [(5, date(2020, 1, 1)), (7, date(2023, 11, 14))]
    d, k = estimate(pts, 50500); assert k == "between" and abs((d - (today - timedelta(days=2000 - 505))).days) <= 1
    assert estimate(pts, 5)[1] == "older_than" and estimate(pts, 199000)[1] == "exact" and estimate(pts, 10 ** 9)[1] == "newer_than"
    f = Path(tempfile.mkdtemp()) / "a.json"; f.write_text(json.dumps(fake)); FILE = f

    async def demo():
        t = TelegramIdAge()
        ok, msg = await t.status(); assert ok and "199 anchors" in msg, msg
        assert await t.days(20500) > 1700                                    # an old account
        assert await t.days(500) > 1900                                      # older than every anchor
        assert 0 <= await t.days(10 ** 9) <= 20                              # newer than the newest anchor (20 days old): certainly young
        os.environ["TELEGRAM_AGE_MARGIN_DAYS"] = "30"; assert await t.days(20500) > 1730
        ok, _ = await add_anchor(10 ** 9, today); assert ok and not (await add_anchor(1, date(2012, 1, 1)))[0]
        t.reset_cache(); assert (await t.points())[-1] == (10 ** 9, today)
        db._backend.docs.pop(("anchor", str(10 ** 9)), None)                  # forget the test anchor again
        FILE.write_text(json.dumps(fake[:5])); t2 = TelegramIdAge()
        try: await t2.days(20500); raise SystemExit("should refuse")
        except NotConnected: pass
        old = [{"id": str(1000 * i), "date": (today - timedelta(days=900 - 3 * i)).isoformat()} for i in range(1, 200)]       # newest anchor 303 days old
        FILE.write_text(json.dumps(old)); t3 = TelegramIdAge()
        try: await t3.days(10 ** 9); raise SystemExit("should refuse")
        except NotConnected as e: assert "newer anchor" in str(e)
        ok, msg = await t3.status(); assert not ok and "cannot be judged" in msg
        print("telegram_age self-check passed")
    asyncio.run(demo())

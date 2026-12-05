"""
ROPS: the Resource Optimization & Predictive Scaler.

Every hour it measures the memory the bot is really using and how many sessions are open. If memory is growing so fast
that the server will run out of room within about 48 hours, or it has passed 75% of the limit, it messages the founder
(and any admin) with a plain alert, then repeats it every 6 hours until the founder confirms the upgrade with /upgraded.
Measured memory is used, because the number of open sessions alone can mislead.
"""
import asyncio
import logging
import os
import time
from collections import deque

log = logging.getLogger("repellano.rops")

DEFAULT_LIMIT_MB = float(os.getenv("MEMORY_LIMIT_MB", "512"))
CHECK_EVERY_SECONDS = 3600
REMIND_EVERY_SECONDS = 6 * 3600
WARN_FRACTION = 0.75                      # the alert level for memory use
HORIZON_HOURS = 48                        # warn when the server would be full within this many hours
HISTORY_POINTS = 48                       # the last 48 hourly readings

# The growth path: what to move to as the number of active users grows (costs are estimates to be checked before paying).
PHASES = [
    ("A", 5_000, "Render Free"),
    ("B", 50_000, "Render Starter (512MB to 1GB of dedicated memory)"),
    ("C", 500_000, "Render Standard (2GB of dedicated memory) with a Redis store for sessions"),
    ("D", float("inf"), "A larger cluster (AWS or DigitalOcean)"),
]


def phase_for(active_users: int) -> tuple[str, str]:
    for name, ceiling, tier in PHASES:
        if active_users < ceiling:
            return name, tier
    return PHASES[-1][0], PHASES[-1][2]


def current_rss_mb() -> float:
    """The memory this process is using right now (megabytes)."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def hours_to_limit(history, limit_mb: float):
    """history: [(hours, rss_mb)]. A straight-line fit of the growth; returns the hours left before the limit, or None."""
    n = len(history)
    if n < 3:
        return None
    mean_t = sum(t for t, _ in history) / n
    mean_m = sum(m for _, m in history) / n
    den = sum((t - mean_t) ** 2 for t, _ in history)
    if den == 0:
        return None
    slope = sum((t - mean_t) * (m - mean_m) for t, m in history) / den      # megabytes per hour
    if slope <= 0:
        return None
    return max(0.0, (limit_mb - history[-1][1]) / slope)


def check(history, limit_mb: float) -> dict:
    rss = history[-1][1]
    pct = rss / limit_mb
    left = hours_to_limit(history, limit_mb)
    if pct >= WARN_FRACTION:
        return {"alert": True, "why": f"memory is at {pct:.0%} of the limit", "hours_left": left, "rss": rss, "pct": pct}
    if left is not None and left <= HORIZON_HOURS:
        return {"alert": True, "why": "memory is growing fast", "hours_left": left, "rss": rss, "pct": pct}
    return {"alert": False, "why": "", "hours_left": left, "rss": rss, "pct": pct}


def alert_text(name: str, sessions: int, result: dict, limit_mb: float, reminder: bool = False) -> str:
    phase, tier = phase_for(sessions)
    left = result["hours_left"]
    when = f"about {left:.0f} hours" if left is not None else "soon"
    head = "Reminder: " if reminder else ""
    return (f"{head}{name}, crowd sizes are spiking. {result['why'].capitalize()} ({result['rss']:.0f} of {limit_mb:.0f} MB, "
            f"{sessions} open sessions), and at this rate we will run out of room in {when}.\n\n"
            f"Please upgrade the server tier. For {sessions} active users, phase {phase} suggests: {tier}.\n"
            f"After the upgrade, send /upgraded (or /upgraded 1024 to give the new memory in MB) and I will stop the reminders.")


class Rops:
    def __init__(self, limit_mb: float = DEFAULT_LIMIT_MB):
        self.limit_mb = limit_mb
        self.history = deque(maxlen=HISTORY_POINTS)
        self.alerting = False
        self.last_sent = 0.0

    def tick(self, now: float, sessions: int, rss_mb: float, name: str = "Leno") -> list[str]:
        """One hourly reading. Returns the messages to send (none, the first alert, or a 6-hourly reminder)."""
        self.history.append((now / 3600, rss_mb))
        result = check(list(self.history), self.limit_mb)
        if result["alert"] and not self.alerting:
            self.alerting, self.last_sent = True, now
            return [alert_text(name, sessions, result, self.limit_mb)]
        if self.alerting and now - self.last_sent >= REMIND_EVERY_SECONDS:
            self.last_sent = now
            return [alert_text(name, sessions, result, self.limit_mb, reminder=True)]
        return []

    def confirm(self, new_limit_mb: float | None = None) -> str:
        """The all-clear handshake: the founder says the upgrade is done."""
        self.alerting, self.last_sent = False, 0.0
        self.history.clear()
        if new_limit_mb:
            self.limit_mb = new_limit_mb
        return f"Upgrade recorded. The memory limit is now {self.limit_mb:.0f} MB and the reminders have stopped."


STATE = Rops()


async def run(bot, admin_ids, sessions_counter, name: str = "Leno") -> None:
    """Runs for as long as the bot runs; one reading an hour."""
    log.info("ROPS is ON (limit %.0f MB)", STATE.limit_mb)
    while True:
        try:
            for text in STATE.tick(time.time(), sessions_counter(), current_rss_mb(), name):
                for admin in admin_ids:
                    try:
                        await bot.send_message(chat_id=admin, text=text, parse_mode=None)
                    except Exception as e:
                        log.info("ROPS alert to %s not delivered: %s", admin, e)
        except Exception:
            log.exception("ROPS reading failed (will retry in an hour)")
        await asyncio.sleep(CHECK_EVERY_SECONDS)


if __name__ == "__main__":
    h = lambda hours: hours * 3600.0
    r = Rops(limit_mb=512)
    assert r.tick(h(0), 100, 150.0) == [] and r.tick(h(1), 110, 152.0) == [] and r.tick(h(2), 120, 151.0) == []          # flat: calm
    r = Rops(limit_mb=512)
    msgs = []
    for i, mb in enumerate([150, 200, 250, 300]):                                                                    # +50 MB an hour: full in under 48 hours
        msgs += r.tick(h(i), 1000 * (i + 1), float(mb))
    assert len(msgs) == 1 and "crowd sizes are spiking" in msgs[0] and "Leno" in msgs[0] and "/upgraded" in msgs[0]
    assert r.tick(h(4), 5000, 350.0) == [] and r.tick(h(7.9), 6000, 400.0) == []                                     # no repeat inside 6 hours of the alert (at hour 2)
    again = r.tick(h(8.1), 6500, 420.0); assert len(again) == 1 and again[0].startswith("Reminder:")                # a reminder after 6 hours
    assert "stopped" in r.confirm(1024) and r.limit_mb == 1024 and r.tick(h(11), 6500, 420.0) == []
    r = Rops(limit_mb=512); out = r.tick(h(0), 50, 400.0); assert len(out) == 1 and "75%" not in out[0] and "78%" in out[0]       # over 75% at once
    assert phase_for(100)[0] == "A" and phase_for(10_000)[0] == "B" and phase_for(60_000)[0] == "C" and phase_for(10 ** 7)[0] == "D"
    assert hours_to_limit([(0, 100.0), (1, 100.0), (2, 100.0)], 512) is None and current_rss_mb() > 1
    print("rops self-check passed")

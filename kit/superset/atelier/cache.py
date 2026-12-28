"""What a source answered, kept in Redis until the next morning run.

THE RULES ARE THE DASHBOARDS' (tools/migrate/cache-rules-119), read from the same settings:
  · an answer is kept until the next run (07:00, or its connection's own time) and half a day past it, so a run that
    fails or stops at its cut-off leaves yesterday's data on the page, with its date;
  · Oracle and the CEM are not read because a reader opened a report: what is missing is written down and filled by the
    next run. PostgreSQL and SQL Server are read at once (DEVKIT_LIVE_BACKENDS). An administrator allowed to force
    (DEVKIT_FORCE_USERS) reads what is missing, and may ask for a fresh reading. Building a table is not reading a
    report: the editor goes to the source, as Explore does. SHARPSIGHT_ATELIER_MISS=source lets readers do it too;
  · one question is sent once, however many people ask it at the same moment.

WHAT IS KEPT is the source's lines, before the Atelier's own columns, totals and colours: changing a formula or a colour
asks nothing of a database. The key is the statement, its bound values and the connection, looked up only after the
page has checked who may read. Nothing goes to PostgreSQL.

WHAT THE RUN REPLAYS is the reader's request, never the statement: « hier » is worked out again each morning. See refresh.py.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import decimal
import hashlib
import json
import logging
import os
import threading
import time
import uuid
import zlib
from zoneinfo import ZoneInfo

from .compiler import Refused

log = logging.getLogger("sharpsight.atelier")

PREFIX = "atelier_cache:"
DATA, LOCK, SIZES, TIMES, REQUESTS = (PREFIX + x for x in ("data:", "lock:", "sizes", "times", "requests"))
ROBOT = "devkit-refresh"
MB = 1024 * 1024
ENTRY_MAX = int(os.environ.get("SHARPSIGHT_ATELIER_CACHE_ENTRY_MB", "16") or 16) * MB        # compressed
TOTAL_MAX = int(os.environ.get("SHARPSIGHT_ATELIER_CACHE_MB", "256") or 256) * MB            # Redis is the dashboards' too
MISS_READS = os.environ.get("SHARPSIGHT_ATELIER_MISS", "cache").strip().lower() == "source"
LIVE = {b.strip().lower() for b in os.environ.get("DEVKIT_LIVE_BACKENDS", "postgresql,mssql").split(",") if b.strip()}
NAMED = {k.strip().lower(): v.strip() for k, _s, v in
         (p.partition("=") for p in os.environ.get("DEVKIT_DAILY_CONNECTIONS", "").split(",")) if k.strip() and v.strip()}
RUN_AT = os.environ.get("DEVKIT_DAILY_REFRESH_AT", "").strip() or "07:00"
FORCE_USERS = {u.strip() for u in os.environ.get("DEVKIT_FORCE_USERS", "").split(",") if u.strip()}
MARGIN, WAIT, LOCK_S = 12 * 3600, 900, 60
MAX_REQUESTS, MAX_BODY = 8000, 256 * 1024
_UNLOCK = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"
_HOLD = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('EXPIRE', KEYS[1], ARGV[2]) end return 0"


class NotYet(Refused):
    """Not in the cache, and this reader may not send the question to that source."""

    def __init__(self, message: str):
        super().__init__(message, 409)


class How:
    """How one request reads: who asks, what they may cause, and what the data turned out to be. Passed along by hand,
    because a report's parts are read on threads that know nothing of the web request."""

    def __init__(self, who: str = "", since: float = 0, may: bool = False, robot: bool = False):
        self.who, self.since, self.may, self.robot = who, since, may, robot
        self.ats: list[float] = []
        self.late = False                     # a fresh reading failed: what is shown is the one before

    @property
    def at(self) -> float | None:
        """When the oldest of the answers used was read."""
        return min(self.ats) if self.ats else None

    def part(self) -> "How":
        """The same reader, for one table of several: each has its own date."""
        return How(self.who, self.since, self.may, self.robot)

    def doc(self) -> dict:
        return {"read_at": self.at and int(self.at), "late": self.late}


def zone() -> ZoneInfo:
    return ZoneInfo(os.environ.get("DEVKIT_TZ") or "Africa/Casablanca")


def run_time(connection: str = "") -> str:
    return NAMED.get((connection or "").lower(), RUN_AT)


def next_run(connection: str = "", now: float | None = None) -> float:
    here = dt.datetime.fromtimestamp(time.time() if now is None else now, zone())
    try:
        h, m = (int(x) for x in run_time(connection).split(":"))
    except ValueError:
        h, m = 7, 0
    then = here.replace(hour=h, minute=m, second=0, microsecond=0)
    if then <= here:
        then = (here + dt.timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)
    return then.timestamp()


def when(at: float, now: float | None = None) -> str:
    then, today = (dt.datetime.fromtimestamp(x, zone()) for x in (at, time.time() if now is None else now))
    gap = (then.date() - today.date()).days
    return {0: "aujourd’hui à ", 1: "demain à ", -1: "hier à "}.get(gap, f"le {then:%d/%m/%Y} à ") + f"{then:%H:%M}"


# ── lines, with their types ──
def _tag(v):
    for kind, say in ((decimal.Decimal, str), (dt.datetime, dt.datetime.isoformat), (dt.date, dt.date.isoformat),
                      (dt.time, dt.time.isoformat), ((bytes, bytearray), lambda b: base64.b64encode(b).decode()),
                      (uuid.UUID, str)):
        if isinstance(v, kind):
            return {"~": (kind[0] if isinstance(kind, tuple) else kind).__name__, "v": say(v)}
    raise TypeError(f"{type(v).__name__} is not kept")


_BACK = {"Decimal": decimal.Decimal, "datetime": dt.datetime.fromisoformat, "date": dt.date.fromisoformat,
         "time": dt.time.fromisoformat, "bytes": base64.b64decode, "UUID": uuid.UUID}


def _untag(o: dict):
    return _BACK[o["~"]](o["v"]) if len(o) == 2 and "~" in o else o


def pack(names, rows, ms, cut, at) -> bytes:
    return zlib.compress(json.dumps([list(names), [list(r) for r in rows], ms, cut, at], default=_tag,
                                    separators=(",", ":"), ensure_ascii=False).encode(), 1)


def unpack(raw: bytes):
    return json.loads(zlib.decompress(raw), object_hook=_untag)


class Cache:
    def __init__(self, store=None):
        self._store = store

    @property
    def store(self):
        if self._store is None:
            import redis
            self._store = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], socket_connect_timeout=3, socket_timeout=20)
        return self._store

    # ── reading ──
    @staticmethod
    def key(database, compiled, who: str = "") -> str:
        whose = who if getattr(database, "impersonate_user", False) else ""
        said = [database.id, getattr(database, "sqlalchemy_uri", ""), whose, compiled.sql, compiled.cap,
                sorted((k, type(v).__name__, repr(v)) for k, v in compiled.params.items())]
        return hashlib.sha256(json.dumps(said, default=str).encode()).hexdigest()

    def get(self, key: str):
        try:
            raw = self.store.get(DATA + key)
            return unpack(raw) if raw else None
        except Exception as exc:  # noqa: BLE001 — Redis away, or an entry of another version: as if it were not there
            log.warning("atelier: cache not read: %s", exc)
            return None

    def read(self, database, compiled, how: How, ask, keep: int | None = None):
        """(names, rows, ms, cut). `ask()` sends the question to the source; it is called only if it must be."""
        key = self.key(database, compiled, how.who)
        had = self.get(key)
        if had and had[4] >= how.since:
            return self._used(had, how)
        name, live = database.database_name or "", self.is_live(database)
        if not (how.may or how.robot or live or MISS_READS):
            raise NotYet(f"Données pas encore en cache : ce tableau sera rempli {when(next_run(name))}.")
        with self._alone(key) as waited:
            if waited:                            # somebody was reading it: theirs will do
                now = self.get(key)
                if now and now[4] >= how.since:
                    return self._used(now, how)
            at = time.time()
            try:
                names, rows, ms, cut = ask()
            except Exception as exc:
                if not had or how.robot:
                    raise                         # the run counts its failures; the answer kept is not touched
                log.warning("atelier: fresh reading failed, the one before is served: %s", exc)
                how.late = True
                return self._used(had, how)
            self.put(key, name, [names, rows, ms, cut, at], keep)
            how.ats.append(at)
            return names, rows, ms, cut

    @staticmethod
    def _used(entry, how: How):
        names, rows, ms, cut, at = entry
        how.ats.append(at)
        return names, rows, ms, cut

    @staticmethod
    def is_live(database) -> bool:
        return (database.backend or "").lower() in LIVE and (database.database_name or "").lower() not in NAMED

    @contextlib.contextmanager
    def _alone(self, key: str):
        """One question at a time per key, over every worker. Yields True when it had to wait. The lock is renewed while
        the source works and lapses within a minute of a crash. Without Redis, everybody asks for themselves."""
        name, token, waited, held = LOCK + key, uuid.uuid4().hex, False, False
        try:
            end = time.time() + WAIT
            while not (held := bool(self.store.set(name, token, nx=True, ex=LOCK_S))):
                waited = True
                if time.time() > end:
                    raise Refused("Ces données sont déjà en cours de lecture. Réessayez dans quelques minutes.", 503)
                time.sleep(0.3)
        except Refused:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: no lock: %s", exc)
        done = threading.Event()

        def hold():
            while not done.wait(LOCK_S / 3):
                with contextlib.suppress(Exception):
                    self.store.eval(_HOLD, 1, name, token, LOCK_S)
        if held:
            threading.Thread(target=hold, daemon=True).start()
        try:
            yield waited
        finally:
            done.set()
            if held:
                with contextlib.suppress(Exception):
                    self.store.eval(_UNLOCK, 1, name, token)

    # ── keeping ──
    def put(self, key: str, connection: str, entry: list, keep: int | None = None) -> bool:
        try:
            raw = pack(*entry)
            if len(raw) > ENTRY_MAX:
                log.warning("atelier: answer of %d lines not kept: %d MB", len(entry[1]), len(raw) // MB)
                return False
            life = keep or int(next_run(connection) - time.time()) + MARGIN
            pipe = self.store.pipeline()
            pipe.set(DATA + key, raw, ex=life)
            pipe.hset(SIZES, key, len(raw))
            pipe.zadd(TIMES, {key: entry[4]})
            pipe.execute()
            self._make_room()
            return True
        except Exception as exc:  # noqa: BLE001 — an answer that cannot be kept is still an answer
            log.warning("atelier: answer not kept: %s", exc)
            return False

    def _make_room(self) -> None:
        """Reports share Redis with the dashboards: past their part, the oldest of their own answers go."""
        sizes = {k: int(v) for k, v in self.store.hgetall(SIZES).items()}
        if sum(sizes.values()) <= TOTAL_MAX:
            return
        order = self.store.zrange(TIMES, 0, -1)
        there = self.store.pipeline()
        for k in order:
            there.exists(DATA.encode() + k)
        there = dict(zip(order, there.execute()))
        total, gone, pushed = sum(n for k, n in sizes.items() if there.get(k)), [], 0
        for k in order:
            if not there[k]:
                gone.append(k)
            elif total > TOTAL_MAX:
                total, pushed = total - sizes.get(k, 0), pushed + 1
                gone.append(k)
        if gone:
            pipe = self.store.pipeline()
            pipe.delete(*[DATA.encode() + k for k in gone])
            pipe.hdel(SIZES, *gone)
            pipe.zrem(TIMES, *gone)
            pipe.execute()
        if pushed:
            log.warning("atelier: the reports' part of the cache is full (%d MB): %d older answers removed", TOTAL_MAX // MB, pushed)

    # ── what the next run will ask again ──
    def note(self, path: str, body: dict, connection: str = "", live: bool = False) -> None:
        """Write down what a reader asked, with only what they chose themselves. The run asks it again."""
        try:
            said = json.dumps([path, body], sort_keys=True, ensure_ascii=False)
            if len(said) > MAX_BODY:
                return
            fp = hashlib.sha1(said.encode()).hexdigest()
            old = json.loads(self.store.hget(REQUESTS, fp) or "{}")
            if not old and self.store.hlen(REQUESTS) >= MAX_REQUESTS:
                log.warning("atelier: %d requests already written down, this one is not", MAX_REQUESTS)
                return
            old.update(path=path, body=body, connection=connection, live=live, seen=int(time.time()))
            self.store.hset(REQUESTS, fp, json.dumps(old, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001 — a convenience: never at the reader's expense
            log.warning("atelier: request not written down: %s", exc)

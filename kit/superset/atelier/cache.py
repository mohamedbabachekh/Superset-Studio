"""What a source answered, kept in Redis for the day.

THE RULE (2026-12-28), which is not the dashboards' one: whoever may open a report may open it at any time, and may ask for
a fresh reading.
  · The first to open it on a given day reads the source, Oracle and the CEM included; everybody else that day gets that
    answer, until somebody asks for a fresh one. No scheduled run: the next day's first opening reads again.
  · One question is sent once, however many people ask it at the same moment. The CEM works on three of ours at a time;
    the others wait their turn.
  · If the source does not answer, the reading before stays on the page, with its date.

WHAT IS KEPT is the source's lines, before the Atelier's own columns, totals and colours: changing a formula or a colour
asks nothing of a database. The key is the statement, its bound values and the connection, looked up only after the
page has checked who may read. Nothing goes to PostgreSQL.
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
DATA, LOCK, FAILED, SIZES, TIMES = (PREFIX + x for x in ("data:", "lock:", "failed:", "sizes", "times"))
MB = 1024 * 1024
ENTRY_MAX = int(os.environ.get("SHARPSIGHT_ATELIER_CACHE_ENTRY_MB", "16") or 16) * MB        # compressed
TOTAL_MAX = int(os.environ.get("SHARPSIGHT_ATELIER_CACHE_MB", "256") or 256) * MB            # Redis is the dashboards' too
WAIT, LOCK_S, REST = 900, 60, 300                # REST: a source that just failed is left alone that long
AT_ONCE = {"yacht": 3}                            # the CEM, over every worker
_UNLOCK = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"
_HOLD = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('EXPIRE', KEYS[1], ARGV[2]) end return 0"


class How:
    """How one request reads: who asks, since when an answer will do, and what the data turned out to be. Passed along by hand,
    because a report's parts are read on threads that know nothing of the web request."""

    def __init__(self, who: str = "", since: float = 0, reader: bool = False):
        self.who, self.since, self.reader = who, since, reader
        self.ats: list[float] = []
        self.late = False                     # a fresh reading failed: what is shown is the one before

    @property
    def at(self) -> float | None:
        """When the oldest of the answers used was read."""
        return min(self.ats) if self.ats else None

    def part(self) -> "How":
        """The same reader, for one table of several: each has its own date."""
        return How(self.who, self.since, self.reader)

    def doc(self) -> dict:
        return {"read_at": self.at and int(self.at), "late": self.late}


def zone() -> ZoneInfo:
    return ZoneInfo(os.environ.get("DEVKIT_TZ") or "Africa/Casablanca")


def midnight(days: int = 0, now: float | None = None) -> float:
    """The start of today, here; or of the day that many days later."""
    here = dt.datetime.fromtimestamp(time.time() if now is None else now, zone())
    return (here.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=days)).timestamp()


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
        since = max(how.since, midnight())

        def ready():
            """(the answer to serve, the last one kept)."""
            had = self.get(key)
            if had and had[4] < since:
                if how.since or not self._failed(key):
                    return None, had
                how.late = True                   # the source failed a moment ago: not everybody waits for it in turn
            return had, had
        now, had = ready()
        if now:
            return self._used(now, how)
        with self._alone([LOCK + key]) as waited:
            if waited:                            # somebody was reading it: theirs will do
                now, had = ready()
                if now:
                    return self._used(now, how)
            with self._turn(database):
                at = time.time()
                try:
                    names, rows, ms, cut = ask()
                except Exception as exc:
                    if not had:
                        raise
                    log.warning("atelier: fresh reading failed, the one before is served: %s", exc)
                    with contextlib.suppress(Exception):
                        self.store.set(FAILED + key, 1, ex=REST)
                    how.late = True
                    return self._used(had, how)
            self.put(key, [names, rows, ms, cut, at], keep)
            how.ats.append(at)
            return names, rows, ms, cut

    def _failed(self, key: str) -> bool:
        try:
            return bool(self.store.exists(FAILED + key))
        except Exception:  # noqa: BLE001
            return False

    def _turn(self, database):
        """The CEM takes three questions at a time: whoever comes fourth waits for a place."""
        places = AT_ONCE.get((database.backend or "").lower())
        return self._alone([f"{LOCK}place:{database.backend}:{i}" for i in range(places)]) if places else contextlib.nullcontext()

    @staticmethod
    def _used(entry, how: How):
        names, rows, ms, cut, at = entry
        how.ats.append(at)
        return names, rows, ms, cut

    @contextlib.contextmanager
    def _alone(self, names: list):
        """Holds one of these names, over every worker. Yields True when it had to wait. The lock is renewed while
        the source works and lapses within a minute of a crash. Without Redis, everybody asks for themselves."""
        token, waited, held = uuid.uuid4().hex, False, None
        try:
            end = time.time() + WAIT
            while not (held := next((n for n in names if self.store.set(n, token, nx=True, ex=LOCK_S)), None)):
                waited = True
                if time.time() > end:
                    raise Refused("La source est occupée depuis un quart d’heure. Réessayez dans quelques minutes.", 503)
                time.sleep(0.3)
        except Refused:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: no lock: %s", exc)
        done = threading.Event()

        def hold():
            while not done.wait(LOCK_S / 3):
                with contextlib.suppress(Exception):
                    self.store.eval(_HOLD, 1, held, token, LOCK_S)
        if held:
            threading.Thread(target=hold, daemon=True).start()
        try:
            yield waited
        finally:
            done.set()
            if held:
                with contextlib.suppress(Exception):
                    self.store.eval(_UNLOCK, 1, held, token)

    # ── keeping ──
    def put(self, key: str, entry: list, keep: int | None = None) -> bool:
        try:
            raw = pack(*entry)
            if len(raw) > ENTRY_MAX:
                log.warning("atelier: answer of %d lines not kept: %d MB", len(entry[1]), len(raw) // MB)
                return False
            life = keep or int(midnight(2) - time.time())      # a day more than it serves, for a source that is down
            pipe = self.store.pipeline()
            pipe.set(DATA + key, raw, ex=life)
            pipe.delete(FAILED + key)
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

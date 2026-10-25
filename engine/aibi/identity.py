"""Who a call from Superset is for: the signed assertion the gateway forwards (ADR 0027, S2).

Superset's token says only that the caller is Superset. Until ADR 0027 the person was the `X-SharpSight-User`
header beside it, so anything holding that token — a fault in the extension, another extension, Superset
itself — could act as anyone on the routes the token reaches. Now the extension signs, from the person's own
Superset session, a short assertion of who they are and which call they are making, and the engine believes
that and nothing else:

    X-SharpSight-Assertion: v1.<payload>.<mac>

    payload  base64url of the JSON {"u": username, "ts": unix seconds, "m": METHOD, "p": engine path}
             — the path as the engine receives it, without its query string
    mac      base64url of HMAC-SHA256(AIBI_ASSERTION_KEY, the payload exactly as sent, as ASCII)

base64url is written without padding; a padded segment is read as well. An assertion is good for 60 seconds,
with 5 seconds of clock skew either way, and for the one method and path it names: one taken from a log
cannot be replayed elsewhere, nor kept. This exact format is the contract with the extension's backend
(studio/extension/backend/src/sharpsight/bi/api.py); changing a byte of it here is changing it there.

With no key configured, no assertion is valid: the engine refuses every call made with Superset's token
rather than fall back to the header.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from typing import Optional

HEADER = "X-SharpSight-Assertion"
VERSION = "v1"
LIFETIME_S = 60
SKEW_S = 5


class AssertionInvalid(Exception):
    """Why an assertion was not believed — said in words, for the 401 and for the audit record. `claimed` is
    the user it named, when it could be read: a refusal on the record says whom it pretended to be."""

    def __init__(self, reason: str, claimed: Optional[str] = None):
        super().__init__(reason)
        self.claimed = claimed


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(key: str, payload: str) -> bytes:
    return hmac.new(key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()


def mint(key: str, user: str, method: str, path: str, ts: Optional[int] = None) -> str:
    """An assertion, as the extension makes one. The engine never mints for itself; this is here so that
    the contract is written once, in code, and the tests and the tools speak it exactly."""
    body = json.dumps({"u": user, "ts": int(time.time()) if ts is None else int(ts), "m": method.upper(),
                       "p": path}, separators=(",", ":"), ensure_ascii=False)
    payload = _b64(body.encode("utf-8"))
    return f"{VERSION}.{payload}.{_b64(_mac(key, payload))}"


def verify(header: str, key: str, method: str, path: str, now: Optional[float] = None) -> str:
    """The username the assertion names, when it is genuine, fresh and for THIS call. Otherwise raises
    AssertionInvalid with the reason — which goes to the record, never a hint at the key."""
    if not key:
        raise AssertionInvalid("this engine has no assertion key (AIBI_ASSERTION_KEY), so it believes no call "
                               "made with Superset's token")
    if not header:
        raise AssertionInvalid(f"no {HEADER}: a call with Superset's token must carry the signed assertion of "
                               "the person it is for")
    parts = header.strip().split(".")
    if len(parts) != 3 or parts[0] != VERSION:
        raise AssertionInvalid(f"the assertion is not {VERSION}.<payload>.<mac>")
    _, payload, mac = parts
    claimed: Optional[str] = None
    try:
        body = json.loads(_unb64(payload).decode("utf-8"))
        if isinstance(body, dict) and isinstance(body.get("u"), str):
            claimed = body["u"]
        presented = _unb64(mac)
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise AssertionInvalid(f"the assertion cannot be read: {type(exc).__name__}") from None
    # the MAC first: an unsigned payload is believed in nothing — the name it carries goes to the record only
    # as what it CLAIMED, so that an attempt to act as someone says whom
    if not hmac.compare_digest(presented, _mac(key, payload)):
        raise AssertionInvalid("the assertion's signature does not match", claimed)
    if not isinstance(body, dict) or not claimed:
        raise AssertionInvalid("the assertion names nobody")
    ts = body.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        raise AssertionInvalid("the assertion carries no time", claimed)
    age = (time.time() if now is None else now) - ts
    if age > LIFETIME_S + SKEW_S:
        raise AssertionInvalid(f"the assertion expired: it was made {int(age)} s ago, and is good for "
                               f"{LIFETIME_S} s", claimed)
    if age < -SKEW_S:
        raise AssertionInvalid("the assertion was made in the future: the two clocks disagree by more than "
                               f"{SKEW_S} s", claimed)
    if str(body.get("m", "")).upper() != method.upper():
        raise AssertionInvalid(f"the assertion is for a {body.get('m')}, and this call is a {method.upper()}",
                               claimed)
    if body.get("p") != path:
        raise AssertionInvalid("the assertion is for another route of the engine", claimed)
    return claimed

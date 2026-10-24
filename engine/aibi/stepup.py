"""The password asked again, for what reaches the audience (ADR 0026).

Approve for PROD and every Publish are decided by a person signed in to Superset, and Superset tells the engine
who that is through a token it holds. A session left open, or a fault in what Superset runs, would then be
enough to put a dashboard in front of its audience. So for those two acts the person types their password
again, and the engine checks it the only way it can without keeping it: it signs in to Superset as them,
with a fresh session that is thrown away (`POST /api/v1/security/login`, provider db).

Nothing is stored — not the password, not the token the sign-in returns. What is counted is the failures, per
person, so that a guessed password stops being worth guessing: five in fifteen minutes, and the next attempt
is refused before Superset is asked (429). The audit says that a step-up failed, never what was typed.

What this does not stop: an administrator of Superset who resets the person's password. The way out is the
person's own OIDC token, checked by the engine (ADR 0026, « revisit when »).
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Optional

from .superset_adapter import SupersetError


class StepUpError(Exception):
    """A step-up that did not pass. `status` is what the route answers: 401 (no or wrong password), 429 (too
    many failures, for a while), 502 (Superset could not be asked)."""

    def __init__(self, message: str, status: int = 401, code: str = "step_up_failed"):
        super().__init__(message)
        self.status = status
        self.code = code


class StepUp:
    """One counter of failures per person, in memory. A restart forgets it, and that is acceptable: a restart
    is not something a guesser can ask for. `login(username, password)` says whether Superset accepts them —
    people.check_password, a sign-in of its own whose token is dropped unread."""

    def __init__(self, login: Callable[[str, str], bool], limit: int = 5, window: float = 15 * 60,
                 clock: Callable[[], float] = time.monotonic):
        self._login = login
        self.limit = limit
        self.window = window
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, username: str) -> deque[float]:
        now = self._clock()
        failures = self._failures.setdefault(username, deque())
        while failures and now - failures[0] > self.window:
            failures.popleft()
        return failures

    def failures(self, username: str) -> int:
        with self._lock:
            return len(self._recent(username))

    def check(self, username: str, password: Optional[str]) -> None:
        """Pass, or raise StepUpError. A missing password counts as a failure: an empty field sent five
        times is five guesses."""
        with self._lock:
            if len(self._recent(username)) >= self.limit:
                minutes = int(self.window // 60)
                raise StepUpError(f"{self.limit} wrong passwords in {minutes} minutes: this decision is refused "
                                  f"for {username} for a while. Nothing was decided.", status=429,
                                  code="step_up_locked")
        try:
            accepted = bool(password) and self._login(username, password or "")
        except SupersetError as exc:
            # Superset could not answer: that is not a wrong password, and it is not counted as one
            raise StepUpError(f"the password could not be checked: {exc}. Nothing was decided.", status=502,
                              code="step_up_unavailable") from exc
        with self._lock:
            if accepted:
                self._failures.pop(username, None)
                return
            self._recent(username).append(self._clock())
        raise StepUpError("this decision needs your Superset password, typed again: it was missing or wrong. "
                          "Nothing was decided.", status=401,
                          code="step_up_missing" if not password else "step_up_failed")

"""Who decides through Superset is an ACCOUNT: pinned to its Superset user id when `people` grants it its roles,
and checked again at the decision — active, holding the role, the same id. And the password asked again
before a PROD decision is a sign-in of its own that leaves nothing behind."""
from __future__ import annotations

import pytest
import requests

from aibi.audit import AuditLog
from aibi.people import People
from aibi.superset_adapter import SupersetAdapter, SupersetError

RM, REVIEWER = "sharpsight_bi_release_manager", "sharpsight_bi_reviewer"


class _Superset:
    """The accounts as the BI engine's admin API holds them, and what `people` changes there."""
    def __init__(self, accounts):
        self.roles = {"Admin": 1, "Gamma": 4, "sql_lab": 5}
        self.accounts = [{"id": i, "username": u, "active": True,
                          "roles": [{"id": self.role(r), "name": r} for r in roles]}
                         for i, (u, roles) in enumerate(accounts.items(), start=40)]
        self.passwords: dict[str, str] = {}

    def role(self, name):
        return self.roles.setdefault(name, 100 + len(self.roles))

    find_role = ensure_role = role

    def list_accounts(self):
        return self.accounts

    def find_account(self, username):
        return next((a for a in self.accounts if a["username"] == username), None)

    def set_account_roles(self, user_id, role_ids):
        names = {v: k for k, v in self.roles.items()}
        next(a for a in self.accounts if a["id"] == user_id)["roles"] = [{"id": i, "name": names[i]} for i in role_ids]

    def create_account(self, username, first, last, email, role_ids, password):
        names = {v: k for k, v in self.roles.items()}
        user_id = 200 + len(self.accounts)
        self.accounts.append({"id": user_id, "username": username, "active": True,
                              "roles": [{"id": i, "name": names[i]} for i in role_ids]})
        return user_id

    def check_password(self, username, password):
        return self.passwords.get(username) == password


def _people(registry, policy, tmp_path, accounts=None):
    superset = _Superset(accounts if accounts is not None else {
        "release.manager": ["Gamma", RM, "sharpsight_auditor"],
        "lead.reviewer": ["Gamma", REVIEWER, "sharpsight_auditor"],
        "dev.user": ["Gamma", "sql_lab", "sharpsight_bi_developer"],
        "sharpsight-ai": ["Admin"]})
    return People(registry, policy, superset, AuditLog(tmp_path / "audit"), "sharpsight-ai"), superset


def test_an_account_is_pinned_when_its_roles_are_granted_and_only_then(registry, policy, tmp_path):
    people, superset = _people(registry, policy, tmp_path)
    assert not people.pin("release.manager", RM)                       # nothing was ever granted with an id
    assert "never granted" in people.why_not_pinned("release.manager", RM)
    done = people.sync(policy.identify("release.manager"), "r1")
    assert "release.manager" in done["pinned"] and "sharpsight-ai" not in done["pinned"]
    record = next(r for r in people.audit.read(action="people:sync"))
    assert record["detail"]["accounts"]["release.manager"] == superset.find_account("release.manager")["id"]
    assert people.pin("release.manager", RM)
    assert people.pin("lead.reviewer", REVIEWER)


def test_an_account_without_the_role_is_not_pinned_for_it(registry, policy, tmp_path):
    people, _ = _people(registry, policy, tmp_path)
    people.sync(policy.identify("release.manager"), "r1")
    assert not people.pin("dev.user", RM)
    assert people.why_not_pinned("dev.user", RM) == f"dev.user does not hold {RM} in the BI engine"
    assert not people.pin("lead.reviewer", RM)


def test_a_deactivated_account_is_not_pinned(registry, policy, tmp_path):
    people, superset = _people(registry, policy, tmp_path)
    people.sync(policy.identify("release.manager"), "r1")
    superset.find_account("release.manager")["active"] = False
    assert not people.pin("release.manager", RM)
    assert "deactivated" in people.why_not_pinned("release.manager", RM)


def test_an_account_made_again_under_the_same_name_is_not_the_one_pinned(registry, policy, tmp_path):
    people, superset = _people(registry, policy, tmp_path)
    people.sync(policy.identify("release.manager"), "r1")
    account = superset.find_account("release.manager")
    pinned = account["id"]
    account["id"] = 777                                                 # deleted, and made again with its roles
    assert not people.pin("release.manager", RM)
    assert people.why_not_pinned("release.manager", RM).startswith(
        f"release.manager's account is not the one its roles were granted to (Superset id 777, granted to {pinned})")
    # a sync by someone who manages access pins it anew, and says so in its record
    done = people.sync(policy.identify("release.manager"), "r2")
    assert done["repinned"] == {"release.manager": {"was": pinned, "now": 777}}
    assert people.pin("release.manager", RM)


def test_a_vanished_account_or_an_unanswering_engine_is_a_refusal(registry, policy, tmp_path):
    people, superset = _people(registry, policy, tmp_path)
    people.sync(policy.identify("release.manager"), "r1")
    superset.accounts = [a for a in superset.accounts if a["username"] != "lead.reviewer"]
    assert not people.pin("lead.reviewer", REVIEWER)

    def down(username):
        raise SupersetError("GET /api/v1/security/users/ → 502", 502)
    superset.find_account = down
    assert not people.pin("release.manager", RM)
    assert "could not be asked" in people.why_not_pinned("release.manager", RM)


def test_a_sync_that_no_longer_grants_an_account_unpins_it_and_create_pins_a_new_one(registry, policy, tmp_path):
    people, superset = _people(registry, policy, tmp_path)
    people.sync(policy.identify("release.manager"), "r1")
    superset.accounts = [a for a in superset.accounts if a["username"] != "lead.reviewer"]
    people.sync(policy.identify("release.manager"), "r2")
    assert "lead.reviewer" not in people.recorded_ids()
    made = people.create(policy.identify("release.manager"), "lead.reviewer", "r3")
    assert made["account"] == "lead.reviewer"
    assert people.recorded_ids()["lead.reviewer"] == superset.find_account("lead.reviewer")["id"]
    assert people.pin("lead.reviewer", REVIEWER)


def test_the_engines_own_accounts_are_never_pinned_nor_their_password_checked(registry, policy, tmp_path):
    people, superset = _people(registry, policy, tmp_path)
    people.sync(policy.identify("release.manager"), "r1")
    superset.passwords["sharpsight-ai"] = "known"
    assert not people.pin("sharpsight-ai", "Admin")
    assert not people.check_password("sharpsight-ai", "known")
    assert not people.check_password("sharpsight-probe-bi_reviewer", "x")
    superset.passwords["release.manager"] = "right"
    assert people.check_password("release.manager", "right")
    assert not people.check_password("release.manager", "wrong")
    assert not people.check_password("release.manager", "")


class _Answer:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


def test_a_password_check_is_a_sign_in_of_its_own_that_keeps_nothing(monkeypatch):
    asked = []

    def post(url, **kwargs):
        asked.append((url, kwargs["json"]))
        right = kwargs["json"]["password"] == "right"
        return _Answer(200, {"access_token": "a-token-for-release-manager"}) if right else _Answer(401, {"message": "Not authorized"})

    monkeypatch.setattr(requests, "post", post)
    adapter = SupersetAdapter("http://bi", "sharpsight-ai", "service-password")
    before = dict(vars(adapter))
    assert adapter.check_password("release.manager", "wrong") is False
    assert adapter.check_password("release.manager", "right") is True
    assert asked[0] == ("http://bi/api/v1/security/login",
                        {"username": "release.manager", "password": "wrong", "provider": "db", "refresh": False})
    # nothing of either sign-in is in the adapter: not a session, not a token, not the person's name
    assert vars(adapter) == before and adapter._session is None
    assert "a-token-for-release-manager" not in repr(vars(adapter)) and "release.manager" not in repr(vars(adapter))


def test_a_bi_engine_that_cannot_answer_is_not_a_wrong_password(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda url, **kwargs: _Answer(503))
    with pytest.raises(SupersetError):
        SupersetAdapter("http://bi", "u", "p").check_password("release.manager", "anything")

    def unreachable(url, **kwargs):
        raise requests.ConnectionError("refused")
    monkeypatch.setattr(requests, "post", unreachable)
    with pytest.raises(SupersetError):
        SupersetAdapter("http://bi", "u", "p").check_password("release.manager", "anything")

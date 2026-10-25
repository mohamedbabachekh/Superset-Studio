from __future__ import annotations

import pytest
import yaml

from aibi.policy_engine import PolicyEngine, PolicyError
from aibi.registry import Registry
from aibi.validation_agent import _HOSTILE

GOOD = "select region, sum(active_users) as users from bi.mart_cem_qoe_daily where rat = '4G' group by region"


@pytest.fixture()
def dev(policy):
    return policy.identify("dev.user")


def test_a_governed_select_is_allowed(policy, dev):
    verdict = policy.validate_sql(GOOD, dev)
    assert verdict.ok, verdict.problems
    assert verdict.datasets == ["cem.qoe_daily"]
    assert all(verdict.checks.values())


def test_a_cte_is_not_mistaken_for_a_table(policy, dev):
    sql = "with daily as (select date, sum(active_users) u from bi.mart_cem_qoe_daily group by date) select * from daily"
    assert policy.validate_sql(sql, dev).ok


@pytest.mark.parametrize("what,statement", _HOSTILE)
def test_everything_hostile_is_refused(policy, dev, what, statement):
    verdict = policy.validate_sql(statement.format(relation="bi.mart_cem_qoe_daily"), dev)
    assert not verdict.ok, f"{what} was let through"


def test_refusals_say_why(policy, dev):
    assert "not a read" in " ".join(policy.validate_sql("delete from bi.mart_cem_qoe_daily", dev).problems) or \
           "only a SELECT" in " ".join(policy.validate_sql("delete from bi.mart_cem_qoe_daily", dev).problems)
    assert "forbidden function: pg_sleep" in " ".join(
        policy.validate_sql("select pg_sleep(5) from bi.mart_cem_qoe_daily", dev).problems)
    assert "not a registered dataset" in " ".join(policy.validate_sql("select * from bi.secrets", dev).problems)
    assert "syntax" in " ".join(policy.validate_sql("selec region frm", dev).problems)


def test_a_user_with_no_grant_reads_nothing(policy):
    guest = policy.identify("guest.user")
    verdict = policy.validate_sql(GOOD, guest)
    assert not verdict.ok and "no access to dataset cem.qoe_daily" in " ".join(verdict.problems)
    assert policy.permitted_datasets(guest) == []
    with pytest.raises(PolicyError):
        policy.require_dataset(guest, "cem.qoe_daily")


def test_an_unknown_user_is_nobody(policy):
    with pytest.raises(PolicyError, match="not a known SharpSight user"):
        policy.identify("mallory")


def test_another_tenant_is_refused_with_the_same_roles(registry_copy):
    path = registry_copy / "security" / "rbac.yaml"
    rbac = yaml.safe_load(path.read_text(encoding="utf-8"))
    rbac["tenants"].append("other")
    rbac["users"]["other.dev"] = {"type": "human", "tenant": "other", "roles": ["bi_developer"]}
    path.write_text(yaml.safe_dump(rbac), encoding="utf-8")
    policy = PolicyEngine(Registry(registry_copy))
    assert not policy.validate_sql(GOOD, policy.identify("other.dev")).ok


def test_a_classified_column_cannot_be_named_or_starred(registry_copy):
    path = registry_copy / "datasets" / "cem.qoe_site_daily.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["columns"]["site_id"]["classification"] = "pii"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    policy = PolicyEngine(Registry(registry_copy))
    dev = policy.identify("dev.user")
    table = "bi.int_cem__qoe_site_daily"
    assert not policy.validate_sql(f"select site_id from {table}", dev).ok
    assert not policy.validate_sql(f"select * from {table}", dev).ok
    assert policy.validate_sql(f"select region, count(*) from {table} group by region", dev).ok
    dataset = policy.registry.dataset("cem.qoe_site_daily")
    assert "site_id" in policy.withheld_columns(dev, dataset)
    assert "site_id" not in policy.readable_columns(dev, dataset)


def test_row_level_policies_are_applied_to_what_runs(registry_copy):
    path = registry_copy / "security" / "rbac.yaml"
    rbac = yaml.safe_load(path.read_text(encoding="utf-8"))
    rbac["row_filters"] = {"bi_developer": {"cem.qoe_daily": "region = 'Oriental'"}}
    path.write_text(yaml.safe_dump(rbac), encoding="utf-8")
    policy = PolicyEngine(Registry(registry_copy))
    dev = policy.identify("dev.user")
    secured = policy.secure_sql(GOOD, dev, 100)
    assert "region = 'Oriental'" in secured
    assert secured.rstrip().endswith("limit 100")
    assert policy.row_policies(dev, "cem.qoe_daily") == "region = 'Oriental'"
    # the AI's own identity shares the role, so it is restricted too
    assert policy.row_policies(policy.identify("sharpsight-ai"), "cem.qoe_daily") is not None


def test_every_query_runs_inside_a_row_limit(policy, dev):
    assert policy.secure_sql(GOOD, dev, 11).rstrip().endswith("limit 11")


# ── the governed schema, and nothing else ───────────────────────────────────────────────────────────────────
def test_a_query_outside_the_governed_schema_is_refused(policy, dev):
    """The development schema the transformation path wrote to is gone with it: a chart that still reads it
    reads a stale copy, and the gateway refuses it as it refuses any schema but `bi`."""
    verdict = policy.validate_sql("select region, count(*) from bi_dev.aigen_cem_qoe__qoe_daily_region_iso group by region", dev)
    assert not verdict.ok
    assert any("bi_dev" in problem for problem in verdict.problems), verdict.problems


def test_the_map_column_is_read_from_the_mart_itself(policy, dev):
    verdict = policy.validate_sql("select region_iso, sum(active_users) from bi.mart_cem_qoe_daily group by region_iso", dev)
    assert verdict.ok, verdict.problems
    assert verdict.datasets == ["cem.qoe_daily"]


# ── approvals ───────────────────────────────────────────────────────────────────────────────────────────────
def test_who_may_approve_what(policy):
    reviewer, manager = policy.identify("lead.reviewer"), policy.identify("release.manager")
    policy.require_approver(reviewer, "UAT", "dev.user")
    policy.require_approver(manager, "PROD", "dev.user")
    with pytest.raises(PolicyError, match="bi.approve_prod"):
        policy.require_approver(reviewer, "PROD", "dev.user")
    with pytest.raises(PolicyError, match="bi.approve_uat"):
        policy.require_approver(policy.identify("dev.user"), "UAT", "dev.user")


def test_the_requester_cannot_approve_their_own_dashboard_for_production(policy):
    with pytest.raises(PolicyError, match="second person"):
        policy.require_approver(policy.identify("release.manager"), "PROD", "release.manager")


def test_by_default_the_requester_does_not_approve_their_own_dashboard_even_for_uat(policy):
    """ADR 0027: one approver, someone other than whoever asked — the version's creator, the project's, or the
    draft's owner. The setting is off unless policies.yaml says true in so many words."""
    reviewer = policy.identify("lead.reviewer")
    assert policy.allows_self_approval() is False
    assert policy.require_approver(reviewer, "UAT", "dev.user") is False
    with pytest.raises(PolicyError) as refused:
        policy.require_approver(reviewer, "UAT", "lead.reviewer")
    assert refused.value.code == "self_approval"
    with pytest.raises(PolicyError, match="someone else"):
        policy.require_approver(reviewer, "UAT", "dev.user", {"dev.user", "lead.reviewer"})


def test_with_the_setting_on_a_self_approval_is_allowed_and_said(policy, registry):
    reviewer = policy.identify("lead.reviewer")
    for spelled in ("true", "yes", 1):                       # not true in so many words: still off
        registry.policies["approval"]["allow_self_approval"] = spelled
        with pytest.raises(PolicyError):
            policy.require_approver(reviewer, "UAT", "lead.reviewer")
    registry.policies["approval"]["allow_self_approval"] = True
    assert policy.require_approver(reviewer, "UAT", "lead.reviewer") is True
    assert policy.require_approver(reviewer, "UAT", "dev.user") is False
    # production still needs a second person, whatever the setting
    with pytest.raises(PolicyError, match="second person"):
        policy.require_approver(policy.identify("release.manager"), "PROD", "release.manager")


def test_the_ai_can_never_approve(registry_copy):
    path = registry_copy / "security" / "rbac.yaml"
    rbac = yaml.safe_load(path.read_text(encoding="utf-8"))
    rbac["users"]["sharpsight-ai"]["roles"] = ["bi_release_manager"]        # even handed every capability
    path.write_text(yaml.safe_dump(rbac), encoding="utf-8")
    policy = PolicyEngine(Registry(registry_copy))
    with pytest.raises(PolicyError, match="only a person"):
        policy.require_approver(policy.identify("sharpsight-ai"), "UAT", "dev.user")


# ── who a dashboard is for, and which rows they see ─────────────────────────────────────────────────────────
EAST = "region in ('Oriental', 'Fès - Boulemane', 'Taza - Al Hoceima - Taounate')"
DERIVED = "cem.qoe_daily_derived"         # what the `with_derived` fixture (conftest.py) adds


def test_a_dashboard_is_for_the_roles_granted_every_one_of_its_datasets(with_derived, policy):
    datasets = [with_derived.dataset("cem.qoe_daily"), with_derived.dataset(DERIVED)]
    assert policy.audience(datasets) == ["bi_developer", "bi_release_manager", "bi_reviewer", "cem_analyst",
                                         "cem_regional_analyst"]
    # an auditor reads the trail, a viewer reads nothing of CEM: neither is granted the dashboard
    assert not {"auditor", "viewer"} & set(policy.audience(datasets))
    assert policy.audience([]) == []


def test_a_role_granted_only_some_of_the_datasets_is_not_in_the_audience(registry_copy):
    path = registry_copy / "security" / "rbac.yaml"
    rbac = yaml.safe_load(path.read_text(encoding="utf-8"))
    rbac["roles"]["mart_only"] = {"capabilities": ["bi.read"], "datasets": ["cem.qoe_daily"], "classifications": ["public"]}
    path.write_text(yaml.safe_dump(rbac, allow_unicode=True), encoding="utf-8")
    registry = Registry(registry_copy)
    policy = PolicyEngine(registry)
    assert "mart_only" in policy.audience([registry.dataset("cem.qoe_daily")])
    assert "mart_only" not in policy.audience([registry.dataset("cem.qoe_daily"), registry.dataset("cem.region")])


def test_a_row_policy_follows_a_dataset_into_what_is_derived_from_it(with_derived, policy):
    """A dataset derived from the mart is the mart under another name. Without this, the regional analyst's
    chart over it would show the whole country while every other chart showed three regions."""
    mart, generated = with_derived.dataset("cem.qoe_daily"), with_derived.dataset(DERIVED)
    assert policy.role_row_policy("cem_regional_analyst", mart) == EAST
    assert policy.role_row_policy("cem_regional_analyst", generated) == EAST
    assert policy.role_row_policy("cem_analyst", generated) is None
    assert policy.row_rules([mart, generated]) == [
        {"role": "cem_regional_analyst", "dataset": "cem.qoe_daily", "clause": EAST},
        {"role": "cem_regional_analyst", "dataset": DERIVED, "clause": EAST}]
    east = policy.identify("east.analyst")
    secured = policy.secure_sql(f"select region_iso, count(*) from {generated.relation} group by region_iso", east, 50)
    assert "region IN ('Oriental'" in secured and generated.relation in secured


def test_a_derived_dataset_that_lost_the_policys_column_shows_the_role_nothing(with_derived, policy):
    generated = with_derived.dataset(DERIVED)
    blind = generated.model_copy(update={
        "id": "cem.qoe_daily_no_region", "source_model": "qoe_daily_no_region", "grain": ["date", "rat"],
        "columns": {k: v for k, v in generated.columns.items() if k not in ("region", "region_iso")}})
    with_derived.datasets[blind.id] = blind
    assert policy.role_row_policy("cem_regional_analyst", blind) == "1 = 0"
    assert policy.role_row_policy("cem_analyst", blind) is None


def test_an_unrestricted_role_does_not_lift_a_restricted_one(registry_copy):
    """The BI engine applies a row-level rule to whoever holds its role, whatever else they hold. The data
    gateway must give the same rows."""
    path = registry_copy / "security" / "rbac.yaml"
    rbac = yaml.safe_load(path.read_text(encoding="utf-8"))
    rbac["users"]["both.roles"] = {"type": "human", "tenant": "default", "roles": ["cem_regional_analyst", "cem_analyst"]}
    rbac["users"]["two.regions"] = {"type": "human", "tenant": "default", "roles": ["cem_regional_analyst", "south"]}
    rbac["roles"]["south"] = {"capabilities": ["bi.read"], "datasets": ["cem.*"], "classifications": ["public"]}
    rbac["row_filters"]["south"] = {"cem.qoe_daily": "region = 'Oued el Dahab'"}
    path.write_text(yaml.safe_dump(rbac, allow_unicode=True), encoding="utf-8")
    registry = Registry(registry_copy)
    policy = PolicyEngine(registry)
    mart = registry.dataset("cem.qoe_daily")
    assert policy.row_policy(policy.identify("both.roles"), mart) == EAST
    assert policy.row_policy(policy.identify("two.regions"), mart) == f"({EAST}) or (region = 'Oued el Dahab')"
    assert policy.row_policy(policy.identify("cem.analyst"), mart) is None
    # an auditor's role grants no CEM dataset, so it neither restricts nor lifts
    assert policy.row_policy(policy.identify("lead.reviewer"), mart) is None


def test_validation_reports_access_that_is_not_what_sharpsight_grants(registry, policy):
    from aibi.data_gateway import QueryLog
    from aibi.models import DashboardSpec
    from aibi.sql_agent import SqlAgent
    from aibi.validation_agent import ValidationAgent

    agent = ValidationAgent(registry, policy, SqlAgent(), store=None)
    spec = DashboardSpec(dashboard={"id": "t", "template": "executive", "title": "T"}, components=[
        {"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"}])
    dev = policy.identify("dev.user")

    def checks(**access):
        base = {"differences": [], "granted": {"roles": ["cem_analyst"], "row_rules": ["r"]},
                "outsider": {"account": "sharpsight-probe-outsider", "dashboard": 404, "data": {"cem.qoe_daily": 403},
                             "direct": {"chart": 404}, "export": {"assets": {"dashboard": 404},
                                                                  "data": {"cem.qoe_daily": 403}}},
                "outsider_refused": True}
        report = agent.security(spec, dev, QueryLog(), None, access={**base, **access})
        return {c.name: c for c in report.checks}

    good = checks()
    assert good["BI engine access is what SharpSight grants"].status == "pass"
    assert good["the BI engine refuses an account with no SharpSight role"].status == "pass"

    drifted = checks(differences=["the dashboard is granted to no role; SharpSight grants it to sharpsight_cem_analyst"])
    assert drifted["BI engine access is what SharpSight grants"].status == "fail"
    assert "granted to no role" in drifted["BI engine access is what SharpSight grants"].detail

    open_door = checks(outsider={"account": "sharpsight-probe-outsider", "dashboard": 200, "data": {"cem.qoe_daily": 200},
                                 "direct": {}, "export": {"assets": {}, "data": {}}},
                       outsider_refused=False)
    assert open_door["the BI engine refuses an account with no SharpSight role"].status == "fail"


def test_what_counts_as_refused_and_as_served():
    from aibi.tools import Toolbox

    assert Toolbox.refused({"dashboard": 404, "data": {"a": 403, "b": 403}})
    assert not Toolbox.refused({"dashboard": 404, "data": {"a": 200}})          # the door shut, the window open
    assert not Toolbox.refused({"dashboard": 200, "data": {"a": 403}})
    assert Toolbox.served({"dashboard": 200, "data": {"a": 200}, "rows": {"a": {"same": True}}})
    assert not Toolbox.served({"dashboard": 200, "data": {"a": 200}, "rows": {"a": {"same": False}}})   # too many rows, or too few
    assert not Toolbox.served({"dashboard": 404, "data": {"a": 200}, "rows": {}})
    assert Toolbox.engine_role("cem_analyst") == "sharpsight_cem_analyst"
    assert Toolbox.rule_name("cem_regional_analyst", "cem.qoe_daily") == "sharpsight:cem_regional_analyst:cem.qoe_daily"


# ── people ──────────────────────────────────────────────────────────────────────────────────────────────────
class _FakeEngine:
    """Superset's accounts and roles, in memory — enough to hold the rules of people.py to account."""

    def __init__(self, accounts):
        self.roles = {"Admin": 1, "Gamma": 4}
        self.accounts = [{"id": i, "username": u, "roles": [{"id": self.role(r), "name": r} for r in roles]}
                         for i, (u, roles) in enumerate(accounts.items(), start=10)]
        self.created = {}

    def role(self, name):
        return self.roles.setdefault(name, 100 + len(self.roles))

    find_role = ensure_role = role

    def list_accounts(self):
        return self.accounts

    def set_account_roles(self, user_id, role_ids):
        names = {v: k for k, v in self.roles.items()}
        account = next(a for a in self.accounts if a["id"] == user_id)
        account["roles"] = [{"id": i, "name": names[i]} for i in role_ids]

    def create_account(self, username, first, last, email, role_ids, password):
        names = {v: k for k, v in self.roles.items()}
        self.created[username] = password
        self.accounts.append({"id": 99, "username": username, "roles": [{"id": i, "name": names[i]} for i in role_ids]})
        return 99

    def held(self, username):
        return sorted(r["name"] for a in self.accounts if a["username"] == username for r in a["roles"])


def _people(registry, policy, tmp_path, accounts):
    from aibi.audit import AuditLog
    from aibi.people import People

    engine = _FakeEngine(accounts)
    return People(registry, policy, engine, AuditLog(tmp_path / "audit"), "sharpsight-ai"), engine


def test_accounts_are_given_exactly_the_roles_rbac_gives_their_user(registry, policy, tmp_path):
    people, engine = _people(registry, policy, tmp_path, {
        "admin": ["Admin", "sharpsight_cem_analyst"],                 # not a user of rbac.yaml: loses it
        "east.analyst": ["Gamma"],                                    # gains its role
        "cem.analyst": ["Gamma", "sharpsight_cem_analyst"],           # already right
        "lead.reviewer": [],                                          # gains its role AND the base role
        "sharpsight-ai": ["Admin"], "sharpsight-probe-cem_analyst": ["Gamma", "sharpsight_cem_analyst"]})
    done = people.sync(policy.identify("release.manager"), "r1")
    assert engine.held("admin") == ["Admin"]
    assert engine.held("east.analyst") == ["Gamma", "sharpsight_cem_regional_analyst"]
    # auditor grants no dataset, and is still a BI-engine role: it is the audience of the audit trail's dashboard
    assert engine.held("lead.reviewer") == ["Gamma", "sharpsight_auditor", "sharpsight_bi_reviewer"]
    assert engine.held("sharpsight-probe-cem_analyst") == ["Gamma", "sharpsight_cem_analyst"]   # the engine's own
    assert {c["account"] for c in done["changed"]} == {"admin", "east.analyst", "lead.reviewer"}
    assert [u["account"] for u in done["unchanged"]] == ["cem.analyst"]
    assert done["without_an_account"] == ["dev.user", "release.manager"]
    # a second pass changes nothing
    assert people.sync(policy.identify("release.manager"), "r2")["changed"] == []


def test_an_account_is_made_only_for_a_person_of_rbac_and_its_password_is_not_kept(registry, policy, tmp_path):
    people, engine = _people(registry, policy, tmp_path, {"admin": ["Admin"]})
    manager = policy.identify("release.manager")
    made = people.create(manager, "east.analyst", "r1")
    assert made["roles"] == ["Gamma", "sharpsight_cem_regional_analyst"] and len(made["password"]) >= 12
    assert made["password"] not in (tmp_path / "audit" / "audit.jsonl").read_text(encoding="utf-8")
    for nobody in ("mallory", "sharpsight-ai", "east.analyst"):       # unknown · not a person · exists now
        with pytest.raises(PolicyError):
            people.create(manager, nobody, "r2")
    with pytest.raises(PolicyError, match="access.manage"):
        people.sync(policy.identify("dev.user"), "r3")


def test_every_sharpsight_role_exists_in_superset_after_a_sync_held_or_not(registry, policy, tmp_path):
    """Superset's addon grants SharpSight's pages to the `sharpsight_*` roles, not to Alpha and Gamma (ADR
    0027): a role nobody holds yet must exist all the same, or the grant is to nobody."""
    people, engine = _people(registry, policy, tmp_path, {"admin": ["Admin"]})
    done = people.sync(policy.identify("release.manager"), "r1")
    declared = set(registry.rbac.superset_roles)
    assert declared == {"sharpsight_bi_developer", "sharpsight_bi_reviewer", "sharpsight_bi_release_manager",
                        "sharpsight_cem_analyst", "sharpsight_cem_regional_analyst", "sharpsight_auditor"}
    assert declared <= set(engine.roles) and declared <= set(done["roles"])
    # and every role a user of rbac.yaml would be given is among them
    assert {r for u in registry.rbac.users for r in people.engine_roles(u)} <= declared


def test_a_superset_role_must_carry_a_role_of_rbac(registry_copy):
    path = registry_copy / "security" / "rbac.yaml"
    rbac = yaml.safe_load(path.read_text(encoding="utf-8"))
    rbac["superset_roles"].append("Alpha")
    path.write_text(yaml.safe_dump(rbac), encoding="utf-8")
    with pytest.raises(Exception, match="superset_roles"):
        Registry(registry_copy)


def test_a_developer_s_account_reaches_sql_lab_where_the_sharpsight_panel_is(registry, policy, tmp_path):
    """Superset 6.1 lets an extension put a panel in SQL Lab only. Those who generate and commit are given
    Superset's own sql_lab role, so the panel is somewhere they can go; nobody else is, and it is not withdrawn."""
    people, engine = _people(registry, policy, tmp_path, {
        "dev.user": ["Gamma", "sharpsight_bi_developer"],
        "lead.reviewer": ["Gamma", "sharpsight_auditor", "sharpsight_bi_reviewer"],
        "cem.analyst": ["Gamma", "sharpsight_cem_analyst", "sql_lab"]})        # handed out by an administrator
    manager = policy.identify("release.manager")
    done = people.sync(manager, "r1")
    assert engine.held("dev.user") == ["Gamma", "sharpsight_bi_developer", "sql_lab"]
    assert engine.held("lead.reviewer") == ["Gamma", "sharpsight_auditor", "sharpsight_bi_reviewer"]
    assert engine.held("cem.analyst") == ["Gamma", "sharpsight_cem_analyst", "sql_lab"]      # Superset's role: left
    assert [(c["account"], c["granted"]) for c in done["changed"]] == [("dev.user", ["sql_lab"])]
    assert people.sync(manager, "r2")["changed"] == []                     # given once
    assert "sql_lab" not in people.create(manager, "east.analyst", "r3")["roles"]

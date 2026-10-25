"""The governed CEM layer's data checks: the 31 tests the dbt project ran, now run by the engine on Submit.

dbt left the kit with ADR 0027 and its tests with it. Each one is kept here under the name dbt gave it, so that a
result recorded before the change and one recorded after it can be read side by side, and each is one count of
the rows that break it, asked through the read-only data gateway like every other query the engine runs.

    not_null · unique · accepted_values · relationships · accepted_range · unique_combination · one singular test

WHERE A CHECK IS MEASURED. The gateway lets a query name registered datasets in schema `bi` and nothing else:
the landed extract (cem_landing) and the staging view are not datasets. dbt's three source tests and six staging
tests are therefore measured on cem.qoe_site_daily (bi.int_cem__qoe_site_daily), the view directly over staging,
which carries the same columns under the same names. The staging view drops a row with no day, as it did under
dbt, so `source_not_null_cem_landing_site_kpi_daily_kpi_date` says that no such row reaches a chart.

A check the requester may not run — a column above their clearance, a dataset they are not granted — is
reported as skipped with the refusal's reason, never as passed: a check nobody ran has proved nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from .models import ValidationReport

# One SQL statement and the purpose recorded with it, as the gateway's callers pass them.
RunSql = Callable[[str, str], Any]

# The relation of each dataset the checks read, when no registry is given to say it.
DEFAULT_RELATIONS = {
    "cem.qoe_daily": "bi.mart_cem_qoe_daily",
    "cem.qoe_site_daily": "bi.int_cem__qoe_site_daily",
    "cem.region": "bi.dim_region",
}

RATS = ("2G", "3G", "4G", "5G")


@dataclass(frozen=True)
class DataCheck:
    id: str                 # the name dbt gave the test
    kind: str               # not_null, unique, accepted_values, relationships, accepted_range, unique_combination, singular
    dataset: str            # the registered dataset it reads
    columns: tuple[str, ...]
    # the statement, with {relation} for the dataset's relation and {region} for the region reference's;
    # it returns one number: how many rows (or groups) break the rule
    sql: str
    # the sentence a failure is reported with; {n} is that number
    failure: str
    success: str

    def statement(self, relations: dict[str, str]) -> str:
        return self.sql.format(relation=relations[self.dataset], region=relations["cem.region"])


def _not_null(check_id: str, dataset: str, column: str, where: str) -> DataCheck:
    return DataCheck(check_id, "not_null", dataset, (column,),
                     f"select count(*) from {{relation}} where {column} is null",
                     f"{{n}} row(s) of {where} have no {column}", f"every row of {where} has a {column}")


def _unique(check_id: str, dataset: str, column: str, where: str) -> DataCheck:
    return DataCheck(check_id, "unique", dataset, (column,),
                     f"select count(*) from (select {column} from {{relation}} where {column} is not null "
                     f"group by {column} having count(*) > 1) repeated",
                     f"{{n}} value(s) of {column} appear more than once in {where}",
                     f"each {column} of {where} appears once")


def _accepted_rats(check_id: str, dataset: str, where: str) -> DataCheck:
    listed = ", ".join(f"'{r}'" for r in RATS)
    return DataCheck(check_id, "accepted_values", dataset, ("rat",),
                     f"select count(*) from {{relation}} where rat is not null and rat not in ({listed})",
                     f"{{n}} row(s) of {where} have a technology other than {', '.join(RATS)}",
                     f"every technology in {where} is one of {', '.join(RATS)}")


def _known_region(check_id: str, dataset: str, where: str) -> DataCheck:
    return DataCheck(check_id, "relationships", dataset, ("region",),
                     "select count(*) from {relation} t where t.region is not null "
                     "and not exists (select 1 from {region} r where r.region = t.region)",
                     f"{{n}} row(s) of {where} name a region the region reference does not hold",
                     f"every region in {where} is in the region reference")


def _in_range(check_id: str, dataset: str, column: str, low: Optional[float], high: Optional[float],
              where: str) -> DataCheck:
    bounds = [f"{column} < {low:g}"] if low is not None else []
    bounds += [f"{column} > {high:g}"] if high is not None else []
    said = (f"between {low:g} and {high:g}" if low is not None and high is not None
            else f"at least {low:g}" if low is not None else f"at most {high:g}")
    return DataCheck(check_id, "accepted_range", dataset, (column,),
                     f"select count(*) from {{relation}} where {column} is not null and ({' or '.join(bounds)})",
                     f"{{n}} row(s) of {where} have a {column} that is not {said}",
                     f"every {column} of {where} is {said}")


def _unique_combination(check_id: str, dataset: str, columns: tuple[str, ...], where: str) -> DataCheck:
    listed = ", ".join(columns)
    return DataCheck(check_id, "unique_combination", dataset, columns,
                     f"select count(*) from (select {listed} from {{relation}} group by {listed} "
                     f"having count(*) > 1) repeated",
                     f"{{n}} ({listed}) combination(s) appear more than once in {where}",
                     f"each ({listed}) appears once in {where}")


_SITE = "cem.qoe_site_daily"
_MART = "cem.qoe_daily"
_REGION = "cem.region"
_AT_SITE = "the site-level data"
_IN_MART = "the QoE mart"
_IN_REF = "the region reference"

CHECKS: tuple[DataCheck, ...] = (
    # dbt sources: cem_landing.site_kpi_daily, measured on the site-level view (see the module's docstring)
    _not_null("source_not_null_cem_landing_site_kpi_daily_kpi_date", _SITE, "date", _AT_SITE),
    _not_null("source_not_null_cem_landing_site_kpi_daily_site_id", _SITE, "site_id", _AT_SITE),
    _not_null("source_not_null_cem_landing_site_kpi_daily_rat", _SITE, "rat", _AT_SITE),
    # dbt staging: stg_cem__site_kpi_daily, measured on the site-level view over it
    _not_null("not_null_stg_cem__site_kpi_daily_date", _SITE, "date", _AT_SITE),
    _not_null("not_null_stg_cem__site_kpi_daily_site_id", _SITE, "site_id", _AT_SITE),
    _not_null("not_null_stg_cem__site_kpi_daily_region", _SITE, "region", _AT_SITE),
    _known_region("relationships_stg_cem__site_kpi_daily_region__region__ref_dim_region_", _SITE, _AT_SITE),
    _not_null("not_null_stg_cem__site_kpi_daily_rat", _SITE, "rat", _AT_SITE),
    _accepted_rats("accepted_values_stg_cem__site_kpi_daily_rat__2G__3G__4G__5G", _SITE, _AT_SITE),
    # dbt intermediate: int_cem__qoe_site_daily
    _unique_combination("unique_combination_int_cem__qoe_site_daily_date__site_id__rat", _SITE,
                        ("date", "site_id", "rat"), _AT_SITE),
    _not_null("not_null_int_cem__qoe_site_daily_qoe_score", _SITE, "qoe_score", _AT_SITE),
    _in_range("accepted_range_int_cem__qoe_site_daily_qoe_score__5__1", _SITE, "qoe_score", 1, 5, _AT_SITE),
    _not_null("not_null_int_cem__qoe_site_daily_active_users", _SITE, "active_users", _AT_SITE),
    _in_range("accepted_range_int_cem__qoe_site_daily_active_users__0", _SITE, "active_users", 0, None, _AT_SITE),
    # dbt mart: mart_cem_qoe_daily
    _unique_combination("unique_combination_mart_cem_qoe_daily_date__region__rat", _MART,
                        ("date", "region", "rat"), _IN_MART),
    _not_null("not_null_mart_cem_qoe_daily_date", _MART, "date", _IN_MART),
    _not_null("not_null_mart_cem_qoe_daily_region", _MART, "region", _IN_MART),
    _known_region("relationships_mart_cem_qoe_daily_region__region__ref_dim_region_", _MART, _IN_MART),
    _not_null("not_null_mart_cem_qoe_daily_rat", _MART, "rat", _IN_MART),
    _accepted_rats("accepted_values_mart_cem_qoe_daily_rat__2G__3G__4G__5G", _MART, _IN_MART),
    _not_null("not_null_mart_cem_qoe_daily_qoe_score", _MART, "qoe_score", _IN_MART),
    _in_range("accepted_range_mart_cem_qoe_daily_qoe_score__5__1", _MART, "qoe_score", 1, 5, _IN_MART),
    _not_null("not_null_mart_cem_qoe_daily_active_users", _MART, "active_users", _IN_MART),
    _in_range("accepted_range_mart_cem_qoe_daily_active_users__0", _MART, "active_users", 0, None, _IN_MART),
    _not_null("not_null_mart_cem_qoe_daily_degraded_users", _MART, "degraded_users", _IN_MART),
    _in_range("accepted_range_mart_cem_qoe_daily_degraded_users__0", _MART, "degraded_users", 0, None, _IN_MART),
    # dbt seed: dim_region
    _not_null("not_null_dim_region_region", _REGION, "region", _IN_REF),
    _unique("unique_dim_region_region", _REGION, "region", _IN_REF),
    _not_null("not_null_dim_region_region_iso", _REGION, "region_iso", _IN_REF),
    _unique("unique_dim_region_region_iso", _REGION, "region_iso", _IN_REF),
    # dbt singular test: a degraded user is an active user; a row saying otherwise mixed two days' counts
    DataCheck("assert_degraded_not_above_active", "singular", _MART, ("active_users", "degraded_users"),
              "select count(*) from {relation} where degraded_users > active_users",
              "{n} row(s) of the QoE mart count more degraded users than active users",
              "no row of the QoE mart counts more degraded users than active users"),
)


def relations_from(registry: Any) -> dict[str, str]:
    """Each dataset's relation as the registry declares it, so a check follows a dataset that moves."""
    found = dict(DEFAULT_RELATIONS)
    for dataset_id in found:
        dataset = (getattr(registry, "datasets", None) or {}).get(dataset_id)
        if dataset is not None and getattr(dataset, "relation", None):
            found[dataset_id] = dataset.relation
    return found


def checks_for(dataset_ids: Optional[Iterable[str]] = None) -> list[DataCheck]:
    """The checks a dashboard over these datasets depends on: a dataset's own, and those of every relation
    it is built from — the mart is built from the site-level view and the region reference, so a dashboard
    on the mart is checked all the way down. With no datasets named, all of them."""
    if dataset_ids is None:
        return list(CHECKS)
    upstream = {_MART: {_MART, _SITE, _REGION}, _SITE: {_SITE, _REGION}, _REGION: {_REGION}}
    wanted: set[str] = set()
    for dataset_id in dataset_ids:
        wanted |= upstream.get(dataset_id, set())
    return [c for c in CHECKS if c.dataset in wanted]


def run_checks(run_sql: RunSql, relations: Optional[dict[str, str]] = None,
               dataset_ids: Optional[Iterable[str]] = None,
               readable: Optional[dict[str, list[str]]] = None) -> ValidationReport:
    """Each check, one statement through `run_sql` (the gateway, as the requester), reported under its dbt
    name. `readable` is, per dataset, the columns the requester is cleared to read: a check naming a column
    outside it is skipped with that reason instead of being sent to be refused. A dataset it does not list is
    asked anyway, and the gateway's own refusal, if there is one, becomes the reason."""
    report = ValidationReport()
    relations = relations or dict(DEFAULT_RELATIONS)
    for check in checks_for(dataset_ids):
        cleared = (readable or {}).get(check.dataset)
        withheld = [c for c in check.columns if cleared is not None and c not in cleared]
        if withheld:
            report.add("data", "data check", "skipped", check.id,
                       f"not measured: {', '.join(withheld)} is classified above what the requester may read",
                       check=check.id, kind=check.kind, dataset=check.dataset)
            continue
        try:
            result = run_sql(check.statement(relations), f"data check {check.id}")
            found = result.scalar() if hasattr(result, "scalar") else result
            offending = int(found or 0)
        except Exception as exc:  # noqa: BLE001 — a refusal or a failed query is reported, never raised
            reason = str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__
            report.add("data", "data check", "skipped", check.id, f"not measured: {reason}",
                       check=check.id, kind=check.kind, dataset=check.dataset)
            continue
        report.add("data", "data check", "fail" if offending else "pass", check.id,
                   check.failure.format(n=offending) if offending else check.success,
                   check=check.id, kind=check.kind, dataset=check.dataset, offending=offending)
    return report

import json
from superset.app import create_app
app = create_app()
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    from superset.connectors.sqla.models import SqlaTable
    from sqlalchemy import text
    d = db.session.query(Dashboard).get(472)
    pos = json.loads(d.position_json)
    row = pos["ROW-3"]
    print("ROW-3", row["children"])
    for c in row["children"]:
        m = pos[c]["meta"]; print(c, m.get("chartId"), m.get("width"), m.get("height"), m.get("sliceName"), m.get("sliceNameOverride"))
    for k, v in [(k, v) for k, v in pos.items() if isinstance(v, dict)]:
        if v.get("type") == "MARKDOWN" and ("tuile" in v["meta"].get("code","").lower() or "Période" in v["meta"].get("code","")):
            print("MD", k, repr(v["meta"]["code"][:900]))
    for k, v in [(k, v) for k, v in pos.items() if isinstance(v, dict)]:
        if v.get("type") == "CHART" and v["meta"].get("chartId") in (13663, 13670):
            print(k, v["meta"].get("chartId"), v["meta"].get("width"), v["meta"].get("height"))
    t = db.session.query(SqlaTable).get(4046)
    print("DS", t.table_name, t.schema, t.database.database_name, t.database.backend, repr((t.sql or "")[:300]))
    t2 = db.session.query(SqlaTable).get(4047)
    print("DS", t2.table_name, t2.schema, repr((t2.sql or "")[:300]))
    def frm(t):
        return "(" + t.sql + ") AS s" if t.sql else ((t.schema + ".") if t.schema else "") + t.table_name
    NX = "day_date > CAST(GETDATE() AS DATE) AND day_date <= DATEADD(month, 12, CAST(GETDATE() AS DATE))"
    LS = "day_date > DATEADD(month, -12, CAST(GETDATE() AS DATE)) AND day_date <= CAST(GETDATE() AS DATE)"
    q1 = f"""SELECT
 COALESCE(FORMAT(MAX(CASE WHEN {NX} THEN prevision_max_gbps END), 'N0', 'fr-FR'), N'–') AS pv,
 COALESCE(FORMAT(CAST(SUBSTRING(MAX(CASE WHEN {NX} AND prevision_max_gbps IS NOT NULL THEN CONCAT(STR(prevision_max_gbps, 14, 3), CONVERT(char(10), day_date, 23)) END), 15, 10) AS DATE), 'MMMM yyyy', 'fr-FR'), N'') AS ps,
 COALESCE(FORMAT(MAX(CASE WHEN {LS} THEN reel_max_gbps END), 'N0', 'fr-FR'), N'–') AS rv,
 COALESCE(FORMAT(CAST(SUBSTRING(MAX(CASE WHEN {LS} AND reel_max_gbps IS NOT NULL THEN CONCAT(STR(reel_max_gbps, 14, 3), CONVERT(char(10), day_date, 23)) END), 15, 10) AS DATE), 'MMMM yyyy', 'fr-FR'), N'') AS rs,
 COALESCE(FORMAT(100.0 * (MAX(CASE WHEN {NX} THEN prevision_max_gbps END) / NULLIF(MAX(CASE WHEN {LS} THEN reel_max_gbps END), 0) - 1), '+0.0;-0.0;0.0', 'fr-FR') + NCHAR(160) + N'%', N'–') AS gv,
 COALESCE(FORMAT(MAX(CASE WHEN {NX} THEN prevision_max_gbps END), 'N0', 'fr-FR') + N' contre ' + FORMAT(MAX(CASE WHEN {LS} THEN reel_max_gbps END), 'N0', 'fr-FR'), N'') AS gs,
 CAST(GETDATE() AS DATE) AS today
FROM {frm(t)}"""
    q2 = f"""SELECT
 COALESCE(FORMAT(AVG(CASE WHEN {LS} THEN CAST(tp_par_attache AS FLOAT) END), 'N2', 'fr-FR'), N'–') AS tv,
 COALESCE(N'moyenne, de ' + FORMAT(MIN(CASE WHEN {LS} THEN CAST(tp_par_attache AS FLOAT) END), 'N2', 'fr-FR') + N' à ' + FORMAT(MAX(CASE WHEN {LS} THEN CAST(tp_par_attache AS FLOAT) END), 'N2', 'fr-FR'), N'') AS ts,
 COALESCE(FORMAT(AVG(CASE WHEN {LS} THEN CAST(attaches_total AS FLOAT) END) / 1e6, 'N1', 'fr-FR'), N'–') AS av,
 COALESCE(N'moyenne, de ' + FORMAT(MIN(CASE WHEN {LS} THEN CAST(attaches_total AS FLOAT) END) / 1e6, 'N1', 'fr-FR') + N' à ' + FORMAT(MAX(CASE WHEN {LS} THEN CAST(attaches_total AS FLOAT) END) / 1e6, 'N1', 'fr-FR') + NCHAR(160) + N'M', N'') AS as_,
 MIN(day_date) AS d0, MAX(day_date) AS d1
FROM {frm(t2)}"""
    q3 = f"""SELECT TOP 4 FORMAT(day_date, 'MMM yyyy', 'fr-FR') AS mois, MAX(reel_max_gbps) AS r, MAX(prevision_max_gbps) AS p, MIN(day_date) AS d
FROM {frm(t)} GROUP BY FORMAT(day_date, 'MMM yyyy', 'fr-FR') ORDER BY MIN(day_date) DESC"""
    with t.database.get_sqla_engine() as eng:
        with eng.connect() as cx:
            for q in (q1, q2, q3):
                r = cx.execute(text(q))
                print(list(r.keys()))
                for row in r.fetchall():
                    print([repr(x) for x in row])

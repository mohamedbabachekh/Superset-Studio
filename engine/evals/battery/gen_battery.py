"""The 16 generation phrasings of the re-audit (2026-10-24), as data.

They were first sent over HTTP to `POST /projects/generate` on the running kit; the engine's eval
(engine/evals/replay.py) now reads `CASES` from here and asks the engine in-process, so the phrasings are
written once and the live run and the eval cannot drift apart. The keys are the ones expected.json scores.

Run directly, it still replays them against a running engine, which builds real projects (prefix « reaudit »)
that have to be cleaned up afterwards:

  AIBI_API_TOKEN=... python gen_battery.py [g01 g07fr ...]     # base URL: AIBI_EVAL_ENGINE_URL, default :8080
"""
CASES = [
 ("g01", "Create a reaudit g01 QoE dashboard using the Executive template.\n\nUse QoE Score, Active Users and Degraded Users.\n\nShow daily trend, regional ranking, QoE distribution and geographic view.\n\nAdd Date, Region and RAT filters."),
 ("g02", "Create a reaudit g02 ops dashboard using the Operational template. Use Degraded Rate and Degraded Users. Show weekly trend of degraded rate, ranking by RAT and detail table. Add Region filter."),
 ("g03", "Create a reaudit g03 management dashboard using the management template. Use QoE Score. Show monthly trend, top regions, share by RAT."),
 ("g04", "Create a reaudit g04 geo dashboard using the Geographic template. Use Active Users. Show map of active users by region and a ranking by site."),
 ("g05", "Create a reaudit g05 kpi dashboard using the Telecom KPI template. Use QoE Score, Active Users, Degraded Users and Degraded Rate. Show volume over time of active users."),
 ("g06", "Create a reaudit g06 cx dashboard using the CX template in inwi's colours. Use QoE Score and Degraded Rate. Show weekly trend of QoE score, degraded rate split by RAT."),
 ("g07fr", "Crée un tableau de bord reaudit g07 QoE avec le modèle Exécutif. Utilise le score QoE et les utilisateurs actifs. Affiche la tendance hebdomadaire, le classement par région et la carte. Ajoute les filtres date et région."),
 ("g08vague", "Create a reaudit g08 dashboard about how our customers are doing lately."),
 ("g09nometric", "Create a reaudit g09 revenue dashboard. Use ARPU and Churn Rate. Show monthly trend and ranking by region."),
 ("g10mixed", "Create a reaudit g10 mixed dashboard. Use QoE Score and Churn Rate. Show daily trend of churn rate and ranking by region."),
 ("g11pie", "Create a reaudit g11 pie dashboard using the Executive template. Use QoE Score. Show QoE score share by region."),
 ("g12dims", "Create a reaudit g12 device dashboard. Use Active Users. Show ranking by device type and hourly trend."),
 ("g13natural", "Create a reaudit g13 natural dashboard using the Executive template with QoE Score and Active Users; I'd like to see the weekly trend and a breakdown by region."),
 ("g14tpl", "Create a reaudit g14 finance dashboard using the Finance template. Use QoE Score. Show daily trend."),
 ("g15frvague", "Montre-moi les utilisateurs dégradés par région, semaine par semaine, reaudit g15."),
 ("g16site", "Create a reaudit g16 site dashboard using the Operational template. Use Degraded Users. Show ranking by site and daily trend. Add Site and Date filters."),
]


def main(argv: list[str]) -> None:
    # Imported here, not at the top: the eval imports this module for CASES alone and must not need the
    # network, a token or the requests package to do so.
    import json
    import os
    import time

    import requests

    base = os.environ.get("AIBI_EVAL_ENGINE_URL", "http://127.0.0.1:8080")
    headers = {"Authorization": "Bearer " + os.environ["AIBI_API_TOKEN"], "X-SharpSight-User": "dev.user"}
    only = argv or [k for k, _ in CASES]
    for key, prompt in CASES:
        if key not in only:
            continue
        t0 = time.time()
        while True:
            r = requests.post(base + "/projects/generate", headers=headers, json={"prompt": prompt, "wait": True},
                              timeout=1800)
            if r.status_code == 409 and "already running" in r.text:
                time.sleep(15)
                t0 = time.time()
                continue
            break
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text[:500]}
        rec = {"key": key, "http": r.status_code, "seconds": round(time.time() - t0, 1), "status": body.get("status"),
               "error": body.get("error"), "project_id": body.get("project_id"), "version": body.get("version"),
               "notes": body.get("notes")}
        for s in body.get("steps", []) or []:
            if s.get("key") == "parse_requirement":
                rec["parsed"] = s.get("summary")
            if s.get("status") == "failed":
                rec.setdefault("failed_steps", []).append({"key": s.get("key"), "error": s.get("error") or s.get("summary")})
        print(json.dumps(rec, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    import sys

    main(sys.argv[1:])

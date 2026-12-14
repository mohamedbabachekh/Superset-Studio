import os, sys, json, redis
r = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
TILES = {13657, 13658, 13659, 13660, 13661}
old, keep = [], []
for k, v in r.hscan_iter("devkit_refresh:requests"):
    e = json.loads(v)
    if str(e.get("dash")) != "472": continue
    sid = json.loads(e.get("args", {}).get("form_data", "{}")).get("slice_id")
    if sid not in TILES | {13663}: continue
    q = (e.get("body") or {}).get("queries") or [{}]
    labels = [m.get("label") if isinstance(m, dict) else m for m in q[0].get("metrics") or []]
    cols = [c.get("label") if isinstance(c, dict) else c for c in q[0].get("columns") or []]
    is_new = ("v" in labels) if sid in TILES else ("Mois" in cols)
    (keep if is_new else old).append((k, sid, labels[:3], cols[:2]))
for x in old: print("OLD ", x)
for x in keep: print("KEEP", x)
print("old", len(old), "keep", len(keep))
if sys.argv[1] == "delete":
    assert 0 < len(old) <= 14, len(old)
    p = r.pipeline()
    for k, *_ in old:
        p.hdel("devkit_refresh:requests", k); p.hdel("devkit_refresh:state", k)
    print("deleted", p.execute())

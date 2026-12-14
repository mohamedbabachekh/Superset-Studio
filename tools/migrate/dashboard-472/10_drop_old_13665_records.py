import os, sys, json, redis
r = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
old, keep = [], []
for k, v in r.hscan_iter("devkit_refresh:requests"):
    e = json.loads(v)
    if str(e.get("dash")) != "472": continue
    if json.loads(e.get("args", {}).get("form_data", "{}")).get("slice_id") != 13665: continue
    q = (e.get("body") or {}).get("queries") or [{}]
    names = [a.get("name") for a in q[0].get("annotation_layers") or []]
    (keep if "CAN 2025" in names else old).append((k, names))
print("old", old); print("keep", keep)
if sys.argv[1] == "delete" and old:
    assert len(old) <= 3
    p = r.pipeline()
    for k, _ in old: p.hdel("devkit_refresh:requests", k); p.hdel("devkit_refresh:state", k)
    print("deleted", p.execute())

# SPDX-License-Identifier: Apache-2.0
# Shared trace normalization for the native and V1 parity traces. Only
# nondeterministic values are normalized, identically on both sides:
#   * service-local transfer ids (V1 N01 reuses one service for four replays,
#     native starts a fresh service per scenario): remapped in first-seen
#     order to 1..n within each scenario's trace;
#   * the concurrent first_bytes events of the two reconnect peers (either
#     peer may observe its first bytes first): sorted by peer label.
def normalize_trace(tr):
    idmap = {}
    next_id = [1]

    def map_id(v):
        if isinstance(v, int) and not isinstance(v, bool):
            if v not in idmap:
                idmap[v] = next_id[0]
                next_id[0] += 1
            return idmap[v]
        return v

    def walk(o):
        if isinstance(o, dict):
            for k in list(o.keys()):
                v = o[k]
                if k == "tid" and isinstance(v, int) and not isinstance(v, bool):
                    o[k] = map_id(v)
                elif k == "ends" and isinstance(v, list):
                    for item in v:
                        if isinstance(item, list) and len(item) == 2 and isinstance(item[0], int):
                            item[0] = map_id(item[0])
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(tr)
    evs = tr.get("events")
    if isinstance(evs, list):
        for e in evs:
            if isinstance(e, dict) and e.get("kind") == "request" and isinstance(e.get("peer"), list):
                e["peer"] = ["resolved-ip"] + list(e["peer"][1:])
        i = 0
        while i < len(evs):
            if isinstance(evs[i], dict) and evs[i].get("kind") == "first_bytes":
                j = i
                while j < len(evs) and isinstance(evs[j], dict) and evs[j].get("kind") == "first_bytes":
                    j += 1
                evs[i:j] = sorted(evs[i:j], key=lambda e: str(e.get("peer", "")))
                i = j
            else:
                i += 1
    return tr

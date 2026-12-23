"""規則版ごとの本人採用と監査。feed-events の同期ロック内で同じ台帳に保存する。"""
import datetime as dt
from collections import defaultdict

import feed_levels as fl


def rule_for(state, tag, now):
    return state.setdefault("rules", {}).setdefault(tag, {
        "status": "shadow", "generation": 0, "since": now.isoformat(), "confirmed": {}, "severe": {}, "history": []})


def review(state, found, now, minimum, logs):
    """前回表示した判断に対する操作を先に集める。同一同期では停止が採用に優先する。"""
    requests = defaultdict(list)
    for eid, note in found.items():
        if note is None:
            continue
        event = state["events"][eid]
        prior = event.get("triage_rule", {})
        fixed = fl.level_of(note.fields.get("triage_fixed"))
        changed = event.get("review_fixed") != fixed
        event["review_fixed"] = fixed
        if not prior.get("decision_id") or not all(k in prior for k in ("rule_id", "rule_version", "rule_digest", "level")):
            continue
        tag = f'{prior["rule_id"]}@{prior["rule_version"]}-{prior["rule_digest"]}'
        rule = rule_for(state, tag, now)
        stratum = prior.get("stratum", tag + ":" + prior.get("scope", "").split(":")[0])
        # 同じ監査対象を低く固定してから再訂正した場合にも停止する。
        if changed and fixed is not None and (prior.get("eligible", prior["level"] < 2)
                                               or eid in rule["confirmed"]):
            if fixed >= 3:
                rule["confirmed"].pop(eid, None)
                rule["severe"][eid] = stratum
                requests[tag].append(("severe", eid))
            elif eid not in rule["severe"] and prior.get("sampled", event.get("last_audit") is not None):
                rule["confirmed"][eid] = stratum
        if note.fields.get("triage_rule") != tag:
            continue
        # ノートの競合でチェックを外せなかった場合も古い要求を予約しない。
        consumed = event.setdefault("rule_requests", [])
        for op in ("stop", "adopt"):
            if note.fields.get("triage_" + op) == "true" and op not in consumed:
                consumed.append(op)
                requests[tag].append((op, eid))

    for tag, actions in requests.items():
        rule = state["rules"][tag]
        stop = any(op != "adopt" for op, _ in actions)
        for op, eid in actions:
            before = rule["status"]
            if op != "adopt":
                if before != "stopped":
                    rule["generation"] += 1
                rule["status"] = "stopped"
            elif (not stop and not rule["severe"] and len(rule["confirmed"]) >= minimum
                  and now - dt.datetime.fromisoformat(rule["since"]) >= dt.timedelta(days=7)):
                rule["status"] = "enabled"
            rule["history"].append(dict(at=now.isoformat(), event=eid, op=op, previous=before, status=rule["status"]))
            result = "採用条件未達または停止優先" if op == "adopt" and rule["status"] != "enabled" else rule["status"]
            logs.setdefault(eid, []).append(f"規則 {tag} {op} → {result}")
    return bool(requests)


def sample(state, pool, today, conf):
    """週の母集団と抽出済み ID を層別に保持。枠待ちは週をまたいでも引き継ぐ。"""
    day = today.isoformat()
    week = (today - dt.timedelta(days=today.weekday())).isoformat()
    daily = state.get("audit", {})
    used = daily["ids"] if daily.get("date") == day else []
    limit = conf["audit_max_per_day"] if conf["audit_percent"] else 0
    strata = state.setdefault("strata", {})
    groups = defaultdict(list)
    events = state["events"]
    for eid in pool:
        groups[events[eid]["triage_rule"]["stratum"]].append(eid)
    queue = {}
    for key in groups:
        strata.setdefault(key, {})
    for key, layer in strata.items():
        ids = groups[key]
        if layer.get("week") != week:
            layer.update(week=week, population=[], sampled=[])
        layer["population"] = sorted(set(layer["population"]).union(ids))
        sampled = set(layer["sampled"])
        quota = (len(layer["population"]) + 19) // 20
        waiting = set(layer.get("waiting", []))

        def priority(eid):
            return (eid not in waiting, *pool[eid], events[eid].get("last_audit", ""), eid)

        ordered = sorted(set(ids) - sampled, key=priority)
        for index, eid in enumerate(ordered):
            if index < quota - len(sampled) or eid in waiting or fl.audited(eid, conf["audit_percent"]):
                queue[eid] = (index >= quota - len(sampled), index, *priority(eid))
    for eid in sorted(queue.keys() - set(used), key=queue.get)[:max(0, limit - len(used))]:
        used.append(eid)
        events[eid]["last_audit"] = day
        strata[events[eid]["triage_rule"]["stratum"]]["sampled"].append(eid)
    selected = {eid for eid in used[:limit] if eid in pool
                and eid in strata[events[eid]["triage_rule"]["stratum"]]["sampled"]}
    pending = queue.keys() - selected
    for key, layer in strata.items():
        # 取得元名にはコロンを含められる。版の後の最初のコロンで分ける。
        rule = state["rules"][key[:key.index(":", key.find("@") + 1)]]
        ids = set(groups[key])
        # 保存直後で今回読めなかったノートの繰り越しを失わない。
        deferred = {eid for eid in layer.get("waiting", []) if eid in events and eid not in pool
                    and events[eid].get("triage_rule", {}).get("eligible")
                    and events[eid]["triage_rule"]["stratum"] == key}
        layer.update(waiting=sorted((ids & pending) | deferred), extracted=len(layer["sampled"]),
                     unreviewed=len(ids - rule["confirmed"].keys() - rule["severe"].keys()),
                     severe=sum(value == key for value in rule["severe"].values()))
    state["audit"] = dict(date=day, ids=used, pending=len(pending) if limit else 0)
    return selected

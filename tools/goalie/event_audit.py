"""規則版・取得元ごとの本人採用と監査。同期ロック内でイベントと同じ台帳に保存する。"""
import datetime as dt
from collections import defaultdict

import event_levels as fl


def rule_for(state, tag, now):
    return state.setdefault("rules", {}).setdefault(tag, {
        "epoch": state.get("policy_epoch", 0), "status": "shadow", "generation": 0, "since": now.isoformat(), "confirmed": {},
        "mismatch": {}, "severe": {}, "recent": [], "history": []})


def matches(fields, prior):
    return bool(prior.get("decision_id") and fields.get("triage_rule") == prior.get("stratum")
                and fields.get("triage_shadow_decision_id") == prior["decision_id"]
                and fields.get("triage_shadow_version") == prior["version"])


def ready(rule, now, conf):
    # 設定の値が設計下限より緩くても、下限（抽出 2% 以上・確認 10 件以上・直近 L2 2 件で不採用）で判定する。
    minimum = max(conf["audit_min_confirmations"], fl.AUDIT_MIN_CONFIRMATIONS)
    threshold = min(conf["audit_l2_threshold"], fl.AUDIT_L2_THRESHOLD)
    return (conf["audit_percent"] >= fl.AUDIT_PERCENT and conf["audit_max_per_day"] > 0
            and not rule["severe"] and sum(e.get("sampled") is True for e in rule["confirmed"].values()) >= minimum
            and sum(eid in rule["mismatch"] for eid in rule["recent"]) < threshold
            and now - dt.datetime.fromisoformat(rule["since"]) >= dt.timedelta(days=7))


def active_sample(event, today):
    try:
        age = (today - dt.date.fromisoformat(event.get("last_audit", ""))).days
    except (TypeError, ValueError):
        return False
    return 0 <= age < 7


def review(state, found, now, conf, logs, versions, *, allow_adopt=False):
    """全件の訂正と失効を反映してから採用する。同一同期では停止が優先。"""
    requests = defaultdict(list)
    # 現在の設定の世代だけを監査し、過去のノートからの再採用を防ぐ。
    rules = {tag: rule for tag, rule in state.setdefault("rules", {}).items()
             if rule.get("epoch") == state.get("policy_epoch", 0)}
    for rule in rules.values():
        for eid, evidence in list(rule["confirmed"].items()):
            if eid not in state["events"] or not versions.get(eid) or versions[eid] != evidence["version"]:
                rule["confirmed"].pop(eid)
                if eid in rule["recent"]:
                    rule["recent"].remove(eid)
                rule["history"].append(dict(at=now.isoformat(), op="expired", event=eid, **evidence))
    for eid, note in found.items():
        if note is None:
            continue
        event = state["events"][eid]
        prior = event.get("triage_rule", {})
        fixed = fl.level_of(note.fields.get("triage_fixed"))
        changed = event.get("review_fixed") != fixed
        event["review_fixed"] = fixed
        displayed = matches(note.fields, prior)
        if changed:
            # 学習台帳への再試行でも、古い操作を次の判断に付け替えない。
            event["fixed_decision"] = prior.get("decision_id") if displayed else None
        if not displayed or not versions.get(eid) or prior["version"] != versions[eid]:
            continue
        tag = prior["stratum"]
        if tag not in rules:
            continue
        rule = rules[tag]
        previous = rule["confirmed"].get(eid) or rule["mismatch"].get(eid, {})
        known = previous.get("version") == prior["version"]
        if changed and fixed is not None and (prior["eligible"] or known) and eid not in rule["severe"]:
            evidence = dict(version=prior["version"], decision_id=prior["decision_id"])
            active = active_sample(event, now.date())
            sampled = (known and previous.get("sampled") is True) or (prior.get("sampled", False) and active)
            evidence["sampled"] = sampled
            # 確認（L0・L1 のまま）として数えるのは抽出の有効期間内だけ。L2 以上の訂正は期限切れでも記録する。
            confirm = sampled and active
            if fixed >= 2 or confirm:
                rule["confirmed"].pop(eid, None)
                rule["mismatch"].pop(eid, None)
                if fixed >= 3:
                    rule["severe"][eid] = evidence
                    requests[tag].append(("severe", eid))
                elif fixed == 2:
                    rule["mismatch"][eid] = evidence
                else:
                    rule["confirmed"][eid] = evidence
                rule["recent"] = ([x for x in rule["recent"] if x != eid] + [eid])[-10:]
                rule["history"].append(dict(at=now.isoformat(), event=eid, op="fix", level=fixed, **evidence))
        consumed = event.setdefault("rule_requests", [])
        for op in (("stop", "adopt") if allow_adopt else ("stop",)):
            if note.fields.get("triage_" + op) == "true" and op not in consumed:
                consumed.append(op)
                requests[tag].append((op, eid))

    for tag, rule in rules.items():
        actions = requests.get(tag, [])
        valid = ready(rule, now, conf)
        if rule["status"] == "enabled" and not valid and not rule["severe"]:
            rule["status"] = "shadow"
            rule["history"].append(dict(at=now.isoformat(), op="rollback", previous="enabled", status="shadow"))
        stop = any(op != "adopt" for op, _ in actions)
        for op, eid in actions:
            before = rule["status"]
            if op != "adopt":
                if before != "stopped":
                    rule["generation"] += 1
                rule["status"] = "stopped"
                if op == "severe":
                    rule["confirmed"].clear()
                    rule["since"] = now.isoformat()
            elif not stop and valid:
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
    selected = set()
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

        for eid in ids:
            decision = events[eid]["triage_rule"]
            if (limit and decision.get("sampled")
                    and active_sample(events[eid], today)):
                selected.add(eid)
        ordered = sorted(set(ids) - sampled - selected, key=priority)
        for index, eid in enumerate(ordered):
            if index < quota - len(sampled) or eid in waiting or fl.audited(eid, conf["audit_percent"]):
                queue[eid] = (index >= quota - len(sampled), index, *priority(eid))
    for eid in sorted(queue.keys() - set(used), key=queue.get)[:max(0, limit - len(used))]:
        used.append(eid)
        selected.add(eid)
        events[eid]["last_audit"] = day
        strata[events[eid]["triage_rule"]["stratum"]]["sampled"].append(eid)
    for eid in pool:
        events[eid]["triage_rule"]["sampled"] = eid in selected
    pending = queue.keys() - selected
    for key, layer in strata.items():
        if key not in state["rules"]:
            continue
        rule = state["rules"][key]
        ids = set(groups[key])
        # 保存直後で今回読めなかったノートの繰り越しを失わない。
        deferred = {eid for eid in layer.get("waiting", []) if eid in events and eid not in pool
                    and events[eid].get("triage_rule", {}).get("eligible")
                    and events[eid]["triage_rule"]["stratum"] == key}
        layer.update(waiting=sorted((ids & pending) | deferred), extracted=len(layer["sampled"]),
                     unreviewed=len(ids),
                     severe=len(rule["severe"]))
    state["audit"] = dict(date=day, ids=used, pending=len(pending) if limit else 0)
    return selected


def source_population(state, scanned, versions, judged, attempts):
    """全出典の現行版を一度ずつ返す。標本確認・採用の証拠には使わない。"""
    for identity, source in scanned.items():
        item = state["items"].get(identity)
        eid = (item or {}).get("event")
        event = state["events"].get(eid)
        version = versions.get(eid)
        rule = (event or {}).get("triage_rule", {})
        proposal = (event or {}).get("propose", {})
        verdict = judged.get(eid, {})
        digest = rule.get("input_digest")
        reason = ""
        if not item:
            outcome = "未処理"  # 同期の件数上限など
        elif not eid:
            outcome, reason = "対象外", "過去分・完了済み・移行済み"
        elif not event or not version:
            outcome = "判定不能"
        elif proposal.get("proposal_id") and proposal.get("pinned") == version:
            outcome = "提案化"
        elif event["status"] in ("見送り", "完了") or event.get("backfilled"):
            outcome, reason = "対象外", "過去分" if event.get("backfilled") else event["status"]
        elif proposal.get("status") == "失敗":
            outcome = "失敗・期限切れ"
        elif rule.get("version") != version or not digest:
            outcome = "判定不能"
        elif proposal.get("status") in ("作成中", "上限"):
            outcome = "未処理"
        elif verdict.get("pin") == version and verdict.get("input_digest") == digest:
            if verdict.get("card") or verdict.get("next"):
                outcome = "未処理"
            else:
                outcome, reason = "対象外", "判定で行動案なし"
        elif attempts.get(f"{eid}:{digest}", 0):
            outcome = "失敗・期限切れ"
        elif rule.get("clear") and rule.get("rule_id") != "strong":
            outcome, reason = "対象外", "事前判定で確定"
        else:
            outcome = "未処理"
        yield identity, source["content_hash"], outcome, reason

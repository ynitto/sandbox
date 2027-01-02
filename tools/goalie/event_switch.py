"""出来事一覧・振り分け・ナレッジのまとめが「いま動いてよいか」を 1 か所で決める。

段の選択（stages.slow_stages）、各段の run（event_triage.run・knowledge_digest.run）、依頼の取り出し直前
（runner.claim_available）、ウィザードの確認画面が、同じ設定から同じ答えを得るために使う。

- 一覧（events）: obsidian.json の events.events が true のときだけ ON。
- 振り分け（triage）: 一覧が ON で、goalie.json に event_triage があり、event_triage.enabled が false でないとき。
  旧設定（一覧を止めたが event_triage が残ったまま、ウィザード未再実行）でも動かさない。
- まとめ（digest）: knowledge_digest.enabled が true なら一覧と関係なく動く。false なら止める。
  未指定なら振り分けの実効状態に追随する。
"""
from __future__ import annotations

import json
from pathlib import Path

import layout

CONFIG = Path(".goalie/config/goalie.json")
OBSIDIAN = "obsidian.json"


def effective_from(events_on: bool, config: dict) -> dict:
    """{"events", "triage", "digest"} の実効状態（bool）。設定の読み込み済みの値から決める純粋関数。"""
    config = config if isinstance(config, dict) else {}
    triage_conf = config.get("event_triage")
    triage = bool(events_on) and isinstance(triage_conf, dict) and triage_conf.get("enabled") is not False
    digest_conf = config.get("knowledge_digest")
    flag = digest_conf.get("enabled") if isinstance(digest_conf, dict) else None
    digest = True if flag is True else False if flag is False else triage
    return {"events": bool(events_on), "triage": triage, "digest": digest}


def pages(hub: Path, config: dict) -> bool:
    """ナレッジの再編（AI がページを作る）を動かすか。まとめが動いていて、AI を使う振り分けも動いているとき。

    knowledge_pages.enabled が false なら止め、true なら振り分けが止まっていても動かす。"""
    state = effective(hub, config)
    block = config.get("knowledge_pages")
    flag = block.get("enabled") if isinstance(block, dict) else None
    return state["digest"] and flag is not False and (flag is True or state["triage"])


def events_enabled(section: object) -> bool:
    """移行中は新旧の両方が明示的に true のときだけ動かす。"""
    return (isinstance(section, dict) and section.get("events") is True
            and section.get("intake", True) is True)


def events_on(hub: Path) -> bool:
    """obsidian.json の events.events が true か。無い・読めない・形が違うときは OFF（動かさない側に倒す）。"""
    try:
        path = layout.place(Path(hub), OBSIDIAN)
        if path.is_symlink() or not path.is_file():
            return False
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError, layout.Migrating):
        return False
    section = data.get("events") if isinstance(data, dict) else None
    return events_enabled(section)


def read_config(hub: Path) -> dict:
    """goalie.json。無ければ空。読めない・形が違うときは ValueError。"""
    path = layout.at(Path(hub), CONFIG)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"設定を読めません: {path}: {type(error).__name__}") from error
    if not isinstance(data, dict):
        raise ValueError(f"設定はオブジェクトにしてください: {path}")
    return data


def effective(hub: Path, config: dict | None = None) -> dict:
    """ハブの今の設定での実効状態。goalie.json が読めないときは、振り分けとまとめを止める側に倒す。"""
    if config is None:
        try:
            config = read_config(hub)
        except (ValueError, layout.Migrating):
            return {"events": events_on(hub), "triage": False, "digest": False}
    return effective_from(events_on(hub), config)


def proposal_routes(config, policy, events):
    """移行診断専用。既定値による harvest 実行を本人の明示選択に数えない。"""
    today = config.get("today_pilot", {})
    present = today.get("enabled") is True and today.get("private_hub") is True
    dispatch = present and today.get("copilot_dispatch") is True
    discovery = policy.get("discovery", {})
    posts = discovery.get("collectors", {}).get("posts", {})
    old = discovery.get("collectors", {}).get("info_intake", {})
    available = (discovery.get("enabled") is True and posts.get("enabled") is True
                 and old.get("enabled", True) is True)
    evaluate = (available and isinstance(config.get("harvest"), dict) and posts.get("harvest") is True
                and old.get("harvest", True) is True)
    routes = []
    if evaluate:
        routes.append("harvest")
    if dispatch and today.get("prepare_candidates") is True:
        routes.append("今日の候補")
    if events and available:
        routes.append("出来事チェック")
    message = "投稿の提案化経路（設定上）: " + ("・".join(routes) or "明示された経路なし")
    if not evaluate:
        message += "（harvest は明示停止）" if posts.get("harvest") is False else "（harvest の有効設定を未確認）"
    if not present:
        message += "（今日の提示先なし）"
    return dict(evaluate=evaluate, present=present, dispatch=dispatch, routes=routes, message=message)


def route_message(hub):
    import goalie
    try:
        return proposal_routes(read_config(hub), goalie.load_policy(hub), events_on(hub))["message"]
    except (OSError, ValueError, AttributeError, layout.Migrating, SystemExit):
        return "投稿の提案化経路: 設定を確認できません"

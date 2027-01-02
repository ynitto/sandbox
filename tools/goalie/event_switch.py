"""振り分け・ナレッジのまとめ・投稿の内部処理が「いま動いてよいか」を 1 か所で決める。

段の選択（stages.slow_stages）、各段の run（event_triage.run・knowledge_digest.run）、依頼の取り出し直前
（runner.claim_available）、ウィザードの確認画面が、同じ設定から同じ答えを得るために使う。

- 振り分け（triage）: goalie.json に event_triage があり、event_triage.enabled が false でないとき。
- まとめ（digest）: knowledge_digest.enabled が true なら動く。false なら止める。
  未指定なら振り分けの実効状態に追随する。
- 投稿の台帳（internal_on）: 振り分けが動くとき。台帳が既にあるハブでは、明示停止中も既存の操作を取り込む。

出来事一覧の面は廃止した。obsidian.json の events は実行時に読まない（残っていても消さず、無視する）。
"""
from __future__ import annotations

import json
from pathlib import Path

import layout

CONFIG = Path(".goalie/config/goalie.json")
OBSIDIAN = "obsidian.json"


def effective_from(config: dict) -> dict:
    """{"events", "triage", "digest"} の実効状態（bool）。設定の読み込み済みの値から決める純粋関数。

    "events" は互換のために残すキー。出来事の面は無いので常に False。"""
    config = config if isinstance(config, dict) else {}
    triage_conf = config.get("event_triage")
    triage = isinstance(triage_conf, dict) and triage_conf.get("enabled") is not False
    digest_conf = config.get("knowledge_digest")
    flag = digest_conf.get("enabled") if isinstance(digest_conf, dict) else None
    digest = True if flag is True else False if flag is False else triage
    return {"events": False, "triage": triage, "digest": digest}


def triage_stopped(config: dict) -> bool:
    """本人が振り分けを明示的に止めているか。setup の再実行でも再開しない。"""
    block = config.get("event_triage") if isinstance(config, dict) else None
    return isinstance(block, dict) and block.get("enabled") is False


def pages(hub: Path, config: dict) -> bool:
    """ナレッジの再編（AI がページを作る）を動かすか。まとめが動いていて、AI を使う振り分けも動いているとき。

    knowledge_pages.enabled が false なら止め、true なら振り分けが止まっていても動かす。"""
    state = effective(hub, config)
    block = config.get("knowledge_pages")
    flag = block.get("enabled") if isinstance(block, dict) else None
    return state["digest"] and flag is not False and (flag is True or state["triage"])


def internal_on(hub: Path) -> bool:
    """投稿の台帳・カードの控え・本人の操作の取り込みを続けるか。設定を読めないときは動かさない。

    振り分けの設定が無いハブでも、台帳が既にあれば既存ノートのチェックと撤回のために続ける。"""
    import event_list
    hub = Path(hub)
    try:
        config = read_config(hub)
        if effective_from(config)["triage"]:
            return True
        return layout.at(hub, event_list.STATE).is_file()
    except (OSError, ValueError, layout.Migrating):
        return False


def retired_notice(hub: Path) -> str:
    """廃止した設定が残っていれば知らせる 1 行（setup と診断だけが使う。設定は変更しない）。"""
    try:
        data = json.loads(layout.place(Path(hub), OBSIDIAN).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError, layout.Migrating):
        return ""
    if not isinstance(data, dict) or "events" not in data:
        return ""
    notice = "obsidian.json の events は廃止済みの設定です。無視します（削除はしません）。"
    old = data["events"]
    if (old is False or isinstance(old, dict) and any(old.get(k) is False for k in ("events", "intake"))) and effective(hub)["triage"]:
        notice += " Copilot への振り分け依頼が再開します。止めるには goalie.json の event_triage.enabled を false にしてください。"
    return notice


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
            return {"events": False, "triage": False, "digest": False}
    return effective_from(config)


ROUTE_HARVEST, ROUTE_TODAY, ROUTE_CARD = "候補収集からの評価", "今日の候補（配信あり）", "今日のカード"


def proposal_routes(config: dict, policy: dict) -> dict:
    """投稿が提案になる経路（設定上）。既定値による harvest 実行を本人の明示選択に数えない。

    経路が無いときは、明示停止・未確認・提示先なしを区別して message に出す。"""
    def block(parent, key):
        value = parent.get(key) if isinstance(parent, dict) else None
        return value if isinstance(value, dict) else {}

    today = block(config, "today_pilot")
    present = today.get("enabled") is True and today.get("private_hub") is True
    dispatch = present and today.get("copilot_dispatch") is True
    discovery = block(policy, "discovery")
    posts, old = (block(block(discovery, "collectors"), key) for key in ("posts", "info_intake"))
    available = (discovery.get("enabled") is True and posts.get("enabled") is True
                 and old.get("enabled", True) is True)
    evaluate = (available and isinstance(config.get("harvest"), dict) and posts.get("harvest", True) is True
                and old.get("harvest", True) is True)
    triage = effective_from(config)["triage"]
    routes = []
    if evaluate:
        routes.append(ROUTE_HARVEST)
    if dispatch and today.get("prepare_candidates") is True:
        routes.append(ROUTE_TODAY)
    # カードの「進める」は、画面のボタンと、承認後の登録で出典を照合する収集元の両方が要る。
    if triage and present and available and today.get("ui_approve") is True:
        routes.append(ROUTE_CARD)
    reasons = []
    if evaluate and "harvest" not in posts:
        reasons.append("未選択（既定値で収集は動作中）")
    if not evaluate:
        if posts.get("harvest") is False or old.get("harvest") is False:
            reasons.append("投稿を自動で提案にする収集は明示停止")
        elif posts.get("harvest") is True:
            reasons.append("投稿を自動で提案にする収集は選択済みだが、収集元か定期実行の設定が停止中")
        else:
            reasons.append("投稿を自動で提案にするかは未選択")
    if not triage:
        reasons.append("振り分けは明示停止" if triage_stopped(config) else "振り分けは未設定")
    elif not available:
        reasons.append("カードから提案を作るための収集元が停止中")
    elif present and today.get("ui_approve") is not True:
        reasons.append("今日のカードの承認ボタンが無効（ui_approve）")
    if not present:
        reasons.append("今日の提示先なし")
    message = ("投稿が提案になる経路（設定上）: " + ("・".join(routes) or "経路がありません")
               + (f"（{'、'.join(reasons)}）" if reasons else ""))
    return dict(evaluate=evaluate, present=present, dispatch=dispatch, triage=triage, routes=routes,
                reasons=reasons, message=message)


def routes_of(hub: Path) -> dict | None:
    """ハブの今の設定での経路。設定を確認できなければ None。"""
    import goalie
    try:
        return proposal_routes(read_config(hub), goalie.load_policy(hub))
    except (OSError, ValueError, AttributeError, layout.Migrating, SystemExit):
        return None


def route_message(hub: Path) -> str:
    found = routes_of(hub)
    return found["message"] if found else "投稿が提案になる経路: 設定を確認できません（未確認）"

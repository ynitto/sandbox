"""Obsidian 周りの時系列スイムレーン図（obsidian-swimlane.png / obsidian-swimlane.drawio）を生成する。

配線図（obsidian-wiring-diagram.py）と同じ箱・矢印を、時間の流れに沿って並べ直したもの。
列（レーン）は役割、縦は時間（上から下）。代表の 6 つのシナリオと、集約マークダウンと記録の一生（（7））、今日（（8））、出来事一覧の規則の監査・採用・停止（（9））、ナレッジのまとめ（（10））、ナレッジの整理（（11））、候補収集（（12））、検査と例外登録（（13））の 13 場面を帯で区切る（（5）と（8）と（11）は実機未検証）。
青=プログラム、オレンジ=ストレージ/ファイル。太枠・濃い塗りは自分で起動する Dagu と Copilot 定期実行だけ。
矢印の文字の先頭で種類を分ける: 「呼ぶ」=プログラムの起動、「ファイル」「同期」=ファイルの受け渡し、「人」=人の操作。
破線の矢印は、条件を満たさないときの戻り先。
"""
from PIL import Image, ImageDraw, ImageFont
from xml.sax.saxutils import escape
import math
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent

REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
STORAGE = "#fff0db"
PERSON = "#ffffff"
MODIFIED = "2026-12-27T18:00:00+09:00"
TITLE = "Obsidian 周りの時系列（Dagu・goalie・Copilot の連携）"

# 矢印の種類ごとの色（PNG と draw.io で同じ。配線図と同じ）。
EDGE_COLORS = {"call": "#2f5f9e", "file": "#a8621c", "person": "#555555"}

LEFT = 250          # 左の「時間の目安」の列
ROW_H = 90
HEAD_H = 58         # 帯の見出し
BAND_GAP = 18
HEADER_Y, HEADER_H = 140, 100
CONTENT_Y = HEADER_Y + HEADER_H + 20
LABEL_FONT = 18

# id: (見出し, 役割, 列の幅, 箱の幅, 種類)
LANES = {
    "P": ("人・Obsidianアプリ", "読む・判定する・書く", 320, 220, "person"),
    "V": ("Vault", "agent/（events・ideas・requests・threads）\nllm-wiki/ のまとめ（digest）", 360, 250, "storage"),
    "D": ("Dagu", "agent-cycle と agent-batch\n毎分起動するだけ", 300, 210, "program"),
    "G": ("goalie", "run（vault・ハブの段）\nbatch（バッチの段）・job", 400, 290, "program"),
    "K": ("Kiro CLI", "高速レーン", 380, 200, "program"),
    "H": ("台帳・受け箱", "採否台帳・.copilot-jobs", 360, 250, "storage"),
    "C": ("Copilot 定期実行", "受付・振り分け", 380, 260, "program"),
    "W": ("Copilot 作業セッション", "判断・作業・報告", 430, 260, "program"),
    "S": ("同期・外部の置き場", "outbox・proposal-inbox\n集約マークダウン", 360, 210, "storage"),
    "T": ("Teams・Power Automate", "MS365内（通知・承認・収集）", 360, 220, "program"),
}
LANE_X = {}
_x = LEFT
for _lid, (_, _, _w, _, _) in LANES.items():
    LANE_X[_lid] = _x
    _x += _w
W = _x + 20


def B(lane, line1, line2="", span=1, kind=None):
    """箱。kind を省くと列の種類。autonomous は Dagu と Copilot 定期実行だけに使う。"""
    return ("box", lane, line1, line2, span, kind)


def A(src, dst, kind, label, bidir=False, dashed=False):
    """その行の高さで横に引く矢印。始点・終点はその行にかかる箱の縁（箱が無ければ列の中心線）。"""
    return ("arrow", src, dst, kind, label, bidir, dashed)


def VA(lane, kind, label):
    """同じ列の中で、上の箱の下端から下の行の箱の上端へ引く矢印。この行に文字を置く。"""
    return ("varrow", lane, kind, label)


def DAGU():
    return B("D", "Dagu agent-cycle", "毎分 goalie run", kind="autonomous")


def BATCH():
    return B("D", "Dagu agent-batch", "毎分 goalie batch", kind="autonomous")


def CALL():
    return A("D", "G", "call", "呼ぶ")


def COPILOT(work):
    """定期実行から別の作業セッションへ依頼を渡す。"""
    return [
        ("15分間隔", [B("C", "受付・振り分け", "job next", kind="autonomous", span=2),
                    A("C", "G", "call", "呼ぶ: job next"), B("G", "goalie job", "依頼を取得")]),
        ("", [A("C", "W", "call", "起動"), B("W", "作業セッション", work, span=2)]),
        ("作業中", [A("W", "G", "call", "呼ぶ: job start・step・report"),
                  B("G", "goalie job", "結果を記録", span=2)]),
    ]


# (見出し, [(時間の目安, [項目…]), …])
SCENARIOS = [
    ("（1）提案の判定 — ideas で承認 → vault 段が取り込む → 採否台帳 → cycle 段が登録 → vault 段がノートへ写す", [
        ("毎分", [DAGU(), CALL(), B("G", "proposal 段", "export", span=2)]),
        ("", [A("G", "V", "file", "ファイル: 判定待ちの\n提案ノートを作る"),
              B("V", "ideas/ 提案ノート", "status: 判定待ち")]),
        ("人の都合で", [B("P", "提案ノートを開き", "承認を選ぶ"), A("P", "V", "person", "人:\n保存"),
                    B("V", "ideas/ 提案ノート", "decision: 承認", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "vault 段", "判定の取り込み", span=3)]),
        ("", [A("V", "G", "file", "ファイル: 判定欄を読む")]),
        ("", [A("G", "H", "file", "ファイル: 判定を記録"), B("H", "採否台帳", "承認（Obsidian）")]),
        ("同じ分か翌分", [DAGU(), CALL(), B("G", "work cycle", "承認済み提案の登録", span=2),
                       A("H", "G", "file", "ファイル: 承認済み提案"), B("H", "採否台帳", "承認済み")]),
        ("", [A("G", "H", "file", "ファイル: 依頼文を置く\n結果を回収", bidir=True),
              B("H", ".copilot-jobs 受け箱", "仕事として登録")]),
        ("翌分", [DAGU(), CALL(), B("G", "vault 段 export", "状態をノートへ写す", span=3)]),
        ("", [A("H", "G", "file", "ファイル: 台帳の状態を読む"), B("H", "採否台帳", "承認・登録済み")]),
        ("", [A("G", "V", "file", "ファイル: status・work\ndecided_via を写す"),
              B("V", "ideas/ 提案ノート", "status: 実行中・work"),
              A("V", "P", "person", "人:\n読む"), B("P", "経過を読む")]),
    ]),
    ("（2）依頼・相談（通常レーン） — 受け箱に登録 → Copilot 定期実行が取得 → 別セッション作業（1 手ずつ） → job report → goalie が返信を追記", [
        ("人の都合で", [B("P", "依頼・相談を", "書いて送る"), A("P", "V", "person", "人:\n保存"),
                    B("V", "requests/・threads/", "submit・submit_seq", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "vault 段", "依頼・相談の登録", span=3)]),
        ("", [A("V", "G", "file", "ファイル: 人の欄と\n新しい発言を読む")]),
        ("", [B("V", "requests/・threads/", "status: 受付・送信待ち"),
              A("G", "V", "file", "ファイル: status を書く"),
              A("G", "H", "file", "ファイル: 依頼・相談を登録\n（ツール指示を検証・写しを添える）"),
              B("H", ".copilot-jobs 受け箱", "pending に job")]),
        ("15分間隔\n（CRON）", [B("C", "github copilot", "定期実行・振り分け\n（15分CRON）", span=2, kind="autonomous"),
                            A("C", "G", "call", "呼ぶ: goalie job next"),
                            B("G", "goalie job", "next（依頼を取得）", span=2)]),
        ("", [A("G", "H", "file", "ファイル: 依頼を取得", bidir=True),
              B("H", ".copilot-jobs 受け箱", "dispatched に移す")]),
        ("", [B("C", "振り分け", "別セッションへ"), A("C", "W", "call", "起動"), B("W", "作業開始", "job start")]),
        ("作業中", [B("W", "github copilot", "別セッションで作業\n（ハブ／各フォルダ）", span=2)]),
        ("", [A("W", "G", "call", "呼ぶ: job step・report で\n1 手ずつ報告（出力のまま）"),
              B("G", "goalie job", "step・report（検索を実行し\n目印で受領・完了を記録）", span=2)]),
        ("", [A("G", "H", "file", "ファイル: 報告を記録"), B("H", ".copilot-jobs 受け箱", "results/ に報告", span=3)]),
        ("数分〜\n数十分後", [DAGU(), CALL(), B("G", "vault 段", "返信・結果の転記", span=3)]),
        ("", [A("H", "G", "file", "ファイル: 報告を読む")]),
        ("", [A("G", "V", "file", "ファイル: 返信を追記\n結果・status を書く"),
              B("V", "threads/ 返信ブロック", "requests/ 結果・完了", span=2),
              A("G", "S", "file", "ファイル: 通知JSON（任意）"), B("S", "同期フォルダ", "outbox 通知JSON", span=2)]),
        ("", [A("V", "P", "person", "人:\n読む"), B("P", "Obsidianで", "返信・結果を読む"),
              A("S", "T", "file", "同期:\nSharePoint"), B("T", "Teams", "通知（任意）")]),
    ]),
    ("（3）高速レーン — スレッドの短い相談だけ Kiro CLI へ。条件を満たさない・Kiro が使えないときは通常レーン（2）へ戻る", [
        ("人の都合で", [B("P", "スレッドに短い", "相談を書いて送る"), A("P", "V", "person", "人:\n保存"),
                    B("V", "threads/ スレッドノート", "lane: 自動・submit_seq", span=3)]),
        ("次の毎分", [DAGU(), CALL(),
                  B("G", "vault 段", "高速レーンの条件\n400字以下\nツール指示・添付なし\nKiro の予算あり", span=4)]),
        ("", [A("V", "G", "file", "ファイル: 発言を読む")]),
        ("", [A("G", "K", "call", "呼ぶ:\n起動・返事", bidir=True), B("K", "Kiro CLI", "判断工程（1回だけ）\n明示登録した版だけ起動")]),
        ("", [A("G", "H", "file", "ファイル: 条件外・Kiro が使えなければ\n通常レーンで登録（以後は（2））\n下の転記は起きない", dashed=True),
              B("H", ".copilot-jobs 受け箱", "pending に job")]),
        ("翌分", [DAGU(), CALL(), B("G", "vault 段", "返信の転記", span=2)]),
        ("", [A("G", "V", "file", "ファイル: 返信を追記\n（Teams通知なし）"),
              B("V", "threads/ 返信ブロック", "経過に Kiro と記録"),
              A("V", "P", "person", "人:\n読む"), B("P", "返信を読む")]),
    ]),
    ("（4）Teams のクイック承認 — Obsidian を開かずに判定しても、同じ採否台帳に入る", [
        ("毎分", [DAGU(), CALL(), B("G", "proposal 段", "export", span=2)]),
        ("", [A("G", "S", "file", "ファイル: 提案JSON"), B("S", "同期フォルダ", "outbox 提案JSON", span=2)]),
        ("", [A("S", "T", "file", "同期:\nSharePoint"), B("T", "Power Automate", "Teamsへ承認カード")]),
        ("人の都合で", [B("P", "Teamsの通知を見て", "クイック承認"),
                    A("P", "T", "person", "人: 通知を見てクイック承認"), B("T", "Teams", "承認を押す", span=2)]),
        ("", [A("T", "S", "file", "同期:\nSharePoint"), B("S", "同期フォルダ", "proposal-inbox\n採否JSON", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "proposal 段", "import-decisions", span=3)]),
        ("", [A("S", "G", "file", "ファイル: 採否JSONを読む")]),
        ("", [A("G", "H", "file", "ファイル: 同じ採否台帳に記録"), B("H", "採否台帳", "承認（Teams）")]),
        ("翌分〜\n（1）と同じ", [DAGU(), CALL(), B("G", "vault 段", "状態をノートへ写す\n（登録は（1）と同じ）", span=2)]),
        ("", [A("G", "V", "file", "ファイル: status\ndecided_via を写す"),
              B("V", "ideas/ 提案ノート", "status: 承認・Teams")]),
    ]),
    ("（5）出来事から提案（実機未検証） — 出来事を毎分出来事一覧へ → 人が選ぶ → ハブの Copilot が job next で受け取り下書き → goalie が検証して提案ノートへ", [
        ("毎分", [DAGU(), CALL(), B("G", "vault 段", "出来事を出来事一覧へ\n方向性は規則で（空欄可）", span=3)]),
        ("", [A("S", "G", "file", "ファイル: 集約マークダウンの\n新着・変化を読む"), B("S", "集約マークダウン", "共有・非共有の置き場所")]),
        ("", [A("G", "V", "file", "ファイル: 出来事ノートを作る\n親と最新の冒頭・会話の全文"),
              B("V", "events/ 出来事ノート", "direction: 返信案\n7日選ばれなければ外す")]),
        ("続報の毎分", [DAGU(), CALL(), B("G", "vault 段", "同じノートを更新\n読んだ後の初回だけ新着に", span=2)]),
        ("", [A("G", "V", "file", "ファイル: 冒頭と全文を更新\nseen を外し上に戻す"),
              B("V", "events/ 出来事ノート", "返信 N 件（新着 M）")]),
        ("番が来たら\n（既定 15 分）", [B("D", "Dagu agent-batch", "毎分 goalie batch", kind="autonomous"), CALL(),
                   B("G", "event_triage 段（batch）", "事前フィルターで決まらない中間だけ\n10件ずつ・1日の上限", span=2)]),
        ("", [A("G", "H", "file", "ファイル: 工程 candidate_generation\n（要約とレベル）"),
              B("H", ".copilot-jobs 受け箱", "判定を依頼")]),
        *COPILOT("要約・レベルを判定"),
        ("", [A("G", "H", "file", "ファイル: 判定結果を記録"), B("H", ".copilot-jobs 受け箱", "results/ に判定")]),
        ("次の番", [B("G", "event_triage 段（batch）", "判定を検証して記録"),
                  A("G", "H", "file", "ファイル: 要約・レベル・理由"),
                  B("H", "event-triage.json", "L4〜L0")]),
        ("次の毎分", [DAGU(), CALL(), B("G", "vault 段", "自分宛て・担当・期限は L4 のまま\n影判定の規則は表示を L2 以上に", span=2)]),
        ("", [A("G", "V", "file", "ファイル: 要約とレベルを書く\n（判定前は事前フィルターで仮に）"),
              B("V", "events/ 出来事ノート", "triage: L4 要判断〜L2 あとで\n採用済みの規則だけ L1・L0（（9））")]),
        ("人の都合で", [B("P", "レベルを固定", "その出来事だけ・学習にも数える"), A("P", "V", "person", "人:\n保存"),
                    B("V", "events/ 出来事ノート", "triage_fixed: L3 要確認")]),
        ("人の都合で", [B("P", "出来事一覧で選び「提案を作る」", "要らなければ「見送る」"), A("P", "V", "person", "人:\n保存"),
                    B("V", "events/ 出来事ノート", "propose: true", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "vault 段", "元の版を固定し\nハブ宛の提案依頼を置く", span=3)]),
        ("", [A("V", "G", "file", "ファイル: propose を読む")]),
        ("", [A("G", "H", "file", "ファイル: 工程 proposal_draft\n（二度押しは同じ依頼）"),
              B("H", ".copilot-jobs 受け箱", "pending に job")]),
        ("15分間隔\n（CRON）", [B("C", "github copilot", "ハブの定期実行\n（15分CRON）", span=2, kind="autonomous"),
                            A("C", "G", "call", "呼ぶ: goalie job next"),
                            B("G", "goalie job", "next（振り分け・確認）\n無ければ「なし」で終了", span=2)]),
        ("", [A("G", "H", "file", "ファイル: 依頼を取得", bidir=True),
              B("H", ".copilot-jobs 受け箱", "dispatched に移す")]),
        ("", [B("C", "振り分け", "ハブへ"), A("C", "W", "call", "起動"), B("W", "作業開始", "job start")]),
        ("作業中", [B("W", "github copilot", "ハブのフォルダで\n提案を下書き（実行しない）", span=2)]),
        ("", [A("W", "G", "call", "呼ぶ: job report（提案JSON）"),
              B("G", "goalie job", "report（報告を記録・受領）", span=2)]),
        ("", [A("G", "H", "file", "ファイル: 報告を記録"), B("H", ".copilot-jobs 受け箱", "results/ に報告", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "vault 段", "提案JSONを検証\n元が同じ版なら提案キューへ", span=4)]),
        ("", [A("H", "G", "file", "ファイル: 報告を読む")]),
        ("", [A("G", "H", "file", "ファイル: 提案キューに入れる\n（cycle・harvest を通らない）"),
              B("H", "採否台帳", "判定待ち（出来事から）")]),
        ("", [A("G", "V", "file", "ファイル: 同じ回で提案ノートを作り\n出来事ノートにリンクを書く"),
              B("V", "ideas/ 提案ノート", "events/ から開ける"),
              A("V", "P", "person", "人:\n判定"), B("P", "提案ノートで", "採否を決める")]),
    ]),
    ("（6）集約マークダウンを置く — goalie の外の収集の仕組みが書き、goalie は読むだけ（ID は振らない・共有側の非共有は読まずに警告）", [
        ("収集の都合で", [B("T", "収集の仕組み", "Teams・メールなど\n（goalie の外）", span=2)]),
        ("", [A("T", "S", "file", "集約md"),
              B("S", "集約マークダウン", "共有（public）\n非共有（private）", span=3)]),
        ("毎分", [DAGU(), CALL(), B("G", "vault 段", "置き場所を読むだけ\nsource・scope・投稿ID")]),
        ("", [A("S", "G", "file", "ファイル: 読むだけ\n（書き換えない・移さない）"),
              B("G", "読み込み", "ID の無い投稿・置き場所の\n取り違えは読まずに警告")]),
    ]),
    ("（7）集約マークダウンと記録の一生 — goalie は集約マークダウンを消さず移さない。印はハブの台帳に本文のハッシュと残す。派生物には出典 ID を記録し、非共有化で止める", [
        ("番が来たら\n（既定 5 分）", [B("D", "Dagu agent-batch", "毎分 goalie batch", kind="autonomous"), CALL(),
                   B("G", "印付け 段（batch）", "posts mark run\n非共有も対象（設定で停止可）\n未完了で未判定・同じ本文は1回", span=3)]),
        ("", [A("S", "G", "file", "ファイル: 読むだけ\n（書き換えない）"),
              B("S", "集約マークダウン", "印の無い投稿")]),
        ("", [A("G", "H", "file", "ファイル: 印付けを依頼"), B("H", ".copilot-jobs 受け箱", "pending に job")]),
        *COPILOT("担当・期限・返信を判定"),
        ("", [A("G", "H", "file", "ファイル: 印を記録"), B("H", ".copilot-jobs 受け箱", "results/ に印")]),
        ("次の番", [B("G", "印付け", "判定を検証"),
              A("G", "H", "file", "ファイル: 印と本文の\nハッシュを記録"),
              B("H", "posts-marks.json", "印: 担当・期限・返信\n新しい5000件まで")]),
        ("毎分", [DAGU(), CALL(), B("G", "vault 段", "本文が同じなら印を重ねる\nファイルの値が優先", span=2)]),
        ("", [A("G", "V", "file", "ファイル: 未完了の新着を\n出来事ノートにする"),
              B("V", "events/ 出来事ノート", "状態: 未完了"),
              A("G", "H", "file", "ファイル: 出来事と\n再発の事実"),
              B("H", "events.json", "event-recurrence.json")]),
        ("選ばれず7日", [B("G", "vault 段", "方向性の表示期間切れ"),
                     A("G", "V", "file", "ファイル: 方向性だけ外す\n（ノートは残る）"),
                     B("V", "events/ 出来事ノート", "direction: 空")]),
        ("元が完了・削除", [B("T", "収集の仕組み", "status: done\nか deleted: true", span=2)]),
        ("", [A("T", "S", "file", "更新"),
              B("S", "集約マークダウン", "goalie は消さない\n欠落だけでは外さない")]),
        ("次の毎分", [B("G", "vault 段", "元が全部閉じた出来事"),
                  A("G", "V", "file", "ファイル: 状態: 完了\n（ノートは残る）"),
                  B("V", "events/ 出来事ノート", "状態: 完了・見送り")]),
        ("完了後に続報", [B("G", "vault 段", "同じスレッドの返信"),
                     A("G", "V", "file", "ファイル: 同じノートを開き直す\n（再発には数えない）"),
                     B("V", "events/ 出来事ノート", "状態: 未完了")]),
        ("完了から30日", [B("G", "vault 段", "台帳の掃除"),
                     A("G", "H", "file", "ファイル: 完了した出来事と\n30日より古い再発を外す"),
                     B("H", "events.json", "見送りは残す")]),
        ("元が非共有に", [B("T", "収集の仕組み", "visibility: private\nの置き場所へ", span=2)]),
        ("次の読み込み", [B("G", "出典の逆引き", "投稿 ID → 派生物"),
                     A("G", "H", "file", "ファイル: 未送信の依頼を取り下げ\n提案を非共有へ・評価の下書きを消す"),
                     B("H", ".copilot-jobs・提案", "送信済みは保留")]),
        ("既定 04:30", [BATCH(), CALL(), B("G", "出典照合 段（batch）", "system derivatives run\n全件照合を開始")]),
        ("毎分", [DAGU(), CALL(), B("G", "出典照合 段（run）", "system derivatives run --if-due\n出典 ID の照合と撤回・残存は再照合"),
                     A("G", "H", "file", "ファイル: 進み具合"),
                     B("H", "derivative-inventory.json", "件数だけを診断に出す")]),
        ("消すとき", [B("P", "人が手で消す"), A("P", "V", "person", "人:\n削除"),
                  B("V", "events/ 出来事ノート", "goalie は消さない")]),
    ]),
    ("（8）今日（実機未確認・配信は別の明示設定・停止可） — 投稿 → 候補 → 人が OK → 結果。許可時のみ Copilot と受け渡す", [
        ("候補作成の番\n（既定 15 分）", [DAGU(), CALL(),
                   B("G", "goalie vault today-sync", "新しい投稿を最大 10 件\n1 件あたり冒頭最大 2,000 字", span=4)]),
        ("", [A("S", "G", "file", "ファイル: 集約マークダウンの\n新しい投稿を読む"), B("S", "集約マークダウン", "共有・非共有")]),
        ("", [
              A("G", "H", "file", "ファイル: 候補の材料"), B("H", "today-pilot/", "pending.json")]),
        ("", [A("G", "H", "file", "ファイル: 候補作りの依頼を置く"), B("H", ".copilot-jobs 受け箱", "pending に job")]),
        *COPILOT("候補を作る"),
        ("", [A("G", "H", "file", "ファイル: 依頼を取得・候補を記録", bidir=True),
              B("H", ".copilot-jobs 受け箱", "results/ に候補")]),
        ("次の毎分", [DAGU(), CALL(), B("G", "goalie vault today-sync", "候補を検証\n元の投稿と版を照合", span=2),
                 A("G", "H", "file", "ファイル: 検証した候補と版"), B("H", "today-pilot/", "catalog.json")]),
        ("", [A("G", "H", "file", "ファイル: 鮮度の証拠（不足は保留）"), B("H", "today-pilot/", "source-check.json")]),
        ("同じ回で", [B("G", "表示を更新", "照合できた候補だけ\n最大 5 件", span=2)]),
        ("", [A("G", "V", "file", "ファイル: 候補と依頼文を書く"), B("V", "agent/today.md", "候補欄・実行の確認待ち件数")]),
        ("人の都合で", [B("P", "Obsidian で原文を確認", "未対応・返信済み・対応済み"), A("P", "V", "person", "人:\n押す"),
                    B("V", "agent/today.md", "確認結果をプロパティに記録", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "goalie vault today-sync", "プロパティを読む")]),
        ("同じ回で", [A("V", "G", "file", "ファイル:\n版を照合"), B("G", "proposal / request", "候補の採否／依頼の取消", span=2)]),
        ("人の都合で", [B("P", "依頼文を読んで OK", "受付・実行中は取り消しも可能"), A("P", "V", "person", "人:\n押す"),
                    B("V", "agent/today.md", "OK・取り消しをプロパティに記録", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "goalie vault today-sync", "プロパティを読む")]),
        ("同じ回で", [A("V", "G", "file", "ファイル:\n版を照合"), B("G", "proposal / request", "候補の採否／依頼の取消", span=2)]),
        ("", [A("G", "H", "file", "ファイル: 承認・取り消しを記録"), B("H", "承認台帳 SQLite", "approvals.sqlite3")]),
        ("同じ回で", [B("G", "受け箱に渡す", "承認と配信許可が必要"),
                  A("G", "H", "file", "ファイル: 承認した依頼を置く"), B("H", ".copilot-jobs 受け箱", "pending に job")]),
        *COPILOT("調査と返信案"),
        ("", [A("G", "H", "file", "ファイル: 依頼を取得・結果を記録", bidir=True),
              B("H", ".copilot-jobs 受け箱", "results/ に結果")]),
        ("次の毎分", [DAGU(), CALL(), B("G", "goalie vault today-sync", "版を照合して結果を記録"),
                 A("G", "H", "file", "ファイル: 結果を記録"), B("H", "承認台帳 SQLite", "確認待ちの結果")]),
        ("同じ回で", [B("G", "表示を更新", "確認待ちの結果を表示", span=2)]),
        ("", [A("G", "V", "file", "ファイル: 結果を書く"), B("V", "agent/today.md", "確認待ちの結果"),
              A("V", "P", "person", "人:\n読む"), B("P", "結果を読む", "送信は本人だけ")]),
        ("止めるとき", [B("P", "今日を", "OFF にする"), A("P", "G", "person", "人: goalie.json の today_pilot.enabled を false"),
                    B("G", "vault today-sync", "渡さない・取り込まない"), B("H", "today-pilot/・受け箱", "記録と依頼は残る")]),
    ]),
    ("（9）出来事一覧の規則の監査・採用・停止 — 規則版・取得元別（Teams はチャネルと DM 別）に本人が採用。条件割れ・直近 10 件中 L2 訂正 2 件で影判定に戻る", [
        ("毎分", [DAGU(), CALL(),
                B("G", "vault 段", "影判定の低レベルを規則版×取得元で\n週 5%（最低 1 件）・新規 20 件/日", span=2),
                A("G", "H", "file", "ファイル: 規則版の状態と\n層ごとの抽出数"), B("H", "events.json", "rules（shadow）・strata")]),
        ("", [A("G", "V", "file", "ファイル: 監査の印と\n規則版・状態を書く"),
              B("V", "events/ 出来事ノート", "未確認は抽出から 7 日間表示")]),
        ("人の都合で", [B("P", "「出来事（監査）」で", "正しいレベルに固定"), A("P", "V", "person", "人:\n保存"),
                    B("V", "events/ 出来事ノート", "L0・L1 は承認、L2 は不一致")]),
        ("7日・10件・\n重大0件で", [B("P", "規則を採用（手動）", "同じ層で再採用も手動"),
                         A("P", "V", "person", "人:\n保存"), B("V", "events/ 出来事ノート", "triage_adopt: true", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "vault 段", "採用の条件を確かめる\n満たせば enabled・チェックは外す", span=3)]),
        ("", [A("V", "G", "file", "ファイル: 固定・採用・\n停止のチェックを読む"),
              A("G", "H", "file", "ファイル: 状態と操作履歴"), B("H", "events.json", "rules（enabled）")]),
        ("", [A("G", "V", "file", "ファイル: L1・L0 と学習の\n1 段補正を表示に反映"),
              B("V", "events/ 出来事ノート", "L1・L0 は一覧から外れる")]),
        ("誤降格に\n気づいたら", [B("P", "低レベルを L3・L4 に訂正", "または「規則を停止」"),
                        A("P", "V", "person", "人:\n保存"),
                        B("V", "events/ 出来事ノート", "triage_fixed: L3・L4\ntriage_stop: true", span=3)]),
        ("次の毎分", [DAGU(), CALL(), B("G", "vault 段", "同じ層を stopped に\n採用より停止を優先", span=3)]),
        ("", [A("V", "G", "file", "ファイル: 訂正・停止を読む"),
              A("G", "H", "file", "ファイル: 状態と操作履歴"), B("H", "events.json", "rules（stopped）")]),
        ("", [A("G", "V", "file", "ファイル: 低レベルを仮 L2 に\n（再判定が低くても L2 以上）"),
              B("V", "events/ 出来事ノート", "triage_by: 未判定")]),
        ("番が来たら\n（既定 15 分）", [BATCH(), CALL(),
                   B("G", "event_triage 段（batch）", "停止した規則の低レベルを再判定\n既存のキュー・1日の上限", span=2)]),
        ("", [A("G", "H", "file", "ファイル: 工程 candidate_generation\n（再判定）"),
              B("H", ".copilot-jobs 受け箱", "判定を依頼")]),
        *COPILOT("要約・レベルを判定"),
        ("", [A("G", "H", "file", "ファイル: 判定結果を記録"), B("H", ".copilot-jobs 受け箱", "results/ に判定")]),
    ]),
    ("（10）ナレッジのまとめ（既定は振り分けに追随） — 振り分けと同じ番の 2 つ目で、集約マークダウンを話題ごとに Wiki の digest/ へ少しずつ。非共有は private/digest/ だけ。明示 ON なら単独実行、OFF なら停止", [
        ("番が来たら\n（既定 15 分）", [BATCH(), CALL(),
                   B("G", "event_triage 段（batch）", "1 つ目: 振り分け\n2 つ目: knowledge digest\n（振り分けの成否によらない）", span=3)]),
        ("", [A("S", "G", "file", "ファイル: 読むだけ\n（過去分も・書き換えない）"),
              B("S", "集約マークダウン", "共有・非共有の置き場所")]),
        ("", [A("G", "H", "file", "ファイル: 処理済みの版と\n話題の所属（続きから）"),
              B("H", "knowledge-digest.json", "1 回 5 話題・100 投稿まで")]),
        ("同じ回で", [B("G", "まとめを書く", "区切りの間だけ差し替え\n中を手で変えた話題は保留\nモデルは呼ばない", span=2),
                  A("G", "V", "file", "ファイル: 共有のまとめ"),
                  B("V", "llm-wiki/digest/", "話題ごとのノート")]),
        ("", [A("G", "V", "file", "ファイル: 非共有のまとめ\n（Git の除外を確かめる）"),
              B("V", "llm-wiki/private/digest/", "非共有の投稿だけ")]),
        ("元が削除・\n非共有に", [B("T", "収集の仕組み", "deleted: true・非共有へ\n（未登録・private 宣言・\nチャット/DM/会議も非共有）", span=2)]),
        ("", [A("T", "S", "file", "更新"),
              B("S", "集約マークダウン", "goalie は消さない")]),
        ("次の番", [BATCH(), CALL(),
                 B("G", "まとめから外す", "上限を待たずに\n共有のまとめから外す", span=2)]),
        ("", [A("G", "V", "file", "ファイル: 共有から外す\n（原本は非共有へ確保）"),
              B("V", "llm-wiki/digest/", "その投稿は出ない")]),
        ("止めるとき", [B("P", "まとめを", "止める"),
                    A("P", "G", "person", "人: goalie.json の knowledge_digest.enabled を false"),
                    B("G", "event_triage 段（batch）", "まとめの生成は呼ばない\n（振り分けは続く）"),
                    B("H", "knowledge-digest.json", "台帳もまとめも残る\n撤回は棚卸しが続ける")]),
    ]),
    ("（11）ナレッジの整理 — 探索・再訪は既定 ON。未処理＋再訪待ちに応じて 15 分〜1 日。既定の 1 日の上限は Wiki 20 ページ・記憶 10 件。原文・記憶・まとめは変更しない", [
        ("番が来たら", [BATCH(), CALL(),
                   B("G", "ナレッジ整理 段（batch）", "knowledge curate\nWiki の整理と記憶の昇華\n既定 30 日で再訪\n周囲の変更時は前倒し", span=3)]),
        ("", [A("V", "G", "file", "ファイル: ページと記憶を読む"),
              B("V", "Wiki・記憶", "atom・topic・memory")]),
        ("", [A("G", "H", "file", "ファイル: 版・区分・進捗"),
              B("H", "knowledge-curate.json", "日次上限と再訪待ちを管理")]),
        ("同じ回で", [B("G", "可逆な追加を自動反映", "版と共有区分を再確認"),
                  A("G", "V", "file", "ファイル: 反映"),
                  B("V", "Wiki", "ページ・索引")]),
        ("承認待ち", [B("G", "提案ノートを作る", "定型修正と個別確認"),
                  A("G", "V", "file", "ファイル: 差分案"),
                  B("V", "curate/・private/curate/", "共有と非共有を分ける")]),
        ("人の都合で", [B("P", "まとめて承認・個別確認", "個別は承認後も手作業"),
                    A("P", "V", "person", "人:\n保存"),
                    B("V", "提案・まとめ", "承認または却下")]),
        ("15 分ごと\n（固定）", [BATCH(), CALL(),
                   B("G", "共有境界の監査 段（batch）", "knowledge audit・回答処理\nOFF でも共有の撤回・監査は継続")]),
        ("有効時", [B("V", "Wiki", "承認済みの定型修正"),
                  A("G", "V", "file", "ファイル: 回答を読み反映", bidir=True),
                  B("G", "対象を再照合", "版と共有区分を確認")]),
        ("失敗・破損・\n読めないとき", [B("G", "警告を残す", "削除扱いにしない\n終了コード 1"),
                         A("G", "H", "file", "ファイル: 警告 ID・種別・件数"),
                         B("H", "knowledge-curate.json", "今日の\n「ナレッジ整理の警告」")]),
    ]),
    ("（12）候補収集 — posts harvest は候補索引を更新する。提案は別の評価サイクルで作る", [
        ("6・13・20時\n（既定）", [BATCH(), CALL(), B("G", "候補収集 段（batch）", "posts harvest\n許可された収集元から候補を収集"),
                     A("G", "H", "file", "ファイル: 候補を保存"), B("H", ".goalie/discovery/", "候補索引")]),
        ("評価の番", [DAGU(), CALL(), B("G", "work cycle", "未評価の候補を選ぶ"),
                     A("G", "H", "file", "ファイル: 評価を依頼"), B("H", ".copilot-jobs", "評価の依頼")]),
        *COPILOT("候補の評価と提案の下書き"),
        ("", [A("G", "H", "file", "ファイル: 評価結果"), B("H", ".copilot-jobs", "results/")]),
        ("結果の回収", [B("G", "評価結果を検証", "条件を満たした提案を登録"),
                     A("G", "H", "file", "ファイル: 提案を保存"), B("H", "提案キュー", "採否の判断へ")]),
    ]),
    ("（13）フックと検査の例外登録 — Copilot の権限照合と、goalie が検査を起動する前の照合は別。例外は対象を限定し、実行直前にも照合する", [
        ("初期設定", [B("P", "ウィザード", "作業先を設定"), A("P", "G", "person", "人: フォルダのフックを配置"),
                    B("G", ".github/hooks/goalie.json", "ハブ・作業先ごと")]),
        ("ツール使用前", [B("W", "Copilot", "preToolUse"), A("W", "G", "call", "呼ぶ: フック"),
                    B("G", "権限を照合", "policy.json")]),
        ("検査の停止時", [B("G", "検査の承認と規則を照合", "ブロックを記録"),
                    A("G", "H", "file", "ファイル: 停止理由"), B("H", "受け箱", "実行ブロックの台帳")]),
        ("申請", [B("P", "例外を申請"), A("P", "V", "person", "人:\n選択"),
                    B("V", "private/実行の確認待ち.md", "チェックは申請のみ")]),
        ("登録可の環境", [B("P", "ウィザード", "対象・期限・理由を確認"),
                    A("P", "G", "person", "人: 対話で確定"), B("G", "例外登録", "exceptions_enabled: true"),
                    A("G", "H", "file", "ファイル: 期限付き承認"), B("H", "承認台帳", "版と共有区分を固定")]),
    ]),
]

# ---- 配置を計算する -------------------------------------------------------
rows = []       # (y_top, scenario index, time label)
bands = []      # (title, y1, y2)
boxes = []      # dict
arrows = []     # dict
varrows = []    # dict
y = CONTENT_Y
for si, (title, srows) in enumerate(SCENARIOS):
    band_top = y
    y += HEAD_H
    first = len(rows)
    for time_label, items in srows:
        rows.append((y, si, time_label))
        y += ROW_H
    last = len(rows) - 1
    bands.append((title, band_top, y + 10))
    for offset, (_, items) in enumerate(srows):
        r = first + offset
        for item in items:
            if item[0] == "box":
                _, lane, line1, line2, span, kind = item
                assert r + span - 1 <= last, f"箱が帯をはみ出します: {line1}"
                kind = kind or LANES[lane][4]
                lw, bw = LANES[lane][2], LANES[lane][3]
                x1 = LANE_X[lane] + (lw - bw) // 2
                y1 = rows[r][0] + 9
                y2 = rows[r][0] + span * ROW_H - 9
                boxes.append(dict(id=f"b{len(boxes)}", lane=lane, rows=(r, r + span - 1),
                                  rect=(x1, y1, x1 + bw, y2), line1=line1, line2=line2, kind=kind))
            elif item[0] == "arrow":
                _, src, dst, kind, label, bidir, dashed = item
                arrows.append(dict(id=f"e{len(arrows)}", row=r, src=src, dst=dst, kind=kind,
                                   label=label, bidir=bidir, dashed=dashed))
            else:
                _, lane, kind, label = item
                varrows.append(dict(id=f"v{len(varrows)}", row=r, lane=lane, kind=kind, label=label))
    y += BAND_GAP + 10
H = y + 10


def box_at(lane, r):
    found = [b for b in boxes if b["lane"] == lane and b["rows"][0] <= r <= b["rows"][1]]
    assert len(found) <= 1, f"同じ列・同じ行に箱が 2 つあります: {lane} 行{r}"
    return found[0] if found else None


def lane_center(lane):
    return LANE_X[lane] + LANES[lane][2] // 2


def row_center(r):
    return rows[r][0] + ROW_H // 2


for a in arrows:
    yc = row_center(a["row"])
    right = LANE_X[a["dst"]] > LANE_X[a["src"]]
    sb, tb = box_at(a["src"], a["row"]), box_at(a["dst"], a["row"])
    assert tb, f"矢印の先に箱がありません: {a['label']!r}"
    assert sb, f"矢印の元に箱がありません: {a['label']!r}"
    sx = sb["rect"][2] if right else sb["rect"][0]
    tx = tb["rect"][0] if right else tb["rect"][2]
    a.update(points=[(sx, yc), (tx, yc)], source=sb, target=tb)

for v in varrows:
    above, below = box_at(v["lane"], v["row"] - 1), box_at(v["lane"], v["row"] + 1)
    assert above and below and not box_at(v["lane"], v["row"]), f"縦の矢印の上下に箱が要ります: {v['label']}"
    x = lane_center(v["lane"])
    v.update(points=[(x, above["rect"][3]), (x, below["rect"][1])], source=above, target=below)

# ---- PNG -----------------------------------------------------------------
MAINTENANCE = "導入・更新：install.py　｜　設定：goalie system setup（ウィザード）　｜　旧版からの更新時は、先にウィザードで旧経路を点検 → 削除対象を選択 → Dagu・Copilot を停止 → 控えを作成・削除 → 再診断"
H += 54
img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)


def font(size, bold=False):
    return ImageFont.truetype(BOLD if bold else REG, size)


def text_size(lines, size, spacing, bold=False):
    f = font(size, bold)
    widths, heights = [], []
    for line in lines:
        b = d.textbbox((0, 0), line, font=f)
        widths.append(b[2] - b[0]); heights.append(b[3] - b[1])
    return widths, heights, sum(heights) + spacing * (len(lines) - 1)


def fit_size(lines, width, height, size=21, spacing=6):
    """箱に収まるまで文字を小さくする。"""
    while size > 14:
        widths, _, total = text_size(lines, size, spacing)
        if max(widths) <= width - 18 and total <= height - 12:
            break
        size -= 1
    widths, _, total = text_size(lines, size, spacing)
    assert max(widths) <= width - 10 and total <= height - 6, f"文字が箱に収まりません: {lines}"
    return size


def text_center(box, text, size=24, bold=False, fill="#222222", spacing=6):
    x1, y1, x2, y2 = box
    f = font(size, bold)
    lines = text.split("\n")
    widths, heights, total = text_size(lines, size, spacing, bold)
    y = (y1 + y2 - total) / 2
    for line, w, h in zip(lines, widths, heights):
        top = d.textbbox((0, 0), line, font=f)[1]
        d.text(((x1 + x2 - w) / 2, y - top), line, font=f, fill=fill)
        y += h + spacing


def dashed_line(p1, p2, color, width=3, dash=14, gap=9):
    length = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    if not length:
        return
    ux, uy = (p2[0] - p1[0]) / length, (p2[1] - p1[1]) / length
    pos = 0
    while pos < length:
        end = min(pos + dash, length)
        d.line([(p1[0] + ux * pos, p1[1] + uy * pos), (p1[0] + ux * end, p1[1] + uy * end)],
               fill=color, width=width)
        pos += dash + gap


def arrowhead(start, end, color):
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    for offset in (2.65, -2.65):
        tip = (end[0] + 16 * math.cos(angle + offset), end[1] + 16 * math.sin(angle + offset))
        d.line([end, tip], fill=color, width=3)


def draw_arrow(points, kind, bidir=False, dashed=False):
    color = EDGE_COLORS[kind]
    if dashed:
        dashed_line(points[0], points[1], color)
    else:
        d.line(points, fill=color, width=3)
    arrowhead(points[-2], points[-1], color)
    if bidir:
        arrowhead(points[1], points[0], color)


def label_rect(label, pos):
    f = font(LABEL_FONT)
    b = d.multiline_textbbox((0, 0), label, font=f, spacing=4, align="center")
    w, h = b[2] - b[0], b[3] - b[1]
    x, y = pos
    return (x - w/2 - 7, y - h/2 - 5, x + w/2 + 7, y + h/2 + 7), b


def draw_label(label, pos):
    f = font(LABEL_FONT)
    rect, b = label_rect(label, pos)
    d.rounded_rectangle(rect, radius=8, fill="white")
    d.multiline_text((rect[0] + 7 - b[0], rect[1] + 5 - b[1]), label, font=f, fill="#333333",
                     spacing=4, align="center")


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def box_fill(kind):
    return {"autonomous": AUTONOMOUS_FILL, "program": PROGRAM, "storage": STORAGE}.get(kind, PERSON)


# 題と凡例
text_center((W/2 - 700, 15, W/2 + 700, 70), TITLE, 34, True)
legend_y = 100
lx = LEFT
for fill, width, name in ((PROGRAM, 2, "プログラム"), (STORAGE, 2, "ストレージ・ファイル"),
                          (AUTONOMOUS_FILL, 6, "自分で起動（Dagu・Copilot定期実行）"), (PERSON, 2, "人")):
    d.rounded_rectangle((lx, legend_y - 14, lx + 46, legend_y + 14), radius=6, fill=fill, outline="#666666", width=width)
    d.text((lx + 56, legend_y - 14), name, font=font(20), fill="#333333")
    lx += 56 + d.textbbox((0, 0), name, font=font(20))[2] + 40
for kind, name, dashed in (("call", "呼ぶ＝起動", False), ("file", "ファイル・同期＝受け渡し", False),
                           ("person", "人＝人の操作", False), ("file", "戻り先（条件外）", True)):
    draw_arrow([(lx, legend_y), (lx + 60, legend_y)], kind, dashed=dashed)
    d.text((lx + 72, legend_y - 14), name, font=font(20), fill="#333333")
    lx += 72 + d.textbbox((0, 0), name, font=font(20))[2] + 40
assert lx < W, "凡例が横にはみ出します"

# 帯（シナリオの区切り）
BAND_FILLS = ("#f3f7fc", "#f9f6f0")
for i, (title, y1, y2) in enumerate(bands):
    d.rounded_rectangle((10, y1, W - 10, y2), radius=18, fill=BAND_FILLS[i % 2], outline="#b8c4d4", width=2)
    tw = d.textbbox((0, 0), title, font=font(24, True))[2]
    assert 30 + tw < W - 20, f"帯の見出しが長すぎます: {title}"
    d.text((30, y1 + 14), title, font=font(24, True), fill="#1f3550")

# 列の境目と中心線（ライフライン）
for lid, (name, role, lw, bw, kind) in LANES.items():
    x = LANE_X[lid]
    d.line([(x, HEADER_Y), (x, H - 54 - 15)], fill="#d5dbe3", width=1)
    cx = lane_center(lid)
    for _, y1, y2 in bands:
        dashed_line((cx, y1 + HEAD_H - 4), (cx, y2 - 4), "#b9c2cc", width=2, dash=8, gap=8)
d.line([(W - 20, HEADER_Y), (W - 20, H - 54 - 15)], fill="#d5dbe3", width=1)

# 列の見出し
header_font = {}
for lid, (name, role, lw, bw, kind) in LANES.items():
    rect = (LANE_X[lid] + 10, HEADER_Y, LANE_X[lid] + lw - 10, HEADER_Y + HEADER_H)
    d.rounded_rectangle(rect, radius=14, fill=box_fill(kind), outline="#666666", width=2)
    lines = [name] + role.split("\n")
    size = fit_size(lines, rect[2] - rect[0], rect[3] - rect[1], size=22, spacing=4)
    header_font[lid] = size
    text_center(rect, "\n".join(lines), size, spacing=4)
text_center((10, HEADER_Y, LEFT - 10, HEADER_Y + HEADER_H), "時間の目安", 22, True)

# 時間の目安
time_rects = []
for r, (y_top, si, label) in enumerate(rows):
    if label:
        lines = label.split("\n")
        widths, _, total = text_size(lines, 20, 4, True)
        assert max(widths) <= LEFT - 50, f"時間の目安が列に収まりません: {label}"
        rect = (24, y_top + 8, LEFT - 16, y_top + 8 + max(ROW_H - 16, total + 14))
        d.rounded_rectangle(rect, radius=10, fill="white", outline="#8aa0b8", width=2)
        text_center(rect, label, 20, True, fill="#2a4766", spacing=4)
        time_rects.append(rect)

# 箱
box_font = {}
for b in boxes:
    x1, y1, x2, y2 = b["rect"]
    auto = b["kind"] == "autonomous"
    d.rounded_rectangle(b["rect"], radius=16, fill=box_fill(b["kind"]), outline="#666666", width=6 if auto else 2)
    lines = [b["line1"]] + (b["line2"].split("\n") if b["line2"] else [])
    size = fit_size(lines, x2 - x1, y2 - y1)
    box_font[b["id"]] = size
    text_center(b["rect"], "\n".join(lines), size)

    if b["lane"] == "P":
        d.rounded_rectangle((x2 - 42, y1 - 8, x2, y1 + 10), radius=6, fill="#c0392b")
        text_center((x2 - 42, y1 - 8, x2, y1 + 10), "手動", 14, True, fill="white")

# 箱どうしが重ならない
for i, a in enumerate(boxes):
    for c in boxes[i + 1:]:
        assert not overlaps(a["rect"], c["rect"]), f"箱が重なっています: {a['line1']} と {c['line1']}"

# 矢印。始点と終点の箱以外を横切らない。
for a in arrows + varrows:
    (x1, y1), (x2, y2) = a["points"]
    seg = (min(x1, x2), min(y1, y2) - 1, max(x1, x2), max(y1, y2) + 1)
    for b in boxes:
        if b is a["source"] or b is a["target"]:
            continue
        assert not overlaps(seg, b["rect"]), f"矢印が箱を横切ります: {a['label']!r} と {b['line1']}"
    draw_arrow(a["points"], a["kind"], a.get("bidir", False), a.get("dashed", False))

# ラベルは最後に重ねる。矢印の上・矢じりより内側に置き、箱・他のラベルと重ねない。
label_items = []
for a in arrows:
    (x1, yc), (x2, _) = a["points"]
    pos = ((x1 + x2) / 2, yc)
    rect = label_rect(a["label"], pos)[0]
    lo, hi = min(x1, x2), max(x1, x2)
    assert rect[0] >= lo + 16 and rect[2] <= hi - 16, f"ラベルが矢印より長い（矢じりにかかる）: {a['label']!r}"
    assert rect[1] >= rows[a["row"]][0] - 6 and rect[3] <= rows[a["row"]][0] + ROW_H + 6, \
        f"ラベルが行をはみ出します: {a['label']!r}"
    label_items.append((a["label"], pos, rect))
for v in varrows:
    (x, y1), (_, y2) = v["points"]
    pos = (x, (y1 + y2) / 2)
    label_items.append((v["label"], pos, label_rect(v["label"], pos)[0]))
for i, (label, _, rect) in enumerate(label_items):
    for other, _, orect in label_items[i + 1:]:
        assert not overlaps(rect, orect), f"ラベルが重なっています: {label!r} と {other!r}"
    for b in boxes:
        assert not overlaps(rect, b["rect"]), f"ラベルが箱に重なっています: {label!r} と {b['line1']}"
for label, pos, _ in label_items:
    draw_label(label, pos)

png_path = OUTPUT_DIR / "obsidian-swimlane.png"
d.text((W / 2, H - 27), MAINTENANCE, anchor="mm", font=font(21), fill="#172b4d")
img.save(png_path)


# ---- draw.io（同じ絶対配置）------------------------------------------------
def html_value(text):
    return escape(text).replace("\n", "&lt;br&gt;")


def box_style(kind, font_size):
    if kind in ("program", "autonomous"):
        style = (f"rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor={PROGRAM};strokeColor=#5384bf;"
                 f"fontColor=#173858;fontSize={font_size};spacing=6;")
        if kind == "autonomous":
            style = style.replace(f"fillColor={PROGRAM}", f"fillColor={AUTONOMOUS_FILL}") + "strokeWidth=3;"
        return style
    if kind == "storage":
        return (f"rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor={STORAGE};strokeColor=#cc7923;"
                f"fontColor=#6b3b13;fontSize={font_size};spacing=6;")
    return (f"rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor={PERSON};strokeColor=#666666;"
            f"fontColor=#222222;fontSize={font_size};spacing=6;")


def cell(cid, value, style, x, y, w, h, parent="1"):
    return [
        f'        <mxCell id="{cid}" value="{value}" style="{style}" vertex="1" parent="{parent}">',
        f'          <mxGeometry x="{round(x)}" y="{round(y)}" width="{round(w)}" height="{round(h)}" as="geometry" />',
        '        </mxCell>',
    ]


lane_top = HEADER_Y
lane_height = H - 54 - 15 - HEADER_Y
lines = [
    f'<mxfile host="app.diagrams.net" modified="{MODIFIED}" agent="Muse" version="24.0.0">',
    '  <diagram id="obsidian-swimlane" name="Obsidian 周りの時系列">',
    f'    <mxGraphModel dx="1200" dy="800" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{W}" pageHeight="{H}" math="0" shadow="0">',
    '      <root>',
    '        <mxCell id="0" />',
    '        <mxCell id="1" parent="0" />',
]
lines += cell("title", escape(TITLE), "text;html=1;align=center;verticalAlign=middle;fontSize=28;fontStyle=1;fontColor=#172b4d;",
              W/2 - 700, 15, 1400, 55)
legend = ("青=プログラム　オレンジ=ストレージ・ファイル　太枠・濃い塗り=自分で起動（Dagu・Copilot定期実行）　"
          "矢印: 呼ぶ=起動（青）　ファイル・同期=受け渡し（茶）　人=人の操作（灰）　破線=条件外の戻り先")
lines += cell("legend", escape(legend), "text;html=1;align=left;verticalAlign=middle;fontSize=15;fontColor=#333333;",
              LEFT, 82, W - LEFT - 30, 36)
for i, (title, y1, y2) in enumerate(bands):
    lines += cell(f"band{i}", escape(title),
                  f"rounded=1;arcSize=3;html=1;whiteSpace=wrap;align=left;verticalAlign=top;spacingLeft=18;spacingTop=8;"
                  f"fontSize=17;fontStyle=1;fontColor=#1f3550;fillColor={BAND_FILLS[i % 2]};strokeColor=#b8c4d4;",
                  10, y1, W - 20, y2 - y1)
lines += cell("time-head", "時間の目安", "rounded=1;html=1;whiteSpace=wrap;fontSize=16;fontStyle=1;fillColor=#ffffff;strokeColor=#666666;",
              10, HEADER_Y, LEFT - 20, HEADER_H)
time_index = 0
for r, (y_top, si, label) in enumerate(rows):
    if label:
        x1, y1, x2, y2 = time_rects[time_index]
        time_index += 1
        lines += cell(f"time{r}", html_value(label),
                      "rounded=1;html=1;whiteSpace=wrap;fontSize=14;fontStyle=1;fontColor=#2a4766;fillColor=#ffffff;strokeColor=#8aa0b8;",
                      x1, y1, x2 - x1, y2 - y1)
for lid, (name, role, lw, bw, kind) in LANES.items():
    fill = box_fill(kind)
    stroke = {"storage": "#cc7923", "person": "#666666"}.get(kind, "#5384bf")
    value = escape(f"<b>{name}</b><br>{role}".replace("\n", "<br>"))
    lines += cell(f"lane-{lid}", value,
                  f"swimlane;html=1;whiteSpace=wrap;startSize={HEADER_H};fontStyle=0;fontSize=14;fillColor={fill};"
                  f"swimlaneFillColor=none;strokeColor={stroke};fontColor=#172b4d;collapsible=0;",
                  LANE_X[lid], lane_top, lw, lane_height)
for b in boxes:
    x1, y1, x2, y2 = b["rect"]
    value = escape(f"<b>{b['line1']}</b>" + (f"<br>{b['line2']}".replace("\n", "<br>") if b["line2"] else ""))
    font_size = max(10, round(14 * box_font[b["id"]] / 21))
    lines += cell(b["id"], value, box_style(b["kind"], font_size),
                  x1 - LANE_X[b["lane"]], y1 - lane_top, x2 - x1, y2 - y1, parent=f"lane-{b['lane']}")


    if b["lane"] == "P":
        lines += cell("manual-" + b["id"], "手動", "rounded=1;fillColor=#c0392b;strokeColor=none;fontColor=#ffffff;fontSize=11;",
                      x2 - x1 - 42, -8, 42, 18, parent=b["id"])


def frac(point, b):
    x1, y1, x2, y2 = b["rect"]
    return (point[0] - x1) / (x2 - x1), (point[1] - y1) / (y2 - y1)


for a in arrows + varrows:
    color = EDGE_COLORS[a["kind"]]
    style = (f"edgeStyle=none;rounded=0;html=1;endArrow=block;endFill=1;strokeWidth=1.5;strokeColor={color};"
             "fontColor=#253956;fontSize=13;labelBackgroundColor=#ffffff;")
    if a.get("bidir"):
        style += "startArrow=block;startFill=1;"
    if a.get("dashed"):
        style += "dashed=1;"
    attrs = f'edge="1" parent="1" target="{a["target"]["id"]}"'
    nx, ny = frac(a["points"][1], a["target"])
    style += f"entryX={nx:.4g};entryY={ny:.4g};entryDx=0;entryDy=0;"
    if a["source"]:
        attrs += f' source="{a["source"]["id"]}"'
        ex, ey = frac(a["points"][0], a["source"])
        style += f"exitX={ex:.4g};exitY={ey:.4g};exitDx=0;exitDy=0;"
    (sx, sy), (tx, ty) = a["points"]
    lines += [
        f'        <mxCell id="{a["id"]}" value="{html_value(a["label"])}" style="{style}" {attrs}>',
        '          <mxGeometry relative="1" as="geometry">',
        f'            <mxPoint x="{sx}" y="{sy}" as="sourcePoint" />',
        f'            <mxPoint x="{tx}" y="{ty}" as="targetPoint" />',
        '          </mxGeometry>',
        '        </mxCell>',
    ]
lines += [
    f'        <mxCell id="maintenance" value="{escape(MAINTENANCE)}" style="text;html=1;align=center;verticalAlign=middle;fontSize=17;fontColor=#172b4d;" vertex="1" parent="1">',
    f'          <mxGeometry x="0" y="{H - 54}" width="{W}" height="54" as="geometry"/>',
    '        </mxCell>',
]
lines += ['      </root>', '    </mxGraphModel>', '  </diagram>', '</mxfile>', '']

drawio_path = OUTPUT_DIR / "obsidian-swimlane.drawio"
drawio_path.write_text("\n".join(lines), encoding="utf-8")
print(png_path)
print(drawio_path)

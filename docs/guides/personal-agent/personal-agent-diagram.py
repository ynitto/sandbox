"""パーソナルエージェントの構成図（personal-agent.png / personal-agent.drawio）を生成する。"""
from PIL import Image, ImageDraw, ImageFont
from xml.sax.saxutils import escape
import math
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent

W, H = 2420, 1730
BOX_W, BOX_H = 320, 84
REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
STORAGE = "#fff0db"
MANUAL_FILL = "#c0392b"
MODIFIED = "2026-12-27T18:00:00+09:00"

TITLE = "パーソナルエージェント"
AUTONOMOUS = {"dagu-cycle", "dagu-batch", "copilot"}
# 人の設定・操作が要る箱。右上の角に「手動」の印を付ける。
# policy-file は設定コマンド（完了の検査・コマンド・検査・Kiro）を人がウィザードで明示登録するまで動かさないので手動。
MANUAL = {"automate", "sharepoint", "obsidian-app", "dagu-cycle", "dagu-batch", "exports", "copilot", "operator",
          "policy-file"}
MANUAL_MARK = "手動"
LEGEND = "＝人の設定・操作が必要"
LEGEND_POS = (1780, 60)  # 凡例の印の左端と、行の中央

GROUPS = {
    "ms365": ("MS365内", (40, 95, 2340, 170), "#eef6fc", "#7aa7c7"),
    "local": ("ローカルPC", (40, 295, 2340, 1220), "#f7fbf8", "#7ac79a"),
    "gitlab": ("GitLab（別経路）", (40, 1545, 2340, 155), "#fdf0f0", "#c77a7a"),
}

FRAMES = {
    "sync": ("同期フォルダ", (1850, 318, 470, 165)),
    "vault": ("Obsidian Vault", (85, 565, 405, 420)),
    "wiki": ("llm-wiki/", (110, 610, 355, 120)),
    "goalie": ("Goalie", (605, 485, 1200, 620)),
    "hub": ("ハブ C:/work/hub", (1850, 565, 470, 555)),
    "skills": ("スキル", (600, 1340, 935, 145)),
}

SMALL = {"vault-cmd": 200, "proposal": 200, "work": 200, "marking": 115, "harvest": 150, "derivatives": 215, "request": 200}
WIDTHS = {"dagu-cycle": 265, "dagu-batch": 265, "exports": 320,
          "sync-data": 430, "config": 430, "jobs": 430, "run": 250, "batch": 250,
          "job": 230, "policy": 230, "policy-file": 240, "discipline-state": 280,
          "operator": 105, "obsidian-app": 250, "session": 230, "result": 265,
          "wiki-public": 148, "wiki-private": 170, "triage": 130, "curate": 140, "kiro": 170, **SMALL}

def width(box_id):
    return WIDTHS.get(box_id, BOX_W)

def height(box_id):
    return 54 if box_id in SMALL or box_id in {"wiki-public", "wiki-private", "discipline-state"} else BOX_H

BOXES = {
    "teams": ("ms365", "Teams", "通知・クイック承認", 900, 145, "program"),
    "automate": ("ms365", "Power Automate", "許可済みの受付・通知", 1350, 145, "program"),
    "sharepoint": ("ms365", "SharePoint", "同期ライブラリ", 1818, 145, "storage"),
    "obsidian-app": ("local", "Obsidian", "", 235, 350, "program"),
    "operator": ("local", "本人", "", 95, 355, "program"),
    "dagu-batch": ("local", "Dagu: agent-batch", "", 630, 350, "program"),
    "dagu-cycle": ("local", "Dagu: agent-cycle", "", 970, 350, "program"),
    "change-watch": ("local", "change-watch", "", 1500, 350, "program"),
    "sync-data": ("sync", "inbox / proposal-inbox / outbox", "依頼・採否・結果", 1870, 375, "storage"),
    "exports": ("local", "集約マークダウン", "public・private", 105, 460, "storage"),
    "wiki-public": ("wiki", "public", "", 120, 650, "storage"),
    "wiki-private": ("wiki", "private", "実行の確認待ち", 280, 650, "storage"),
    "feed": ("vault", "agent/feed/", "出来事・判断結果", 125, 740, "storage"),
    "today-note": ("vault", "agent/today.md ほか", "ホーム・承認・確認待ち件数", 125, 865, "storage"),
    "batch": ("goalie", "batch", "番の段を 1 件実行", 635, 530, "program"),
    "run": ("goalie", "run", "毎分の巡回", 970, 530, "program"),
    # 箱の見出しはドメインの責任、2 行目に実際のコマンド名を小さく書く（段名・箱の ID は内部名のまま）。
    "marking": ("goalie", "印付け", "posts mark", 620, 645, "program"),
    "harvest": ("goalie", "候補収集", "posts harvest", 620, 716, "program"),
    "triage": ("goalie", "振り分け→まとめ", "feed_triage\nknowledge digest", 775, 640, "program"),
    "curate": ("goalie", "ナレッジ整理 既定ON", "knowledge curate\naudit 15分ごと\nOFFでも撤回", 910, 640, "program"),
    "derivatives": ("goalie", "出典照合・毎分継続", "system derivatives", 1350, 597, "program"),
    "kiro": ("local", "Kiro CLI", "設定した工程のみ", 1220, 1120, "program"),
    "work": ("goalie", "work", "継続案件", 1230, 665, "program"),
    "vault-cmd": ("goalie", "vault", "入出力・投影", 660, 865, "program"),
    "proposal": ("goalie", "proposal", "判断・提案", 1000, 865, "program"),
    "request": ("goalie", "request", "承認済みの依頼", 1310, 865, "program"),
    "job": ("goalie", "job", "実行・結果", 1550, 850, "program"),
    "policy": ("goalie", "policy", "権限・作法", 1550, 1000, "program"),
    "config": ("hub", ".goalie/", "config・ledger・queue・中核", 1870, 620, "storage"),
    "policy-file": ("hub", "policy.json", "権限・例外登録の可否", 1870, 1000, "storage"),
    # 受け箱は承認台帳（検査の承認・設定コマンドの登録）と依存一式の固定コピーも持つ。起動は同じ排他の中で照合してから。
    "jobs": ("hub", ".copilot-jobs/", "依頼・結果・承認台帳（例外登録）", 1870, 850, "storage"),
    "copilot": ("local", "GitHub Copilot 定期実行", "", 1000, 1220, "program"),
    "session": ("local", "Copilot 作業先", ".github/hooks/goalie.json", 1450, 1220, "program"),
    "knowledge": ("skills", "ナレッジ系スキル", "persona / ltm / wiki", 630, 1382, "program"),
    "other-skills": ("skills", "業務・補助スキル", "statemachine-use 等", 1100, 1382, "program"),
    "discipline-state": ("local", "Goalie 状態領域", "作法設定・job印・台帳", 1870, 1133, "storage"),
    "result": ("local", "成果物", "C:/work/artifacts", 1950, 1220, "storage"),
    "gitlab-box": ("gitlab", "Issue・MR・CI", "", 1800, 1585, "storage"),
}
# No duplicated command boxes. Arrows from run show its supported calls, not order.
EDGES = [
    ("e-teams-automate", "teams", "automate", "", [(1220,187),(1350,187)], None, True),
    ("e-automate-sharepoint", "automate", "sharepoint", "通知・承認", [(1670,187),(1818,187)], (1744,161), True),
    ("e-sharepoint-sync", "sharepoint", "sync", "同期", [(1978,229),(1978,318)], (1978,272), True),
    ("e-person", "operator", "obsidian-app", "", [(200,392),(235,392)], None, False),
    ("e-app-vault", "obsidian-app", "vault", "", [(240,434),(240,445),(72,445),(72,580),(85,580)],None, True),
    ("e-batch-batch", "dagu-batch", "batch", "", [(760,434),(760,530)], None, False),
    ("e-cycle-run", "dagu-cycle", "run", "", [(1095,434),(1095,530)], None, False),
    ("e-cycle-watch", "dagu-cycle", "change-watch", "", [(1235,392),(1500,392)], None, False),
    ("e-sync-watch", "sync-data", "change-watch", "", [(1870,392),(1820,392)], None, False),
    ("e-watch-job", "change-watch", "job", "run", [(1655,434),(1655,850)],(1684,490), False),
    ("e-batch-marking", "batch", "marking", "", [(675,614),(675,645)], None, False),
    ("e-run-vault", "run", "vault-cmd", "", [(1060,614),(1060,812),(760,812),(760,865)], None, False),
    ("e-batch-triage", "batch", "triage", "", [(810,614),(810,640)], None, False),
    ("e-batch-harvest", "batch", "harvest", "", [(753,614),(753,716)], None, False),
    ("e-run-derivatives", "run", "derivatives", "", [(1220,605),(1350,605)], None, False),
    ("e-batch-derivatives", "batch", "derivatives", "", [(865,530),(865,506),(1450,506),(1450,597)], None, False),
    ("e-job-kiro", "job", "kiro", "", [(1550,925),(1430,925),(1430,1080),(1340,1080),(1340,1120)], None, False),
    ("e-batch-curate", "batch", "curate", "", [(885,580),(940,580),(940,640)], None, False),
    ("e-md-triage", "exports", "triage", "", [(425,490),(595,490),(595,631),(880,631),(880,640)], None, False),
    ("e-digest-wiki", "triage", "wiki", "", [(820,724),(820,778),(455,778),(455,730)], None, False),
    ("e-curate-wiki", "curate", "wiki", "", [(970,724),(970,795),(480,795),(480,720),(465,720)], None, True),
    ("e-run-proposal", "run", "proposal", "", [(1100,614),(1100,865)], None, False),
    ("e-run-work", "run", "work", "", [(1220,580),(1330,580),(1330,665)], None, False),
    ("e-work-job", "work", "job", "run", [(1430,692),(1490,692),(1490,810),(1560,810),(1560,850)], (1520,786), False),
    ("e-work-proposal", "work", "proposal", "候補・採択", [(1300,719),(1300,750),(1160,750),(1160,865)], (1230,770), True),
    ("e-run-job", "run", "job", "", [(1220,550),(1580,550),(1580,830),(1630,830),(1630,850)], None, False),
    ("e-raw-marking", "exports", "marking", "", [(425,510),(580,510),(580,675),(620,675)], None, False),
    ("e-md-vault", "exports", "vault-cmd", "", [(425,530),(550,530),(550,850),(700,850),(700,865)], None, False),
    ("e-feed-vault", "feed", "vault-cmd", "", [(445,805),(520,805),(520,877),(660,877)], None, True),
    ("e-today-vault", "today-note", "vault-cmd", "確認・OK", [(445,908),(660,908)], (515,927), True),
    ("e-vault-proposal", "vault-cmd", "proposal", "", [(860,892),(1000,892)], None, False),
    ("e-proposal-request", "proposal", "request", "採択", [(1200,892),(1310,892)], (1255,875), False),
    ("e-vault-request", "vault-cmd", "request", "", [(760,919),(760,945),(1410,945),(1410,919)], None, False),
    ("e-request-job", "request", "job", "", [(1510,892),(1550,892)], None, False),
    ("e-job-box", "job", "jobs", "", [(1780,892),(1870,892)], None, True),
    ("e-hub-state", "goalie", "config", "", [(1805,662),(1870,662)], None, True),
    ("e-sync-proposals", "sync-data", "goalie", "採否", [(1870,448),(1840,448),(1840,474),(1790,474),(1790,485)], (1840,474), True),
    ("e-job-sync", "job", "sync-data", "結果", [(1755,850),(1755,520),(2080,520),(2080,459)], (1840,520), False),
    ("e-copilot-job", "copilot", "job", "next / report", [(1160,1220),(1160,965),(1555,965),(1555,934)], (1160,1030), False),
    ("e-copilot-session", "copilot", "session", "", [(1320,1262),(1450,1262)], None, False),
    ("e-session-finish", "session", "job", "start / step / report", [(1500,1220),(1500,985),(1580,985),(1580,934)], (1500,1150), False),
    ("e-session-policy", "session", "policy", "hook", [(1650,1220),(1650,1084)], (1684,1115), False),
    ("e-policy-file", "policy-file", "policy", "", [(1870,1042),(1780,1042)], None, False),
    ("e-session-skills", "session", "skills", "", [(1470,1304),(1470,1340)], None, False),
    ("e-policy-discipline", "policy", "discipline-state", "", [(1780,1070),(1825,1070),(1825,1160),(1870,1160)], None, True),
    ("e-knowledge-wiki", "knowledge", "wiki", "ltm / wiki", [(630,1424),(72,1424),(72,670),(110,670)], (350,1405), True),
    ("e-session-result", "session", "result", "", [(1680,1262),(1950,1262)], None, False),
    ("e-session-gitlab", "session", "gitlab-box", "", [(1680,1290),(1910,1290),(1910,1585)], None, False),
]
INTERNAL_FLOW = []
# 配置上どうしても交わる矢印の組（先の矢印が後の矢印を跨ぐ。PNG は跨ぎの弧、draw.io は jumpStyle で描く）。
# Goalie のまとめから Vault 内の llm-wiki/ へは、集約マークダウンから vault への線を必ず跨ぐ。
CROSSINGS = [("e-job-kiro", "e-copilot-job"), ("e-run-derivatives", "e-run-work"), ("e-batch-derivatives", "e-cycle-run"), ("e-batch-derivatives", "e-run-job"),
             ("e-curate-wiki", "e-md-vault"), ("e-curate-wiki", "e-digest-wiki"),
             ("e-md-triage", "e-batch-harvest"), ("e-digest-wiki", "e-md-vault"), ("e-md-triage", "e-batch-marking"), ("e-md-triage", "e-batch-triage")]

MAINTENANCE = "導入・更新：install.py（リポジトリ）　｜　設定・旧経路の点検：goalie system setup　｜　診断：system doctor / drift　｜　候補収集 6・13・20 時、04:30 棚卸し開始　｜　まとめ（knowledge digest）は振り分けに追随"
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

def fit_size(lines, width, height, size=23, spacing=7):
    """箱に収まるまで文字を小さくする。"""
    while size > 14:
        widths, _, total = text_size(lines, size, spacing)
        if max(widths) <= width - 18 and total <= height - 12:
            break
        size -= 1
    return size

def text_center(box, text, size=24, bold=False, fill="#222222", spacing=7):
    x1, y1, x2, y2 = box
    f = font(size, bold)
    lines = text.split("\n")
    widths, heights, total = text_size(lines, size, spacing, bold)
    y = (y1 + y2 - total) / 2
    for line, w, h in zip(lines, widths, heights):
        top = d.textbbox((0, 0), line, font=f)[1]
        d.text(((x1 + x2 - w) / 2, y - top), line, font=f, fill=fill)
        y += h + spacing

def arrowhead(start, end, color="#555555"):
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    for offset in (2.65, -2.65):
        tip = (end[0] + 16 * math.cos(angle + offset), end[1] + 16 * math.sin(angle + offset))
        d.line([end, tip], fill=color, width=3)

def edge_color(source, target):
    if {source, target} == {"work", "proposal"} or source in (FRAMES.keys() - {"skills"}) or target in (FRAMES.keys() - {"skills"}) or any(BOXES.get(node, (None,)*6)[5] == "storage" for node in (source, target)):
        return "#a66b2b"
    return "#285fa0"

def draw_arrow(points, bidirectional=False, color="#555555"):
    d.line(points, fill=color, width=3, joint="curve")
    arrowhead(points[-2], points[-1], color)
    if bidirectional:
        arrowhead(points[1], points[0], color)

def label_rect(label, label_pos):
    b = d.multiline_textbbox((0, 0), label, font=font(20), spacing=4, align="center")
    w, h = b[2] - b[0], b[3] - b[1]
    x, y = label_pos
    return (x - w/2 - 7, y - h/2 - 5, x + w/2 + 7, y + h/2 + 7), b

def draw_label(label, label_pos):
    rect, b = label_rect(label, label_pos)
    d.rounded_rectangle(rect, radius=8, fill="white")
    d.multiline_text((rect[0] + 7 - b[0], rect[1] + 5 - b[1]), label, font=font(20), fill="#333333",
                     spacing=4, align="center")

def badge_rect(box_id):
    """「手動」の印の位置。箱の右上の角に、枠線をまたいで置く。"""
    _, _, _, x, y, _ = BOXES[box_id]
    right = x + width(box_id) - 10
    return (right - 58, y - 15, right, y + 15)

def draw_badge(rect):
    d.rounded_rectangle(rect, radius=10, fill=MANUAL_FILL)
    text_center(rect, MANUAL_MARK, 20, True, fill="white")

def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

def check_routes():
    from itertools import combinations
    pieces = [(eid, a, b, points[0], points[-1])
              for eid, _, _, _, points, _, _ in EDGES
              for a, b in zip(points, points[1:])]
    for (left, a, b, first_a, last_a), (right, c, d, first_b, last_b) in combinations(pieces, 2):
        if left == right:
            continue
        horizontal_a, horizontal_b = a[1] == b[1], c[1] == d[1]
        if horizontal_a == horizontal_b:
            axis = 0 if horizontal_a else 1
            other = 1 - axis
            lo = max(min(a[axis], b[axis]), min(c[axis], d[axis]))
            hi = min(max(a[axis], b[axis]), max(c[axis], d[axis]))
            assert a[other] != c[other] or lo >= hi, f"矢印が重なっています: {left} と {right}"
        else:
            if not horizontal_a:
                a, b, c, d = c, d, a, b
            x, y = c[0], a[1]
            if min(a[0], b[0]) <= x <= max(a[0], b[0]) and min(c[1], d[1]) <= y <= max(c[1], d[1]):
                if {left, right} in [set(pair) for pair in CROSSINGS]:
                    continue
                point = (x, y)
                assert point in (first_a, last_a) and point in (first_b, last_b), f"矢印が交差しています: {left} と {right}"


def check_new_elements():
    """箱・線・ラベル・手動の印・枠の見出しが、互いに重ならないことを確かめる。"""
    boxes = {bid: (x, y, x + width(bid), y + height(bid)) for bid, (_, _, _, x, y, _) in BOXES.items()}
    labels = {eid: label_rect(label, pos)[0] for eid, _, _, label, _, pos, _ in EDGES if label and pos}
    marks = {f"{bid} の手動の印": badge_rect(bid) for bid in MANUAL}
    for fid, (label, (x, y, _, _)) in FRAMES.items():
        marks[f"{fid} の見出し"] = (x + 18, y + 8, x + 18 + d.textlength(label, font=font(22, True)), y + 36)
    for bid, rect in boxes.items():
        for other, other_rect in boxes.items():
            assert other == bid or not overlaps(rect, other_rect), f"箱が重なっています: {bid} と {other}"
        for name, mark in marks.items():
            assert name == f"{bid} の手動の印" or not overlaps(rect, mark), f"箱が重なっています: {bid} と {name}"
        parent = BOXES[bid][0]
        x, y, w, h = (FRAMES[parent] if parent in FRAMES else GROUPS[parent])[1]
        assert x < rect[0] and y < rect[1] and rect[2] < x + w and rect[3] < y + h, f"箱がグループの外です: {bid}"
    for eid, rect in labels.items():
        for name, other_rect in [*boxes.items(), *marks.items()]:
            assert not overlaps(rect, other_rect), f"ラベルが重なっています: {eid} と {name}"
        for other, other_rect in labels.items():
            assert other == eid or not overlaps(rect, other_rect), f"ラベルが重なっています: {eid} と {other}"
    for eid, source, target, _, points, _, _ in EDGES:
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            line = (min(x1, x2) - 1, min(y1, y2) - 1, max(x1, x2) + 1, max(y1, y2) + 1)
            for bid, rect in boxes.items():
                assert bid in (source, target) or not overlaps(line, rect), f"線が箱を横切ります: {eid} と {bid}"
            for name, mark in marks.items():
                assert not overlaps(line, mark), f"線が重なっています: {eid} と {name}"
            for other, rect in labels.items():
                assert other == eid or not overlaps(line, rect), f"線がラベルを横切ります: {eid} と {other}"

text_center((W/2 - 300, 15, W/2 + 300, 80), TITLE, 36, True)
draw_badge((LEGEND_POS[0], LEGEND_POS[1] - 15, LEGEND_POS[0] + 58, LEGEND_POS[1] + 15))
d.text((LEGEND_POS[0] + 64, LEGEND_POS[1]), LEGEND, font=font(22), fill="#333333", anchor="lm")
d.text((55, 55), "青：呼び出し", font=font(22), fill="#285fa0")
d.text((210, 55), "茶：データ", font=font(22), fill="#a66b2b")
for label, (x, y, w, h), fill, outline in GROUPS.values():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 14), label, font=font(27, True), fill="#333333")
for fid, (label, (x, y, w, h)) in FRAMES.items():
    d.rounded_rectangle((x, y, x + w, y + h), radius=16, fill=STORAGE if fid == "wiki" else PROGRAM if fid == "skills" else "white",
                        outline="#cc7923" if fid == "wiki" else "#b9a78c", width=2)
    d.text((x + 18, y + 6), label, font=font(22, True), fill="#6b3b13")

box_font = {}
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    fill = "#f2f7fe" if bid in SMALL else AUTONOMOUS_FILL if bid in AUTONOMOUS else PROGRAM if kind == "program" else STORAGE
    if bid in {"wiki-public", "wiki-private"}:
        fill = "#fffaf2"
    bw, bh = width(bid), height(bid)
    d.rounded_rectangle((x, y, x + bw, y + bh), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    lines = [line1] + line2.splitlines()
    spacing = 3 if len(lines) > 2 else 7
    size = fit_size(lines, bw, bh, size=13 if bid == "curate" else 23, spacing=spacing)
    box_font[bid] = size
    text_center((x, y, x + bw, y + bh), "\n".join(lines), size, spacing=spacing)
    if bid in MANUAL:
        draw_badge(badge_rect(bid))

# 線を先に全部描き、ラベルを最後に重ねる（ラベルが他の線に隠れないように）。
check_new_elements()
check_routes()
for eid, source, target, label, points, label_pos, bidirectional in EDGES:
    draw_arrow(points, bidirectional, edge_color(source,target))


def draw_jump(eid, other):
    """跨ぐ側の線を交点の前後で切り、半円で跨がせる。"""
    edges = {e[0]: e for e in EDGES}
    for a, b in zip(edges[eid][4], edges[eid][4][1:]):
        for c, e in zip(edges[other][4], edges[other][4][1:]):
            if (a[0] == b[0]) == (c[0] == e[0]):
                continue
            vertical = a[0] == b[0]
            x, y = (a[0], c[1]) if vertical else (c[0], a[1])
            if (min(a[0], b[0]) <= x <= max(a[0], b[0]) and min(a[1], b[1]) <= y <= max(a[1], b[1])
                    and min(c[0], e[0]) <= x <= max(c[0], e[0]) and min(c[1], e[1]) <= y <= max(c[1], e[1])):
                r = 11
                mine, theirs = edge_color(*edges[eid][1:3]), edge_color(*edges[other][1:3])
                if vertical:
                    d.line([(x, y - r), (x, y + r)], fill="white", width=7)
                    d.line([(x - r - 2, y), (x + r + 2, y)], fill=theirs, width=3)
                    d.arc((x - r, y - r, x + r, y + r), -90, 90, fill=mine, width=3)
                else:
                    d.line([(x - r, y), (x + r, y)], fill="white", width=7)
                    d.line([(x, y - r - 2), (x, y + r + 2)], fill=theirs, width=3)
                    d.arc((x - r, y - r, x + r, y + r), 180, 360, fill=mine, width=3)
                return
    raise AssertionError(f"交わっていません: {eid} と {other}")


for eid, other in CROSSINGS:
    draw_jump(eid, other)
for _, _, _, label, points, label_pos, bidirectional in EDGES:
    if label and label_pos:
        draw_label(label, label_pos)

for i, line in enumerate(INTERNAL_FLOW):
    d.text((645, 1139 + 25 * i), line, font=font(22), fill="#173858")

png_path = OUTPUT_DIR / "personal-agent.png"
d.text((W / 2, H - 27), MAINTENANCE, anchor="mm", font=font(21), fill="#172b4d")
img.save(png_path)

# draw.io, using the same absolute layout.
def frac(point, node_id):
    """箱か枠の中での、線の端の相対位置。"""
    if node_id in FRAMES:
        x, y, w, h = FRAMES[node_id][1]
    else:
        x, y = BOXES[node_id][3:5]
        w, h = width(node_id), height(node_id)
    return (point[0] - x) / w, (point[1] - y) / h

def label_fraction(points, label_pos):
    if not label_pos:
        return 0
    total = sum(math.hypot(b[0]-a[0], b[1]-a[1]) for a, b in zip(points, points[1:]))
    best = (float("inf"), 0)
    walked = 0
    for a, b in zip(points, points[1:]):
        seg = math.hypot(b[0]-a[0], b[1]-a[1])
        if seg:
            t = max(0, min(1, ((label_pos[0]-a[0])*(b[0]-a[0]) + (label_pos[1]-a[1])*(b[1]-a[1])) / (seg*seg)))
            px, py = a[0] + t*(b[0]-a[0]), a[1] + t*(b[1]-a[1])
            dist = math.hypot(label_pos[0]-px, label_pos[1]-py)
            if dist < best[0]:
                best = (dist, (walked + t*seg) / total)
        walked += seg
    return round(2 * best[1] - 1, 3)

def html_value(text):
    return escape(text).replace("\n", "&lt;br&gt;")

lines = [
    f'<mxfile host="app.diagrams.net" modified="{MODIFIED}" agent="Muse" version="24.0.0">',
    '  <diagram id="personal-agent" name="パーソナルエージェント">',
    f'    <mxGraphModel dx="1200" dy="800" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{W}" pageHeight="{H}" math="0" shadow="0">',
    '      <root>',
    '        <mxCell id="0" />',
    '        <mxCell id="1" parent="0" />',
    '        <mxCell id="colors" value="青：呼び出し　茶：データ" style="text;html=1;align=left;verticalAlign=middle;fontSize=15;" vertex="1" parent="1"><mxGeometry x="55" y="35" width="320" height="40" as="geometry" /></mxCell>',
    '        <mxCell id="title" value="パーソナルエージェント" style="text;html=1;align=center;verticalAlign=middle;fontSize=30;fontStyle=1;fontColor=#172b4d;" vertex="1" parent="1">',
    f'          <mxGeometry x="{W//2 - 300}" y="15" width="600" height="65" as="geometry" />',
    '        </mxCell>',
    f'        <mxCell id="legend" value="［{MANUAL_MARK}］{escape(LEGEND)}" style="text;html=1;align=right;verticalAlign=middle;fontSize=15;fontColor=#172b4d;" vertex="1" parent="1">',
    f'          <mxGeometry x="{LEGEND_POS[0]}" y="{LEGEND_POS[1] - 20}" width="{W - 40 - LEGEND_POS[0]}" height="40" as="geometry" />',
    '        </mxCell>',
]
for gid, (label, (x, y, w, h), fill, _) in GROUPS.items():
    lines += [
        f'        <mxCell id="{gid}" value="{escape(label)}" style="swimlane;html=1;startSize=42;rounded=1;arcSize=12;fontStyle=1;fontSize=19;align=left;spacingLeft=18;fillColor={fill};swimlaneFillColor={fill};strokeColor=#a4b2c4;fontColor=#172b4d;collapsible=0;" vertex="1" parent="1">',
        f'          <mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry" />',
        '        </mxCell>',
    ]
for fid, (label, (x, y, w, h)) in FRAMES.items():
    parent = "vault" if fid == "wiki" else "local"
    frame_fill = STORAGE if fid == "wiki" else PROGRAM if fid == "skills" else "#ffffff"
    frame_stroke = "#cc7923" if fid == "wiki" else "#b9a78c"
    gx, gy = (FRAMES[parent] if parent in FRAMES else GROUPS[parent])[1][:2]
    lines += [
        f'        <mxCell id="{fid}" value="{escape(label)}" style="rounded=1;absoluteArcSize=1;arcSize=24;html=1;fillColor={frame_fill};strokeColor={frame_stroke};fontColor=#6b3b13;fontStyle=1;fontSize=15;align=left;verticalAlign=top;spacingLeft=12;spacingTop=4;" vertex="1" parent="{parent}">',
        f'          <mxGeometry x="{x-gx}" y="{y-gy}" width="{w}" height="{h}" as="geometry" />',
        '        </mxCell>',
    ]
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    gx, gy = (FRAMES[parent] if parent in FRAMES else GROUPS[parent])[1][:2]
    font_size = max(10, round(14 * box_font[bid] / 23))
    if kind == "program":
        style = f"rounded=1;absoluteArcSize=1;arcSize=24;whiteSpace=wrap;html=1;fillColor=#e5f0ff;strokeColor=#5384bf;fontColor=#173858;fontSize={font_size};spacing=7;"
    else:
        style = f"rounded=1;absoluteArcSize=1;arcSize=24;whiteSpace=wrap;html=1;fillColor=#fff0db;strokeColor=#cc7923;fontColor=#6b3b13;fontSize={font_size};spacing=7;"
    if bid in {"wiki-public", "wiki-private"}:
        style = style.replace("fillColor=#fff0db", "fillColor=#fffaf2")
    if bid in AUTONOMOUS:
        style = style.replace("fillColor=#e5f0ff", "fillColor=#a9c8f5") + "strokeWidth=3;"
    if bid in SMALL:
        style = style.replace("fillColor=#e5f0ff", "fillColor=#f2f7fe")
    mark = f"［{MANUAL_MARK}］" if bid in MANUAL else ""
    value = escape((f"<b>{line1}{mark}</b>" + (f"<br>{line2}" if line2 else "")).replace("\n", "<br>"))
    lines += [
        f'        <mxCell id="{bid}" value="{value}" style="{style}" vertex="1" parent="{parent}">',
        f'          <mxGeometry x="{x-gx}" y="{y-gy}" width="{width(bid)}" height="{height(bid)}" as="geometry" />',
        '        </mxCell>',
    ]
for i, line in enumerate(INTERNAL_FLOW):
    lines.extend((
        f'        <mxCell id="flow-{i}" value="{escape(line)}" style="text;html=1;align=left;fontSize=16;" vertex="1" parent="goalie">',
        f'          <mxGeometry x="35" y="{588 + 25 * i}" width="980" height="27" as="geometry" />',
        '        </mxCell>',
    ))
for eid, source, target, label, points, label_pos, bidirectional in EDGES:
    ex, ey = frac(points[0], source)
    nx, ny = frac(points[-1], target)
    style = (
        "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=block;endFill=1;"
        f"strokeWidth=1.5;strokeColor={edge_color(source,target)};fontColor=#253956;fontSize=13;"
        f"labelBackgroundColor=#ffffff;exitX={ex:.6g};exitY={ey:.6g};entryX={nx:.6g};entryY={ny:.6g};jumpStyle=arc;"
    )
    if bidirectional:
        style += "startArrow=block;startFill=1;"
    lines.append(
        f'        <mxCell id="{eid}" value="{html_value(label)}" style="{style}" edge="1" parent="1" source="{source}" target="{target}">'
    )
    lines.append(f'          <mxGeometry relative="1" x="{label_fraction(points, label_pos)}" as="geometry">')
    if len(points) > 2:
        lines.append('            <Array as="points">')
        for px, py in points[1:-1]:
            lines.append(f'              <mxPoint x="{px}" y="{py}" />')
        lines.append('            </Array>')
    lines += ['          </mxGeometry>', '        </mxCell>']
lines += [
    f'        <mxCell id="maintenance" value="{escape(MAINTENANCE)}" style="text;html=1;align=center;verticalAlign=middle;fontSize=17;fontColor=#172b4d;" vertex="1" parent="1">',
    f'          <mxGeometry x="0" y="{H - 54}" width="{W}" height="54" as="geometry"/>',
    '        </mxCell>',
]
lines += ['      </root>', '    </mxGraphModel>', '  </diagram>', '</mxfile>', '']

drawio_path = OUTPUT_DIR / "personal-agent.drawio"
drawio_path.write_text("\n".join(lines), encoding="utf-8")
print(png_path)
print(drawio_path)

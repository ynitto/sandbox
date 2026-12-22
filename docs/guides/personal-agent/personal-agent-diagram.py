"""パーソナルエージェントの構成図（personal-agent.png / personal-agent.drawio）を生成する。"""
from PIL import Image, ImageDraw, ImageFont
from xml.sax.saxutils import escape
import math
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent

W, H = 2420, 1690
BOX_W, BOX_H = 320, 84
REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
STORAGE = "#fff0db"
MANUAL_FILL = "#c0392b"
MODIFIED = "2026-12-22T07:17:00+09:00"

TITLE = "パーソナルエージェント"
AUTONOMOUS = {"dagu-cycle", "dagu-batch", "copilot"}
# 人の設定・操作が要る箱。右上の角に「手動」の印を付ける。
MANUAL = {"automate", "sharepoint", "obsidian-app", "dagu-cycle", "dagu-batch", "exports", "copilot", "operator"}
MANUAL_MARK = "手動"
LEGEND = "＝人の設定・操作が必要。印なしはウィザード/自動"
LEGEND_POS = (1780, 60)  # 凡例の印の左端と、行の中央

GROUPS = {
    "ms365": ("MS365内", (40, 95, 2340, 170), "#eef6fc", "#7aa7c7"),
    "local": ("ローカルPC", (40, 295, 2340, 1160), "#f7fbf8", "#7ac79a"),
    "gitlab": ("GitLab", (40, 1485, 2340, 170), "#fdf0f0", "#c77a7a"),
}

# 同じ親フォルダの箱を囲む細い枠（すべてローカルPCの中）。箱の名前は枠からの相対パス。
FRAMES = {
    "sync": ("同期フォルダ（Power Automate の往復）", (1594, 318, 766, 165)),
    "vault": ("Obsidian Vault", (87, 570, 413, 704)),
    "goalie": ("Goalie", (610, 550, 1040, 697)),
    "hub": ("ハブ C:/work/hub", (1740, 565, 589, 567)),
}

SMALL = {
    "vault-import": 250, "proposals": 250, "cycle": 250,
    "job-sync": 250, "vault-export": 250,
    "intake": 172, "harvest": 172, "today-sync": 172, "request": 172, "proposal": 172,
}

WIDTHS = {"dagu-cycle": 278, "dagu-batch": 278, "exports": 380,
          "sync-inbox": 220, "sync-proposal": 220, "sync-outbox": 220,
          "config": 480, "ledger": 480, "jobs": 480, "today-ledger": 480,
          "run": 280, "batch": 280, "operator": 105, "job": 280, **SMALL}

def width(box_id):
    return WIDTHS.get(box_id, BOX_W)

def height(box_id):
    return 46 if box_id in SMALL else BOX_H

BOXES = {
    "teams": ("ms365", "Teams", "通知・クイック承認", 900, 145, "program"),
    "automate": ("ms365", "Power Automate", "許可済みの受付・通知", 1350, 145, "program"),
    "sharepoint": ("ms365", "SharePoint", "同期ライブラリ", 1818, 145, "storage"),
    "obsidian-app": ("local", "Obsidianアプリ", "読む・採否・依頼文を確認してOK", 125, 375, "program"),
    "change-watch": ("local", "change-watch", "", 955, 375, "program"),
    "dagu-cycle": ("local", "Dagu: agent-cycle", "", 630, 375, "program"),
    "dagu-batch": ("local", "Dagu: agent-batch", "", 1285, 375, "program"),
    "sync-inbox": ("local", "inbox/", "依頼JSON", 1612, 375, "storage"),
    "sync-proposal": ("local", "proposal-inbox/", "判定JSON", 1868, 375, "storage"),
    "sync-outbox": ("local", "outbox/", "結果JSON", 2124, 375, "storage"),
    "agent-notes": ("vault", "agent/", "フィード・提案・依頼・相談", 125, 640, "storage"),
    "intake-data": ("vault", "inbox/", "情報インテークの設定先", 125, 890, "storage"),
    "today-note": ("vault", "agent/today.md", "ホーム・候補・OK・結果", 125, 1040, "storage"),
    "wiki": ("vault", "llm-wiki/", "許可済みの原文・ナレッジ", 125, 1160, "storage"),
    "run": ("goalie", "run", "", 645, 625, "program"),
    "vault-import": ("goalie", "vault import", "", 660, 733, "program"),
    "proposals": ("goalie", "proposal 入出力", "", 660, 800, "program"),
    "cycle": ("goalie", "work cycle", "", 660, 867, "program"),
    "job-sync": ("goalie", "job route-sync・結果回収", "", 660, 934, "program"),
    "vault-export": ("goalie", "vault export", "", 660, 1001, "program"),
    "batch": ("goalie", "batch", "", 1150, 625, "program"),
    "intake": ("goalie", "intake", "", 985, 817, "program"),
    "harvest": ("goalie", "intake harvest", "", 1204, 817, "program"),
    "today-sync": ("goalie", "vault today-sync", "", 1423, 817, "program"),
    "proposal": ("goalie", "proposal", "", 1204, 924, "program"),
    "request": ("goalie", "request", "", 1423, 924, "program"),
    "job": ("goalie", "job / runner.py", "", 1325, 1040, "program"),
    "config": ("hub", ".goalie/config/goalie.json", "設定と実行タイミング", 1790, 640, "storage"),
    "ledger": ("hub", ".goalie/", "フィード・採否・処理の記録", 1790, 775, "storage"),
    "jobs": ("hub", ".copilot-jobs/", "依頼・結果・振り先", 1790, 890, "storage"),
    "today-ledger": ("hub", ".goalie/today-pilot/", "承認した版と作業の記録", 1790, 1020, "storage"),
    "copilot": ("local", "GitHub Copilot 定期実行", "", 1790, 1185, "program"),
    "session": ("local", "Copilot 作業先", "", 1325, 1330, "program"),
    "artifacts": ("local", "成果物フォルダ", "C:/work/artifacts", 2030, 1185, "storage"),
    "exports": ("local", "Teams・メールの書き出し", "許可済みの生データ（読むだけ）", 105, 1330, "storage"),
    "operator": ("local", "本人", "", 490, 375, "program"),
    "knowledge": ("local", "ナレッジ系スキル", "検索・記録", 645, 1330, "program"),
    "gitlab-box": ("gitlab", "Issue・MR・CI", "開発成果（別経路）", 1790, 1535, "storage"),
}
# 右側の成果物ボックスは Copilot 実行ボックスと分ける。
BOXES["artifacts"] = ("local", "成果物", "C:/work/artifacts", 2140, 1185, "storage")
WIDTHS["artifacts"] = 210

# 矢印は主経路だけ。内部の呼び分けは箱の下の帯で読む。
EDGES = [
    ("e-teams-automate", "teams", "automate", "通知・承認", [(1220,187),(1350,187)], (1285,161), True),
    ("e-automate-sharepoint", "automate", "sharepoint", "依頼・結果", [(1670,187),(1818,187)], (1744,161), True),
    ("e-sharepoint-sync", "sharepoint", "sync", "同期", [(1978,229),(1978,318)], (1978,272), True),
    ("e-app-vault", "obsidian-app", "vault", "閲覧・判定", [(285,459),(285,570)], (285,514), True),
    ("e-dagu-receive", "dagu-cycle", "change-watch", "", [(908,417),(955,417)], None, False),
    ("e-inbox-receive", "sync-inbox", "change-watch", "", [(1722,375),(1722,356),(1115,356),(1115,375)], None, False),
    ("e-dagu-run", "dagu-cycle", "run", "", [(785,459),(785,625)], None, False),
    ("e-change-watch-job", "change-watch", "job", "job run", [(962,459),(962,1017),(1465,1017),(1465,1040)], (1100,1017), False),
    ("e-dagu-batch", "dagu-batch", "batch", "", [(1305,459),(1305,625)], None, False),
    ("e-run-import", "run", "vault-import", "", [(785,709),(785,733)], None, False),
    ("e-import-proposals", "vault-import", "proposals", "", [(785,779),(785,800)], None, False),
    ("e-proposals-cycle", "proposals", "cycle", "", [(785,846),(785,867)], None, False),
    ("e-cycle-job", "cycle", "job-sync", "", [(785,913),(785,934)], None, False),
    ("e-job-export", "job-sync", "vault-export", "", [(785,980),(785,1001)], None, False),
    ("e-batch-intake", "batch", "intake", "", [(1195,709),(1195,760),(1071,760),(1071,817)], None, False),
    ("e-batch-harvest", "batch", "harvest", "", [(1290,709),(1290,817)], None, False),
    ("e-export-today", "vault-export", "today-sync", "", [(910,1024),(920,1024),(920,793),(1509,793),(1509,817)], None, False),
    ("e-raw-intake", "exports", "intake", "", [(485,1350),(490,1350),(490,1280),(470,1280),(470,857),(985,857)], None, False),
    ("e-intake-inbox", "intake", "intake-data", "共通形式", [(985,845),(948,845),(948,920),(445,920)], (530,933), False),
    ("e-inbox-feed", "intake-data", "vault-import", "", [(445,905),(574,905),(574,769),(660,769)], None, False),
    ("e-vault-import", "agent-notes", "vault-import", "読む", [(445,672),(630,672),(630,756),(660,756)], (530,651), False),
    ("e-vault-export", "vault-export", "agent-notes", "書く", [(660,1024),(602,1024),(602,698),(445,698)], (547,698), False),
    ("e-operator-app", "operator", "obsidian-app", "", [(490,417),(445,417)], None, False),
    ("e-app-today", "obsidian-app", "today-note", "", [(125,417),(65,417),(65,1082),(125,1082)], None, False),
    ("e-today-proposal", "today-sync", "proposal", "", [(1450,863),(1450,904),(1290,904),(1290,924)], None, False),
    ("e-today-request", "today-sync", "request", "共通処理", [(1555,863),(1555,924)], (1615,893), False),
    ("e-home-vault", "vault-export", "today-note", "", [(660,1036),(565,1036),(565,1058),(445,1058)], None, False),
    ("e-home-today", "today-note", "today-sync", "", [(445,1098),(928,1098),(928,905),(1509,905),(1509,863)], None, True),
    ("e-today-queue", "today-sync", "jobs", "許可時のみ", [(1595,840),(1680,840),(1680,915),(1790,915)], (1730,895), True),
    ("e-request-ledger", "request", "today-ledger", "", [(1540,970),(1540,993),(1760,993),(1760,1062),(1790,1062)], None, True),
    ("e-job-data", "job", "jobs", "依頼／結果", [(1605,1075),(1658,1075),(1658,952),(1790,952)], (1718,975), True),
    ("e-copilot-job", "copilot", "job", "next / done", [(1790,1227),(1615,1227),(1615,1112),(1605,1112)], (1700,1205), False),
    ("e-copilot-session", "copilot", "session", "", [(1790,1250),(1580,1250),(1580,1330)], None, False),
    ("e-session-finish", "session", "job", "finish", [(1430,1330),(1430,1124)], (1430,1250), False),
    ("e-knowledge-wiki", "knowledge", "wiki", "", [(645,1372),(535,1372),(535,1202),(445,1202)], None, True),
    ("e-session-gitlab", "session", "gitlab-box", "Issue・MR", [(1485,1414),(1485,1577),(1790,1577)], (1570,1577), False),
]

INTERNAL_FLOW = ["大：外部から呼ぶ　小：内部で呼ぶ"]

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

def draw_arrow(points, bidirectional=False):
    color = "#555555"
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
for label, (x, y, w, h), fill, outline in GROUPS.values():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 14), label, font=font(27, True), fill="#333333")
for label, (x, y, w, h) in FRAMES.values():
    d.rounded_rectangle((x, y, x + w, y + h), radius=16, fill="white", outline="#b9a78c", width=2)
    d.text((x + 18, y + 6), label, font=font(22, True), fill="#6b3b13")

box_font = {}
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    fill = "#f2f7fe" if bid in SMALL else AUTONOMOUS_FILL if bid in AUTONOMOUS else PROGRAM if kind == "program" else STORAGE
    bw, bh = width(bid), height(bid)
    d.rounded_rectangle((x, y, x + bw, y + bh), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    lines = [line1, line2] if line2 else [line1]
    size = fit_size(lines, bw, bh)
    box_font[bid] = size
    text_center((x, y, x + bw, y + bh), "\n".join(lines), size)
    if bid in MANUAL:
        draw_badge(badge_rect(bid))

# 線を先に全部描き、ラベルを最後に重ねる（ラベルが他の線に隠れないように）。
check_new_elements()
for eid, _, _, label, points, label_pos, bidirectional in EDGES:
    draw_arrow(points, bidirectional)
for _, _, _, label, points, label_pos, bidirectional in EDGES:
    if label and label_pos:
        draw_label(label, label_pos)

for i, line in enumerate(INTERNAL_FLOW):
    d.text((645, 1139 + 25 * i), line, font=font(22), fill="#173858")

png_path = OUTPUT_DIR / "personal-agent.png"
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
    gx, gy = GROUPS["local"][1][0], GROUPS["local"][1][1]
    lines += [
        f'        <mxCell id="{fid}" value="{escape(label)}" style="rounded=1;absoluteArcSize=1;arcSize=24;html=1;fillColor=#ffffff;strokeColor=#b9a78c;fontColor=#6b3b13;fontStyle=1;fontSize=15;align=left;verticalAlign=top;spacingLeft=12;spacingTop=4;" vertex="1" parent="local">',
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
    if bid in AUTONOMOUS:
        style = style.replace("fillColor=#e5f0ff", "fillColor=#a9c8f5") + "strokeWidth=3;"
    if bid in SMALL:
        style = style.replace("fillColor=#e5f0ff", "fillColor=#f2f7fe")
    mark = f"［{MANUAL_MARK}］" if bid in MANUAL else ""
    value = escape(f"<b>{line1}{mark}</b>" + (f"<br>{line2}" if line2 else ""))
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
        "strokeWidth=1.5;strokeColor=#4c607a;fontColor=#253956;fontSize=13;"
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
lines += ['      </root>', '    </mxGraphModel>', '  </diagram>', '</mxfile>', '']

drawio_path = OUTPUT_DIR / "personal-agent.drawio"
drawio_path.write_text("\n".join(lines), encoding="utf-8")
print(png_path)
print(drawio_path)

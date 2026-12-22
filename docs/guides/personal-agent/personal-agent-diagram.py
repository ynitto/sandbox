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
MANUAL = {"automate", "sharepoint", "obsidian-app", "dagu-cycle", "dagu-batch", "exports", "copilot", "operator", "wizard"}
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
    "sync": ("同期フォルダ", (1710, 318, 650, 165)),
    "vault": ("Obsidian Vault", (87, 570, 413, 704)),
    "goalie": ("Goalie", (610, 550, 1040, 697)),
    "hub": ("ハブ C:/work/hub", (1740, 565, 589, 567)),
}

# Each command family has exactly one box. Operations are not separate nodes.
SMALL = {"vault-cmd": 200, "proposal": 200, "work": 200, "intake": 200, "request": 200}
WIDTHS = {"dagu-cycle": 278, "dagu-batch": 278, "exports": 380,
          "sync-data": 560, "config": 480, "jobs": 480, "today-ledger": 480,
          "run": 280, "batch": 280, "job": 280, "goal": 280, "system": 280, "policy": 280, "wizard": 280, "operator": 105, "artifacts": 210, **SMALL}

def width(box_id):
    return WIDTHS.get(box_id, BOX_W)

def height(box_id):
    return 46 if box_id in SMALL else BOX_H

BOXES = {
    "teams": ("ms365", "Teams", "通知・クイック承認", 900, 145, "program"),
    "automate": ("ms365", "Power Automate", "許可済みの受付・通知", 1350, 145, "program"),
    "sharepoint": ("ms365", "SharePoint", "同期ライブラリ", 1818, 145, "storage"),
    "obsidian-app": ("local", "Obsidianアプリ", "", 125, 375, "program"),
    "operator": ("local", "本人", "", 490, 375, "program"),
    "dagu-cycle": ("local", "Dagu: agent-cycle", "", 630, 375, "program"),
    "dagu-batch": ("local", "Dagu: agent-batch", "", 985, 375, "program"),
    "change-watch": ("local", "change-watch", "", 1325, 375, "program"),
    "sync-data": ("sync", "inbox / proposal-inbox / outbox", "依頼・判定・結果JSON", 1760, 375, "storage"),
    "today-note": ("vault", "agent/today.md", "ホーム・候補・OK・結果", 125, 640, "storage"),
    "agent-notes": ("vault", "agent/", "フィード・提案・依頼・相談", 125, 765, "storage"),
    "intake-data": ("vault", "inbox/", "情報インテーク", 125, 890, "storage"),
    "wiki": ("vault", "llm-wiki/", "許可済み原文・ナレッジ", 125, 1110, "storage"),
    "run": ("goalie", "run", "", 645, 625, "program"),
    "batch": ("goalie", "batch", "", 985, 625, "program"),
    "job": ("goalie", "job", "", 1325, 625, "program"),
    "vault-cmd": ("goalie", "vault", "", 645, 820, "program"),
    "proposal": ("goalie", "proposal", "", 880, 820, "program"),
    "work": ("goalie", "work", "", 1115, 820, "program"),
    "intake": ("goalie", "intake", "", 1350, 820, "program"),
    "request": ("goalie", "request", "", 880, 980, "program"),
    "goal": ("goalie", "goal", "", 645, 1160, "program"),
    "system": ("goalie", "system", "", 985, 1160, "program"),
    "policy": ("goalie", "policy", "", 1325, 1160, "program"),
    "wizard": ("local", "初期設定ウィザード", "", 985, 1330, "program"),
    "config": ("hub", ".goalie/", "設定・仕事・採否・処理の記録", 1790, 640, "storage"),
    "jobs": ("hub", ".copilot-jobs/", "依頼・結果・振り先", 1790, 890, "storage"),
    "today-ledger": ("hub", ".goalie/today-pilot/", "承認した版・依頼の記録", 1790, 1020, "storage"),
    "copilot": ("local", "GitHub Copilot 定期実行", "", 1790, 1185, "program"),
    "session": ("local", "Copilot 作業先", "", 1325, 1330, "program"),
    "artifacts": ("local", "成果物", "C:/work/artifacts", 2140, 1185, "storage"),
    "exports": ("local", "Teams・メールの書き出し", "許可済み生データ", 105, 1330, "storage"),
    "knowledge": ("local", "ナレッジ系スキル", "検索・記録", 645, 1330, "program"),
    "gitlab-box": ("gitlab", "Issue・MR・CI", "開発成果（別経路）", 1790, 1535, "storage"),
}
# Calls are directed arrows; files/data are links. Keep actual runtime entry points.
EDGES = [
    ("e-teams-automate", "teams", "automate", "通知・承認", [(1220,187),(1350,187)], (1285,161), True),
    ("e-automate-sharepoint", "automate", "sharepoint", "依頼・結果", [(1670,187),(1818,187)], (1744,161), True),
    ("e-sharepoint-sync", "sharepoint", "sync", "同期", [(1978,229),(1978,318)], (1978,272), True),
    ("e-operator-app", "operator", "obsidian-app", "", [(490,417),(445,417)], None, False),
    ("e-app-today", "obsidian-app", "today-note", "", [(285,459),(285,640)], None, True),
    ("e-cycle-run", "dagu-cycle", "run", "", [(785,459),(785,625)], None, False),
    ("e-batch-batch", "dagu-batch", "batch", "", [(1125,459),(1125,625)], None, False),
    ("e-cycle-watch", "dagu-cycle", "change-watch", "", [(900,459),(900,495),(1440,495),(1440,459)], None, False),
    ("e-sync-watch", "sync-data", "change-watch", "依頼JSON", [(1760,414),(1645,414)], (1700,394), False),
    ("e-watch-job", "change-watch", "job", "run", [(1480,459),(1480,625)], (1480,540), False),
    ("e-job-sync", "job", "sync-data", "結果JSON", [(1605,642),(1700,642),(1700,510),(1840,510),(1840,459)], (1770,510), False),
    ("e-run-vault", "run", "vault-cmd", "", [(730,709),(730,820)], None, False),
    ("e-run-proposal", "run", "proposal", "", [(785,709),(785,752),(980,752),(980,820)], None, False),
    ("e-run-work", "run", "work", "", [(855,709),(855,768),(1215,768),(1215,820)], None, False),
    ("e-run-job", "run", "job", "", [(925,675),(945,675),(945,732),(1465,732),(1465,709)], None, False),
    ("e-batch-intake", "batch", "intake", "", [(1150,709),(1150,785),(1450,785),(1450,820)], None, False),
    ("e-note-vault", "today-note", "vault-cmd", "確認・OK・結果", [(445,682),(560,682),(560,833),(645,833)], (540,662), True),
    ("e-agent-vault", "agent-notes", "vault-cmd", "", [(445,807),(575,807),(575,848),(645,848)], None, True),
    ("e-inbox-vault", "intake-data", "vault-cmd", "", [(445,932),(590,932),(590,860),(645,860)], None, False),
    ("e-vault-proposal", "vault-cmd", "proposal", "", [(845,843),(880,843)], None, False),
    ("e-vault-request", "vault-cmd", "request", "", [(745,866),(745,1003),(880,1003)], None, False),
    ("e-proposal-request", "proposal", "request", "採択", [(980,866),(980,980)], (1034,947), False),
    ("e-intake-inbox", "intake", "intake-data", "", [(1450,866),(1450,912),(510,912),(510,920),(445,920)], None, False),
    ("e-raw-intake", "exports", "intake", "", [(485,1350),(510,1350),(510,1280),(530,1280),(530,1085),(1280,1085),(1280,890),(1410,890),(1410,866)], None, False),
    ("e-intake-wiki", "intake", "wiki", "", [(1515,866),(1515,1152),(445,1152)], None, False),
    ("e-request-ledger", "request", "today-ledger", "", [(1080,1003),(1740,1003),(1740,1062),(1790,1062)], None, True),
    ("e-request-job", "request", "job", "許可時のみ", [(1080,994),(1570,994),(1570,709)], (1400,970), False),
    ("e-job-queue", "job", "jobs", "", [(1605,665),(1680,665),(1680,911),(1790,911)], None, True),
    ("e-work-ledger", "work", "config", "", [(1215,866),(1215,879),(1660,879),(1660,681),(1790,681)], None, True),
    ("e-copilot-job", "copilot", "job", "next / done", [(1790,1227),(1640,1227),(1640,685),(1605,685)], (1705,1207), False),
    ("e-wizard-goal", "wizard", "goal", "", [(1030,1330),(1030,1275),(785,1275),(785,1244)], None, False),
    ("e-wizard-system", "wizard", "system", "", [(1125,1330),(1125,1244)], None, False),
    ("e-session-policy", "session", "policy", "hook", [(1410,1330),(1410,1244)], (1410,1292), False),
    ("e-copilot-session", "copilot", "session", "", [(1790,1250),(1580,1250),(1580,1330)], None, False),
    ("e-session-finish", "session", "job", "finish", [(1620,1330),(1620,699),(1605,699)], (1620,1280), False),
    ("e-knowledge-wiki", "knowledge", "wiki", "", [(645,1372),(535,1372),(535,1173),(445,1173)], None, True),
    ("e-session-gitlab", "session", "gitlab-box", "Issue・MR", [(1485,1414),(1485,1577),(1790,1577)], (1570,1577), False),
    ("e-artifacts", "copilot", "artifacts", "", [(2110,1227),(2140,1227)], None, False),
]

INTERNAL_FLOW = []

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

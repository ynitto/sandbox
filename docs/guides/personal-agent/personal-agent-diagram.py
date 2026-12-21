"""パーソナルエージェントの構成図（personal-agent.png / personal-agent.drawio）を生成する。"""
from PIL import Image, ImageDraw, ImageFont
from xml.sax.saxutils import escape
import math
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent

W, H = 1960, 1620
BOX_W, BOX_H = 340, 84
REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
AUTONOMOUS = {"dagu", "dagu-harvest", "copilot"}
STORAGE = "#fff0db"
MODIFIED = "2026-12-20T13:30:00+09:00"

TITLE = "パーソナルエージェント"
AUTONOMOUS = {"dagu", "copilot"}
MODIFIED = "2026-12-21T19:30:00+09:00"

GROUPS = {
    "ms365": ("MS365内", (40, 95, 1880, 170), "#eef6fc", "#7aa7c7"),
    "local": ("ローカルPC", (40, 295, 1880, 1045), "#f7fbf8", "#7ac79a"),
    "gitlab": ("GitLab", (40, 1370, 1880, 170), "#fdf0f0", "#c77a7a"),
}

# 既定（BOX_W）と違う幅の箱だけ書く。
WIDTHS = {"goalie": 820}

def width(box_id):
    return WIDTHS.get(box_id, BOX_W)

# id: (parent, line1, line2, x, y, kind)  line2 の \n は役割の折り返し
BOXES = {
    "teams": ("ms365", "Teams", "通知・クイック承認", 320, 140, "program"),
    "automate": ("ms365", "Power Automate", "通知・承認", 800, 140, "program"),
    "sharepoint": ("ms365", "SharePoint", "依頼・結果", 1280, 140, "storage"),
    "obsidian-app": ("local", "Obsidianアプリ", "人の画面", 80, 360, "program"),
    "sync": ("local", "同期フォルダ", "依頼・結果", 560, 360, "storage"),
    "dagu": ("local", "Dagu", "毎分起動", 1040, 360, "program"),
    "intake": ("local", "情報インテーク", "取り込み", 1520, 360, "program"),
    "vault": ("local", "Vault", "フィード・依頼・相談", 80, 540, "storage"),
    "goalie": ("local", "goalie", "受付・判定・記録", 560, 540, "program"),
    "hub": ("local", ".goalie台帳", "設定・採否・記録", 1520, 540, "storage"),
    "today-note": ("local", "今日-試作.md", "候補・結果・OK", 80, 720, "storage"),
    "today": ("local", "goalie today（試作）", "既定ON・OFFに戻せる", 560, 720, "program"),
    "copilot": ("local", "github copilot", "定期実行・依頼取得", 1040, 720, "program"),
    "kiro": ("local", "Kiro CLI", "判断", 1520, 720, "program"),
    "today-ledger": ("local", "承認台帳", "承認・結果", 560, 900, "storage"),
    "session": ("local", "github copilot", "フォルダ作業", 1040, 900, "program"),
    "knowledge": ("local", "ナレッジ系スキル", "検索・記録", 1520, 900, "program"),
    "routine": ("local", "定型業務・開発自動化", "選択・実行", 560, 1080, "program"),
    "artifacts": ("local", "成果物フォルダ", "資料・レポート", 1040, 1080, "storage"),
    "memory": ("local", "ナレッジフォルダ", "記憶・原文", 1520, 1080, "storage"),
    "gitlab-box": ("gitlab", "Issue・MR・CI", "開発成果", 1040, 1420, "storage"),
}

# id, source, target, label, points, label_pos, bidirectional
EDGES = [
    ("e1", "teams", "automate", "通知・承認", [(660,182),(800,182)], (730,155), True),
    ("e3", "automate", "sharepoint", "依頼・結果", [(1140,182),(1280,182)], (1210,155), True),
    ("e5", "sharepoint", "sync", "同期", [(1450,224),(1450,262),(730,262),(730,360)], (1090,262), True),
    ("e-sync-goalie", "sync", "goalie", "依頼・結果", [(730,444),(730,540)], (800,492), True),
    ("e-dagu-goalie", "dagu", "goalie", "起動", [(1210,444),(1210,540)], (1265,492), False),
    ("e-intake-goalie", "intake", "goalie", "取り込み", [(1690,444),(1690,492),(1330,492),(1330,540)], (1540,465), False),
    ("e-obsidian-vault", "obsidian-app", "vault", "閲覧・判定", [(250,444),(250,540)], (330,492), True),
    ("e-vault-goalie", "vault", "goalie", "読み書き", [(420,582),(560,582)], (490,552), True),
    ("e-goalie-hub", "goalie", "hub", "記録", [(1380,582),(1520,582)], (1450,552), True),
    ("e-goalie-today", "goalie", "today", "準備", [(730,624),(730,720)], (790,672), False),
    ("e-today-note", "today", "today-note", "候補・OK", [(560,762),(420,762)], (490,732), True),
    ("e-app-note", "obsidian-app", "today-note", "OK", [(80,402),(60,402),(60,762),(80,762)], (110,672), True),
    ("e-today-ledger", "today", "today-ledger", "記録", [(730,804),(730,900)], (790,852), True),
    ("e-today-copilot", "today", "copilot", "手動転送", [(900,762),(1040,762)], (970,732), True),
    ("e-goalie-copilot", "goalie", "copilot", "依頼・報告", [(1210,624),(1210,720)], (1300,672), True),
    ("e-goalie-kiro", "goalie", "kiro", "判断", [(1380,610),(1450,610),(1450,762),(1520,762)], (1450,690), True),
    ("e-copilot-session", "copilot", "session", "起動", [(1210,804),(1210,900)], (1270,852), False),
    ("e-session-goalie", "session", "goalie", "結果", [(1040,930),(970,930),(970,624)], (1010,662), False),
    ("e-session-knowledge", "session", "knowledge", "検索・記録", [(1380,942),(1520,942)], (1450,912), True),
    ("e-knowledge-memory", "knowledge", "memory", "", [(1690,984),(1690,1080)], None, False),
    ("e-session-artifacts", "session", "artifacts", "作成", [(1210,984),(1210,1080)], (1270,1032), False),
    ("e-session-routine", "session", "routine", "実行", [(1040,960),(950,960),(950,1122),(900,1122)], (970,1035), False),
    ("e-session-gitlab", "session", "gitlab-box", "Issue・MR", [(1100,984),(1000,984),(1000,1462),(1040,1462)], (1000,1300), False),
    ("e-routine-gitlab", "routine", "gitlab-box", "MR", [(730,1164),(730,1462),(1040,1462)], (730,1300), False),
]
# プログラムがまだつながっていない（人が手で受け渡す）経路。破線で描く。
DASHED = {"e-today-copilot"}
# 位置を手で決めた新しい要素。ほかの箱・ラベルと重なったら生成を止める。
CHECKED_BOXES = set(BOXES)
CHECKED_EDGES = {e[0] for e in EDGES}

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

def dashed_line(p1, p2, color, dash=14, gap=9):
    length = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    ux, uy = (p2[0] - p1[0]) / length, (p2[1] - p1[1]) / length
    pos = 0
    while pos < length:
        end = min(pos + dash, length)
        d.line([(p1[0] + ux * pos, p1[1] + uy * pos), (p1[0] + ux * end, p1[1] + uy * end)], fill=color, width=3)
        pos += dash + gap

def draw_arrow(points, bidirectional=False, dashed=False):
    color = "#555555"
    if dashed:
        for p1, p2 in zip(points, points[1:]):
            dashed_line(p1, p2, color)
    else:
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

def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

def check_new_elements():
    """新しく足した箱・線・ラベルが、ほかの箱やラベルと重ならないことを確かめる。"""
    boxes = {bid: (x, y, x + width(bid), y + BOX_H) for bid, (_, _, _, x, y, _) in BOXES.items()}
    labels = {eid: label_rect(label, pos)[0] for eid, _, _, label, _, pos, _ in EDGES if label and pos}
    for bid in CHECKED_BOXES:
        for other, rect in boxes.items():
            assert other == bid or not overlaps(boxes[bid], rect), f"箱が重なっています: {bid} と {other}"
        for eid, rect in labels.items():
            assert not overlaps(boxes[bid], rect), f"ラベルが箱に重なっています: {eid} と {bid}"
    for eid, source, target, _, points, _, _ in EDGES:
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            line = (min(x1, x2) - 1, min(y1, y2) - 1, max(x1, x2) + 1, max(y1, y2) + 1)
            for bid, rect in boxes.items():
                if bid not in (source, target) and (eid in CHECKED_EDGES or bid in CHECKED_BOXES):
                    assert not overlaps(line, rect), f"線が箱を横切ります: {eid} と {bid}"
    for eid in CHECKED_EDGES & labels.keys():
        for bid, rect in boxes.items():
            assert not overlaps(labels[eid], rect), f"ラベルが箱に重なっています: {eid} と {bid}"
        for other, rect in labels.items():
            assert other == eid or not overlaps(labels[eid], rect), f"ラベルが重なっています: {eid} と {other}"

text_center((W/2 - 300, 15, W/2 + 300, 80), TITLE, 36, True)
for label, (x, y, w, h), fill, outline in GROUPS.values():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 14), label, font=font(27, True), fill="#333333")

box_font = {}
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    fill = AUTONOMOUS_FILL if bid in AUTONOMOUS else PROGRAM if kind == "program" else STORAGE
    bw = width(bid)
    d.rounded_rectangle((x, y, x + bw, y + BOX_H), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    lines = [line1] + line2.split("\n")
    spacing = 7 if len(lines) == 2 else 3
    size = fit_size(lines, bw, BOX_H, spacing=spacing)
    box_font[bid] = size
    text_center((x, y, x + bw, y + BOX_H), "\n".join(lines), size, spacing=spacing)

# 線を先に全部描き、ラベルを最後に重ねる（ラベルが他の線に隠れないように）。
check_new_elements()
for eid, _, _, label, points, label_pos, bidirectional in EDGES:
    draw_arrow(points, bidirectional, eid in DASHED)
for _, _, _, label, points, label_pos, bidirectional in EDGES:
    if label and label_pos:
        draw_label(label, label_pos)

png_path = OUTPUT_DIR / "personal-agent.png"
img.save(png_path)

# draw.io, using the same absolute layout.
def frac(point, box_id):
    _, _, _, x, y, _ = BOXES[box_id]
    return (point[0] - x) / width(box_id), (point[1] - y) / BOX_H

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
]
for gid, (label, (x, y, w, h), fill, _) in GROUPS.items():
    lines += [
        f'        <mxCell id="{gid}" value="{escape(label)}" style="swimlane;html=1;startSize=42;rounded=1;arcSize=12;fontStyle=1;fontSize=19;align=left;spacingLeft=18;fillColor={fill};swimlaneFillColor={fill};strokeColor=#a4b2c4;fontColor=#172b4d;collapsible=0;" vertex="1" parent="1">',
        f'          <mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry" />',
        '        </mxCell>',
    ]
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    gx, gy = GROUPS[parent][1][0], GROUPS[parent][1][1]
    font_size = max(10, round(14 * box_font[bid] / 23))
    if kind == "program":
        style = f"rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor=#e5f0ff;strokeColor=#5384bf;fontColor=#173858;fontSize={font_size};spacing=7;"
    else:
        style = f"rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor=#fff0db;strokeColor=#cc7923;fontColor=#6b3b13;fontSize={font_size};spacing=7;"
    if bid in AUTONOMOUS:
        style = style.replace("fillColor=#e5f0ff", "fillColor=#a9c8f5") + "strokeWidth=3;"
    value = escape(f"<b>{line1}</b><br>{line2}".replace("\n", "<br>"))
    lines += [
        f'        <mxCell id="{bid}" value="{value}" style="{style}" vertex="1" parent="{parent}">',
        f'          <mxGeometry x="{x-gx}" y="{y-gy}" width="{width(bid)}" height="{BOX_H}" as="geometry" />',
        '        </mxCell>',
    ]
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
    if eid in DASHED:
        style += "dashed=1;"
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

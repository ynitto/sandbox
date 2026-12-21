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
MODIFIED = "2026-12-21T21:00:00+09:00"

TITLE = "パーソナルエージェント"
AUTONOMOUS = {"dagu", "copilot"}
# 人の設定・操作が要る箱。右上の角に「手動」の印を付ける。
MANUAL = {"automate", "sharepoint", "obsidian-app", "dagu", "exports", "copilot", "kiro"}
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
    "sync": ("同期フォルダ", (1602, 328, 751, 146)),
    "vault": ("Vault", (172, 715, 356, 707)),
    "hub": ("ハブ C:/work/hub", (1092, 715, 356, 567)),
}

# 既定（BOX_W・BOX_H）と違う大きさの箱だけ書く。
WIDTHS = {"obsidian-app": 338, "exports": 295, "dag-yaml": 390,
          "sync-inbox": 225, "sync-proposal": 225, "sync-outbox": 225}
HEIGHTS = {"goalie": 524}

def width(box_id):
    return WIDTHS.get(box_id, BOX_W)

def height(box_id):
    return HEIGHTS.get(box_id, BOX_H)

# id: (parent, line1, line2, x, y, kind)  line2 は役割かパスを 1 行だけ
BOXES = {
    "teams": ("ms365", "Teams", "通知・クイック承認", 880, 145, "program"),
    "automate": ("ms365", "Power Automate", "フロー作成・許可リスト", 1350, 145, "program"),
    "sharepoint": ("ms365", "SharePoint", "ライブラリ作成・OneDrive同期", 1817, 145, "storage"),
    "obsidian-app": ("local", "Obsidianアプリ", "プラグイン導入・有効化", 190, 375, "program"),
    "dagu": ("local", "Dagu", "毎分起動（登録・常駐起動）", 650, 375, "program"),
    "dag-yaml": ("local", "Dagu DAG", "agent-cycle.yaml / agent-batch.yaml", 1110, 375, "storage"),
    "sync-inbox": ("local", "inbox/", "依頼JSON", 1620, 375, "storage"),
    "sync-proposal": ("local", "proposal-inbox/", "判定JSON", 1865, 375, "storage"),
    "sync-outbox": ("local", "outbox/", "結果JSON", 2110, 375, "storage"),
    "exports": ("local", "Teams・メールの書き出し", "ウィザード11・12の場所に置く", 190, 600, "storage"),
    "goalie": ("local", "goalie", "受付・判定・記録", 650, 600, "program"),
    "kiro": ("local", "Kiro CLI", "有効化（既定はCopilot固定）", 1110, 600, "program"),
    "intake": ("local", "inbox/", "情報インテーク", 190, 760, "storage"),
    "agent-notes": ("local", "agent/", "フィード・依頼・相談", 190, 900, "storage"),
    "today-page": ("local", "agent/今日.md", "今日の一覧", 190, 1040, "storage"),
    "today-note": ("local", "agent/今日-試作.md", "候補・結果・OK", 190, 1180, "storage"),
    "wiki": ("local", "llm-wiki/", "ナレッジ", 190, 1320, "storage"),
    "config": ("local", ".goalie/config/goalie.json", "設定", 1110, 760, "storage"),
    "ledger": ("local", ".goalie/", "台帳・記録", 1110, 900, "storage"),
    "jobs": ("local", ".copilot-jobs/", "受け箱", 1110, 1040, "storage"),
    "today-ledger": ("local", ".goalie/today-pilot/", "承認台帳", 1110, 1180, "storage"),
    "today": ("local", "goalie today（試作）", "既定ON・OFFに戻せる", 650, 1180, "program"),
    "knowledge": ("local", "ナレッジ系スキル", "検索・記録", 650, 1320, "program"),
    "artifacts": ("local", "成果物フォルダ", "C:/work/artifacts", 1570, 760, "storage"),
    "session": ("local", "github copilot", "フォルダ作業", 1570, 900, "program"),
    "copilot": ("local", "github copilot 定期実行", "15分CRON・プロンプト貼り付け", 1570, 1040, "program"),
    "routine": ("local", "定型業務・開発自動化", "選択・実行", 2020, 900, "program"),
    "gitlab-box": ("gitlab", "Issue・MR・CI", "開発成果", 2020, 1535, "storage"),
}

# id, source, target, label, points, label_pos, bidirectional（source・target は箱か枠）
EDGES = [
    ("e-teams-automate", "teams", "automate", "通知・承認", [(1200,187),(1350,187)], (1275,160), True),
    ("e-automate-sharepoint", "automate", "sharepoint", "依頼・結果", [(1670,187),(1817,187)], (1743,160), True),
    ("e-sharepoint-sync", "sharepoint", "sync", "同期", [(1977,229),(1977,328)], (1977,280), True),
    ("e-yaml-dagu", "dag-yaml", "dagu", "定義", [(1110,417),(970,417)], (1040,390), False),
    ("e-dagu-goalie", "dagu", "goalie", "起動", [(710,459),(710,600)], (710,530), False),
    ("e-request-goalie", "sync-inbox", "goalie", "依頼", [(1732,459),(1732,492),(800,492),(800,600)], (1540,492), False),
    ("e-proposal-goalie", "sync-proposal", "goalie", "判定", [(1977,459),(1977,530),(870,530),(870,600)], (1660,530), False),
    ("e-goalie-result", "goalie", "sync-outbox", "結果", [(940,600),(940,568),(2222,568),(2222,459)], (1780,568), False),
    ("e-app-vault", "obsidian-app", "vault", "閲覧・判定", [(506,459),(506,715)], (506,530), True),
    ("e-app-ok", "obsidian-app", "today-note", "人のOK\n（手動）", [(190,417),(100,417),(100,1222),(190,1222)], (100,970), False),
    ("e-exports-intake", "exports", "intake", "取り込み", [(337,684),(337,760)], (337,712), False),
    ("e-intake-goalie", "intake", "goalie", "読み書き", [(510,802),(650,802)], (590,775), True),
    ("e-notes-goalie", "agent-notes", "goalie", "読み書き", [(510,942),(650,942)], (590,915), True),
    ("e-goalie-page", "goalie", "today-page", "作成", [(650,1082),(510,1082)], (590,1055), False),
    ("e-goalie-kiro", "goalie", "kiro", "判断", [(970,642),(1110,642)], (1040,615), True),
    ("e-config-goalie", "config", "goalie", "設定", [(1110,802),(970,802)], (1032,775), False),
    ("e-goalie-ledger", "goalie", "ledger", "記録", [(970,942),(1110,942)], (1032,915), True),
    ("e-goalie-jobs", "goalie", "jobs", "依頼・結果", [(970,1082),(1110,1082)], (1032,1055), True),
    ("e-goalie-today", "goalie", "today", "準備", [(740,1124),(740,1180)], (785,1152), False),
    ("e-today-note", "today", "today-note", "候補・OK", [(650,1222),(510,1222)], (590,1195), True),
    ("e-today-ledger", "today", "today-ledger", "記録", [(970,1222),(1110,1222)], (1032,1195), True),
    ("e-today-copilot", "today", "copilot", "手動: 受け渡し・結果取り込み\nsource-check.json確認",
     [(900,1180),(900,1152),(1730,1152),(1730,1124)], (1660,1196), True),
    ("e-jobs-copilot", "jobs", "copilot", "依頼取得", [(1430,1106),(1570,1106)], (1509,1080), False),
    ("e-copilot-session", "copilot", "session", "起動", [(1730,1040),(1730,984)], (1775,1012), False),
    ("e-session-jobs", "session", "jobs", "結果", [(1570,942),(1500,942),(1500,1054),(1430,1054)], (1500,995), False),
    ("e-session-artifacts", "session", "artifacts", "作成", [(1730,900),(1730,844)], (1775,872), False),
    ("e-session-routine", "session", "routine", "実行", [(1890,920),(2020,920)], (1955,893), False),
    ("e-session-knowledge", "session", "knowledge", "検索・記録",
     [(1890,970),(1920,970),(1920,1362),(970,1362)], (1270,1362), True),
    ("e-knowledge-wiki", "knowledge", "wiki", "読み書き", [(650,1362),(510,1362)], (590,1335), True),
    ("e-session-gitlab", "session", "gitlab-box", "Issue・MR",
     [(1890,945),(1955,945),(1955,1577),(2020,1577)], (1955,1410), False),
    ("e-routine-gitlab", "routine", "gitlab-box", "MR", [(2180,984),(2180,1535)], (2180,1410), False),
]
# プログラムがまだつながっていない（人が手で受け渡す）経路。破線で描く。
DASHED = {"e-today-copilot"}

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
        x, y, w, h = GROUPS[BOXES[bid][0]][1]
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
    fill = AUTONOMOUS_FILL if bid in AUTONOMOUS else PROGRAM if kind == "program" else STORAGE
    bw, bh = width(bid), height(bid)
    d.rounded_rectangle((x, y, x + bw, y + bh), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    lines = [line1, line2]
    size = fit_size(lines, bw, bh)
    box_font[bid] = size
    text_center((x, y, x + bw, y + bh), "\n".join(lines), size)
    if bid in MANUAL:
        draw_badge(badge_rect(bid))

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
    gx, gy = GROUPS[parent][1][0], GROUPS[parent][1][1]
    font_size = max(10, round(14 * box_font[bid] / 23))
    if kind == "program":
        style = f"rounded=1;absoluteArcSize=1;arcSize=24;whiteSpace=wrap;html=1;fillColor=#e5f0ff;strokeColor=#5384bf;fontColor=#173858;fontSize={font_size};spacing=7;"
    else:
        style = f"rounded=1;absoluteArcSize=1;arcSize=24;whiteSpace=wrap;html=1;fillColor=#fff0db;strokeColor=#cc7923;fontColor=#6b3b13;fontSize={font_size};spacing=7;"
    if bid in AUTONOMOUS:
        style = style.replace("fillColor=#e5f0ff", "fillColor=#a9c8f5") + "strokeWidth=3;"
    mark = f"［{MANUAL_MARK}］" if bid in MANUAL else ""
    value = escape(f"<b>{line1}{mark}</b><br>{line2}")
    lines += [
        f'        <mxCell id="{bid}" value="{value}" style="{style}" vertex="1" parent="{parent}">',
        f'          <mxGeometry x="{x-gx}" y="{y-gy}" width="{width(bid)}" height="{height(bid)}" as="geometry" />',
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

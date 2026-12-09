from PIL import Image, ImageDraw, ImageFont
from xml.sax.saxutils import escape
import math
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent

W, H = 1680, 1760
BOX_W, BOX_H = 300, 78
REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
AUTONOMOUS = {"dagu", "dagu-harvest", "copilot"}
STORAGE = "#fff0db"

GROUPS = {
    "ms365": ("MS365内", (40, 95, 1600, 180), "#eef6fc", "#7aa7c7"),
    "local": ("ローカルPC", (40, 305, 1600, 1120), "#f7fbf8", "#7ac79a"),
    "gitlab": ("GitLab", (40, 1460, 1600, 230), "#fdf0f0", "#c77a7a"),
}

# id: (parent, line1, line2, x, y, kind)
BOXES = {
    "teams": ("ms365", "Teams", "依頼・承認", 90, 145, "program"),
    "automate": ("ms365", "Power Automate", "通知・承認", 480, 145, "program"),
    "sharepoint": ("ms365", "SharePoint", "依頼・結果・成果物", 870, 145, "storage"),
    "sync": ("local", "同期フォルダ inbox/outbox", "依頼・結果・成果物", 90, 365, "storage"),
    "dagu": ("local", "Dagu agent-cycle.yaml", "毎分起動", 480, 365, "program"),
    "dagu-harvest": ("local", "Dagu harvest DAG", "毎朝起動", 1260, 365, "program"),
    "change": ("local", "change-watch", "同期・差分検出", 90, 545, "program"),
    "goalie": ("local", "goalie work", "タスク管理", 480, 545, "program"),
    "discovery": ("local", "goalie harvest", "候補収集", 1260, 545, "program"),
    "goalie-cycle": ("local", "goalie cycle", "巡回・評価", 480, 725, "program"),
    "discovery-store": ("local", ".goalie/discovery", "候補・提案・履歴", 1260, 725, "storage"),
    "jobs": ("local", ".copilot-jobs", "依頼・結果・振り先索引", 90, 905, "storage"),
    "goalie-job": ("local", "goalie job", "依頼取得・結果記録", 480, 905, "program"),
    "copilot": ("local", "github copilot", "定期実行・依頼取得", 870, 905, "program"),
    "goalie-proposals": ("local", "goalie proposals", "提案確認・採否", 870, 725, "program"),
    "knowledge": ("local", "ナレッジ系スキル", "検索・記録", 90, 1085, "program"),
    "session": ("local", "github copilot", "フォルダ作業", 870, 1085, "program"),
    "memory": ("local", "ナレッジフォルダ", "記憶", 90, 1265, "storage"),
    "artifacts": ("local", "成果物フォルダ", "資料・レポート", 480, 1265, "storage"),
    "statemachine-store": ("local", ".statemachine", "定型業務の定義", 1260, 905, "storage"),
    "statemachine-use": ("local", "statemachine-useスキル", "選択・作成・実行", 1260, 1085, "program"),
    "factory": ("local", "software-factory", "開発自動化", 1260, 1265, "program"),
    "issue": ("gitlab", "Issue（任意）", "Skills経由で作成・記録", 480, 1530, "storage"),
    "mr": ("gitlab", "MR・CI", "開発成果", 1260, 1530, "storage"),
}

# id, source, target, label, points, label_pos, dashed, bidirectional
EDGES = [
    ("e1", "teams", "automate", "投稿・返信", [(390,184),(480,184)], (435,160), False, True),
    ("e3", "automate", "sharepoint", "依頼・結果JSON", [(780,184),(870,184)], (825,160), False, True),
    ("e5", "sharepoint", "sync", "同期(change-watch)", [(1020,223),(1020,290),(240,290),(240,365)], (630,290), False, False),
    ("e6", "dagu", "change", "起動", [(480,385),(425,385),(425,595),(390,595)], (425,485), False, False),
    ("e7", "dagu", "goalie-cycle", "起動", [(780,404),(840,404),(840,745),(780,745)], (840,520), False, False),
    ("e8", "sync", "change", "依頼JSON", [(240,443),(240,545)], (292,494), False, False),
    ("e9", "change", "goalie", "提出", [(390,555),(480,555)], (435,533), False, False),
    ("e11", "goalie-cycle", "jobs", "依頼文・結果回収", [(560,803),(560,865),(240,865),(240,905)], (400,865), False, True),
    ("e13", "goalie-job", "sync", "結果JSON", [(560,983),(560,1015),(55,1015),(55,435),(90,435)], (300,1015), False, False),
    ("e14", "jobs", "goalie-job", "next・結果記録", [(390,944),(480,944)], (435,920), False, True),
    ("e14-request", "goalie-job", "copilot", "依頼", [(780,955),(870,955)], (825,933), False, False),
    ("e15", "copilot", "session", "セッション起動", [(1020,983),(1020,1085)], (1020,1034), False, False),
    ("e16", "session", "goalie-job", "finish", [(950,1085),(950,1025),(700,1025),(700,983)], (825,1025), False, False),
    ("e17", "session", "knowledge", "", [(870,1145),(390,1145)], None, False, False),
    ("e18", "knowledge", "memory", "", [(240,1163),(240,1265)], None, False, False),
    ("e-session-statemachine", "session", "statemachine-use", "定型業務",
     [(1170,1115),(1260,1115)], (1215,1067), False, False),
    ("e-statemachine-store", "statemachine-use", "statemachine-store", "選択・作成",
     [(1410,1085),(1410,983)], (1410,1034), False, False),
    ("e-proposals-session", "goalie-proposals", "session", "承認後に作成・改善依頼",
     [(1170,794),(1235,794),(1235,1060),(1120,1060),(1120,1085)], (1235,855), False, False),
    ("e19", "session", "factory", "実行結果", [(1170,1145),(1210,1145),(1210,1304),(1260,1304)], (1210,1225), False, False),
    ("e20", "session", "issue", "必要時に作成・更新", [(1090,1163),(1090,1445),(630,1445),(630,1530)], (860,1445), False, False),
    ("e21", "factory", "mr", "ブランチ・MR", [(1410,1343),(1410,1530)], (1470,1435), False, False),
    ("e22", "dagu-harvest", "discovery", "起動", [(1410,443),(1410,545)], (1452,494), False, False),
    ("e22-proposals", "dagu", "goalie-proposals", "", [(780,404),(840,404),(840,785),(870,785)], None, False, False),
    ("e22-job", "dagu", "goalie-job", "", [(780,404),(840,404),(840,925),(780,925)], None, False, False),
    ("e23", "goalie", "discovery", "状態・放置・失敗", [(780,584),(1260,584)], (1020,558), False, False),
    ("e24", "goalie-proposals", "goalie", "承認済み・限定自動実行", [(1020,725),(1020,665),(730,665),(730,623)], (950,640), False, False),
    ("e25", "discovery", "discovery-store", "候補", [(1410,623),(1410,725)], (1452,674), False, False),
    ("e26", "goalie-proposals", "sync", "提案・採否JSON", [(1170,735),(1210,735),(1210,345),(300,345),(300,365)], (760,345), False, True),
    ("e27", "session", "artifacts", "資料・レポート作成", [(950,1163),(950,1225),(630,1225),(630,1265)], (790,1225), False, False),
    ("e28", "artifacts", "sync", "goalie jobがコピー", [(630,1343),(630,1375),(55,1375),(55,435),(90,435)], (300,1375), False, False),
    ("e-work-cycle", "goalie", "goalie-cycle", "タスク状態・評価", [(630,623),(630,725)], (700,674), False, True),
    ("e-store-proposals", "discovery-store", "goalie-proposals", "提案", [(1260,775),(1170,775)], (1215,752), False, False),
]

img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)

def font(size, bold=False):
    return ImageFont.truetype(BOLD if bold else REG, size)

def text_center(box, text, size=24, bold=False, fill="#222222", spacing=7):
    x1, y1, x2, y2 = box
    f = font(size, bold)
    lines = text.split("\n")
    heights, widths = [], []
    for line in lines:
        b = d.textbbox((0, 0), line, font=f)
        widths.append(b[2] - b[0]); heights.append(b[3] - b[1])
    total = sum(heights) + spacing * (len(lines) - 1)
    y = (y1 + y2 - total) / 2
    for line, w, h in zip(lines, widths, heights):
        d.text(((x1 + x2 - w) / 2, y), line, font=f, fill=fill)
        y += h + spacing

def arrowhead(start, end, color="#555555"):
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    for offset in (2.65, -2.65):
        tip = (end[0] + 16 * math.cos(angle + offset), end[1] + 16 * math.sin(angle + offset))
        d.line([end, tip], fill=color, width=3)

def draw_arrow(points, label, label_pos, dashed=False, bidirectional=False):
    color = "#555555"
    if dashed:
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            length = math.hypot(x2 - x1, y2 - y1)
            dx, dy = (x2 - x1) / length, (y2 - y1) / length
            for start in range(0, math.ceil(length), 19):
                end = min(start + 11, length)
                d.line([(x1 + dx * start, y1 + dy * start),
                        (x1 + dx * end, y1 + dy * end)], fill=color, width=3)
    else:
        d.line(points, fill=color, width=3, joint="curve")
    arrowhead(points[-2], points[-1], color)
    if bidirectional:
        arrowhead(points[1], points[0], color)
    if label and label_pos:
        f = font(20)
        b = d.textbbox((0, 0), label, font=f)
        w, h = b[2] - b[0], b[3] - b[1]
        x, y = label_pos
        d.rounded_rectangle((x - w/2 - 7, y - h/2 - 5, x + w/2 + 7, y + h/2 + 7),
                            radius=8, fill="white")
        d.text((x - w/2 - b[0], y - h/2 - b[1]), label, font=f, fill="#333333")

text_center((540, 15, 1140, 80), "パーソナルエージェント", 36, True)
for label, (x, y, w, h), fill, outline in GROUPS.values():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 14), label, font=font(27, True), fill="#333333")

for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    fill = AUTONOMOUS_FILL if bid in AUTONOMOUS else PROGRAM if kind == "program" else STORAGE
    d.rounded_rectangle((x, y, x + BOX_W, y + BOX_H), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    text_center((x, y, x + BOX_W, y + BOX_H), f"{line1}\n{line2}", 23, False)

for _, _, _, label, points, label_pos, dashed, bidirectional in EDGES:
    draw_arrow(points, label, label_pos, dashed, bidirectional)

png_path = OUTPUT_DIR / "personal-agent.png"
img.save(png_path)

# draw.io, using the same absolute layout.
def frac(point, box_id):
    _, _, _, x, y, _ = BOXES[box_id]
    return (point[0] - x) / BOX_W, (point[1] - y) / BOX_H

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

lines = [
    '<mxfile host="app.diagrams.net" modified="2026-12-08T21:18:54+09:00" agent="Muse" version="24.0.0">',
    '  <diagram id="personal-agent" name="パーソナルエージェント">',
    f'    <mxGraphModel dx="1200" dy="800" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{W}" pageHeight="{H}" math="0" shadow="0">',
    '      <root>',
    '        <mxCell id="0" />',
    '        <mxCell id="1" parent="0" />',
    '        <mxCell id="title" value="パーソナルエージェント" style="text;html=1;align=center;verticalAlign=middle;fontSize=30;fontStyle=1;fontColor=#172b4d;" vertex="1" parent="1">',
    '          <mxGeometry x="540" y="15" width="600" height="65" as="geometry" />',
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
    if kind == "program":
        style = "rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor=#e5f0ff;strokeColor=#5384bf;fontColor=#173858;fontSize=14;spacing=7;"
    else:
        style = "rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor=#fff0db;strokeColor=#cc7923;fontColor=#6b3b13;fontSize=14;spacing=7;"
    if bid in AUTONOMOUS:
        style = style.replace("fillColor=#e5f0ff", "fillColor=#a9c8f5") + "strokeWidth=3;"
    value = escape(f"<b>{line1}</b><br>{line2}")
    lines += [
        f'        <mxCell id="{bid}" value="{value}" style="{style}" vertex="1" parent="{parent}">',
        f'          <mxGeometry x="{x-gx}" y="{y-gy}" width="{BOX_W}" height="{BOX_H}" as="geometry" />',
        '        </mxCell>',
    ]
for eid, source, target, label, points, label_pos, dashed, bidirectional in EDGES:
    ex, ey = frac(points[0], source)
    nx, ny = frac(points[-1], target)
    style = (
        "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=block;endFill=1;"
        "strokeWidth=1.5;strokeColor=#4c607a;fontColor=#253956;fontSize=13;"
        f"labelBackgroundColor=#ffffff;exitX={ex:.6g};exitY={ey:.6g};entryX={nx:.6g};entryY={ny:.6g};jumpStyle=arc;"
    )
    if dashed:
        style += "dashed=1;"
    if bidirectional:
        style += "startArrow=block;startFill=1;"
    lines.append(
        f'        <mxCell id="{eid}" value="{escape(label)}" style="{style}" edge="1" parent="1" source="{source}" target="{target}">'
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

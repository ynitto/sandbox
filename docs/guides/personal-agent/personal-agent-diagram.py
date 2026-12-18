from PIL import Image, ImageDraw, ImageFont
from xml.sax.saxutils import escape
import math
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent

W, H = 2620, 2280
BOX_W, BOX_H = 320, 80
REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
AUTONOMOUS = {"dagu", "dagu-harvest", "copilot"}
STORAGE = "#fff0db"
MODIFIED = "2026-12-19T05:05:00+09:00"

GROUPS = {
    "ms365": ("MS365内", (40, 95, 2540, 180), "#eef6fc", "#7aa7c7"),
    "local": ("ローカルPC", (40, 305, 2540, 1560), "#f7fbf8", "#7ac79a"),
    "gitlab": ("GitLab", (40, 1960, 2540, 230), "#fdf0f0", "#c77a7a"),
}

# 設計段階の候補（未実装）は破線の枠で描く。
DASHED = {"canvas", "canvas-decisions", "info-intake", "info-store"}
# 既定の幅（BOX_W）と違う箱だけ書く。
BOX_WIDTHS = {"canvas": 300, "canvas-decisions": 300}

# id: (parent, line1, line2, x, y, kind)  line2 の \n は役割の折り返し
BOXES = {
    "teams": ("ms365", "Teams", "通知・クイック承認", 650, 145, "program"),
    "automate": ("ms365", "Power Automate", "通知・承認", 1120, 145, "program"),
    "sharepoint": ("ms365", "SharePoint", "依頼・結果・成果物", 1590, 145, "storage"),
    "sync": ("local", "同期フォルダ inbox/outbox", "依頼・結果・成果物", 650, 365, "storage"),
    "dagu": ("local", "Dagu agent-cycle.yaml", "毎分起動", 1120, 365, "program"),
    "info-intake": ("local", "情報インテーク", "設計段階・Teams・メール・Jira", 1590, 365, "storage"),
    "dagu-harvest": ("local", "Dagu harvest DAG", "毎朝起動", 2120, 365, "program"),
    "obsidian-app": ("local", "Obsidianアプリ", "人の画面: フィード・判定\n依頼・相談", 90, 555, "program"),
    "change": ("local", "change-watch", "同期・差分検出", 650, 555, "program"),
    "goalie": ("local", "goalie work", "タスク管理", 1120, 555, "program"),
    "info-store": ("local", "情報ストア", "設計段階・正規化済み", 1590, 555, "storage"),
    "discovery": ("local", "goalie harvest", "未回答・期限・滞留を検出", 2120, 555, "program"),
    "vault": ("local", "Vault agent/ ノート", "提案・フィード・依頼・相談", 90, 785, "storage"),
    "goalie-obsidian": ("local", "goalie obsidian", "Vault同期・判定取り込み", 650, 785, "program"),
    "goalie-cycle": ("local", "goalie cycle", "巡回・評価", 1120, 785, "program"),
    "goalie-proposals": ("local", "goalie proposals", "提案確認・採否（台帳が正本）", 1590, 785, "program"),
    "discovery-store": ("local", ".goalie/discovery", "候補・提案・履歴", 2120, 785, "storage"),
    "jobs": ("local", ".copilot-jobs", "依頼・結果・振り先索引", 650, 975, "storage"),
    "goalie-job": ("local", "goalie job", "依頼取得・結果記録・実行先判定\nツール指示の検証・証拠", 1120, 975, "program"),
    "copilot": ("local", "github copilot", "定期実行・依頼取得（15分CRON）", 1590, 975, "program"),
    "statemachine-store": ("local", ".statemachine", "定型業務の定義", 2120, 975, "storage"),
    "canvas-decisions": ("local", ".goalie/canvas-decisions", "判定依頼（案）", 1700, 1180, "storage"),
    "kiro": ("local", "Kiro CLI", "判断工程", 1120, 1325, "program"),
    "canvas": ("local", "routine作成Canvas", "設計段階・Phase 0で勝てば採用", 1700, 1340, "program"),
    "knowledge": ("local", "ナレッジ系スキル", "検索・記録", 650, 1505, "program"),
    "session": ("local", "github copilot", "フォルダ作業", 1590, 1505, "program"),
    "statemachine-use": ("local", "statemachine-useスキル", "選択・作成・実行", 2120, 1505, "program"),
    "memory": ("local", "ナレッジフォルダ", "記憶", 650, 1695, "storage"),
    "artifacts": ("local", "成果物フォルダ", "資料・レポート", 1120, 1695, "storage"),
    "factory": ("local", "software-factory", "開発自動化", 2120, 1695, "program"),
    "issue": ("gitlab", "Issue（任意）", "Skills経由で作成・記録", 1120, 2030, "storage"),
    "mr": ("gitlab", "MR・CI", "開発成果", 2120, 2030, "storage"),
}

# id, source, target, label, points, label_pos, dashed, bidirectional
# label の \n は改行。
EDGES = [
    ("e1", "teams", "automate", "投稿・返信", [(970,185),(1120,185)], (1045,160), False, True),
    ("e3", "automate", "sharepoint", "依頼・結果JSON", [(1440,185),(1590,185)], (1515,160), False, True),
    ("e5", "sharepoint", "sync", "同期(change-watch)", [(1750,225),(1750,290),(810,290),(810,365)], (1280,290), False, False),
    ("e6", "dagu", "change", "起動", [(1120,385),(995,385),(995,590),(970,590)], (995,520), False, False),
    ("e-dagu-obsidian", "dagu", "goalie-obsidian", "毎分起動", [(1120,385),(995,385),(995,720),(760,720),(760,785)], (870,720), False, False),
    ("e7", "dagu", "goalie-cycle", "起動", [(1440,405),(1515,405),(1515,805),(1440,805)], (1550,620), False, False),
    ("e8", "sync", "change", "依頼JSON", [(810,445),(810,555)], (865,500), False, False),
    ("e9", "change", "goalie", "提出", [(970,615),(1120,615)], (1060,615), False, False),
    ("e11", "goalie-cycle", "jobs", "依頼文・結果回収", [(1200,865),(1200,925),(810,925),(810,975)], (1005,925), False, True),
    ("e13", "goalie-job", "sync", "結果JSON", [(1200,1055),(1200,1085),(55,1085),(55,425),(650,425)], (910,1085), False, False),
    ("e14", "jobs", "goalie-job", "next・結果記録", [(970,1015),(1120,1015)], (1045,990), False, True),
    ("e14-request", "goalie-job", "copilot", "依頼", [(1440,1015),(1590,1015)], (1550,1015), False, False),
    ("e-copilot-session", "copilot", "session", "フォルダ作業\nを起動", [(1620,1055),(1620,1505)], (1620,1300), False, False),
    ("e-engine-kiro", "goalie-job", "kiro", "ゲート通過・予算確保", [(1280,1055),(1280,1325)], (1280,1190), False, False),
    ("e-kiro-fallback", "kiro", "goalie-job", "失敗・上限→待ち行列へ戻す", [(1180,1405),(1180,1440),(1040,1440),(1040,1045),(1120,1045)], (1040,1280), True, False),
    ("e-kiro-result", "kiro", "goalie-job", "判断結果・使用量", [(1120,1365),(1070,1365),(1070,1035),(1120,1035)], (1000,1245), False, False),
    ("e16", "session", "goalie-job", "finish", [(1590,1525),(1540,1525),(1540,1130),(1320,1130),(1320,1055)], (1430,1130), False, False),
    ("e17", "session", "knowledge", "", [(1590,1545),(970,1545)], None, False, False),
    ("e18", "knowledge", "memory", "", [(810,1585),(810,1695)], None, False, False),
    ("e-session-statemachine", "session", "statemachine-use", "定型業務", [(1910,1545),(2120,1545)], (2050,1545), False, False),
    ("e-statemachine-store", "statemachine-use", "statemachine-store", "選択・作成", [(2280,1505),(2280,1055)], (2280,1450), False, False),
    ("e-proposals-job", "goalie-proposals", "goalie-job", "承認後に作成・改善依頼を登録", [(1860,865),(1860,890),(1345,890),(1345,975)], (1680,890), False, False),
    ("e19", "session", "factory", "実行結果", [(1910,1575),(2015,1575),(2015,1735),(2120,1735)], (2015,1650), False, False),
    ("e20", "session", "issue", "必要時に作成・更新", [(1760,1585),(1760,1925),(1280,1925),(1280,2030)], (1480,1925), False, False),
    ("e21", "factory", "mr", "ブランチ・MR", [(2280,1775),(2280,2030)], (2340,1900), False, False),
    ("e22", "dagu-harvest", "discovery", "起動", [(2280,445),(2280,555)], (2325,500), False, False),
    ("e22-proposals", "dagu", "goalie-proposals", "", [(1440,405),(1515,405),(1515,805),(1590,805)], None, False, False),
    ("e22-job", "dagu", "goalie-job", "", [(1440,405),(1515,405),(1515,995),(1440,995)], None, False, False),
    ("e23", "goalie", "discovery", "状態・放置・失敗", [(1380,635),(1380,660),(2120,660),(2120,635)], (1860,660), False, False),
    ("e24", "goalie-proposals", "goalie", "承認済み・限定自動実行", [(1680,785),(1680,700),(1320,700),(1320,635)], (1570,700), False, False),
    ("e-info-intake", "change", "info-intake", "変化検出・取り込み", [(970,565),(1075,565),(1075,475),(1650,475),(1650,445)], (1350,475), True, False),
    ("e-info-store", "info-intake", "info-store", "正規化", [(1750,445),(1750,555)], (1830,500), True, False),
    ("e-info-harvest", "info-store", "discovery", "新着・変化", [(1910,595),(2120,595)], (2015,570), True, False),
    ("e25", "discovery", "discovery-store", "候補作成バッチ", [(2280,635),(2280,785)], (2325,710), False, False),
    ("e-candidate-job", "discovery-store", "goalie-job", "候補作成依頼", [(2280,865),(2280,925),(1395,925),(1395,975)], (1750,925), False, False),
    ("e-candidate-json", "session", "discovery-store", "候補JSON", [(1910,1515),(2090,1515),(2090,890),(2310,890),(2310,865)], (2090,1300), False, False),
    ("e26", "goalie-proposals", "sync", "提案・採否JSON（同じ採否台帳）", [(1910,805),(2015,805),(2015,345),(860,345),(860,365)], (1420,345), False, True),
    ("e27", "session", "artifacts", "資料・レポート作成", [(1640,1585),(1640,1635),(1280,1635),(1280,1695)], (1480,1635), False, False),
    ("e28", "artifacts", "sync", "goalie jobがコピー", [(1200,1775),(1200,1815),(55,1815),(55,425),(650,425)], (910,1815), False, False),
    ("e-work-cycle", "goalie", "goalie-cycle", "タスク状態・評価", [(1280,635),(1280,785)], (1200,690), False, True),
    ("e-store-proposals", "discovery-store", "goalie-proposals", "提案", [(2120,825),(1910,825)], (2065,825), False, False),
    # Obsidian フロントエンド。Vault に書くのは goalie obsidian だけ（フォルダセッションは書かない）。
    ("e-obsidian-vault", "obsidian-app", "vault", "人が閲覧・判定・依頼・相談\nファイル保存", [(250,635),(250,785)], (250,710), False, True),
    ("e-vault-obsidian", "vault", "goalie-obsidian", "人の欄を読む\n自分の欄と\n追記だけ書く", [(410,825),(650,825)], (530,825), False, True),
    ("e-obsidian-jobs", "goalie-obsidian", "jobs", "依頼・相談の登録\n返信の追記", [(720,865),(720,975)], (705,920), False, True),
    ("e-obsidian-proposals", "goalie-obsidian", "goalie-proposals", "判定の取り込み／提案ノートへ写す", [(930,785),(930,750),(1640,750),(1640,785)], (1100,750), False, True),
    ("e-obsidian-sync", "goalie-obsidian", "sync", "返信・確認待ちの\n通知JSON（任意）", [(670,785),(670,760),(560,760),(560,470),(700,470),(700,445)], (560,700), False, False),
    # routine 作成 Canvas（設計段階・未実装）。
    ("e-vault-canvas", "vault", "canvas", "提案ノートから開く（導線未確認）\n待ち一覧はObsidianに集める", [(300,865),(300,1470),(1670,1470),(1670,1390),(1700,1390)], (300,1200), True, False),
    ("e-canvas-session", "canvas", "session", "設計合意をChatへ渡す\n外部通信ゼロ", [(1850,1420),(1850,1505)], (1850,1462), True, False),
    ("e-canvas-decisions", "canvas", "canvas-decisions", "判定依頼を書くだけ\n（台帳は書かない）", [(1850,1340),(1850,1260)], (1850,1300), True, False),
    ("e-decisions-proposals", "canvas-decisions", "goalie-proposals", "取り込み・\n照合（案）", [(1960,1180),(1960,845),(1910,845)], (1960,1115), True, False),
]

img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)

def font(size, bold=False):
    return ImageFont.truetype(BOLD if bold else REG, size)

def box_w(bid):
    return BOX_WIDTHS.get(bid, BOX_W)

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

def dashed_segments(points, color, width=3, dash=11, gap=8):
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        length = math.hypot(x2 - x1, y2 - y1)
        if not length:
            continue
        dx, dy = (x2 - x1) / length, (y2 - y1) / length
        for start in range(0, math.ceil(length), dash + gap):
            end = min(start + dash, length)
            d.line([(x1 + dx * start, y1 + dy * start),
                    (x1 + dx * end, y1 + dy * end)], fill=color, width=width)

def dashed_box(x1, y1, x2, y2, radius, fill, outline, width):
    d.rounded_rectangle((x1, y1, x2, y2), radius=radius, fill=fill)
    r = radius
    for seg in ([(x1 + r, y1), (x2 - r, y1)], [(x2, y1 + r), (x2, y2 - r)],
                [(x2 - r, y2), (x1 + r, y2)], [(x1, y2 - r), (x1, y1 + r)]):
        dashed_segments(seg, outline, width, dash=12, gap=8)
    for (cx, cy), (start, end) in (((x1 + r, y1 + r), (180, 270)), ((x2 - r, y1 + r), (270, 360)),
                                   ((x2 - r, y2 - r), (0, 90)), ((x1 + r, y2 - r), (90, 180))):
        d.arc((cx - r, cy - r, cx + r, cy + r), start, end, fill=outline, width=width)

def arrowhead(start, end, color="#555555"):
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    for offset in (2.65, -2.65):
        tip = (end[0] + 16 * math.cos(angle + offset), end[1] + 16 * math.sin(angle + offset))
        d.line([end, tip], fill=color, width=3)

def draw_arrow(points, label, label_pos, dashed=False, bidirectional=False):
    color = "#555555"
    if dashed:
        dashed_segments(points, color)
    else:
        d.line(points, fill=color, width=3, joint="curve")
    arrowhead(points[-2], points[-1], color)
    if bidirectional:
        arrowhead(points[1], points[0], color)

def draw_label(label, label_pos):
    f = font(20)
    b = d.multiline_textbbox((0, 0), label, font=f, spacing=4, align="center")
    w, h = b[2] - b[0], b[3] - b[1]
    x, y = label_pos
    d.rounded_rectangle((x - w/2 - 7, y - h/2 - 5, x + w/2 + 7, y + h/2 + 7),
                        radius=8, fill="white")
    d.multiline_text((x - w/2 - b[0], y - h/2 - b[1]), label, font=f, fill="#333333",
                     spacing=4, align="center")

text_center((W/2 - 300, 15, W/2 + 300, 80), "パーソナルエージェント", 36, True)
for label, (x, y, w, h), fill, outline in GROUPS.values():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 14), label, font=font(27, True), fill="#333333")

box_font = {}
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    bw = box_w(bid)
    fill = AUTONOMOUS_FILL if bid in AUTONOMOUS else PROGRAM if kind == "program" else STORAGE
    if bid in DASHED:
        dashed_box(x, y, x + bw, y + BOX_H, 18, fill, "#666666", 3)
    else:
        d.rounded_rectangle((x, y, x + bw, y + BOX_H), radius=18, fill=fill, outline="#666666",
                            width=6 if bid in AUTONOMOUS else 2)
    lines = [line1] + line2.split("\n")
    spacing = 7 if len(lines) == 2 else 3
    size = fit_size(lines, bw, BOX_H, spacing=spacing)
    box_font[bid] = size
    text_center((x, y, x + bw, y + BOX_H), "\n".join(lines), size, spacing=spacing)

# 線を先に全部描き、ラベルを最後に重ねる（ラベルが他の線に隠れないように）。
for _, _, _, label, points, label_pos, dashed, bidirectional in EDGES:
    draw_arrow(points, label, label_pos, dashed, bidirectional)
for _, _, _, label, points, label_pos, dashed, bidirectional in EDGES:
    if label and label_pos:
        draw_label(label, label_pos)

png_path = OUTPUT_DIR / "personal-agent.png"
img.save(png_path)

# draw.io, using the same absolute layout.
def frac(point, box_id):
    _, _, _, x, y, _ = BOXES[box_id]
    return (point[0] - x) / box_w(box_id), (point[1] - y) / BOX_H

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
    if bid in DASHED:
        style += "dashed=1;strokeWidth=2;"
    value = escape(f"<b>{line1}</b><br>{line2}".replace("\n", "<br>"))
    lines += [
        f'        <mxCell id="{bid}" value="{value}" style="{style}" vertex="1" parent="{parent}">',
        f'          <mxGeometry x="{x-gx}" y="{y-gy}" width="{box_w(bid)}" height="{BOX_H}" as="geometry" />',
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

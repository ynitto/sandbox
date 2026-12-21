"""パーソナルエージェントの構成図（personal-agent.png / personal-agent.drawio）を生成する。"""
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
MODIFIED = "2026-12-20T13:30:00+09:00"

TITLE = "パーソナルエージェント"
AUTONOMOUS = {"dagu", "copilot"}
MODIFIED = "2026-12-21T18:00:00+09:00"

GROUPS = {
    "ms365": ("MS365内", (40, 95, 2540, 180), "#eef6fc", "#7aa7c7"),
    "local": ("ローカルPC", (40, 305, 2540, 1560), "#f7fbf8", "#7ac79a"),
    "gitlab": ("GitLab", (40, 1960, 2540, 230), "#fdf0f0", "#c77a7a"),
}

# 既定（BOX_W）と違う幅の箱だけ書く。
WIDTHS = {"hub-stages": 790}

def width(box_id):
    return WIDTHS.get(box_id, BOX_W)

# id: (parent, line1, line2, x, y, kind)  line2 の \n は役割の折り返し
BOXES = {
    "teams": ("ms365", "Teams", "通知・クイック承認", 650, 145, "program"),
    "automate": ("ms365", "Power Automate", "通知・承認", 1120, 145, "program"),
    "sharepoint": ("ms365", "SharePoint", "依頼・結果・成果物", 1590, 145, "storage"),
    "sync": ("local", "同期フォルダ inbox/outbox", "依頼・結果・提案・採否", 650, 365, "storage"),
    "dagu": ("local", "Dagu（DAG は 2 本）", "agent-cycle 毎分: ① 受付 → ② goalie run\nagent-batch 毎分: goalie batch", 1120, 365, "program"),
    "intake": ("local", "goalie intake（バッチの段）", "Teams・メール・Redmine… はアダプタ\n→ inbox・原文の保管", 1590, 365, "program"),
    "discovery": ("local", "goalie harvest（バッチの段）", "目標ごとに放置・失敗・期限を検出", 2120, 365, "program"),
    "obsidian-app": ("local", "Obsidianアプリ", "人の画面: フィードで選ぶ・判定\n依頼・相談", 90, 555, "program"),
    "change": ("local", "change-watch", "同期・差分検出", 650, 555, "program"),
    "run": ("local", "goalie run（起動係・薄い）", "段の表を見て番の段を呼ぶだけ\n段の中身・Obsidian は知らない", 1120, 555, "program"),
    "batch": ("local", "goalie batch", "番を決めて 1 回 1 件・前景で\n取り込み・要約・片付け・today・harvest", 1590, 555, "program"),
    "vault": ("local", "Vault agent/ と inbox/", "フィード・提案・依頼・相談\ninbox は intake の持ち物", 90, 785, "storage"),
    "vault-stage": ("local", "goalie vault（今日-試作.md 以外を書く）", "import: 人の欄・判定・依頼を読む\nexport: 台帳の状態をノートへ", 650, 785, "program"),
    "hub-stages": ("local", "ハブの段（Vault には書かない）",
                   "proposals: 採否の正本・Teams との出し入れ → cycle: 承認済みを仕事に・巡回\n→ jobs: 受け箱への登録・振り先・結果の回収・滞留", 1120, 785, "program"),
    "hub": ("local", ".goalie/ 設定と台帳", "config/goalie.json・仕事・採否・既読\n実行の記録（毎分・バッチ）", 2120, 785, "storage"),
    "jobs": ("local", ".copilot-jobs（変えない）", "依頼・結果・振り先索引", 650, 975, "storage"),
    "goalie-job": ("local", "goalie job", "依頼取得・結果記録・実行先判定\nツール指示の検証・証拠", 1120, 975, "program"),
    "copilot": ("local", "github copilot", "ハブの定期実行（15分CRON）\njob next・提案の下書き", 1590, 975, "program"),
    "today-note": ("local", "今日-試作.md（Vault agent/）", "鮮度を確認できた候補と結果だけ表示\n今日.md とは別", 90, 1120, "storage"),
    "today": ("local", "goalie today（試作・実機未確認）",
              "材料の準備・候補の表示・承認と結果の記録\nウィザードで既定 ON・OFF に戻せる", 590, 1120, "program"),
    "today-ledger": ("local", "承認台帳 SQLite", ".goalie/today-pilot/\n承認した版・作業・結果", 590, 1310, "storage"),
    "kiro": ("local", "Kiro CLI", "判断工程", 1120, 1325, "program"),
    "statemachine-store": ("local", ".statemachine", "定型業務の定義", 2120, 1325, "storage"),
    "knowledge": ("local", "ナレッジ系スキル", "検索・記録", 650, 1505, "program"),
    "session": ("local", "github copilot", "フォルダ作業", 1590, 1505, "program"),
    "statemachine-use": ("local", "statemachine-useスキル", "選択・作成・実行", 2120, 1505, "program"),
    "memory": ("local", "ナレッジフォルダ", "記憶・VaultのWiki\nTeams・メールの原文（sources）", 650, 1695, "storage"),
    "artifacts": ("local", "成果物フォルダ", "資料・レポート", 1120, 1695, "storage"),
    "factory": ("local", "software-factory", "開発自動化", 2120, 1695, "program"),
    "issue": ("gitlab", "Issue（任意）", "Skills経由で作成・記録", 1120, 2030, "storage"),
    "mr": ("gitlab", "MR・CI", "開発成果", 2120, 2030, "storage"),
}

# id, source, target, label, points, label_pos, bidirectional
EDGES = [
    ("e1", "teams", "automate", "投稿・返信", [(970,185),(1120,185)], (1045,160), True),
    ("e3", "automate", "sharepoint", "依頼・結果JSON", [(1440,185),(1590,185)], (1515,160), True),
    ("e5", "sharepoint", "sync", "同期(change-watch)", [(1750,225),(1750,290),(810,290),(810,365)], (1280,290), False),
    ("e6", "dagu", "change", "① 受付", [(1120,385),(995,385),(995,590),(970,590)], (995,520), False),
    ("e-dagu-run", "dagu", "run", "② 毎分", [(1280,445),(1280,555)], (1280,500), False),
    ("e-dagu-batch", "dagu", "batch", "agent-batch", [(1440,405),(1515,405),(1515,575),(1590,575)], (1515,500), False),
    ("e8", "sync", "change", "依頼JSON", [(810,445),(810,555)], (865,500), False),
    ("e-change-jobs", "change", "jobs", "依頼を登録", [(650,595),(600,595),(600,1015),(650,1015)], (600,930), False),
    ("e-run-vault", "run", "vault-stage", "前に import・後に export", [(1150,635),(1150,700),(810,700),(810,785)], (960,700), False),
    ("e-run-hub", "run", "hub-stages", "② ハブの段", [(1300,635),(1300,785)], (1300,710), False),
    ("e-batch-intake", "batch", "intake", "取り込み", [(1750,555),(1750,445)], (1750,500), False),
    ("e-batch-harvest", "batch", "discovery", "harvest", [(1910,565),(1990,565),(1990,405),(2120,405)], (1990,480), False),
    ("e-batch-hub", "batch", "hub", "番を決める・実行を記録", [(1910,615),(2280,615),(2280,785)], (2140,615), True),
    ("e-intake-vault", "intake", "vault", "共通形式で inbox へ", [(1620,365),(1620,330),(470,330),(470,805),(410,805)], (1100,330), False),
    ("e-intake-memory", "intake", "memory", "許可したチャンネルをスレッドごとに写す（Wiki の sources/）",
     [(1910,425),(2060,425),(2060,1460),(620,1460),(620,1735),(650,1735)], (1300,1460), False),
    ("e-obsidian-vault", "obsidian-app", "vault", "人が閲覧・判定・依頼・相談\nファイル保存", [(250,635),(250,785)], (250,710), True),
    ("e-vault-stage", "vault-stage", "vault", "人の欄を読む\n自分の欄と\n追記だけ書く", [(650,825),(410,825)], (530,825), True),
    ("e-vault-hub", "vault-stage", "hub-stages", "台帳を介す", [(970,825),(1120,825)], (1045,825), True),
    ("e-hub-ledger", "hub-stages", "hub", "台帳を読み書き", [(1910,825),(2120,825)], (2030,825), True),
    ("e-hub-sync", "hub-stages", "sync", "提案・結果\nJSON", [(1140,785),(1140,740),(1030,740),(1030,480),(930,480),(930,445)], (1030,600), True),
    ("e-hub-jobs", "hub-stages", "jobs", "依頼・相談の登録\n結果の回収", [(1180,865),(1180,925),(810,925),(810,975)], (995,925), True),
    ("e14", "jobs", "goalie-job", "next・結果記録", [(970,1015),(1120,1015)], (1045,990), True),
    ("e14-request", "goalie-job", "copilot", "依頼・報告", [(1440,1015),(1590,1015)], (1530,990), True),
    ("e-copilot-session", "copilot", "session", "フォルダ作業\nを起動", [(1620,1055),(1620,1505)], (1620,1300), False),
    ("e-engine-kiro", "goalie-job", "kiro", "ゲート通過・予算確保", [(1280,1055),(1280,1325)], (1280,1190), False),
    ("e-kiro-fallback", "kiro", "goalie-job", "失敗・上限時は待ち行列へ戻す", [(1180,1405),(1180,1440),(1040,1440),(1040,1045),(1120,1045)], (1040,1280), False),
    ("e-kiro-result", "kiro", "goalie-job", "判断結果・使用量", [(1120,1365),(1070,1365),(1070,1035),(1120,1035)], (1000,1245), False),
    ("e16", "session", "goalie-job", "finish", [(1590,1525),(1540,1525),(1540,1130),(1320,1130),(1320,1055)], (1430,1130), False),
    ("e17", "session", "knowledge", "", [(1590,1545),(970,1545)], None, False),
    ("e18", "knowledge", "memory", "", [(810,1585),(810,1695)], None, False),
    ("e-session-statemachine", "session", "statemachine-use", "定型業務", [(1910,1545),(2120,1545)], (2050,1545), False),
    ("e-statemachine-store", "statemachine-use", "statemachine-store", "選択・作成", [(2280,1505),(2280,1405)], (2340,1455), False),
    ("e19", "session", "factory", "実行結果", [(1910,1575),(2015,1575),(2015,1735),(2120,1735)], (2015,1650), False),
    ("e20", "session", "issue", "必要時に作成・更新", [(1760,1585),(1760,1925),(1280,1925),(1280,2030)], (1480,1925), False),
    ("e21", "factory", "mr", "ブランチ・MR", [(2280,1775),(2280,2030)], (2340,1900), False),
    ("e27", "session", "artifacts", "資料・レポート作成", [(1640,1585),(1640,1635),(1280,1635),(1280,1695)], (1480,1635), False),
    ("e28", "artifacts", "sync", "jobs 段が結果と一緒にコピー", [(1200,1775),(1200,1815),(55,1815),(55,425),(650,425)], (910,1815), False),
    ("e-batch-today", "batch", "today", "today（15 分ごと）", [(1910,590),(1935,590),(1935,1090),(850,1090),(850,1120)], (1465,1090), False),
    ("e-inbox-today", "vault", "today", "インテークの投稿を読む", [(330,865),(330,1085),(700,1085),(700,1120)], (560,1085), False),
    ("e-today-note", "today", "today-note", "候補・結果", [(590,1140),(410,1140)], (500,1140), False),
    ("e-note-today", "today-note", "today", "人のOK", [(410,1180),(590,1180)], (500,1180), False),
    ("e-app-note", "obsidian-app", "today-note", "人が読む\nOK を押す", [(410,610),(440,610),(440,1160),(410,1160)], (440,950), True),
    ("e-today-ledger", "today", "today-ledger", "承認・結果を記録", [(750,1200),(750,1310)], (750,1255), True),
    ("e-today-copilot", "today", "copilot", "Copilot 転送は手動\n（自動配送は未接続）", [(910,1160),(1870,1160),(1870,1055)], (1745,1160), True),
]
# プログラムがまだつながっていない（人が手で受け渡す）経路。破線で描く。
DASHED = {"e-today-copilot"}
# 位置を手で決めた新しい要素。ほかの箱・ラベルと重なったら生成を止める。
CHECKED_BOXES = {"today", "today-note", "today-ledger"}
CHECKED_EDGES = {"e-batch-today", "e-inbox-today", "e-today-note", "e-note-today", "e-app-note",
                 "e-today-ledger", "e-today-copilot"}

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
    for eid in CHECKED_EDGES:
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

"""Obsidian 周りの配線図（obsidian-wiring.png / obsidian-wiring.drawio）を生成する。

全体の構成図（personal-agent-diagram.py）と同じ流儀で描く。
青=プログラム、オレンジ=ストレージ。太枠・濃い塗りは自分で起動する Dagu と Copilot 定期実行だけ。
矢印の文字の先頭で種類を分ける: 「呼ぶ」=プログラムの起動、「ファイル」=ファイルの読み書き、「人」=人の操作。
"""
from PIL import Image, ImageDraw, ImageFont
from xml.sax.saxutils import escape
import math
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent

W, H = 3150, 1450
BOX_W, BOX_H = 320, 86
REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
AUTONOMOUS = {"dagu", "copilot"}
STORAGE = "#fff0db"
PERSON = "#ffffff"
MODIFIED = "2026-12-19T22:00:00+09:00"

# 矢印の種類ごとの色（PNG と draw.io で同じ）。
EDGE_COLORS = {"call": "#2f5f9e", "file": "#a8621c", "person": "#555555"}

GROUPS = {
    "ms365": ("MS365内", (560, 95, 2560, 150), "#eef6fc", "#7aa7c7"),
    "local": ("ローカルPC", (30, 280, 3090, 1130), "#f7fbf8", "#7ac79a"),
    "vault": ("Vault agent/", (50, 500, 460, 700), "#fffaf2", "#cc9a5a"),
}

# 既定（BOX_W × BOX_H）と違う箱だけ書く。
BOX_SIZES = {
    "person": (420, BOX_H), "obsidian-app": (420, BOX_H), "dagu": (440, BOX_H),
    "today": (420, 100), "ideas": (420, 100), "requests": (420, 100),
    "threads": (420, 100), "feed": (420, 100),
}

C1, C2, C3, C4, C5 = 780, 1240, 1700, 2160, 2700
R1, R2, R3, R4 = 520, 720, 1040, 1250

# id: (parent, line1, line2, x, y, kind)  line2 の \n は役割の折り返し
BOXES = {
    "person": (None, "人", "読む・判定する・依頼や相談を書く", 70, 140, "person"),
    "teams": ("ms365", "Teams", "通知・クイック承認", C4, 140, "program"),
    "automate": ("ms365", "Power Automate", "通知・承認の中継", C5, 140, "program"),
    "obsidian-app": ("local", "Obsidianアプリ", "人の画面（今日.md・一覧・ボタン）", 70, 340, "program"),
    "dagu": ("local", "Dagu agent-cycle", "毎分起動するだけ（状態は持たない）", 1250, 330, "program"),
    # Vault のノート。2 行目は欄の持ち分（人の欄 / goalie の欄）。
    "today": ("vault", "今日.md", "ホーム: 新着・判定待ち・動いている依頼", 70, 560, "storage"),
    "ideas": ("vault", "ideas/ 提案ノート", "人: decision・decision_reason\ngoalie: status・decided_via・経過", 70, 675, "storage"),
    "requests": ("vault", "requests/ 依頼ノート", "人: 依頼の本文・submit・followup\ngoalie: status・progress・結果・経過", 70, 790, "storage"),
    "threads": ("vault", "threads/ スレッドノート", "人: ### 人 の発言・submit_seq\ngoalie: status・handled_seq・返信の追記", 70, 905, "storage"),
    "feed": ("vault", "feed/ フィードノート", "goalie: 結果・通知・期限・出来事を作る\n人: seen・pinned・提案を作る・見送る", 70, 1020, "storage"),
    "proposals": ("local", "goalie proposals", "export・import-decisions\n提案の書き出し・採否の取り込み", C2, R1, "program"),
    "cycle": ("local", "goalie cycle", "承認済み提案の登録・巡回", C3, R1, "program"),
    "job-export": ("local", "goalie job", "export-results・route-sync\ndetect-stuck（結果・振り先・滞留）", C4, R1, "program"),
    "change-watch": ("local", "change-watch", "Teamsの依頼を受け付ける", C5, R1, "program"),
    "obsidian": ("local", "goalie obsidian", "Vault同期・判定取り込み・出来事\n依頼・相談の登録・返信の転記", C1, R2, "program"),
    "ledger": ("local", "採否台帳", "提案キュー・採否の正本\n（Obsidian・Teams共通）", C2, R2, "storage"),
    "jobs": ("local", ".copilot-jobs 受け箱", "依頼・結果・振り先索引", 1930, R2, "storage"),
    "sync": ("local", "同期フォルダ", "inbox・outbox・proposal-inbox", C5, R2, "storage"),
    "kiro": ("local", "Kiro CLI", "判断工程", C1, R3, "program"),
    "job-next": ("local", "goalie job", "next・finish\n依頼取得・報告の記録", C4, R3, "program"),
    "copilot": ("local", "github copilot", "ハブの定期実行（15分CRON）\njob next・提案の下書き", C5, R3, "program"),
    "session": ("local", "github copilot", "フォルダ作業", C5, R4, "program"),
}

BUS_Y = 465
DAGU_X = 1470

# id, source, target, kind, label, points, label_pos, bidirectional
# kind: call=呼ぶ / file=ファイルの読み書き / person=人の操作。label の \n は改行。
EDGES = [
    # 人と Obsidian。Obsidian と goalie が互いを呼ぶ矢印はない。
    ("p-app", "person", "obsidian-app", "person", "人: 見る・判定・書く",
     [(280, 226), (280, 340)], (280, 252), False),
    ("p-vault", "obsidian-app", "vault", "person", "人: 人の欄を書いて保存",
     [(380, 426), (380, 500)], (380, 463), True),
    # Dagu は毎分 5 つを呼ぶだけ。ラベルは幹に 1 つ。
    ("d-obsidian", "dagu", "obsidian", "call", "",
     [(DAGU_X, 416), (DAGU_X, BUS_Y), (940, BUS_Y), (940, R2)], None, False),
    ("d-proposals", "dagu", "proposals", "call", "",
     [(DAGU_X, 416), (DAGU_X, BUS_Y), (1400, BUS_Y), (1400, R1)], None, False),
    ("d-cycle", "dagu", "cycle", "call", "呼ぶ（毎分）",
     [(DAGU_X, 416), (DAGU_X, BUS_Y), (1860, BUS_Y), (1860, R1)], (1665, BUS_Y), False),
    ("d-job", "dagu", "job-export", "call", "",
     [(DAGU_X, 416), (DAGU_X, BUS_Y), (2320, BUS_Y), (2320, R1)], None, False),
    ("d-cw", "dagu", "change-watch", "call", "",
     [(DAGU_X, 416), (DAGU_X, BUS_Y), (2860, BUS_Y), (2860, R1)], None, False),
    # goalie obsidian の読み書き。
    ("o-vault", "obsidian", "vault", "file", "ファイル: 人の欄を読む\ngoalieの欄と\n返信の追記だけ書く",
     [(C1, 763), (510, 763)], (645, 763), True),
    ("o-ledger", "obsidian", "ledger", "file", "ファイル:\n判定を記録\n状態を読む",
     [(1100, 763), (C2, 763)], (1170, 763), True),
    ("o-jobs", "obsidian", "jobs", "file", "ファイル: 依頼・相談・選んだ出来事の提案依頼を登録／結果を読む\n（返信は数分〜数十分後）",
     [(1000, 806), (1000, 845), (2010, 845), (2010, 806)], (1400, 845), True),
    ("o-sync", "obsidian", "sync", "file", "ファイル: 返信・確認待ちの通知JSON（任意・高速レーン除く）",
     [(900, 806), (900, 905), (2780, 905), (2780, 806)], (1500, 905), False),
    ("o-kiro", "obsidian", "kiro", "call", "呼ぶ: 高速レーン\nスレッドの短い相談だけ\n（400字以下・ツール指示/添付なし・予算あり）",
     [(860, 806), (860, R3)], (860, 965), True),
    # goalie proposals。提案ノートは判定待ちの提案だけ作る（判定の取り込みは goalie obsidian）。
    ("pr-ideas", "proposals", "ideas", "file", "ファイル: 判定待ちの\n提案ノートを作る",
     [(C2, 545), (560, 545), (560, 700), (490, 700)], (750, 545), False),
    ("pr-ledger", "proposals", "ledger", "file", "ファイル: 提案・採否",
     [(1350, 606), (1350, R2)], (1350, 663), True),
    ("pr-sync", "proposals", "sync", "file", "ファイル: 提案JSON／Teamsの採否JSON",
     [(1520, 606), (1520, 655), (1705, 655), (1705, 955), (2860, 955), (2860, 806)], (1900, 955), True),
    # goalie cycle。承認済みの提案を仕事として登録する。
    ("ledger-cycle", "ledger", "cycle", "file", "ファイル:\n承認済み提案",
     [(1560, 750), (1620, 750), (1620, 580), (C3, 580)], (1630, 690), False),
    ("cycle-jobs", "cycle", "jobs", "file", "ファイル: 依頼文\n結果回収",
     [(1960, 606), (1960, R2)], (1960, 663), True),
    # goalie job（Dagu 側）。
    ("jx-jobs", "job-export", "jobs", "file", "ファイル: 結果\n振り先索引",
     [(2200, 606), (2200, R2)], (2200, 663), True),
    ("jx-sync", "job-export", "sync", "file", "ファイル: 通知JSON",
     [(2480, 580), (2600, 580), (2600, 763), (C5, 763)], (2600, 715), False),
    ("jx-feed", "job-export", "feed", "file", "ファイル: 結果・滞留のフィードノートを作る",
     [(2460, R1), (2460, 495), (3100, 495), (3100, 1370), (560, 1370), (560, 1070), (490, 1070)],
     (1500, 1370), False),
    # change-watch（Teams 受付）。登録は goalie job run を呼んで行う。
    ("sync-cw", "sync", "change-watch", "file", "ファイル: 依頼JSON",
     [(2940, R2), (2940, 606)], (2940, 663), False),
    ("cw-jobs", "change-watch", "jobs", "call", "呼ぶ: goalie job run\n（依頼を登録）",
     [(2730, 606), (2730, 650), (2300, 650), (2300, 763), (2250, 763)], (2470, 650), False),
    # MS365 との往復。
    ("teams-pa", "teams", "automate", "person", "人: Teamsで見る\nクイック承認",
     [(2480, 183), (C5, 183)], (2590, 183), True),
    ("pa-sync", "automate", "sync", "file", "同期:\nSharePoint経由",
     [(3020, 183), (3070, 183), (3070, 763), (3020, 763)], (3070, 400), True),
    # Copilot の定期実行。フォルダ作業は Vault に書かない。
    ("cp-next", "copilot", "job-next", "call", "呼ぶ: job next\n（15分間隔）",
     [(C5, 1083), (2480, 1083)], (2590, 1083), False),
    ("next-jobs", "job-next", "jobs", "file", "ファイル: 依頼を取得\n報告を記録",
     [(2220, R3), (2220, 806)], (2220, 1000), True),
    ("cp-session", "copilot", "session", "call", "呼ぶ: 起動",
     [(2860, 1126), (2860, R4)], (2860, 1188), False),
    ("session-finish", "session", "job-next", "call", "呼ぶ: job finishで報告\n（Vaultには書かない）",
     [(C5, 1293), (2320, 1293), (2320, 1126)], (2510, 1293), False),
]

img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)


def font(size, bold=False):
    return ImageFont.truetype(BOLD if bold else REG, size)


def box_size(bid):
    return BOX_SIZES.get(bid, (BOX_W, BOX_H))


def box_rect(bid):
    _, _, _, x, y, _ = BOXES[bid]
    w, h = box_size(bid)
    return x, y, x + w, y + h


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
    widths, _, total = text_size(lines, size, spacing)
    assert max(widths) <= width - 10 and total <= height - 6, f"文字が箱に収まりません: {lines}"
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


def arrowhead(start, end, color):
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    for offset in (2.65, -2.65):
        tip = (end[0] + 16 * math.cos(angle + offset), end[1] + 16 * math.sin(angle + offset))
        d.line([end, tip], fill=color, width=3)


def draw_arrow(points, kind, bidirectional=False):
    color = EDGE_COLORS[kind]
    d.line(points, fill=color, width=3, joint="curve")
    arrowhead(points[-2], points[-1], color)
    if bidirectional:
        arrowhead(points[1], points[0], color)


def label_rect(label, label_pos):
    f = font(20)
    b = d.multiline_textbbox((0, 0), label, font=f, spacing=4, align="center")
    w, h = b[2] - b[0], b[3] - b[1]
    x, y = label_pos
    return (x - w/2 - 7, y - h/2 - 5, x + w/2 + 7, y + h/2 + 7), b


def draw_label(label, label_pos):
    f = font(20)
    rect, b = label_rect(label, label_pos)
    d.rounded_rectangle(rect, radius=8, fill="white")
    x1, y1 = rect[0] + 7, rect[1] + 5
    d.multiline_text((x1 - b[0], y1 - b[1]), label, font=f, fill="#333333", spacing=4, align="center")


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


text_center((W/2 - 400, 15, W/2 + 400, 80), "Obsidian 周りの配線（Dagu・goalie・Copilot）", 34, True)
for gid, (label, (x, y, w, h), fill, outline) in GROUPS.items():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 12), label, font=font(25 if gid == "vault" else 27, True), fill="#333333")

box_font = {}
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    bw, bh = box_size(bid)
    fill = AUTONOMOUS_FILL if bid in AUTONOMOUS else {"program": PROGRAM, "storage": STORAGE}.get(kind, PERSON)
    d.rounded_rectangle((x, y, x + bw, y + bh), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    lines = [line1] + line2.split("\n")
    spacing = 7 if len(lines) == 2 else 3
    size = fit_size(lines, bw, bh, spacing=spacing)
    box_font[bid] = size
    text_center((x, y, x + bw, y + bh), "\n".join(lines), size, spacing=spacing)

# 線を先に全部描き、ラベルを最後に重ねる（ラベルが他の線に隠れないように）。
for _, _, _, kind, _, points, _, bidirectional in EDGES:
    draw_arrow(points, kind, bidirectional)

labels = [(label, pos) for _, _, _, _, label, _, pos, _ in EDGES if label and pos]
rects = [label_rect(label, pos)[0] for label, pos in labels]
for i, a in enumerate(rects):
    for j in range(i + 1, len(rects)):
        assert not overlaps(a, rects[j]), f"ラベルが重なっています: {labels[i][0]!r} と {labels[j][0]!r}"
    for bid in BOXES:
        assert not overlaps(a, box_rect(bid)), f"ラベルが箱に重なっています: {labels[i][0]!r} と {bid}"
for label, pos in labels:
    draw_label(label, pos)

png_path = OUTPUT_DIR / "obsidian-wiring.png"
img.save(png_path)


# draw.io, using the same absolute layout.
def node_rect(node_id):
    if node_id in GROUPS:
        x, y, w, h = GROUPS[node_id][1]
        return x, y, w, h
    x1, y1, x2, y2 = box_rect(node_id)
    return x1, y1, x2 - x1, y2 - y1


def frac(point, node_id):
    x, y, w, h = node_rect(node_id)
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


def group_origin(parent):
    """draw.io の子の座標は親（swimlane）からの相対。入れ子の Vault は ローカルPC の中。"""
    if parent is None:
        return 0, 0
    x, y = GROUPS[parent][1][:2]
    return x, y


GROUP_PARENT = {"ms365": None, "local": None, "vault": "local"}

lines = [
    f'<mxfile host="app.diagrams.net" modified="{MODIFIED}" agent="Muse" version="24.0.0">',
    '  <diagram id="obsidian-wiring" name="Obsidian 周りの配線">',
    f'    <mxGraphModel dx="1200" dy="800" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{W}" pageHeight="{H}" math="0" shadow="0">',
    '      <root>',
    '        <mxCell id="0" />',
    '        <mxCell id="1" parent="0" />',
    '        <mxCell id="title" value="Obsidian 周りの配線（Dagu・goalie・Copilot）" style="text;html=1;align=center;verticalAlign=middle;fontSize=28;fontStyle=1;fontColor=#172b4d;" vertex="1" parent="1">',
    f'          <mxGeometry x="{W//2 - 400}" y="15" width="800" height="65" as="geometry" />',
    '        </mxCell>',
]
for gid, (label, (x, y, w, h), fill, outline) in GROUPS.items():
    parent = GROUP_PARENT[gid]
    ox, oy = group_origin(parent)
    lines += [
        f'        <mxCell id="{gid}" value="{escape(label)}" style="swimlane;html=1;startSize=42;rounded=1;arcSize=12;fontStyle=1;fontSize=19;align=left;spacingLeft=18;fillColor={fill};swimlaneFillColor={fill};strokeColor={outline};fontColor=#172b4d;collapsible=0;" vertex="1" parent="{parent or 1}">',
        f'          <mxGeometry x="{x - ox}" y="{y - oy}" width="{w}" height="{h}" as="geometry" />',
        '        </mxCell>',
    ]
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    ox, oy = group_origin(parent)
    bw, bh = box_size(bid)
    font_size = max(10, round(14 * box_font[bid] / 23))
    if kind == "program":
        style = f"rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor=#e5f0ff;strokeColor=#5384bf;fontColor=#173858;fontSize={font_size};spacing=7;"
    elif kind == "storage":
        style = f"rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor=#fff0db;strokeColor=#cc7923;fontColor=#6b3b13;fontSize={font_size};spacing=7;"
    else:
        style = f"rounded=1;arcSize=14;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#666666;fontColor=#222222;fontSize={font_size};spacing=7;"
    if bid in AUTONOMOUS:
        style = style.replace("fillColor=#e5f0ff", "fillColor=#a9c8f5") + "strokeWidth=3;"
    value = escape(f"<b>{line1}</b><br>{line2}".replace("\n", "<br>"))
    lines += [
        f'        <mxCell id="{bid}" value="{value}" style="{style}" vertex="1" parent="{parent or 1}">',
        f'          <mxGeometry x="{x - ox}" y="{y - oy}" width="{bw}" height="{bh}" as="geometry" />',
        '        </mxCell>',
    ]
for eid, source, target, kind, label, points, label_pos, bidirectional in EDGES:
    ex, ey = frac(points[0], source)
    nx, ny = frac(points[-1], target)
    color = EDGE_COLORS[kind]
    style = (
        "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=block;endFill=1;"
        f"strokeWidth=1.5;strokeColor={color};fontColor=#253956;fontSize=13;"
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

drawio_path = OUTPUT_DIR / "obsidian-wiring.drawio"
drawio_path.write_text("\n".join(lines), encoding="utf-8")
print(png_path)
print(drawio_path)

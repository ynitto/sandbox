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

BOX_W, BOX_H = 320, 86
REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
STORAGE = "#fff0db"
PERSON = "#ffffff"

# 矢印の種類ごとの色（PNG と draw.io で同じ）。
EDGE_COLORS = {"call": "#2f5f9e", "file": "#a8621c", "person": "#555555"}

TITLE = "Obsidian 周りの配線（Dagu・goalie・Copilot）"
W, H = 3150, 1700
AUTONOMOUS = {'copilot', 'dagu-cycle', 'dagu-batch'}
MODIFIED = '2026-12-21T23:00:00+09:00'

GROUPS = {'ms365': ('MS365内', (560, 95, 2560, 150), '#eef6fc', '#7aa7c7'),
 'local': ('ローカルPC', (30, 280, 3090, 1390), '#f7fbf8', '#7ac79a'),
 'vault': ('Vault', (50, 650, 460, 480), '#fffaf2', '#cc9a5a'),
 'goalie': ('Goalie：サブコマンド', (650, 485, 1890, 520), '#edf5ff', '#5384bf'),
 'hub': ('ハブ .goalie/', (1700, 1080, 840, 200), '#fffaf2', '#cc9a5a')}

BOX_SIZES = {'person': (420, 86),
 'obsidian-app': (420, 86),
 'dagu-cycle': (440, 100),
 'dagu-batch': (440, 100),
 'today': (420, 100),
 'inbox': (420, 100),
 'notes': (420, 100),
 'config': (780, 100),
 'run': (520, 100),
 'vault-stage': (310, 72),
 'request-check': (310, 72),
 'proposals': (310, 72),
 'cycle': (310, 72),
 'job-next': (520, 100),
 'batch': (520, 100),
 'intake': (310, 72)}

# id: (parent, line1, line2, x, y, kind)
BOXES = {'person': (None, '人', '読む・判定する・依頼や相談を書く', 70, 140, 'person'),
 'teams': ('ms365', 'Teams', '通知・クイック承認', 2160, 140, 'program'),
 'automate': ('ms365', 'Power Automate', '通知・承認の中継', 2700, 140, 'program'),
 'obsidian-app': ('local', 'Obsidianアプリ', '人の画面（ホーム・一覧・ボタン）', 70, 340, 'program'),
 'dagu-cycle': ('local', 'Dagu: agent-cycle', '', 1250, 330, 'program'),
 'dagu-batch': ('local', 'Dagu: agent-batch', '', 680, 330, 'program'),
 'today': ('vault', 'agent/today.md', 'ホーム・候補・承認・結果', 70, 710, 'storage'),
 'inbox': ('vault', 'inbox/', '情報インテーク', 70, 1000, 'storage'),
 'config': ('hub', '設定・台帳・記録', 'goalie.json・採否・依頼状態・診断', 1730, 1140, 'storage'),
 'notes': ('vault', '運用ノート', 'ideas/・requests/・threads/・feed/', 70, 825, 'storage'),
 'change-watch': ('local', 'change-watch', '', 2700, 670, 'program'),
 'sync': ('local', '同期フォルダ', '依頼・採否・結果', 2700, 910, 'storage'),
 'jobs': ('local', '.copilot-jobs', '依頼・結果', 2700, 1110, 'storage'),
 'job-next': ('goalie', 'job', '', 1930, 545, 'program'),
 'copilot': ('local', 'GitHub Copilot', '', 2700, 1290, 'program'),
 'intake': ('goalie', 'intake', '', 1250, 875, 'program'),
 'batch': ('goalie', 'batch', '', 680, 860, 'program'),
 'wiki': ('local', 'llm-wiki/sources/', '原文の保管先（許可範囲）', 1620, 1550, 'storage'),
 'session': ('local', 'Copilot 作業先', '', 2700, 1480, 'program'),
 'raw': ('local', 'Teams・メールの生データ', 'Goalie の外（読むだけ）', 1090, 1550, 'storage'),
 'run': ('goalie', 'run', '', 680, 545, 'program'),
 'vault-stage': ('goalie', 'vault', '', 680, 705, 'program'),
 'proposals': ('goalie', 'proposal', '', 1040, 705, 'program'),
 'cycle': ('goalie', 'work', '', 1400, 705, 'program'),
 'request-check': ('goalie', 'request', '', 1730, 785, 'program')}

# id, source, target, kind, label, points, label_pos, bidirectional
EDGES = [
 ('p-app','person','obsidian-app','person','読む・操作',[(280,226),(280,340)],(280,275),False),
 ('p-vault','obsidian-app','today','person','',[(380,426),(380,710)],None,False),
 ('d-cw','dagu-cycle','change-watch','call','',[(1690,373),(2860,373),(2860,670)],(2290,373),False),
 ('d-run','dagu-cycle','run','call','毎分',[(1260,430),(1260,460),(1215,460),(1215,585),(1200,585)],(1260,460),False),
 ('d-batch','dagu-batch','batch','call','毎分',[(680,380),(602,380),(602,910),(680,910)],(602,452),False),
 ('r-vault','run','vault-stage','call','',[(835,645),(835,705)],None,False),

 ('r-prop','run','proposals','call','',[(1090,645),(1090,673),(1195,673),(1195,705)],None,False),
 ('r-work','run','cycle','call','',[(1200,620),(1555,620),(1555,705)],None,False),
 ('r-job','run','job-next','call','',[(1200,575),(1930,575)],None,False),
 ('v-prop','vault-stage','proposals','call','',[(990,740),(1040,740)],None,False),
 ('v-request','vault-stage','request-check','call','',[(970,777),(970,810),(1730,810)],None,False),
 ('v-vault','today','vault-stage','file','確認・操作',[(490,746),(680,746)],(590,746),True),
 ('v-notes','vault-stage','notes','file','',[(740,777),(740,840),(490,840)],None,True),
 ('p-request','proposals','request-check','call','',[(1195,777),(1195,833),(1730,833)],None,False),
 ('req-job','request-check','job-next','call','許可時のみ',[(1930,785),(1930,675),(2170,675),(2170,645)],(2070,675),False),
 ('req-state','request-check','config','file','',[(1860,857),(1860,1140)],None,True),
 ('b-intake','batch','intake','call','',[(1200,910),(1250,910)],None,False),
 ('raw-intake','raw','intake','file','資料を読む',[(1110,1550),(1110,1380),(1580,1380),(1580,1070),(1370,1070),(1370,947)],(1510,1380),False),
 ('i-inbox','intake','inbox','file','共通形式の写し',[(1330,947),(1330,1055),(490,1055)],(715,1055),False),
 ('inbox-feed','inbox','vault-stage','file','入力',[(490,1020),(565,1020),(565,798),(710,798),(710,777)],(565,886),False),
 ('i-wiki','intake','wiki','file','許可した原文',[(1460,947),(1460,1008),(1670,1008),(1670,1490),(1780,1490),(1780,1550)],(1670,1440),False),
 ('sync-cw','sync','change-watch','file','依頼 JSON',[(2940,910),(2940,756)],(2940,820),False),
 ('cw-job-run','change-watch','job-next','call','job run',[(2760,670),(2760,510),(2375,510),(2375,545)],(2620,510),False),
 ('runner-inbox','job-next','jobs','file','',[(2445,645),(2445,805),(2530,805),(2530,1127),(2700,1127)],None,True),
 ('teams-pa','teams','automate','person','承認・通知',[(2480,183),(2700,183)],(2590,183),True),
 ('pa-sync','automate','sync','file','SharePoint 同期',[(3020,183),(3110,183),(3110,950),(3020,950)],(3010,445),True),
 ('cp-next','copilot','job-next','call','next / done',[(3020,1333),(3090,1333),(3090,590),(2450,590)],(2830,590),False),
 ('session-finish','session','job-next','call','finish',[(3020,1520),(3125,1520),(3125,630),(2450,630)],(3065,1510),False),
 ('cp-session','copilot','session','call','起動',[(2860,1376),(2860,1480)],(2860,1425),False),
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


text_center((W/2 - 400, 15, W/2 + 400, 80), TITLE, 34, True)
for gid, (label, (x, y, w, h), fill, outline) in GROUPS.items():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 12), label, font=font(25 if gid in ("vault", "hub") else 27, True), fill="#333333")

box_font = {}
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    bw, bh = box_size(bid)
    fill = AUTONOMOUS_FILL if bid in AUTONOMOUS else {"program": PROGRAM, "storage": STORAGE}.get(kind, PERSON)
    d.rounded_rectangle((x, y, x + bw, y + bh), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    lines = [line1] + (line2.split("\n") if line2 else [])
    spacing = 7 if len(lines) == 2 else 3
    size = fit_size(lines, bw, bh, spacing=spacing)
    box_font[bid] = size
    text_center((x, y, x + bw, y + bh), "\n".join(lines), size, spacing=spacing)

# 線を先に全部描き、ラベルを最後に重ねる（ラベルが他の線に隠れないように）。
for eid, _, _, kind, _, points, _, bidirectional in EDGES:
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


GROUP_PARENT = {"ms365": None, "local": None, "vault": "local", "hub": "local", "goalie": "local"}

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
    value = escape((f"<b>{line1}</b>" + (f"<br>{line2}" if line2 else "")).replace("\n", "<br>"))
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

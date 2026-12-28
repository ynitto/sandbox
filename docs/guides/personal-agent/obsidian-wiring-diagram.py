"""Obsidian 周りの配線図（obsidian-wiring.png / obsidian-wiring.drawio）を生成する。

見やすさを優先し、次の決まりで描く。
- 同じ場所・同じコマンドは 1 つの箱にまとめる（MS365、Copilot、ハブ、goalie のコマンドごと）。
  ただし Dagu の agent-cycle・agent-batch と goalie の run・batch は、起動する先が違うので分ける。
- 文字は単語だけ。仕組みの説明は README と obsidian-frontend.md に書き、図には載せない。
- 矢印は交差させない（check_layout が検査する）。goalie の多くのコマンドが使う集約マークダウンとハブは、
  個々の箱ではなく goalie の枠に 1 本でつなぐ。

青=プログラム、オレンジ=保存。太枠・濃い塗りは自分で起動する Dagu と Copilot だけ。
矢印の色: 青=呼び出し、橙=読み書き、灰=人の操作。右上の「手動」は人の設定・操作が必要な箱。

goalie の箱の見出しは公開コマンド名、2 行目以降は役割:
posts=印付け（mark）・候補収集（harvest）・フィードの振り分け、knowledge=まとめ（digest）・整理（curate・audit）、
system=派生物の出典照合（derivatives）、vault=Obsidian との入出力、proposal・request・work=提案・承認・継続、
job=実行・結果・ナレッジ検索、policy=制約と検査。run・batch は起動・順序・キューだけ。
"""
from PIL import Image, ImageDraw, ImageFont
from xml.sax.saxutils import escape
import math
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent

LABEL_SIZE = 24
REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
PROGRAM = "#e5f0ff"
AUTONOMOUS_FILL = "#a9c8f5"
STORAGE = "#fff0db"
PERSON = "#ffffff"

# 矢印の種類ごとの色（PNG と draw.io で同じ）。
EDGE_COLORS = {"call": "#2f5f9e", "file": "#a8621c", "person": "#555555"}

TITLE = "Obsidian 周りの配線"
W, H = 1990, 1350
AUTONOMOUS = {"copilot", "dagu-cycle", "dagu-batch"}
# 人の設定・操作が要る箱。右上の角に「手動」の印を付ける（全体の構成図と同じ意味）。
MANUAL = {"obsidian-app", "aggregates", "dagu-cycle", "dagu-batch", "copilot", "hub", "ms365"}
MANUAL_MARK = "手動"
# 凡例: 印と、線の色の意味。(x, y) は左端と行の中央。
LEGEND = "人の設定・操作"
LEGEND_POS = (40, 135)
LINE_LEGEND = [("call", "呼び出し", 300), ("file", "読み書き", 480), ("person", "人の操作", 660)]
MODIFIED = "2026-12-28T21:00:00+09:00"

GROUPS = {
 'local': ('ローカルPC', (20, 185, 1950, 1145), '#f7fbf8', '#7ac79a'),
 'goalie': ('goalie', (60, 360, 1510, 520), '#edf5ff', '#5384bf'),
 'vault': ('Vault', (390, 960, 620, 170), '#fffaf2', '#cc9a5a'),
}

# id: (parent, 見出し, 補足, (x, y, 幅, 高さ), kind)
BOXES = {
 'ms365': (None, 'MS365', 'Teams・Power Automate', (1580, 55, 370, 95), 'program'),
 'sync': ('local', 'SharePoint', '同期フォルダ', (1710, 225, 240, 85), 'storage'),
 'change-watch': ('local', 'change-watch', '', (1710, 390, 240, 80), 'program'),
 'copilot': ('local', 'Copilot', '定期実行\nhooks\nスキル', (1710, 640, 240, 210), 'program'),
 'dagu-batch': ('local', 'Dagu', 'agent-batch', (225, 225, 270, 85), 'program'),
 'dagu-cycle': ('local', 'Dagu', 'agent-cycle', (965, 225, 270, 85), 'program'),
 'batch': ('goalie', 'batch', '', (90, 430, 540, 60), 'program'),
 'run': ('goalie', 'run', '', (660, 430, 880, 60), 'program'),
 'system': ('goalie', 'system', '照合', (565, 580, 160, 125), 'program'),
 'posts': ('goalie', 'posts', '収集\n振り分け', (90, 580, 190, 125), 'program'),
 'knowledge': ('goalie', 'knowledge', 'まとめ\n整理', (320, 580, 210, 125), 'program'),
 'vault-cmd': ('goalie', 'vault', '入出力', (770, 580, 190, 125), 'program'),
 'proposal': ('goalie', 'proposal', 'request\nwork', (1080, 580, 170, 125), 'program'),
 'job': ('goalie', 'job', '実行・検索', (1370, 580, 170, 125), 'program'),
 'policy': ('goalie', 'policy', '制約', (1370, 775, 170, 80), 'program'),
 'aggregates': ('local', '集約マークダウン', 'public・private', (60, 1015, 300, 95), 'storage'),
 'wiki': ('vault', 'llm-wiki/', 'public・private', (415, 1015, 320, 95), 'storage'),
 'agent': ('vault', 'agent/', 'today・feed', (765, 1015, 220, 95), 'storage'),
 'hub': ('local', 'ハブ', '.goalie/・.copilot-jobs/\npolicy.json', (1080, 960, 490, 150), 'storage'),
 'obsidian-app': ('local', 'Obsidian', '', (765, 1185, 220, 70), 'program'),
}

# id, source, target, kind, label, points, label_pos, bidirectional
EDGES = [
 ('ms365-sync','ms365','sync','file','同期',[(1830,150),(1830,225)],(1830,185),True),
 ('sync-cw','sync','change-watch','file','依頼',[(1830,310),(1830,390)],(1830,345),False),
 ('cycle-cw','dagu-cycle','change-watch','call','毎分',[(1235,268),(1635,268),(1635,430),(1710,430)],(1435,268),False),
 ('cycle-run','dagu-cycle','run','call','毎分',[(1100,310),(1100,430)],(1100,360),False),
 ('batch-dagu','dagu-batch','batch','call','毎分',[(360,310),(360,430)],(360,360),False),
 # run・batch は起動・順序・キューだけなので、出ていく矢印に文字を書かない。
 # system の出典照合は、run の毎分の段が続きを進め、batch の毎日の段が全件照合を始める。
 ('batch-system','batch','system','call','',[(598,490),(598,580)],None,False),
 ('run-system','run','system','call','',[(692,490),(692,580)],None,False),
 ('batch-posts','batch','posts','call','',[(185,490),(185,580)],None,False),
 ('batch-knowledge','batch','knowledge','call','',[(425,490),(425,580)],None,False),
 ('run-vault','run','vault-cmd','call','',[(865,490),(865,580)],None,False),
 ('run-proposal','run','proposal','call','',[(1165,490),(1165,580)],None,False),
 ('run-job','run','job','call','',[(1455,490),(1455,580)],None,False),
 ('vault-proposal','vault-cmd','proposal','call','採否',[(960,642),(1080,642)],(1014,642),False),
 ('proposal-job','proposal','job','call','承認',[(1250,642),(1370,642)],(1304,642),False),
 ('job-policy','job','policy','call','検査',[(1455,705),(1455,775)],(1455,734),False),
 ('cw-job','change-watch','job','call','登録',[(1830,470),(1830,605),(1540,605)],(1640,605),False),
 ('copilot-job','copilot','job','call','受付・結果',[(1710,680),(1540,680)],(1630,680),False),
 ('copilot-policy','copilot','policy','call','制約',[(1710,815),(1540,815)],(1640,815),False),
 ('copilot-wiki','copilot','wiki','file','検索・記録',[(1830,850),(1830,1295),(600,1295),(600,1110)],(1300,1295),True),
 # 集約マークダウンは posts・knowledge・vault が読み、ハブは各コマンドが読み書きする。
 ('md-goalie','aggregates','goalie','file','投稿',[(210,1015),(210,880)],(210,950),False),
 ('goalie-hub','goalie','hub','file','記録',[(1325,880),(1325,960)],(1325,920),True),
 ('knowledge-wiki','knowledge','wiki','file','整理',[(510,705),(510,1015)],(510,800),True),
 ('vault-agent','vault-cmd','agent','file','提案・採否・結果',[(865,705),(865,1015)],(865,800),True),
 ('app-agent','obsidian-app','agent','person','操作',[(875,1185),(875,1110)],(875,1155),False),
]
img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)


def font(size, bold=False):
    return ImageFont.truetype(BOLD if bold else REG, size)


def box_rect(bid):
    x, y, w, h = BOXES[bid][3]
    return x, y, x + w, y + h


def fit_size(lines, width, height, size=28):
    """箱に収まるまで文字を小さくする。"""
    def fits(size):
        widest = max(d.textlength(line, font=font(size, i == 0)) for i, line in enumerate(lines))
        return widest <= width - 24 and round(size * 1.28) * len(lines) <= height - 10
    while size > 20 and not fits(size):
        size -= 1
    assert fits(size), f"文字が箱に収まりません: {lines}"
    return size


def text_center(box, text, size=24, bold=False, fill="#222222"):
    """箱の中央に等間隔の行で書く。複数行のときは 1 行目（見出し）を太字にする。"""
    x1, y1, x2, y2 = box
    lines = text.split("\n")
    pitch = round(size * 1.28)
    y = (y1 + y2) / 2 - pitch * (len(lines) - 1) / 2
    for i, line in enumerate(lines):
        heading = bold or (len(lines) > 1 and i == 0)
        d.text(((x1 + x2) / 2, y), line, font=font(size, heading), fill=fill, anchor="mm")
        y += pitch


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
    f = font(LABEL_SIZE)
    b = d.multiline_textbbox((0, 0), label, font=f, spacing=4, align="center")
    w, h = b[2] - b[0], b[3] - b[1]
    x, y = label_pos
    return (x - w/2 - 7, y - h/2 - 5, x + w/2 + 7, y + h/2 + 7), b


def draw_label(label, label_pos):
    f = font(LABEL_SIZE)
    rect, b = label_rect(label, label_pos)
    d.rounded_rectangle(rect, radius=8, fill="white")
    x1, y1 = rect[0] + 7, rect[1] + 5
    d.multiline_text((x1 - b[0], y1 - b[1]), label, font=f, fill="#333333", spacing=4, align="center")


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def check_layout():
    """各矢印は直交配置で、互いに交差・重複せず、他の箱を横切らない。"""
    from itertools import combinations
    box_rects = {bid: box_rect(bid) for bid in BOXES}
    for (bid, rect), (other, other_rect) in combinations(box_rects.items(), 2):
        assert not overlaps(rect, other_rect), f"箱が重なっています: {bid} と {other}"
    segments = []
    labels = {eid: label_rect(label, pos)[0] for eid, _, _, _, label, _, pos, _ in EDGES if label and pos}
    for eid, source, target, _, _, points, _, _ in EDGES:
        for a, b in zip(points, points[1:]):
            assert a[0] == b[0] or a[1] == b[1], f"直交していない: {eid}"
            segments.append((eid, a, b, points[0], points[-1]))
            rect = (min(a[0], b[0])-1, min(a[1], b[1])-1, max(a[0], b[0])+1, max(a[1], b[1])+1)
            for bid, box in box_rects.items():
                assert bid in (source, target) or not overlaps(rect, box), f"矢印が箱を横切っています: {eid} と {bid}"
            for other, label in labels.items():
                assert other == eid or not overlaps(rect, label), f"矢印がラベルを横切っています: {eid} と {other}"
    for (eid, a, b, first, last), (other, c, d, ofirst, olast) in combinations(segments, 2):
        if eid == other:
            continue
        ha, hb = a[1] == b[1], c[1] == d[1]
        if ha == hb:
            axis = 0 if ha else 1
            lo = max(min(a[axis], b[axis]), min(c[axis], d[axis]))
            hi = min(max(a[axis], b[axis]), max(c[axis], d[axis]))
            assert a[1-axis] != c[1-axis] or lo >= hi, f"矢印が重なっています: {eid} と {other}"
        else:
            if not ha:
                a, b, c, d = c, d, a, b
            x, y = c[0], a[1]
            if min(a[0], b[0]) <= x <= max(a[0], b[0]) and min(c[1], d[1]) <= y <= max(c[1], d[1]):
                assert (x,y) in (first,last) and (x,y) in (ofirst,olast), f"矢印が交差しています: {eid} と {other}"


check_layout()
text_center((W/2 - 400, 15, W/2 + 400, 80), TITLE, 34, True)
for gid, (label, (x, y, w, h), fill, outline) in GROUPS.items():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 12), label, font=font(29, True), fill="#333333")

box_font = {}
for bid, (parent, line1, line2, (x, y, bw, bh), kind) in BOXES.items():
    fill = AUTONOMOUS_FILL if bid in AUTONOMOUS else {"program": PROGRAM, "storage": STORAGE}.get(kind, PERSON)
    d.rounded_rectangle((x, y, x + bw, y + bh), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    lines = [line1] + (line2.split("\n") if line2 else [])
    size = fit_size(lines, bw, bh)
    box_font[bid] = size
    text_center((x, y, x + bw, y + bh), "\n".join(lines), size, bold=len(lines) == 1)

    if bid in MANUAL:
        right = x + bw - 8
        d.rounded_rectangle((right - 46, y - 11, right, y + 11), radius=8, fill="#c0392b")
        text_center((right - 46, y - 11, right, y + 11), MANUAL_MARK, 16, True, fill="white")

# 凡例。
legend_badge = (LEGEND_POS[0], LEGEND_POS[1] - 11, LEGEND_POS[0] + 46, LEGEND_POS[1] + 11)
d.rounded_rectangle(legend_badge, radius=8, fill="#c0392b")
text_center(legend_badge, MANUAL_MARK, 16, True, fill="white")
d.text((LEGEND_POS[0] + 54, LEGEND_POS[1]), LEGEND, font=font(22), fill="#333333", anchor="lm")
for kind, text, x in LINE_LEGEND:
    y = LEGEND_POS[1]
    d.line([(x, y), (x + 50, y)], fill=EDGE_COLORS[kind], width=4)
    arrowhead((x, y), (x + 50, y), EDGE_COLORS[kind])
    d.text((x + 60, y), text, font=font(22), fill="#333333", anchor="lm")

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
    """draw.io の子の座標は親（swimlane）からの相対。goalie と Vault は ローカルPC の中。"""
    if parent is None:
        return 0, 0
    x, y = GROUPS[parent][1][:2]
    return x, y


GROUP_PARENT = {"local": None, "goalie": "local", "vault": "local"}

lines = [
    f'<mxfile host="app.diagrams.net" modified="{MODIFIED}" agent="Muse" version="24.0.0">',
    '  <diagram id="obsidian-wiring" name="Obsidian 周りの配線">',
    f'    <mxGraphModel dx="1200" dy="800" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{W}" pageHeight="{H}" math="0" shadow="0">',
    '      <root>',
    '        <mxCell id="0" />',
    '        <mxCell id="1" parent="0" />',
    f'        <mxCell id="title" value="{TITLE}" style="text;html=1;align=center;verticalAlign=middle;fontSize=28;fontStyle=1;fontColor=#172b4d;" vertex="1" parent="1">',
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
for bid, (parent, line1, line2, (x, y, bw, bh), kind) in BOXES.items():
    ox, oy = group_origin(parent)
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
    if bid in MANUAL:
        lines += [
            f'        <mxCell id="manual-{bid}" value="{MANUAL_MARK}" style="rounded=1;fillColor=#c0392b;strokeColor=none;fontColor=#ffffff;fontSize=12;" vertex="1" parent="{bid}">',
            f'          <mxGeometry x="{bw - 54}" y="-11" width="46" height="22" as="geometry" />',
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
lines += [
    f'        <mxCell id="legend" value="［{MANUAL_MARK}］{escape(LEGEND)}" style="text;html=1;align=left;verticalAlign=middle;fontSize=15;fontColor=#172b4d;" vertex="1" parent="1">',
    f'          <mxGeometry x="{LEGEND_POS[0]}" y="{LEGEND_POS[1] - 20}" width="250" height="40" as="geometry" />',
    '        </mxCell>',
]
for kind, text, x in LINE_LEGEND:
    lines += [
        f'        <mxCell id="legend-{kind}" value="→ {text}" style="text;html=1;align=left;verticalAlign=middle;fontSize=15;fontColor={EDGE_COLORS[kind]};" vertex="1" parent="1">',
        f'          <mxGeometry x="{x}" y="{LEGEND_POS[1] - 20}" width="170" height="40" as="geometry" />',
        '        </mxCell>',
    ]
lines += ['      </root>', '    </mxGraphModel>', '  </diagram>', '</mxfile>', '']

drawio_path = OUTPUT_DIR / "obsidian-wiring.drawio"
drawio_path.write_text("\n".join(lines), encoding="utf-8")
print(png_path)
print(drawio_path)

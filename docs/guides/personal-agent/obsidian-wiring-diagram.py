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
W, H = 3150, 1980
AUTONOMOUS = {'copilot', 'dagu-cycle', 'dagu-batch'}
MODIFIED = '2026-12-21T23:00:00+09:00'

GROUPS = {'ms365': ('MS365内', (560, 95, 2560, 150), '#eef6fc', '#7aa7c7'),
 'local': ('ローカルPC', (30, 280, 3090, 1660), '#f7fbf8', '#7ac79a'),
 'vault': ('Vault', (50, 650, 460, 880), '#fffaf2', '#cc9a5a'),
 'goalie': ('Goalie：サブコマンド', (650, 485, 1890, 520), '#edf5ff', '#5384bf'),
 'hub': ('ハブ .goalie/（設定・台帳・受け口・診断）', (650, 1080, 1890, 260), '#fffaf2', '#cc9a5a')}

BOX_SIZES = {'person': (420, 86),
 'obsidian-app': (420, 86),
 'dagu-cycle': (440, 100),
 'dagu-batch': (440, 100),
 'today': (420, 100),
 'ideas': (420, 100),
 'requests': (420, 100),
 'threads': (420, 100),
 'feed': (420, 100),
 'inbox': (420, 100),
 'config': (400, 170),
 'ledger': (400, 170),
 'queue': (400, 170),
 'log': (400, 170),
 'run': (520, 100),
 'vault-stage': (310, 72),
 'vault-export': (310, 72),
 'job-stage': (310, 72),
 'request-check': (172, 72),
 'proposal-ops': (172, 72),
 'proposals': (310, 72),
 'cycle': (310, 72),
 'job-next': (520, 100),
 'batch': (520, 100),
 'intake': (310, 72),
 'harvest': (310, 72),
 'today-cmd': (350, 72)}

# id: (parent, line1, line2, x, y, kind)
BOXES = {'person': (None, '人', '読む・判定する・依頼や相談を書く', 70, 140, 'person'),
 'teams': ('ms365', 'Teams', '通知・クイック承認', 2160, 140, 'program'),
 'automate': ('ms365', 'Power Automate', '通知・承認の中継', 2700, 140, 'program'),
 'obsidian-app': ('local', 'Obsidianアプリ', '人の画面（ホーム・一覧・ボタン）', 70, 340, 'program'),
 'dagu-cycle': ('local', 'Dagu: agent-cycle', '', 1250, 330, 'program'),
 'dagu-batch': ('local', 'Dagu: agent-batch', '', 680, 330, 'program'),
 'today': ('vault', 'agent/today.md', 'ホーム・候補・承認・結果', 70, 710, 'storage'),
 'ideas': ('vault', 'ideas/ 提案ノート', '人: decision・decision_reason\ngoalie: status・decided_via・経過', 70, 825, 'storage'),
 'requests': ('vault', 'requests/ 依頼ノート', '人: 依頼の本文・submit・followup\ngoalie: status・progress・結果・経過', 70, 940, 'storage'),
 'threads': ('vault', 'threads/ スレッドノート', '人: ### 人 の発言・submit_seq\ngoalie: status・handled_seq・返信の追記', 70, 1055, 'storage'),
 'feed': ('vault', 'feed/ フィードノート', 'goalie: 結果・通知・期限・出来事を作る\n人: seen・pinned・提案を作る・見送る', 70, 1170, 'storage'),
 'inbox': ('vault', 'inbox/（<Vault>/inbox）', '情報インテークの設定先', 70, 1285, 'storage'),
 'today-cmd': ('goalie', 'vault today-sync', '', 2060, 875, 'program'),
 'today-ledger': ('local', '承認台帳 SQLite', '.goalie/today-pilot/\n承認した版・作業・結果', 2060, 1550, 'storage'),
 'config': ('hub', '設定（人とウィザードが書く）', 'config/goalie.json: run・取り込み・today・番\nobsidian.json・intake.json\npolicy.json・setup-state.json', 680, 1140, 'storage'),
 'ledger': ('hub', '台帳（goalie だけが書く）', 'state・仕事・採否台帳・提案キュー\nフィード・既読・取り込みの位置\n実行の記録（schedule・batch）', 1145, 1140, 'storage'),
 'queue': ('hub', '受け口', 'Vault の判定（vault-decisions）\n外からの通知（feed-inbox）', 1605, 1140, 'storage'),
 'log': ('hub', '診断（消しても動く）', 'フック・ツール指示\n状態の変更履歴', 2070, 1140, 'storage'),
 'change-watch': ('local', 'change-watch', '', 2700, 670, 'program'),
 'sync': ('local', '同期フォルダ（変えない）', 'inbox・outbox・proposal-inbox', 2700, 910, 'storage'),
 'jobs': ('local', '.copilot-jobs 受け箱（変えない）', '依頼・結果・振り先索引', 2700, 1110, 'storage'),
 'kiro': ('local', 'Kiro CLI', '判断工程', 680, 1410, 'program'),
 'job-next': ('goalie', 'job / runner', '', 1930, 545, 'program'),
 'copilot': ('local', 'GitHub Copilot', '', 2700, 1290, 'program'),
 'intake': ('goalie', 'intake', '', 1250, 875, 'program'),
 'batch': ('goalie', 'batch', '', 680, 860, 'program'),
 'harvest': ('goalie', 'intake harvest', '', 1650, 875, 'program'),
 'wiki': ('local', 'llm-wiki/sources/', '原文の保管先（許可範囲）', 1620, 1550, 'storage'),
 'session': ('local', 'GitHub Copilot', '', 2700, 1480, 'program'),
 'raw': ('local', 'Teams・メールの生データ', 'Goalie の外（読むだけ）', 1090, 1550, 'storage'),
 'run': ('goalie', 'run', '', 680, 545, 'program'),
 'vault-stage': ('goalie', 'vault import', '', 680, 705, 'program'),
 'proposals': ('goalie', 'proposal', 'import-decisions / export', 1040, 705, 'program'),
 'cycle': ('goalie', 'work cycle', '', 1400, 705, 'program'),
 'vault-export': ('goalie', 'vault export', '', 2120, 705, 'program'),
 'job-stage': ('goalie', 'job route-sync / export-results', 'job detect-stuck', 1760, 705, 'program'),
 'request-check': ('goalie', 'request', '', 1260, 573, 'program'),
 'proposal-ops': ('goalie', 'proposal', '', 1730, 573, 'program')}

# id, source, target, kind, label, points, label_pos, bidirectional
EDGES = [
 ('p-app','person','obsidian-app','person','読む・操作',[(280,226),(280,340)],(280,275),False),
 ('p-vault','obsidian-app','today','person','',[(380,426),(380,710)],None,False),
 ('d-cw','dagu-cycle','change-watch','call','',[(1690,373),(2860,373),(2860,670)],(2290,373),False),
 ('d-run','dagu-cycle','run','call','毎分',[(1260,430),(1260,460),(1215,460),(1215,585),(1200,585)],(1260,460),False),
 ('d-batch','dagu-batch','batch','call','毎分',[(680,380),(602,380),(602,910),(680,910)],(602,452),False),
 ('r-vault','run','vault-stage','call','',[(835,645),(835,705)],None,False),
 ('r-prop','vault-stage','proposals','call','',[(990,741),(1040,741)],None,False),
 ('r-cycle','proposals','cycle','call','',[(1350,741),(1400,741)],None,False),
 ('r-job','cycle','job-stage','call','',[(1710,741),(1760,741)],None,False),
 ('r-export','job-stage','vault-export','call','',[(2070,741),(2120,741)],None,False),

 ('v-vault','vault-stage','today','file','ノート・操作',[(680,741),(490,741)],(593,741),True),
 ('b-intake','batch','intake','call','',[(1200,910),(1250,910)],None,False),
 ('b-harvest','batch','harvest','call','',[(1170,860),(1170,817),(1780,817),(1780,875)],None,False),
 ('r-today','vault-export','today-cmd','call','',[(2275,777),(2275,875)],None,False),
 ('t-note','today','today-cmd','file','確認・OK・取り消し',[(490,785),(520,785),(520,1760),(2505,1760),(2505,971),(2330,971),(2330,947)],(1220,1760),True),
 ('proposal-shared','today-cmd','proposal-ops','call','',[(2410,880),(2485,880),(2485,654),(1810,654),(1810,645)],None,False),
 ('request-shared','today-cmd','request-check','call','共通処理',[(2410,893),(2495,893),(2495,665),(1346,665),(1346,645)],(1580,665),False),
 ('t-ledger','today-cmd','today-ledger','file','承認済みの版',[(2380,947),(2485,947),(2485,1593),(2380,1593)],(2485,1460),True),
 ('t-jobs','today-cmd','jobs','file','許可時のみ配信',[(2410,910),(2580,910),(2580,1175),(2700,1175)],(2650,1040),True),
 ('raw-intake','raw','intake','file','資料を読む',[(1110,1550),(1110,1380),(1580,1380),(1580,1070),(1370,1070),(1370,947)],(1510,1380),False),
 ('i-inbox','intake','inbox','file','共通形式の写し',[(1330,947),(1330,1055),(550,1055),(550,1335),(490,1335)],(715,1055),False),
 ('inbox-feed','inbox','vault-stage','file','出来事の入力',[(490,1302),(568,1302),(568,717),(680,717)],(568,790),False),
 ('inbox-today','inbox','today-cmd','file','候補・版照合の入力',[(490,1368),(535,1368),(535,1690),(2464,1690),(2464,932),(2410,932)],(1600,1690),False),
 ('i-wiki','intake','wiki','file','許可した原文',[(1460,947),(1460,1008),(2020,1008),(2020,1593),(1940,1593)],(2020,1470),False),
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

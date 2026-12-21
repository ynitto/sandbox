"""Obsidian 周りの配線図（obsidian-wiring.png / obsidian-wiring.drawio）を生成する。

全体の構成図（personal-agent-diagram.py）と同じ流儀で描く。
青=プログラム、オレンジ=ストレージ。太枠・濃い塗りは自分で起動する Dagu と Copilot 定期実行だけ。
矢印の文字の先頭で種類を分ける: 「呼ぶ」=プログラムの起動、「ファイル」=ファイルの読み書き、「人」=人の操作。
破線の矢印は、プログラムがまだつながっておらず人が手で受け渡す経路。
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

TITLE = "Obsidian 周りの配線（Dagu・goalie・Copilot）"
W, H = 3150, 1980
AUTONOMOUS = {'copilot', 'dagu'}
MODIFIED = '2026-12-21T18:00:00+09:00'

GROUPS = {'ms365': ('MS365内', (560, 95, 2560, 150), '#eef6fc', '#7aa7c7'),
 'local': ('ローカルPC', (30, 280, 3090, 1660), '#f7fbf8', '#7ac79a'),
 'vault': ('Vault（今日-試作.md 以外は vault 段）', (50, 650, 460, 880), '#fffaf2', '#cc9a5a'),
 'hub': ('ハブ .goalie/（設定・台帳・受け口・診断）', (760, 910, 1720, 260), '#fffaf2', '#cc9a5a')}

BOX_SIZES = {'person': (420, 86),
 'obsidian-app': (420, 86),
 'dagu': (440, 100),
 'today': (420, 100),
 'ideas': (420, 100),
 'requests': (420, 100),
 'threads': (420, 100),
 'feed': (420, 100),
 'inbox': (420, 100),
 'today-note': (420, 100),
 'config': (400, 170),
 'ledger': (400, 170),
 'queue': (400, 170),
 'log': (400, 170),
 'vault-stage': (600, 110),
 'hub-stages': (1060, 110),
 'run': (640, 100)}

# id: (parent, line1, line2, x, y, kind)
BOXES = {'person': (None, '人', '読む・判定する・依頼や相談を書く', 70, 140, 'person'),
 'teams': ('ms365', 'Teams', '通知・クイック承認', 2160, 140, 'program'),
 'automate': ('ms365', 'Power Automate', '通知・承認の中継', 2700, 140, 'program'),
 'obsidian-app': ('local', 'Obsidianアプリ', '人の画面（今日.md・一覧・ボタン）', 70, 340, 'program'),
 'dagu': ('local', 'Dagu（DAG は 2 本）', 'agent-cycle 毎分: ① 受付 → ② goalie run\nagent-batch 毎分: goalie batch', 1250, 330, 'program'),
 'today': ('vault', '今日.md', 'ホーム: 新着・判定待ち・動いている依頼', 70, 710, 'storage'),
 'ideas': ('vault', 'ideas/ 提案ノート', '人: decision・decision_reason\ngoalie: status・decided_via・経過', 70, 825, 'storage'),
 'requests': ('vault', 'requests/ 依頼ノート', '人: 依頼の本文・submit・followup\ngoalie: status・progress・結果・経過', 70, 940, 'storage'),
 'threads': ('vault', 'threads/ スレッドノート', '人: ### 人 の発言・submit_seq\ngoalie: status・handled_seq・返信の追記', 70, 1055, 'storage'),
 'feed': ('vault', 'feed/ フィードノート', 'goalie: 結果・通知・期限・出来事を作る\n人: seen・pinned・提案を作る・見送る', 70, 1170, 'storage'),
 'inbox': ('vault', 'inbox/（<Vault>/inbox。intake の持ち物）', 'goalie intake: 共通形式で書く\ngoalie vault: 読んで出来事にする', 70, 1285, 'storage'),
 'today-note': ('vault', '今日-試作.md（試作・実機未確認）', 'goalie today: 候補・依頼文・結果\n人: OK ボタン', 70, 1400, 'storage'),
 'today-cmd': ('local', 'goalie today（試作・実機未確認）', '材料の準備・候補の表示・承認と結果の記録\nウィザードで既定 ON・OFF に戻せる', 780, 1620, 'program'),
 'today-ledger': ('local', '承認台帳 SQLite', '.goalie/today-pilot/\n承認した版・作業・結果', 780, 1810, 'storage'),
 'config': ('hub', '設定（人とウィザードが書く）', 'config/goalie.json: run・取り込み・today・番\nobsidian.json・intake.json\npolicy.json・setup-state.json', 790, 970, 'storage'),
 'ledger': ('hub', '台帳（goalie だけが書く）', 'state・仕事・採否台帳・提案キュー\nフィード・既読・取り込みの位置\n実行の記録（schedule・batch）', 1210, 970, 'storage'),
 'queue': ('hub', '受け口', 'Vault の判定（vault-decisions）\n外からの通知（feed-inbox）', 1630, 970, 'storage'),
 'log': ('hub', '診断（消しても動く）', 'フック・ツール指示\n状態の変更履歴', 2050, 970, 'storage'),
 'change-watch': ('local', 'change-watch', 'Teamsの依頼を受け付ける', 2700, 670, 'program'),
 'sync': ('local', '同期フォルダ（変えない）', 'inbox・outbox・proposal-inbox', 2700, 910, 'storage'),
 'jobs': ('local', '.copilot-jobs 受け箱（変えない）', '依頼・結果・振り先索引', 2700, 1110, 'storage'),
 'kiro': ('local', 'Kiro CLI', '判断工程', 780, 1300, 'program'),
 'job-next': ('local', 'goalie job', 'next・finish\n依頼取得・報告の記録', 2200, 1300, 'program'),
 'copilot': ('local', 'github copilot', 'ハブの定期実行（15分CRON）\njob next・提案の下書き', 2700, 1300, 'program'),
 'intake': ('local', 'goalie intake', 'アダプタで変換 → 原文の保管\n印付けはフィードを切ったときだけ', 1210, 1480, 'program'),
 'batch': ('local', 'goalie batch（agent-batch）', '番を決めて 1 回 1 件・前景で\n取り込み・today・harvest など', 1630, 1300, 'program'),
 'harvest': ('local', 'goalie harvest', '目標ごと・候補を ledger へ', 1630, 1480, 'program'),
 'wiki': ('local', 'llm-wiki/sources/', 'Teams・メールの原文\n許可したチャンネルだけ', 1630, 1650, 'storage'),
 'session': ('local', 'github copilot', 'フォルダ作業', 2700, 1480, 'program'),
 'raw': ('local', 'Teams・メールの生データ', 'goalie の外（読むだけ）', 1210, 1650, 'storage'),
 'run': ('local', 'goalie run（起動係・薄い。段の中身は知らない）', '段の表で番の段を呼ぶ: vault import → ハブの段 → vault export\n取り込みと harvest は待たない（agent-batch）', 1150, 520, 'program'),
 'vault-stage': ('local', 'goalie vault（今日-試作.md 以外のノートを書く）', 'import: 人の欄・判定・依頼・相談を読む\nexport: 台帳の状態をノートへ（提案・フィード・結果・返信）', 780, 710, 'program'),
 'hub-stages': ('local', 'ハブの段（Vault には書かない）', 'proposals: 採否の正本・Teams との出し入れ\ncycle: 承認済みを仕事に・巡回\u3000jobs: 受け箱・振り先・結果の回収・滞留', 1420, 710, 'program')}

# id, source, target, kind, label, points, label_pos, bidirectional
EDGES = [('p-app', 'person', 'obsidian-app', 'person', '人: 見る・判定・書く', [(280, 226), (280, 340)], (280, 252), False),
 ('p-vault', 'obsidian-app', 'vault', 'person', '人: 人の欄を書いて保存', [(380, 426), (380, 650)], (380, 463), True),
 ('d-cw', 'dagu', 'change-watch', 'call', '呼ぶ（毎分・先に受付）', [(1690, 373), (2860, 373), (2860, 670)], (2300, 373), False),
 ('t-vault', 'vault-stage', 'vault', 'file', 'ファイル: 人の欄と\ninbox を読む／\ngoalieの欄と追記だけ', [(780, 765), (510, 765)], (645, 765), True),
 ('t-config', 'config', 'vault-stage', 'file', '読む', [(990, 970), (990, 820)], (990, 865), False),
 ('t-ledger', 'hub-stages', 'ledger', 'file', '読み書き', [(1520, 820), (1520, 970)], (1520, 865), True),
 ('t-queue', 'hub-stages', 'queue', 'file', '書く・読んで消す', [(1830, 820), (1830, 970)], (1830, 865), True),
 ('t-log', 'hub-stages', 'log', 'file', '書く', [(2250, 820), (2250, 970)], (2250, 865), False),
 ('t-kiro', 'vault-stage', 'kiro', 'call', '呼ぶ: 高速レーン\n（短い相談だけ）', [(780, 800), (620, 800), (620, 1343), (780, 1343)], (620, 1210), True),
 ('t-sync', 'hub-stages', 'sync', 'file', 'ファイル: 結果・提案・\n採否・通知JSON', [(2480, 780), (2600, 780), (2600, 950), (2700, 950)], (2600, 860), True),
 ('t-jobs',
  'hub-stages',
  'jobs',
  'file',
  'ファイル: 依頼・相談・\n提案依頼の登録／\n結果の回収',
  [(2440, 820), (2440, 880), (2560, 880), (2560, 1153), (2700, 1153)],
  (2577, 1050),
  True),
 ('raw-intake', 'raw', 'intake', 'file', 'ファイル: 読むだけ', [(1370, 1650), (1370, 1566)], (1370, 1608), False),
 ('i-inbox', 'intake', 'inbox', 'file', 'ファイル: 共通形式で inbox へ書く', [(1210, 1523), (560, 1523), (560, 1335), (510, 1335)], (880, 1523), False),
 ('i-wiki', 'intake', 'wiki', 'file', '', [(1530, 1545), (1580, 1545), (1580, 1693), (1630, 1693)], None, False),
 ('b-ledger', 'batch', 'ledger', 'file', 'ファイル: 番と\n実行の記録', [(1700, 1300), (1700, 1200), (1560, 1200), (1560, 1140)], (1700, 1225), True),
 ('b-intake', 'batch', 'intake', 'call', '', [(1680, 1386), (1680, 1445), (1500, 1445), (1500, 1480)], None, False),
 ('b-harvest', 'batch', 'harvest', 'call', '呼ぶ', [(1790, 1386), (1790, 1480)], (1790, 1433), False),
 ('i-ledger', 'intake', 'ledger', 'file', 'ファイル: 取り込み位置\n写しの履歴', [(1450, 1480), (1450, 1140)], (1450, 1405), True),
 ('sync-cw', 'sync', 'change-watch', 'file', 'ファイル:\n依頼JSON', [(2940, 910), (2940, 756)], (2940, 833), False),
 ('cw-jobs', 'change-watch', 'jobs', 'call', '呼ぶ: job run\n（依頼を登録）', [(3020, 713), (3060, 713), (3060, 1153), (3020, 1153)], (3060, 1050), False),
 ('teams-pa', 'teams', 'automate', 'person', '人: Teamsで見る\nクイック承認', [(2480, 183), (2700, 183)], (2590, 183), True),
 ('pa-sync', 'automate', 'sync', 'file', '同期:\nSharePoint経由', [(3020, 183), (3110, 183), (3110, 950), (3020, 950)], (3075, 440), True),
 ('next-jobs', 'job-next', 'jobs', 'file', 'ファイル: 依頼を取得\n報告を記録', [(2360, 1300), (2360, 1250), (2780, 1250), (2780, 1196)], (2560, 1250), True),
 ('cp-next', 'copilot', 'job-next', 'call', '呼ぶ: job next\n（15分）', [(2700, 1343), (2520, 1343)], (2610, 1343), False),
 ('cp-session', 'copilot', 'session', 'call', '呼ぶ: 起動', [(2860, 1386), (2860, 1480)], (2860, 1433), False),
 ('session-finish', 'session', 'job-next', 'call', '呼ぶ: job finishで報告\n（Vaultには書かない）', [(2700, 1523), (2320, 1523), (2320, 1386)], (2520, 1523), False),
 ('d-run', 'dagu', 'run', 'call', '呼ぶ（毎分）', [(1470, 430), (1470, 520)], (1470, 475), False),
 ('r-vault', 'run', 'vault-stage', 'call', '呼ぶ: import・export', [(1250, 620), (1250, 710)], (1250, 665), False),
 ('r-hub', 'run', 'hub-stages', 'call', '呼ぶ: ハブの段', [(1700, 620), (1700, 710)], (1700, 665), False),
 ('v-ledger', 'vault-stage', 'ledger', 'file', '読み書き', [(1300, 820), (1300, 970)], (1300, 865), True),
 ('b-today', 'batch', 'today-cmd', 'call', '呼ぶ（15 分ごと）', [(1630, 1343), (1150, 1343), (1150, 1663), (1100, 1663)], (1290, 1343), False),
 ('today-inbox', 'inbox', 'today-cmd', 'file', 'ファイル: 投稿を読む', [(490, 1370), (530, 1370), (530, 1690), (780, 1690)], (655, 1690), False),
 ('today-note-file', 'today-cmd', 'today-note', 'file', 'ファイル: 書く・\nOK を読む', [(780, 1650), (640, 1650), (640, 1450), (490, 1450)], (640, 1585), True),
 ('today-ledger-file', 'today-cmd', 'today-ledger', 'file', 'ファイル: 承認・結果を記録', [(940, 1706), (940, 1810)], (940, 1758), True),
 ('today-copilot', 'today-cmd', 'copilot', 'person', '人: 手で受け渡す（自動配送は未接続）', [(1100, 1690), (1170, 1690), (1170, 1780), (3060, 1780), (3060, 1343), (3020, 1343)], (2200, 1780), True)]
# プログラムがまだつながっていない（人が手で受け渡す）経路。破線で描く。
DASHED = {'today-copilot'}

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


def dashed_line(p1, p2, color, dash=14, gap=9):
    length = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    ux, uy = (p2[0] - p1[0]) / length, (p2[1] - p1[1]) / length
    pos = 0
    while pos < length:
        end = min(pos + dash, length)
        d.line([(p1[0] + ux * pos, p1[1] + uy * pos), (p1[0] + ux * end, p1[1] + uy * end)], fill=color, width=3)
        pos += dash + gap


def draw_arrow(points, kind, bidirectional=False, dashed=False):
    color = EDGE_COLORS[kind]
    if dashed:
        for p1, p2 in zip(points, points[1:]):
            dashed_line(p1, p2, color)
    else:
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
    lines = [line1] + line2.split("\n")
    spacing = 7 if len(lines) == 2 else 3
    size = fit_size(lines, bw, bh, spacing=spacing)
    box_font[bid] = size
    text_center((x, y, x + bw, y + bh), "\n".join(lines), size, spacing=spacing)

# 線を先に全部描き、ラベルを最後に重ねる（ラベルが他の線に隠れないように）。
for eid, _, _, kind, _, points, _, bidirectional in EDGES:
    draw_arrow(points, kind, bidirectional, eid in DASHED)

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


GROUP_PARENT = {"ms365": None, "local": None, "vault": "local", "hub": "local"}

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

drawio_path = OUTPUT_DIR / "obsidian-wiring.drawio"
drawio_path.write_text("\n".join(lines), encoding="utf-8")
print(png_path)
print(drawio_path)

"""Obsidian 周りの配線図（obsidian-wiring.png / obsidian-wiring.drawio）を生成する。

全体の構成図（personal-agent-diagram.py）と同じ流儀で描く。
青=プログラム、オレンジ=保存。太枠・濃い塗りは自分で起動する Dagu と Copilot 定期実行だけ。
矢印の色で種類を分ける: 青=呼び出し、橙=読み書き、灰=人の操作（文字の先頭に「手動」）。矢印の文字は意味で書く。
箱の右上の「手動」の印は、全体の構成図と同じく「人の設定・操作が必要」の意味（凡例を右上に出す）。

goalie の箱は責務単位で、見出しはドメインの責任、2 行目にコマンド名を小さく書く:
印付け=posts mark、候補収集=posts harvest、proposal=判断・提案、request=承認された意図、
job=実行・結果、work=継続案件、policy=判断・実行の制約、
ナレッジまとめ=knowledge digest。集約マークダウンの話題ごとのまとめを Wiki の digest/（非共有は private/digest/）へ（既定は振り分けに追随）。
ナレッジ整理=batch の 2 段。探索・再訪（knowledge curate）は既定 ON で未処理と再訪待ちに応じた間隔（schedule で固定可）。
共有境界の監査と回答処理（knowledge audit）は 15 分固定。探索を OFF にしても共有の撤回・監査は続く。
出典照合=system derivatives。派生物の出典 ID の照合（run の毎分の段が続きを進め、batch の毎日 04:30 の段が全件照合を始める）。
vault は Obsidian との入出力・投影だけ（採用チェックを読んでドメインに渡し、結果を書き戻す）。
run・batch は Dagu からの起動・順序・キューだけ。
検査=実行可否の照合（承認∩policy・例外登録、設定コマンドは人の明示登録と依存一式の固定コピー、照合から起動までは同じ排他。LLM の書けるファイルは実行しない。ブロック詳細は Wiki private/ の専用ノート、「今日」は件数だけ）。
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
W, H = 2220, 1350
AUTONOMOUS = {'copilot', 'dagu-cycle', 'dagu-batch'}
# 人の設定・操作が要る箱。右上の角に「手動」の印を付ける（全体の構成図と同じ意味・同じ凡例）。
MANUAL = {"person", "obsidian-app", "aggregates", "dagu-cycle", "dagu-batch", "copilot", "policy-file", "automate"}
MANUAL_MARK = "手動"
LEGEND = "＝人の設定・操作が必要"
LEGEND_POS = (1810, 47)  # 凡例の印の左端と、行の中央
MODIFIED = '2026-12-27T18:00:00+09:00'

GROUPS = {
 'ms365': ('MS365', (1810, 94, 380, 257), '#eef6fc', '#7aa7c7'),
 'local': ('ローカルPC', (25, 75, 1760, 1245), '#f7fbf8', '#7ac79a'),
 'connectors': ('ローカルPC（連携）', (1810, 368, 380, 952), '#f7fbf8', '#7ac79a'),
 'vault': ('Vault', (45, 392, 498, 399), '#fffaf2', '#cc9a5a'),
 'wiki': ('llm-wiki/', (56, 1085, 560, 110), STORAGE, '#cc7923'),
 'goalie': ('Goalie', (620, 230, 1090, 832), '#edf5ff', '#5384bf'),
 'hub': ('ハブ', (1020, 1090, 740, 140), '#fffaf2', '#cc9a5a'),
}
# MS365 とローカル連携の表示領域を分ける。
GROUPS = {k: GROUPS[k] for k in ('local', 'ms365', 'connectors', 'vault', 'wiki', 'goalie', 'hub')}

BOX_SIZES = {
 'person': (340, 72), 'obsidian-app': (340, 82), 'today': (330, 75), 'notes': (330, 65),
 'aggregates': (220, 75), 'wiki-public': (220, 54), 'wiki-private': (230, 54), 'ledger': (300, 72),
 'run': (230, 80), 'batch': (230, 84), 'vault-cmd': (210, 70), 'proposal': (175, 70),
 'work': (160, 70), 'policy': (190, 70), 'request': (175, 70), 'marking': (210, 76), 'job': (260, 94),
 'dagu-cycle': (270, 77), 'dagu-batch': (270, 77), 'teams': (290, 70),
 'automate': (290, 70), 'sync': (290, 72), 'change-watch': (290, 72),
 'copilot': (290, 82), 'jobs': (150, 46), 'policy-file': (180, 60), 'skills': (290, 82), 'session': (290, 82),
 'feed': (210, 75), 'digest': (200, 90), 'triage': (170, 56), 'harvest': (185, 56), 'curate': (190, 62),
 'derivatives': (150, 104),
 'search': (195, 68), 'gate': (60, 68),
}

# id: (parent, 名前, 補足, x, y, kind)
BOXES = {
 'person': ('local', '本人', '', 85, 125, 'person'),
 'obsidian-app': ('local', 'Obsidian', '', 85, 254, 'program'),
 'today': ('vault', 'agent/today.md', '候補・承認・結果', 85, 445, 'storage'),
 'notes': ('vault', '運用ノート', '', 85, 566, 'storage'),
 'aggregates': ('local', '集約マークダウン', 'public・private', 314, 900, 'storage'),
 'wiki-public': ('wiki', 'public', 'digest/・curate/', 85, 1130, 'storage'),
 'wiki-private': ('wiki', 'private', 'private/digest・curate', 350, 1130, 'storage'),
 'dagu-cycle': ('local', 'Dagu: agent-cycle', '', 1055, 122, 'program'),
 'dagu-batch': ('local', 'Dagu: agent-batch', '', 650, 1105, 'program'),
 'run': ('goalie', 'run', '起動・順序', 1075, 284, 'program'),
 'batch': ('goalie', 'batch', '起動・キュー', 670, 890, 'program'),
 'vault-cmd': ('goalie', 'vault', '入出力・投影', 670, 445, 'program'),
 'proposal': ('goalie', 'proposal', '判断・提案', 1100, 445, 'program'),
 'request': ('goalie', 'request', '承認された意図', 1100, 680, 'program'),
 'work': ('goalie', 'work', '継続案件', 1460, 289, 'program'),
 # 箱の見出しはドメインの責任、2 行目に実際のコマンド名を小さく書く（段名・箱の ID は内部名のまま）。
 'marking': ('goalie', '印付け', 'posts mark', 670, 680, 'program'),
 'triage': ('goalie', '振り分け', 'feed_triage', 970, 866, 'program'),
 'harvest': ('goalie', '候補収集 6・13・20時', 'posts harvest', 970, 928, 'program'),
 # 派生物の出典 ID の照合（system 配下の保守の仕事）。続きは run の毎分の段、全件照合の開始は batch の毎日 04:30（既定）の段。
 'derivatives': ('goalie', '出典照合', 'system derivatives\n毎分継続\n04:30 棚卸し開始', 728, 563, 'program'),
 # 探索・再訪（knowledge curate）と監査（knowledge audit）の 2 段をまとめて表示。
 'curate': ('goalie', 'ナレッジ整理（既定ON）', 'knowledge curate・audit\n15分監査・OFFでも撤回', 965, 990, 'program'),
 'search': ('goalie', 'ナレッジ検索', 'ハブは読取専用', 1460, 790, 'program'),
 'gate': ('goalie', '検査', '照合', 1450, 870, 'program'),
 'digest': ('goalie', 'ナレッジまとめ', 'knowledge digest\n振り分けの後・独立も可', 860, 768, 'program'),
 'job': ('goalie', 'job', '実行・結果', 1430, 670, 'program'),
 'policy': ('goalie', 'policy', '判断・実行の制約', 1515, 875, 'program'),
 'ledger': ('hub', '.goalie/', '依頼・規則・監査・学習・まとめ・整理台帳', 1050, 1133, 'storage'),
 'teams': ('ms365', 'Teams', '', 1855, 140, 'program'),
 'automate': ('ms365', 'Power Automate', '', 1855, 245, 'program'),
 'sync': ('connectors', 'SharePoint 同期フォルダ', '', 1855, 416, 'storage'),
 'change-watch': ('connectors', 'change-watch', '', 1855, 527, 'program'),
 'copilot': ('connectors', 'Copilot 定期実行', '受付・振り分け', 1855, 855, 'program'),
 'policy-file': ('hub', 'policy.json', '例外の可否・権限', 1565, 1133, 'storage'),
 'jobs': ('hub', '.copilot-jobs/', '承認・例外登録', 1410, 1133, 'storage'),
 'session': ('connectors', 'Copilot 作業先', '.github/hooks/goalie.json', 1855, 1000, 'program'),
 'skills': ('connectors', 'スキル', 'ナレッジ・業務・補助', 1855, 1150, 'program'),
 'feed': ('vault', 'agent/feed/', '出来事＋判断結果', 85, 680, 'storage'),
}

# id, source, target, kind, label, points, label_pos, bidirectional
EDGES = [
 ('human-app','person','obsidian-app','person','',[(255,197),(255,254)],None,False),
 ('app-today','obsidian-app','today','person','',[(255,336),(255,445)],None,False),
 ('today-vault','today','vault-cmd','file','提案・承認・結果',[(415,480),(670,480)],(544,464),True),
 ('notes-vault','vault-cmd','notes','file','',[(670,501),(565,501),(565,590),(415,590)],None,True),
 ('md-marking','aggregates','marking','file','',[(534,934),(565,934),(565,809),(745,809),(745,756)],None,False),
 ('md-vault','aggregates','vault-cmd','file','投稿',[(424,900),(424,702),(600,702),(600,550),(720,550),(720,515)],(520,702),False),
 ('cycle-run','dagu-cycle','run','call','毎分',[(1190,199),(1190,284)],(1190,241),False),
 ('cycle-cw','dagu-cycle','change-watch','call','受付',[(1325,157),(1768,157),(1768,550),(1855,550)],(1768,402),False),
 ('batch-dagu','dagu-batch','batch','call','毎分',[(785,1105),(785,974)],(785,1038),False),
 # run・batch は起動・順序・キューだけなので、出ていく矢印に段の名前を書かない。
 ('batch-marking','batch','marking','call','',[(785,890),(785,756)],None,False),
 ('batch-triage','batch','triage','call','',[(900,906),(970,906)],None,False),
 ('batch-harvest','batch','harvest','call','',[(900,956),(970,956)],None,False),
 # 派生物の出典照合は、run の毎分の段が続きを進め、batch の毎日 04:30 の段が全件照合を始める（呼び出しだけ）。
 ('run-derivatives','run','derivatives','call','',[(1075,350),(900,350),(900,615),(878,615)],None,False),
 ('batch-derivatives','batch','derivatives','call','',[(670,930),(645,930),(645,615),(728,615)],None,False),
 # 整理は適応間隔の独立段。可逆な追加は Wiki へ自動反映し、定型の修正はまとめて承認、判断の要る案は個別に確認してから
 # 反映する（提案ノートは curate/）。記憶・原文・digest は変えない。承認実績と取り消し用の差分は台帳に残す。
 ('batch-curate','batch','curate','call','',[(860,974),(860,1021),(965,1021)],None,False),
 ('curate-wiki','curate','wiki','file','整理',[(1000,1052),(1000,1262),(560,1262),(560,1195)],(1000,1160),True),
 ('curate-ledger','curate','ledger','file','',[(1110,1052),(1110,1133)],None,True),
 ('job-search','job','search','call','',[(1550,764),(1550,790)],None,False),
 ('job-gate','job','gate','call','',[(1454,764),(1454,870)],None,False),
 # まとめは振り分けと同じ番の 2 つ目。集約マークダウンから投稿を読み、Wiki の digest/・private/digest/ にだけ書く。
 ('batch-digest','batch','digest','call','',[(880,890),(880,858)],None,False),
 ('md-digest','aggregates','digest','file','投稿',[(510,900),(510,790),(860,790)],(700,790),False),
 ('digest-wiki','digest','wiki','file','まとめ',[(950,858),(950,1240),(590,1240),(590,1195)],(770,1240),False),
 ('run-vault','run','vault-cmd','call','',[(1075,313),(772,313),(772,445)],None,False),
 ('run-proposal','run','proposal','call','',[(1190,364),(1190,445)],None,False),
 ('run-work','run','work','call','',[(1305,308),(1460,308)],None,False),
 ('run-job','run','job','call','振り先・結果',[(1270,284),(1270,265),(1660,265),(1660,670)],(1660,430),False),
 ('work-job','work','job','call','実行',[(1540,359),(1540,670)],(1540,525),False),
 ('work-proposal','work','proposal','file','候補・採択',[(1460,340),(1410,340),(1410,460),(1275,460)],(1345,462),True),
 # vault は採用チェックを読んで判断に渡すだけ。中間判定の依頼は feed_triage が扱う。
 ('vault-proposal','vault-cmd','proposal','call','出来事・採否\n固定・採用・停止',[(880,460),(1100,460)],(990,425),False),
 ('vault-request','vault-cmd','request','call','取り消し',[(880,498),(1015,498),(1015,717),(1100,717)],(1015,614),False),
 ('proposal-request','proposal','request','call','承認',[(1188,515),(1188,680)],(1188,592),False),
 # 提案の下書きや中間判定には job の受け箱を使う。
 ('proposal-job','proposal','job','call','提案依頼',[(1275,485),(1450,485),(1450,670)],(1450,580),False),
 # 判断が規則・監査・学習の台帳を読み書きする（学習は判断の内部の共通サービス）。
 ('proposal-ledger','proposal','ledger','file','規則・監査・学習',[(1275,500),(1300,500),(1300,1133)],(1300,640),True),
 ('request-job','request','job','file','許可時のみ',[(1275,721),(1430,721)],(1366,700),False),
 ('triage-jobs','triage','jobs','file','中間判定',[(1140,894),(1162,894),(1162,1072),(1450,1072),(1450,1133)],(1240,1072),True),
 ('request-ledger','request','ledger','file','',[(1188,750),(1188,1133)],None,True),
 ('job-ledger','job','ledger','file','実行結果',[(1430,745),(1380,745),(1380,1160),(1350,1160)],(1380,950),False),
 ('teams-automate','teams','automate','person','',[(2000,210),(2000,245)],None,True),
 ('automate-sync','automate','sync','file','同期',[(2135,315),(2135,416)],(2135,366),True),
 ('sync-cw','sync','change-watch','file','依頼',[(2000,488),(2000,527)],(2000,504),False),
 ('cw-job','change-watch','job','call','実行',[(2000,599),(2000,687),(1690,687)],(1814,667),False),
 ('copilot-job','copilot','job','call','受付・振り分け',[(2000,855),(2000,732),(1690,732)],(1830,732),False),
 ('copilot-policy','copilot','policy','call','制約',[(1855,910),(1705,910)],(1768,870),False),
 ('copilot-session','copilot','session','call','',[(1950,937),(1950,1000)],None,False),
 ('session-skills','session','skills','call','',[(2000,1082),(2000,1150)],None,False),
 ('session-job','session','job','call','実行・結果',[(2145,1025),(2165,1025),(2165,710),(1690,710)],(2095,766),False),
 ('skills-wiki','skills','wiki','file','wiki-use で検索・記録',[(2000,1232),(2000,1280),(300,1280),(300,1195)],(1040,1280),True),
 ('session-policy','session','policy','call','制約',[(1855,1040),(1760,1040),(1760,935),(1705,935)],(1790,985),False),
 ('policy-running','jobs','policy','file','実行中の依頼',[(1500,1133),(1500,1015),(1540,1015),(1540,945)],(1568,1015),False),
 ('policy-config-read','policy-file','policy','file','',[(1640,1133),(1640,945)],None,False),
 ('job-storage','job','jobs','file','',[(1435,764),(1435,1133)],None,True),
 # フィードは出来事と判断結果の投影。本人の固定・採用・停止は vault が読んで判断に渡す。
 ('app-feed','obsidian-app','feed','person','手動 固定・採用・停止',[(85,300),(65,300),(65,717),(85,717)],(145,365),False),
 ('vault-feed','vault-cmd','feed','file','出来事・判断結果／固定・採用・停止',[(690,515),(690,535),(585,535),(585,655),(190,655),(190,680)],(400,655),True),
]

# 配置上どうしても交わる矢印の組（先の矢印が後の矢印を跨ぐ。PNG は跨ぎの弧、draw.io は jumpStyle で描く）。
# vault・proposal・request が三角に結ばれ、request が job と台帳の両方に繋がるため、平面では避けられない。
# まとめから Wiki への線は、振り分け・候補収集・整理への線を跨ぐ（Wiki が左下、まとめが batch の右上にあるため）。
CROSSINGS = [('md-digest', 'md-marking'), ('md-digest', 'batch-marking'), ('triage-jobs', 'request-ledger'), ('triage-jobs', 'proposal-ledger'), ('triage-jobs', 'job-ledger'), ('triage-jobs', 'job-storage'), ('proposal-ledger', 'request-job'), ('digest-wiki', 'batch-triage'), ('digest-wiki', 'batch-harvest'),
             ('digest-wiki', 'batch-curate'),
             # 出典照合は run（上）と batch（下）の両方から呼ばれ、vault と marking の間に置くため、
             # run からの線は vault→proposal・request を、batch からの線は集約マークダウンからの 2 本を跨ぐ。
             ('run-derivatives', 'vault-proposal'), ('run-derivatives', 'vault-request'),
             ('batch-derivatives', 'md-digest'), ('batch-derivatives', 'md-marking')]

MAINTENANCE = "ウィザード既定（Windows）：C:/work/hub　｜　例外登録は手動（ウィザードで確定）　｜　更新時はウィザードで旧経路を点検 → 削除対象を選択 → Dagu・Copilot を停止 → 控えを作成・削除 → 再診断"
H += 54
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
                if {eid, other} in [set(pair) for pair in CROSSINGS]:
                    continue
                assert (x,y) in (first,last) and (x,y) in (ofirst,olast), f"矢印が交差しています: {eid} と {other}"


def crossing_point(eid, other):
    """2 本の矢印が直交して交わる点と、跨ぐ側の線の向き（縦なら True）。"""
    edges = {e[0]: e[5] for e in EDGES}
    for a, b in zip(edges[eid], edges[eid][1:]):
        for c, d_ in zip(edges[other], edges[other][1:]):
            if (a[0] == b[0]) == (c[0] == d_[0]):
                continue
            vertical = a[0] == b[0]
            x, y = (a[0], c[1]) if vertical else (c[0], a[1])
            if (min(a[0], b[0]) <= x <= max(a[0], b[0]) and min(a[1], b[1]) <= y <= max(a[1], b[1])
                    and min(c[0], d_[0]) <= x <= max(c[0], d_[0]) and min(c[1], d_[1]) <= y <= max(c[1], d_[1])):
                return (x, y), vertical
    raise AssertionError(f"交わっていません: {eid} と {other}")


def draw_jump(eid, other):
    """跨ぐ側の線を交点の前後で切り、半円で跨がせる。"""
    kinds = {e[0]: e[3] for e in EDGES}
    (x, y), vertical = crossing_point(eid, other)
    r = 11
    if vertical:
        d.line([(x, y - r), (x, y + r)], fill="white", width=7)
        d.line([(x - r - 2, y), (x + r + 2, y)], fill=EDGE_COLORS[kinds[other]], width=3)
        d.arc((x - r, y - r, x + r, y + r), -90, 90, fill=EDGE_COLORS[kinds[eid]], width=3)
    else:
        d.line([(x - r, y), (x + r, y)], fill="white", width=7)
        d.line([(x, y - r - 2), (x, y + r + 2)], fill=EDGE_COLORS[kinds[other]], width=3)
        d.arc((x - r, y - r, x + r, y + r), 180, 360, fill=EDGE_COLORS[kinds[eid]], width=3)


check_layout()
text_center((W/2 - 400, 15, W/2 + 400, 80), TITLE, 34, True)
for gid, (label, (x, y, w, h), fill, outline) in GROUPS.items():
    d.rounded_rectangle((x, y, x + w, y + h), radius=24, fill=fill, outline=outline, width=3)
    d.text((x + 24, y + 12), label, font=font(25 if gid in ("vault", "wiki", "hub") else 27, True), fill="#333333")

box_font = {}
for bid, (parent, line1, line2, x, y, kind) in BOXES.items():
    bw, bh = box_size(bid)
    fill = AUTONOMOUS_FILL if bid in AUTONOMOUS else {"program": PROGRAM, "storage": STORAGE}.get(kind, PERSON)
    if bid in {"wiki-public", "wiki-private"}:
        fill = "#fffaf2"
    d.rounded_rectangle((x, y, x + bw, y + bh), radius=18, fill=fill, outline="#666666",
                        width=6 if bid in AUTONOMOUS else 2)
    lines = [line1] + (line2.split("\n") if line2 else [])
    spacing = 7 if len(lines) == 2 else 3
    size = fit_size(lines, bw, bh, spacing=spacing)
    box_font[bid] = size
    text_center((x, y, x + bw, y + bh), "\n".join(lines), size, spacing=spacing)

    if bid in MANUAL:
        right = x + bw - 8
        d.rounded_rectangle((right - 46, y - 11, right, y + 11), radius=8, fill="#c0392b")
        text_center((right - 46, y - 11, right, y + 11), MANUAL_MARK, 16, True, fill="white")

# 凡例（全体の構成図と同じ文言）。
legend_badge = (LEGEND_POS[0], LEGEND_POS[1] - 11, LEGEND_POS[0] + 46, LEGEND_POS[1] + 11)
d.rounded_rectangle(legend_badge, radius=8, fill="#c0392b")
text_center(legend_badge, MANUAL_MARK, 16, True, fill="white")
d.text((LEGEND_POS[0] + 54, LEGEND_POS[1]), LEGEND, font=font(22), fill="#333333", anchor="lm")
assert d.textbbox((LEGEND_POS[0] + 54, LEGEND_POS[1]), LEGEND, font=font(22), anchor="lm")[2] < W, "凡例が横にはみ出します"

# 線を先に全部描き、ラベルを最後に重ねる（ラベルが他の線に隠れないように）。
for eid, _, _, kind, _, points, _, bidirectional in EDGES:
    draw_arrow(points, kind, bidirectional)
for eid, other in CROSSINGS:
    draw_jump(eid, other)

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
d.text((W / 2, H - 27), MAINTENANCE, anchor="mm", font=font(21), fill="#172b4d")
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


GROUP_PARENT = {"ms365": None, "local": None, "connectors": None, "vault": "local", "wiki": "local", "hub": "local", "goalie": "local"}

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
    if bid in {"wiki-public", "wiki-private"}:
        style = style.replace("fillColor=#fff0db", "fillColor=#fffaf2")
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
    f'          <mxGeometry x="{LEGEND_POS[0]}" y="{LEGEND_POS[1] - 20}" width="{W - 20 - LEGEND_POS[0]}" height="40" as="geometry" />',
    '        </mxCell>',
    f'        <mxCell id="maintenance" value="{escape(MAINTENANCE)}" style="text;html=1;align=center;verticalAlign=middle;fontSize=17;fontColor=#172b4d;" vertex="1" parent="1">',
    f'          <mxGeometry x="0" y="{H - 54}" width="{W}" height="54" as="geometry"/>',
    '        </mxCell>',
]
lines += ['      </root>', '    </mxGraphModel>', '  </diagram>', '</mxfile>', '']

drawio_path = OUTPUT_DIR / "obsidian-wiring.drawio"
drawio_path.write_text("\n".join(lines), encoding="utf-8")
print(png_path)
print(drawio_path)

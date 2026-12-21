"""PDF 経路のテスト（モデル・PDF ライブラリなしで回す）。"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from ast_builder import _assign_stable_ids, _grid_to_table
from models import Document, Paragraph, Section, _stable_id
from table_extractor import BBox, header_row_indices


def _page(*values):
    tables = [_grid_to_table([["項目"], [v]], 0, (0, 0, 1, 1), []) for v in values]
    doc = Document(
        source="spec.pdf",
        sections=[Section("Page 1", [Paragraph("本文"), *tables])],
    )
    _assign_stable_ids(doc)
    return doc


def _ids(doc):
    ids = []
    for table in doc.all_tables():
        ids.append(table.node_id)
        for row in table.rows:
            ids.append(row.node_id)
            ids.extend(cell.node_id for cell in row.cells)
    return ids


def test_tables_on_one_page_get_distinct_ids():
    ids = _ids(_page("A", "B", "C"))
    assert len(ids) == len(set(ids))
    assert ids == _ids(_page("A", "B", "C"))  # 再実行しても同じ


def test_first_table_keeps_the_id_already_stored_in_neo4j():
    doc = _page("A", "B")
    section = doc.sections[0]
    assert doc.all_tables()[0].node_id == _stable_id(section.node_id, "", "0")


def _row(top, bottom):
    return BBox(0, top, 1, bottom)


def test_header_rows_are_found_by_position():
    rows = [_row(0.0, 0.2), _row(0.2, 0.4), _row(0.4, 0.6), _row(0.6, 1.0)]
    assert header_row_indices(rows, [_row(0.0, 0.21)]) == [0]
    assert header_row_indices(rows, [_row(0.0, 0.39)]) == [0, 1]
    assert header_row_indices(rows, []) == []

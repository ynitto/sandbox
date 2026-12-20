"""Tests for search.py that run without a Neo4j server.

The neo4j driver is replaced by a stub so the query text and the way
records are turned into hits can be checked offline.
"""
from __future__ import annotations

import re
import sys
import types

import pytest

if "neo4j" not in sys.modules:
    try:
        import neo4j  # noqa: F401
    except ImportError:
        stub = types.ModuleType("neo4j")
        stub.GraphDatabase = types.SimpleNamespace(driver=lambda *a, **k: None)
        sys.modules["neo4j"] = stub

import search  # noqa: E402
from search import (  # noqa: E402
    CellHit,
    GraphSearcher,
    ParagraphHit,
    SearchResult,
    format_results,
)


def _top_level_clauses(query: str) -> list[str]:
    """First keyword of each unindented line, e.g. ['CALL', 'YIELD', 'WHERE', 'MATCH', ...]."""
    return [line.split()[0].upper() for line in query.strip().splitlines()
            if line.strip() and not line[0].isspace()]


@pytest.mark.parametrize("query", [search._CELL_QUERY, search._PARA_QUERY],
                         ids=["cell", "paragraph"])
def test_order_by_follows_with_not_match(query):
    """Cypher only allows ORDER BY after WITH or RETURN; after MATCH it is a syntax error."""
    clauses = _top_level_clauses(query)
    idx = clauses.index("ORDER")
    assert clauses[idx - 1] == "WITH", clauses


def test_para_query_carries_fields_used_by_return():
    with_line = next(l for l in search._PARA_QUERY.splitlines() if l.strip().startswith("WITH"))
    carried = {v.strip() for v in with_line.strip()[len("WITH"):].split(",")}
    returned = set(re.findall(r"\b(\w+)\.\w+\s+AS", search._PARA_QUERY))
    assert returned <= carried
    assert "score" in carried


def test_para_query_has_limit_and_order():
    assert re.search(r"ORDER BY score DESC\s+LIMIT \$limit\s+RETURN", search._PARA_QUERY)


class _FakeSession:
    def __init__(self, records_by_index):
        self._records = records_by_index
        self.calls = []

    def run(self, cypher, **params):
        self.calls.append((cypher, params))
        if "cell_fulltext" in cypher:
            return iter(self._records["cell"])
        return iter(self._records["para"])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _FakeDriver:
    def __init__(self, session):
        self._session = session
        self.closed = False
        self.database = None

    def session(self, database=None):
        self.database = database
        return self._session

    def close(self):
        self.closed = True


def _searcher(monkeypatch, records):
    session = _FakeSession(records)
    driver = _FakeDriver(session)
    monkeypatch.setattr(search.GraphDatabase, "driver", lambda *a, **k: driver)
    return GraphSearcher("bolt://x", "u", "p", database="db"), session, driver


def test_search_builds_hits_from_records(monkeypatch):
    records = {
        "cell": [{
            "text": "100", "row_idx": 1, "col_idx": 2, "is_header": False,
            "table_page": 0, "table_sheet": None, "section_title": "仕様",
            "document_source": "a.pdf", "column_header": "上限",
        }],
        "para": [{
            "text": "上限は 100 とする。", "page": 3,
            "section_title": "概要", "document_source": "a.pdf",
        }],
    }
    searcher, session, driver = _searcher(monkeypatch, records)
    with searcher:
        result = searcher.search("上限", limit=5)

    assert driver.database == "db"
    assert driver.closed
    assert [c[1] for c in session.calls] == [{"query": "上限", "limit": 5}] * 2
    assert result.query == "上限"
    assert result.cell_hits == [CellHit(
        text="100", row_idx=1, col_idx=2, is_header=False, table_page=0,
        table_sheet="", section_title="仕様", document_source="a.pdf",
        column_header="上限",
    )]
    assert result.paragraph_hits == [ParagraphHit(
        text="上限は 100 とする。", page=3, section_title="概要", document_source="a.pdf",
    )]


def test_search_with_no_hits(monkeypatch):
    searcher, _, _ = _searcher(monkeypatch, {"cell": [], "para": []})
    result = searcher.search("none")
    assert result.cell_hits == [] and result.paragraph_hits == []


def test_format_results_lists_paragraphs():
    long_text = "あ" * 250
    out = format_results(SearchResult(
        query="q",
        cell_hits=[],
        paragraph_hits=[ParagraphHit(text=long_text, page=0, section_title="S",
                                     document_source="d.docx")],
    ))
    assert "No table cell hits." in out
    assert "=== Paragraphs (1) ===" in out
    assert "d.docx › S (page 1)" in out
    assert "あ" * 200 + "…" in out

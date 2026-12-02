"""Testes do VectorStore: compatibilidade de API e escape de filtros."""

from __future__ import annotations

from typing import ClassVar

import numpy as np
import pytest

from nexus_core.memory.vector import VectorStore


def test_table_names_supports_new_and_old_lancedb_apis() -> None:
    class Listing:
        tables: ClassVar[list[str]] = ["memories"]

    class NewDatabase:
        def list_tables(self):
            return Listing()

        def table_names(self):  # pragma: no cover - não deve ser chamado
            raise AssertionError("API antiga não deveria ser usada quando há list_tables")

    class OldDatabase:
        def table_names(self):
            return ["memories"]

    assert VectorStore._table_names(NewDatabase()) == {"memories"}
    assert VectorStore._table_names(OldDatabase()) == {"memories"}


def test_literal_escapes_single_quotes() -> None:
    assert VectorStore._literal("abc") == "'abc'"
    assert VectorStore._literal("a'b") == "'a''b'"
    assert VectorStore._literal("a\\b") == "'a\\b'"


def test_upsert_replaces_existing_and_delete_escapes_id(tmp_path) -> None:
    pytest.importorskip("lancedb")

    store = VectorStore(str(tmp_path / "vectors"))
    store.embed = lambda text: np.array([1.0, 0.0], dtype=np.float32)  # type: ignore[method-assign]

    # ID com aspas e backslash exercita o escape do filtro SQL.
    memory_id = "mem-1'o\\b"
    store.upsert(memory_id, "primeira versão")
    store.upsert(memory_id, "segunda versão")

    assert store._db is not None
    table = store._db.open_table("nexus_memories")
    assert table.count_rows() == 1
    assert table.to_arrow().column("memory_id").to_pylist() == [memory_id]

    store.delete(memory_id)
    # O handle aberto antes do delete continua vendo a versão antiga da tabela.
    table = store._db.open_table("nexus_memories")
    assert table.count_rows() == 0


def test_search_without_pandas(tmp_path, monkeypatch) -> None:
    pytest.importorskip("lancedb")
    from lancedb.query import LanceQueryBuilder

    def missing_pandas(*args, **kwargs):
        raise ModuleNotFoundError("No module named 'pandas'")

    monkeypatch.setattr(LanceQueryBuilder, "to_pandas", missing_pandas)
    store = VectorStore(str(tmp_path / "vectors"))
    vectors = {
        "first": np.array([1.0, 0.0], dtype=np.float32),
        "second": np.array([0.0, 1.0], dtype=np.float32),
        "query": np.array([1.0, 0.0], dtype=np.float32),
    }
    store.embed = vectors.__getitem__  # type: ignore[method-assign]
    store.upsert("near", "first")
    store.upsert("far", "second")

    results = store.search("query")
    assert [result.memory_id for result in results] == ["near", "far"]
    assert [result.score for result in results] == pytest.approx([0.0, 2.0])
    assert [result.memory_id for result in store.search("query", limit=1)] == ["near"]


def test_transient_upsert_failure_does_not_disable_store(monkeypatch) -> None:
    store = VectorStore("unused")
    store.embed = lambda text: np.array([1.0, 0.0], dtype=np.float32)  # type: ignore[method-assign]

    class BrokenDatabase:
        def list_tables(self):
            raise RuntimeError("I/O temporariamente indisponível")

    monkeypatch.setattr(store, "_connect", lambda: BrokenDatabase())

    store.upsert("mem-1", "conteúdo")
    assert store._available is True


def test_transient_search_failure_does_not_disable_store(monkeypatch) -> None:
    store = VectorStore("unused")

    class BrokenDatabase:
        def list_tables(self):
            raise RuntimeError("I/O temporariamente indisponível")

    monkeypatch.setattr(store, "_connect", lambda: BrokenDatabase())

    assert store.search("consulta") == []
    assert store._available is True

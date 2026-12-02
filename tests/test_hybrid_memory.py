import numpy as np

from nexus_core.memory.records import MemoryStore
from nexus_core.memory.store import Database
from nexus_core.memory.vector import VectorStore


def test_hybrid_search(tmp_path, monkeypatch):
    content = "The Linux kernel provides a very stable environment for cognitive agents."
    other_content = "The sky is blue on a clear day."
    query = "reliability of the operating system"
    vectors = {
        content: np.array([1.0, 0.0], dtype=np.float32),
        other_content: np.array([0.0, 1.0], dtype=np.float32),
        query: np.array([1.0, 0.0], dtype=np.float32),
    }
    monkeypatch.setattr(
        VectorStore,
        "embed",
        lambda self, text: vectors[text],
    )

    with Database(":memory:") as db:
        db.migrate()
        store = MemoryStore(db, vector_dir=str(tmp_path / "vectors"))
        rec = store.create(
            kind="semantic",
            title="System Stability",
            content=content,
        )
        store.create(kind="semantic", title="Weather", content=other_content)

        assert [item.memory_id for item in store.search("stable")] == [rec.memory_id]
        assert store.search(query, hybrid=False) == []
        assert [
            item.memory_id for item in store.search(query, hybrid=True, limit=1)
        ] == [rec.memory_id]

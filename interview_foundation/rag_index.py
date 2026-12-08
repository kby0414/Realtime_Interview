import sqlite3
import struct
from pathlib import Path
from time import time
from uuid import uuid4

from .chunking import chunking_profile, digest, index_profile, split_document
from .config import RAG, SQLITE_PATH, TEST_EMBEDDING_MODEL, RagSettings
from .embeddings import OpenAIEmbeddings, TestEmbeddings
from .keywords import keyword_text
from .schemas import DocumentChunk, DocumentRef
from .storage import connect
from .vector_store import COLLECTIONS, VectorIndex


Embedder = OpenAIEmbeddings | TestEmbeddings
LEASE_SECONDS = 180

CHUNK_SOURCE = """
    SELECT c.*, d.source_type, d.company_id, d.job_posting_id, d.job_category, d.technology,
           NULLIF(v.source_url, '') AS source_url, v.title, v.collected_at
    FROM document_chunks AS c
    JOIN documents AS d ON d.id = c.document_id
    JOIN document_versions AS v ON v.document_id = c.document_id AND v.version = c.document_version
"""


def _document(db: sqlite3.Connection, document_id: str, version: int) -> sqlite3.Row:
    result = db.execute("""
        SELECT v.*, d.source_type, d.company_id, d.job_posting_id, d.job_category, d.technology
        FROM document_versions AS v JOIN documents AS d ON d.id = v.document_id
        WHERE v.document_id = ? AND v.version = ?
    """, (document_id, version)).fetchone()
    if result is None:
        raise ValueError("The requested document version does not exist.")
    return result


def _chunk_rows(db: sqlite3.Connection, document_id: str, version: int, settings: RagSettings) -> list[sqlite3.Row]:
    return db.execute(
        CHUNK_SOURCE + " WHERE c.document_id = ? AND c.document_version = ? AND c.chunking_profile = ? ORDER BY c.chunk_index",
        (document_id, version, chunking_profile(settings)),
    ).fetchall()


def _prepare_keywords(path: Path, document_id: str, version: int, settings: RagSettings) -> list[sqlite3.Row]:
    profile = chunking_profile(settings)
    with connect(path, read_only=True) as db:
        document = _document(db, document_id, version)
    if document["validation_status"] != "format_validated" or not document["processed_text"]:
        raise ValueError("Only nonempty, format-validated document versions can be indexed.")
    slices = split_document(document_id, version, document["title"], document["processed_text"], settings)
    if not slices:
        raise ValueError("No nonempty chunks were generated.")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        result = _chunk_rows(db, document_id, version, settings)
        if result and [(row["chunk_id"], row["content_hash"]) for row in result] != [
            (chunk.id, chunk.content_hash) for chunk in slices
        ]:
            raise ValueError("Stored chunks do not match this document and chunking profile.")
        if not result:
            first = db.execute("""
                SELECT COALESCE(MAX(position), -1) + 1 FROM document_chunks
                WHERE document_id = ? AND document_version = ?
            """, (document_id, version)).fetchone()[0]
            db.executemany("""
                INSERT INTO document_chunks (
                    chunk_id, document_id, document_version, position, text, chunking_profile, chunk_index,
                    section, start_offset, end_offset, overlap_tokens, token_count, content_hash, search_text, keyword_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (chunk.id, document_id, version, first + chunk.index, chunk.text, profile, chunk.index,
                 chunk.section, chunk.start, chunk.end, chunk.overlap, chunk.tokens, chunk.content_hash,
                 chunk.search_text, keyword_text(chunk.search_text))
                for chunk in slices
            ])
            result = _chunk_rows(db, document_id, version, settings)
        db.execute("""
            INSERT INTO rag_index_state (
                document_id, document_version, index_profile, chunking_profile, embedding_model,
                embedding_dimensions, expected_chunks, keyword_status, vector_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'indexed', 'pending')
            ON CONFLICT(document_id, document_version, index_profile) DO NOTHING
        """, (document_id, version, index_profile(settings), profile,
              settings.embedding_model, settings.embedding_dimensions, len(slices)))
    return result


def _expect_metadata(row: sqlite3.Row, profile: str) -> dict[str, str | int]:
    metadata = {
        "chunk_id": row["chunk_id"], "document_id": row["document_id"], "document_version": row["document_version"],
        "source_type": row["source_type"], "section": row["section"], "token_count": row["token_count"],
        "content_hash": row["content_hash"], "chunking_profile": row["chunking_profile"], "index_profile": profile,
        "chunk_index": row["chunk_index"], "start_offset": row["start_offset"], "end_offset": row["end_offset"],
        "overlap_tokens": row["overlap_tokens"],
    }
    if row["source_url"] is not None:
        metadata["source_url"] = row["source_url"]
    return metadata


def matches_index(row: sqlite3.Row, text: str, meta: dict, profile: str) -> bool:
    expected = _expect_metadata(row, profile)
    for key in ("company_id", "job_posting_id", "job_category", "source_url"):
        if meta.get(key) != row[key]:
            return False
    return (
        text == row["search_text"]
        and digest(text) == row["content_hash"]
        and all(meta.get(key) == value for key, value in expected.items())
    )


def validated_vectors(
    store: VectorIndex, rows: list[sqlite3.Row], profile: str,
) -> tuple[dict[str, dict], list[str]]:
    if not rows:
        return {}, []
    expected = {row["chunk_id"]: row for row in rows}
    collection = store.collection(COLLECTIONS[rows[0]["source_type"]])
    result = collection.get(ids=list(expected), include=["documents", "metadatas", "embeddings"])
    valid = {}
    for chunk_id, text, meta, vector in zip(
        result["ids"], result["documents"], result["metadatas"], result["embeddings"], strict=True
    ):
        if chunk_id not in expected or not matches_index(expected[chunk_id], text, meta, profile):
            continue
        try:
            store.validate_vector(vector, store.settings.embedding_model)
        except (ValueError, TypeError):
            continue
        valid[chunk_id] = {"dimensions": len(vector), "metadata": meta}
    return valid, [chunk_id for chunk_id in expected if chunk_id not in valid]


def _cache_batch(path: Path, profile: str, rows: list[sqlite3.Row], embedder: Embedder, store: VectorIndex) -> dict:
    packing = struct.Struct(f"<{embedder.settings.embedding_dimensions}f")
    with connect(path, read_only=True) as db:
        cached = {
            row["chunk_id"]: db.execute("""
                SELECT vector FROM rag_embedding_cache WHERE index_profile = ? AND chunk_id = ? AND content_hash = ?
            """, (profile, row["chunk_id"], row["content_hash"])).fetchone()
            for row in rows
        }
    vectors = {}
    for chunk_id, item in cached.items():
        if item is not None:
            try:
                vectors[chunk_id] = store.validate_vector(packing.unpack(item["vector"]), embedder.settings.embedding_model)
            except (struct.error, ValueError):
                pass
    needed = [row for row in rows if row["chunk_id"] not in vectors]
    if needed:
        fresh = embedder.embed([row["search_text"] for row in needed])
        for row, vector in zip(needed, fresh, strict=True):
            vectors[row["chunk_id"]] = store.validate_vector(vector, embedder.settings.embedding_model)
        with connect(path) as db:
            db.executemany("""
                INSERT INTO rag_embedding_cache(index_profile, chunk_id, content_hash, vector) VALUES (?, ?, ?, ?)
                ON CONFLICT(index_profile, chunk_id) DO UPDATE SET content_hash=excluded.content_hash, vector=excluded.vector
            """, [(profile, row["chunk_id"], row["content_hash"], packing.pack(*vectors[row["chunk_id"]]))
                  for row in needed])
    return vectors


def _update_lease(path: Path, key: tuple[str, int, str], owner: str, *, claim: bool = False) -> None:
    now = time()
    predicate = "(lease_until IS NULL OR lease_until < ?)" if claim else "lease_token = ?"
    with connect(path) as db:
        cursor = db.execute(f"""
            UPDATE rag_index_state SET vector_status='indexing', error_code=NULL, lease_token=?, lease_until=?,
                   updated_at=CURRENT_TIMESTAMP
            WHERE document_id=? AND document_version=? AND index_profile=? AND {predicate}
        """, (owner, now + LEASE_SECONDS, *key, now if claim else owner))
        if cursor.rowcount != 1:
            raise ValueError("This document and index profile are already being indexed.")


def index_document(
    path: Path, document_id: str, version: int, *, settings: RagSettings = RAG,
    store: VectorIndex | None = None, embedder: Embedder | None = None,
) -> dict:
    profile = index_profile(settings)
    key = (document_id, version, profile)
    if settings.embedding_model == TEST_EMBEDDING_MODEL and path.resolve() == SQLITE_PATH.resolve():
        raise ValueError("Test indexing requires a separate SQLite database.")
    if (store is None) != (embedder is None) or (
        store is not None and embedder is not None and (
            store.profile != profile or index_profile(store.settings) != profile or index_profile(embedder.settings) != profile
        )
    ):
        raise ValueError("The embedding provider, vector store, and index profile must match.")
    rows = _prepare_keywords(path, document_id, version, settings)
    if store is not None and embedder is not None:
        owner = uuid4().hex
        _update_lease(path, key, owner, claim=True)
        outcome, error = "failed", None
        try:
            _, missing = validated_vectors(store, rows, profile)
            needed = set(missing)
            pending = [row for row in rows if row["chunk_id"] in needed]
            for start in range(0, len(pending), settings.embedding_batch_size):
                _update_lease(path, key, owner)
                batch = pending[start:start + settings.embedding_batch_size]
                vectors = _cache_batch(path, profile, batch, embedder, store)
                for row in batch:
                    document = DocumentRef(
                        id=document_id, version=version, title=row["title"], source_type=row["source_type"],
                        source_url=row["source_url"], collected_at=row["collected_at"], company_id=row["company_id"],
                        job_posting_id=row["job_posting_id"], job_category=row["job_category"], technology=row["technology"],
                    )
                    chunk = DocumentChunk(id=row["chunk_id"], document=document, position=row["chunk_index"], text=row["text"])
                    store.upsert(chunk, vectors[chunk.id], model=settings.embedding_model,
                                 search_text=row["search_text"], extra=_expect_metadata(row, profile))
            if validated_vectors(store, rows, profile)[1]:
                raise ValueError("The vector index does not contain every expected chunk.")
            outcome = "indexed"
        except Exception as exc:
            error = type(exc).__name__
        finally:
            with connect(path) as db:
                updated = db.execute("""
                    UPDATE rag_index_state SET vector_status=?, error_code=?, lease_token=NULL, lease_until=NULL,
                           updated_at=CURRENT_TIMESTAMP
                    WHERE document_id=? AND document_version=? AND index_profile=? AND lease_token=?
                """, (outcome, error, *key, owner))
                if updated.rowcount != 1:
                    raise ValueError("The indexing lease was lost before completion.")
                db.execute("""
                    UPDATE document_versions SET index_status=CASE
                        WHEN EXISTS (SELECT 1 FROM rag_index_state AS s
                                     WHERE s.document_id=document_versions.document_id
                                     AND s.document_version=document_versions.version AND s.vector_status='indexed')
                        THEN 'indexed' ELSE ? END
                    WHERE document_id=? AND version=?
                """, (outcome, document_id, version))
    with connect(path, read_only=True) as db:
        state = dict(db.execute("""
            SELECT document_id, document_version, index_profile, chunking_profile, embedding_model,
                   embedding_dimensions, expected_chunks, keyword_status, vector_status, error_code, updated_at
            FROM rag_index_state WHERE document_id=? AND document_version=? AND index_profile=?
        """, key).fetchone())
    if embedder is not None:
        state.update(provider_requests=embedder.requests, provider_tokens=embedder.used_tokens)
    return state


def inspect_chunks(
    path: Path, document_id: str, version: int, settings: RagSettings, store: VectorIndex | None,
) -> dict:
    with connect(path, read_only=True) as db:
        document = dict(_document(db, document_id, version))
        rows = _chunk_rows(db, document_id, version, settings)
        state = db.execute("""
            SELECT keyword_status, vector_status, expected_chunks, error_code FROM rag_index_state
            WHERE document_id=? AND document_version=? AND index_profile=?
        """, (document_id, version, index_profile(settings))).fetchone()
    if store is not None:
        if store.profile != index_profile(settings):
            raise ValueError("The inspected vector store does not match this profile.")
        vectors, missing = validated_vectors(store, rows, index_profile(settings))
    else:
        vectors, missing = {}, None
    return {"document": document, "chunks": [dict(row) for row in rows],
            "state": dict(state) if state else None, "vectors": vectors, "missing_vectors": missing}

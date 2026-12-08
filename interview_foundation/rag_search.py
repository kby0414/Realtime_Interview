import json
import sqlite3
from collections import defaultdict
from math import isfinite
from pathlib import Path
from uuid import uuid4

from .chunking import chunking_profile, digest, index_profile, token_count
from .config import RAG, RagSettings
from .keywords import fts_query
from .rag_index import CHUNK_SOURCE, Embedder, matches_index
from .rag_models import (
    EngineResult, EvidenceChunk, FusedChunk, IndexDocumentStatus, RankedChunk, RerankResult, SearchReport, SearchScope,
)
from .reranker import LocalReranker
from .storage import connect
from .vector_store import COLLECTIONS, VectorIndex


def reciprocal_rank_fusion(vector_ids: list[str], keyword_ids: list[str], k: int) -> list[FusedChunk]:
    if k < 1:
        raise ValueError("RRF k must be positive.")
    vector_ranks, keyword_ranks = {}, {}
    for ranking, positions in ((vector_ids, vector_ranks), (keyword_ids, keyword_ranks)):
        for rank, chunk_id in enumerate(ranking, 1):
            positions.setdefault(chunk_id, rank)
    rows = []
    for chunk_id in vector_ranks.keys() | keyword_ranks.keys():
        vector, keyword = vector_ranks.get(chunk_id), keyword_ranks.get(chunk_id)
        score = sum(1 / (k + rank) for rank in (vector, keyword) if rank is not None)
        rows.append((chunk_id, vector, keyword, score))
    return [
        FusedChunk(chunk_id=chunk_id, rank=rank, score=score, vector_rank=vector, keyword_rank=keyword)
        for rank, (chunk_id, vector, keyword, score) in enumerate(
            sorted(rows, key=lambda row: (-row[3], row[0])), 1
        )
    ]


def _scope_sql(scope: SearchScope) -> tuple[str, list[str | int]]:
    posting = "d.source_type='job_posting' AND d.company_id=? AND d.job_posting_id=? AND v.version=?"
    parameters: list[str | int] = [scope.company_id, scope.job_posting_id, scope.document_version]
    if scope.document_id is not None:
        posting += " AND d.id=?"
        parameters.append(scope.document_id)
    conditions = [posting]
    latest = "v.version=(SELECT max(version) FROM document_versions WHERE document_id=d.id)"
    if scope.include_company:
        conditions.append(f"d.source_type='company' AND d.company_id=? AND {latest}")
        parameters.append(scope.company_id)
    if scope.professional_role is not None:
        conditions.append(f"d.source_type='professional' AND d.job_category=? AND {latest}")
        parameters.append(scope.professional_role)
    return "(" + " OR ".join(f"({condition})" for condition in conditions) + ")", parameters


def _index_statuses(db: sqlite3.Connection, clause: str, parameters: list, profile: str) -> list[IndexDocumentStatus]:
    return [IndexDocumentStatus.model_validate(dict(row)) for row in db.execute(f"""
        SELECT d.id AS document_id, v.version AS document_version, d.source_type,
            COALESCE(s.keyword_status,'unindexed') AS keyword_status,
            COALESCE(s.vector_status,'unindexed') AS vector_status,
            COALESCE(s.expected_chunks,0) AS expected_chunks, s.error_code AS index_error
        FROM documents AS d JOIN document_versions AS v ON v.document_id=d.id
        LEFT JOIN rag_index_state AS s ON s.document_id=d.id AND s.document_version=v.version AND s.index_profile=?
        WHERE {clause} ORDER BY d.source_type, d.id, v.version
    """, [profile, *parameters])]


def _keywords(db: sqlite3.Connection, query: str, allowed: list[str], limit: int) -> EngineResult:
    match = fts_query(query)
    if not allowed:
        return EngineResult(status="unavailable", score_kind="bm25", issue="no_keyword_index_in_scope")
    if not match:
        return EngineResult(status="ok", score_kind="bm25", issue="no_searchable_keyword")
    try:
        rows = db.execute("""
            SELECT c.chunk_id, bm25(document_keywords_fts) AS score
            FROM document_keywords_fts JOIN document_chunks AS c ON c.id=document_keywords_fts.rowid
            WHERE document_keywords_fts MATCH ? AND c.chunk_id IN (SELECT value FROM json_each(?))
            ORDER BY score ASC, c.chunk_id ASC LIMIT ?
        """, (match, json.dumps(allowed), limit)).fetchall()
        return EngineResult(status="ok", score_kind="bm25", ranking=[
            RankedChunk(chunk_id=row["chunk_id"], rank=rank, score=row["score"])
            for rank, row in enumerate(rows, 1)
        ])
    except sqlite3.Error as exc:
        return EngineResult(status="failed", score_kind="bm25", issue=type(exc).__name__)


def _vectors(
    query: str, ready: dict[str, sqlite3.Row], scope: SearchScope, settings: RagSettings,
    store: VectorIndex | None, embedder: Embedder | None,
) -> EngineResult:
    if embedder is None:
        return EngineResult(status="disabled", score_kind="cosine_distance", issue="vector_search_disabled")
    if store is None:
        return EngineResult(status="unavailable", score_kind="cosine_distance", issue="vector_store_missing")
    if not ready:
        return EngineResult(status="unavailable", score_kind="cosine_distance", issue="no_ready_vector_index_in_scope")
    profile = index_profile(settings)
    if store.profile != profile or index_profile(store.settings) != profile or index_profile(embedder.settings) != profile:
        return EngineResult(status="failed", score_kind="cosine_distance", issue="index_profile_mismatch")
    groups = defaultdict(list)
    for row in ready.values():
        groups[row["source_type"]].append(row["chunk_id"])
    try:
        vector = embedder.embed([query])[0]
        store.validate_vector(vector, settings.embedding_model)
    except Exception as exc:
        return EngineResult(status="failed", score_kind="cosine_distance", issue=type(exc).__name__)
    distances = {}
    issues = set()
    successful = 0
    for source, ids in groups.items():
        try:
            result = store.search(
                COLLECTIONS[source], vector, model=settings.embedding_model, ids=ids,
                company_id=scope.company_id if source != "professional" else None,
                job_posting_id=scope.job_posting_id if source == "job_posting" else None,
                document_id=scope.document_id if source == "job_posting" else None,
                document_version=scope.document_version if source == "job_posting" else None,
                job_category=scope.professional_role if source == "professional" else None,
                limit=min(settings.vector_top_k, len(ids)),
            )
            hits = zip(result["ids"][0], result["documents"][0], result["metadatas"][0],
                       result["distances"][0], strict=True)
            accepted = {}
            for chunk_id, text, meta, distance in hits:
                row = ready.get(chunk_id)
                if (row is None or row["source_type"] != source or not isfinite(distance)
                        or not matches_index(row, text, meta, profile)):
                    issues.add("index_contents_mismatch")
                    continue
                accepted[chunk_id] = float(distance)
            if len(accepted) < min(settings.vector_top_k, len(ids)):
                issues.add("index_contents_mismatch")
            distances.update(accepted)
            successful += 1
        except Exception as exc:
            issues.add(type(exc).__name__)
    ranking = sorted(distances.items(), key=lambda item: (item[1], item[0]))[:settings.vector_top_k]
    return EngineResult(
        status="failed" if not successful else "partial" if issues else "ok", score_kind="cosine_distance",
        ranking=[RankedChunk(chunk_id=key, rank=rank, score=distance) for rank, (key, distance) in enumerate(ranking, 1)],
        issue=", ".join(sorted(issues)) if issues else None,
    )


def search(
    path: Path, query: str, scope: SearchScope, *, settings: RagSettings = RAG,
    store: VectorIndex | None = None, embedder: Embedder | None = None, reranker: LocalReranker | None = None,
) -> SearchReport:
    query = query.strip()
    if len(query) > settings.embedding_max_tokens * 12 or (query and token_count(query) > settings.embedding_max_tokens):
        raise ValueError("The search query exceeds the token limit.")
    profile = index_profile(settings)
    chunk_profile = chunking_profile(settings)
    clause, parameters = _scope_sql(scope)
    with connect(path, read_only=True) as db:
        statuses = _index_statuses(db, clause, parameters, profile)
        status_map = {(item.document_id, item.document_version): item for item in statuses}
        rows = {row["chunk_id"]: row for row in db.execute(
            CHUNK_SOURCE + f" WHERE c.chunking_profile=? AND {clause}", [chunk_profile, *parameters]
        )}
        def for_version(row):
            return status_map[row["document_id"], row["document_version"]]

        has_posting = any(item.source_type == "job_posting" for item in statuses)
        if not has_posting:
            statuses, rows = [], {}
        allowed = [key for key, row in rows.items() if for_version(row).keyword_status == "indexed"]
        keyword = _keywords(db, query, allowed, settings.keyword_top_k)
    ready = {key: row for key, row in rows.items() if for_version(row).vector_status == "indexed"}
    previous_requests = embedder.requests if embedder is not None else 0
    previous_tokens = embedder.used_tokens if embedder is not None else 0
    vectors = (_vectors(query, ready, scope, settings, store, embedder) if query else
               EngineResult(status="disabled", score_kind="cosine_distance", issue="empty_query"))
    if keyword.status == "ok" and any(item.keyword_status != "indexed" for item in statuses):
        keyword = keyword.model_copy(update={"status": "partial", "issue": "some_keyword_indexes_unavailable"})
    if vectors.status == "ok" and any(item.vector_status != "indexed" for item in statuses):
        vectors = vectors.model_copy(update={"status": "partial", "issue": "some_vector_indexes_unavailable"})
    fused = reciprocal_rank_fusion(
        [item.chunk_id for item in vectors.ranking], [item.chunk_id for item in keyword.ranking], settings.rrf_k,
    )
    distances = {item.chunk_id: item.score for item in vectors.ranking}
    bm25 = {item.chunk_id: item.score for item in keyword.ranking}
    candidates = []
    for score in fused[:settings.rerank_top_k]:
        row = rows[score.chunk_id]
        state = for_version(row)
        candidates.append(EvidenceChunk(
            chunk_id=score.chunk_id, document_id=row["document_id"], document_version=row["document_version"],
            company_id=row["company_id"], job_posting_id=row["job_posting_id"], source_type=row["source_type"],
            source_url=row["source_url"], section=row["section"], text=row["text"],
            start_offset=row["start_offset"], end_offset=row["end_offset"], token_count=row["token_count"],
            keyword_status=state.keyword_status, vector_status=state.vector_status,
            vector_rank=score.vector_rank, vector_distance=distances.get(score.chunk_id),
            keyword_rank=score.keyword_rank, keyword_score=bm25.get(score.chunk_id),
            rrf_score=score.score, rrf_rank=score.rank,
        ))
    ranked = candidates
    rerank_status = RerankResult(status="no_candidates" if not candidates else "disabled")
    if candidates and reranker is not None:
        try:
            prediction = reranker.predict(query, [rows[item.chunk_id]["search_text"] for item in candidates])
            by_score = sorted(zip(candidates, prediction.scores, prediction.input_tokens, strict=True),
                              key=lambda value: (-value[1], value[0].rrf_rank, value[0].chunk_id))
            ranked = [
                item.model_copy(update={
                    "reranker_score": score, "reranker_pair_tokens": tokens,
                    "reranker_truncated": tokens > prediction.input_limit, "reranker_rank": ordinal,
                })
                for ordinal, (item, score, tokens) in enumerate(by_score, 1)
            ]
            rerank_status = RerankResult(
                status="completed", model=reranker.settings.reranker_model, revision=reranker.settings.reranker_revision,
                device=prediction.device, load_ms=prediction.load_ms, prediction_ms=prediction.prediction_ms,
                gpu_peak_mib=prediction.gpu_peak_mib, input_limit=prediction.input_limit,
            )
        except Exception as exc:
            rerank_status = RerankResult(
                status="fallback", model=reranker.settings.reranker_model,
                revision=reranker.settings.reranker_revision, issue=type(exc).__name__,
            )
    final = [item.model_copy(update={"final_rank": rank})
             for rank, item in enumerate(ranked[:settings.final_top_k], 1)]
    by_id = {item.chunk_id: item for item in ranked}
    limits = []
    if not has_posting:
        limits.append("no_document_matches_the_requested_posting_and_version")
    if any(item.vector_status != "indexed" for item in statuses):
        limits.append("some_documents_have_no_ready_vector_index")
    if any(item.keyword_status != "indexed" for item in statuses):
        limits.append("some_documents_have_no_keyword_index")
    if any(item.reranker_truncated for item in ranked):
        limits.append("one_or_more_crossencoder_inputs_were_truncated")
    return SearchReport(
        execution_id=uuid4().hex, query=query, scope=scope, embedding_model=settings.embedding_model,
        embedding_dimensions=settings.embedding_dimensions,
        embedding_provider_requests=embedder.requests - previous_requests if embedder is not None else 0,
        embedding_provider_tokens=embedder.used_tokens - previous_tokens if embedder is not None else 0,
        index_profile=profile, chunking_profile=chunk_profile,
        settings_fingerprint=digest(settings.model_dump_json())[:16], rrf_k=settings.rrf_k, vector=vectors, keyword=keyword,
        hybrid_status=("insufficient" if not fused else "completed" if vectors.status == keyword.status == "ok" else "partial"),
        rrf_ranking=fused, candidates=[by_id[item.chunk_id] for item in candidates],
        final=final, reranking=rerank_status, index_documents=statuses, limits=limits,
    )

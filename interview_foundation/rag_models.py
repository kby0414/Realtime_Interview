from typing import Literal

from pydantic import Field

from .schemas import Contract, SourceType, Text


class SearchScope(Contract):
    company_id: Text
    job_posting_id: Text
    document_version: int = Field(ge=1)
    document_id: Text | None = None
    include_company: bool = False
    professional_role: Text | None = None


class RankedChunk(Contract):
    chunk_id: str
    rank: int = Field(ge=1)
    score: float = Field(allow_inf_nan=False)


class FusedChunk(RankedChunk):
    vector_rank: int | None = None
    keyword_rank: int | None = None


class EngineResult(Contract):
    status: Literal["ok", "partial", "unavailable", "failed", "disabled"]
    score_kind: Literal["cosine_distance", "bm25"]
    ranking: list[RankedChunk] = Field(default_factory=list)
    issue: str | None = None


class EvidenceChunk(Contract):
    chunk_id: str
    document_id: str
    document_version: int
    company_id: str | None
    job_posting_id: str | None
    section: str
    source_type: SourceType
    source_url: str | None
    text: str
    start_offset: int
    end_offset: int
    token_count: int
    keyword_status: str
    vector_status: str
    vector_rank: int | None = None
    vector_distance: float | None = None
    keyword_rank: int | None = None
    keyword_score: float | None = None
    rrf_score: float
    rrf_rank: int
    reranker_score: float | None = None
    reranker_rank: int | None = None
    reranker_pair_tokens: int | None = None
    reranker_truncated: bool = False
    final_rank: int | None = None


class RerankResult(Contract):
    status: Literal["completed", "fallback", "disabled", "no_candidates"]
    model: str | None = None
    revision: str | None = None
    issue: str | None = None
    device: str | None = None
    load_ms: float | None = None
    prediction_ms: float | None = None
    gpu_peak_mib: float | None = None
    input_limit: int | None = None


class IndexDocumentStatus(Contract):
    document_id: str
    document_version: int
    source_type: SourceType
    keyword_status: str
    vector_status: str
    expected_chunks: int
    index_error: str | None = None


class SearchReport(Contract):
    execution_id: str
    query: str
    scope: SearchScope
    embedding_model: str
    embedding_dimensions: int
    embedding_provider_requests: int
    embedding_provider_tokens: int
    index_profile: str
    chunking_profile: str
    settings_fingerprint: str
    rrf_k: int
    vector: EngineResult
    keyword: EngineResult
    hybrid_status: Literal["completed", "partial", "insufficient"]
    rrf_ranking: list[FusedChunk]
    candidates: list[EvidenceChunk]
    final: list[EvidenceChunk]
    reranking: RerankResult
    index_documents: list[IndexDocumentStatus]
    limits: list[str] = Field(default_factory=list)

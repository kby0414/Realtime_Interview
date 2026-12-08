from pathlib import Path

from pydantic import BaseModel, Field, model_validator


PROJECT_DIR = Path(__file__).resolve().parents[1]
SQLITE_PATH = PROJECT_DIR / "data" / "answer_dataset.sqlite3"
CHROMA_PATH = PROJECT_DIR / "data" / "chroma_db"
DEMO_PATH = PROJECT_DIR / "data" / "step1_demo"
RAG_DEMO_PATH = PROJECT_DIR / "data" / "step3_demo"
RAG_DEMO_DB = RAG_DEMO_PATH / "postings.sqlite3"


class RagSettings(BaseModel, frozen=True):
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = Field(default=1536, gt=0)
    chunk_tokens: int = Field(default=400, gt=0)
    overlap_tokens: int = Field(default=80, ge=0)
    vector_top_k: int = Field(default=10, gt=0)
    keyword_top_k: int = Field(default=10, gt=0)
    rerank_top_k: int = Field(default=10, gt=0)
    final_top_k: int = Field(default=5, gt=0)
    rrf_k: int = Field(default=60, gt=0)
    max_additional_searches: int = Field(default=2, ge=0)
    max_agent_reworks: int = Field(default=2, ge=0)
    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    reranker_revision: str = "953dc6f"
    reranker_max_tokens: int = Field(default=1024, ge=32, le=8192)
    chunking_version: str = "sections-v1"
    embedding_max_tokens: int = Field(default=8191, gt=0)
    embedding_batch_size: int = Field(default=32, ge=1, le=128)

    @model_validator(mode="after")
    def validate_search_limits(self) -> "RagSettings":
        if self.overlap_tokens >= self.chunk_tokens:
            raise ValueError("Chunk overlap must be smaller than the chunk size.")
        if self.chunk_tokens > self.embedding_max_tokens:
            raise ValueError("The chunk size cannot exceed the embedding input limit.")
        if self.final_top_k > self.rerank_top_k:
            raise ValueError("The final limit cannot exceed the reranking limit.")
        return self


RAG = RagSettings()

TEST_EMBEDDING_MODEL = "test-lexical-hash-v1"
TEST_RAG = RAG.model_copy(update={"embedding_model": TEST_EMBEDDING_MODEL})

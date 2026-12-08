from pathlib import Path
from typing import Literal, Sequence

import chromadb
from chromadb.config import Settings

from .config import CHROMA_PATH, RAG, TEST_EMBEDDING_MODEL, RagSettings
from .embeddings import validate_vector
from .schemas import DocumentChunk, SourceType


CollectionName = Literal["company_documents", "job_posting_documents", "professional_knowledge"]
COLLECTIONS: dict[SourceType, CollectionName] = {
    "company": "company_documents",
    "job_posting": "job_posting_documents",
    "professional": "professional_knowledge",
}


class VectorIndex:
    def __init__(self, path: Path = CHROMA_PATH, *, settings: RagSettings = RAG, profile: str | None = None):
        path = path.resolve()
        if path.is_relative_to(CHROMA_PATH.resolve()) and settings.embedding_model in {TEST_EMBEDDING_MODEL, "step1-fixture-v1"}:
            raise ValueError("Test vectors cannot be stored in the production ChromaDB directory.")
        self.settings = settings
        self.profile = profile
        self.client = chromadb.PersistentClient(
            path=str(path), settings=Settings(anonymized_telemetry=False)
        )

    def close(self) -> None:
        self.client.close()

    def collection(self, name: CollectionName):
        contract = {
            "embedding_model": self.settings.embedding_model,
            "embedding_dimensions": self.settings.embedding_dimensions,
            "distance_metric": "cosine",
        }
        if self.profile is not None:
            contract["index_profile"] = self.profile
        collection = self.client.get_or_create_collection(
            name=name,
            configuration={"hnsw": {"space": "cosine"}},
            metadata=contract,
            embedding_function=None,
        )
        if (any((collection.metadata or {}).get(key) != value for key, value in contract.items())
                or collection.configuration["hnsw"]["space"] != "cosine"):
            raise ValueError("The collection uses a different embedding configuration. Rebuild it separately.")
        return collection

    def validate_vector(self, vector: Sequence[float], model: str) -> list[float]:
        if model != self.settings.embedding_model:
            raise ValueError("The embedding model does not match the collection.")
        return validate_vector(vector, self.settings.embedding_dimensions)

    def upsert(
        self, chunk: DocumentChunk, vector: Sequence[float], *, model: str,
        search_text: str | None = None, extra: dict[str, str | int] | None = None,
    ) -> None:
        values = self.validate_vector(vector, model)
        document = chunk.document
        metadata = {
            **(extra or {}),
            "chunk_id": chunk.id,
            "document_id": document.id,
            "document_version": document.version,
            "source_type": document.source_type,
            "collected_at": document.collected_at.isoformat(),
        }
        if document.source_url is not None:
            metadata.setdefault("source_url", str(document.source_url))
        for key in ("company_id", "job_posting_id", "job_category", "technology"):
            value = getattr(document, key)
            if value is not None:
                metadata[key] = value
        self.collection(COLLECTIONS[document.source_type]).upsert(
            ids=[chunk.id], documents=[search_text if search_text is not None else chunk.text],
            metadatas=[metadata], embeddings=[values]
        )

    def search(
        self,
        name: CollectionName,
        vector: Sequence[float],
        *,
        model: str,
        company_id: str | None = None,
        job_posting_id: str | None = None,
        document_id: str | None = None,
        document_version: int | None = None,
        job_category: str | None = None,
        ids: list[str] | None = None,
        limit: int | None = None,
    ):
        values = self.validate_vector(vector, model)
        if limit is None:
            limit = self.settings.vector_top_k
        if limit < 1:
            raise ValueError("The search limit must be positive.")
        if ids == []:
            return {"ids": [[]], "documents": [[]], "metadatas": [[]], "distances": [[]]}
        filters = {key: value for key, value in {
            "company_id": company_id, "job_posting_id": job_posting_id, "document_id": document_id,
            "document_version": document_version, "job_category": job_category, "index_profile": self.profile,
        }.items() if value is not None}
        where = filters or None
        if len(filters) > 1:
            where = {"$and": [{key: value} for key, value in filters.items()]}
        return self.collection(name).query(
            query_embeddings=[values],
            ids=ids,
            where=where,
            n_results=limit,
            include=["documents", "metadatas", "distances"],
        )

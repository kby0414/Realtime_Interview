from pathlib import Path
from threading import Lock
from typing import Literal

from openai import OpenAI
from pydantic import BaseModel, Field, HttpUrl, TypeAdapter, model_validator

from interview_foundation.config import RAG


EMBEDDING_MODEL = RAG.embedding_model
MAX_RESULTS = 3
MIN_EVIDENCE = 2
_vector_cache: dict[str, list[float]] = {}
_vector_lock = Lock()


class Criterion(BaseModel):
    id: str
    label: str
    points: int = Field(gt=0, le=100)
    full_credit: str
    partial_credit: str


class Rubric(BaseModel):
    question_id: str
    version: str
    total_points: Literal[100] = 100
    criteria: list[Criterion]

    @model_validator(mode="after")
    def validate_criteria(self) -> "Rubric":
        if sum(item.points for item in self.criteria) != self.total_points:
            raise ValueError("Rubric points must sum to 100")
        if len({item.id for item in self.criteria}) != len(self.criteria):
            raise ValueError("Rubric criterion IDs must be unique")
        return self


class EvidenceSource(BaseModel):
    id: str
    title: str
    source: str
    section: str
    url: HttpUrl
    summary: str


class KnowledgeChunk(EvidenceSource):
    role: str
    question_ids: list[str]


class KnowledgeQuestion(BaseModel):
    id: str
    role: str
    type: str
    difficulty: str
    prompt: str
    evidence_topics: list[str]
    sources: list[EvidenceSource]


class KnowledgeCorpus(BaseModel):
    questions: list[KnowledgeQuestion]


class LegacyKnowledgeCorpus(BaseModel):
    sources: list[KnowledgeChunk]


class EvidenceResult(BaseModel):
    question_id: str
    status: Literal["available", "insufficient"]
    sources: list[EvidenceSource]


_rubrics = TypeAdapter(list[Rubric])
_knowledge = TypeAdapter(KnowledgeCorpus | LegacyKnowledgeCorpus | list[KnowledgeChunk])


def read_rubric(path: Path, question_id: str) -> Rubric | None:
    data = _rubrics.validate_json(path.read_bytes())
    if len({item.question_id for item in data}) != len(data):
        raise ValueError("Rubric question IDs must be unique")
    return next((item for item in data if item.question_id == question_id), None)


def read_candidates(path: Path, question_id: str, role: str) -> list[KnowledgeChunk]:
    corpus = _knowledge.validate_json(path.read_bytes())
    if isinstance(corpus, KnowledgeCorpus):
        questions = {item.id: item for item in corpus.questions}
        if len(questions) != len(corpus.questions):
            raise ValueError("Knowledge question IDs must be unique")
        question = questions.get(question_id)
        if question is None:
            return []
        data = [
            KnowledgeChunk(**source.model_dump(), role=question.role, question_ids=[question.id])
            for source in question.sources
        ]
    else:
        data = corpus.sources if isinstance(corpus, LegacyKnowledgeCorpus) else corpus
    if len({item.id for item in data}) != len(data):
        raise ValueError("Knowledge chunk IDs must be unique")
    return [item for item in data if item.role == role and question_id in item.question_ids]


def _embed(client: OpenAI, texts: list[str]) -> list[list[float]]:
    # Serializing cache misses avoids charging for the same texts on concurrent requests.
    with _vector_lock:
        unique_texts = dict.fromkeys(texts)
        vectors = {text: _vector_cache[text] for text in unique_texts if text in _vector_cache}
        missing = [text for text in unique_texts if text not in vectors]
        if missing:
            response = client.embeddings.create(model=EMBEDDING_MODEL, input=missing, encoding_format="float")
            indexed = {item.index: item.embedding for item in response.data}
            if indexed.keys() != set(range(len(missing))):
                raise ValueError("Incomplete embedding response")
            generated = {text: indexed[index] for index, text in enumerate(missing)}
            if len(_vector_cache) + len(generated) > 256:
                _vector_cache.clear()
            _vector_cache.update(generated)
            vectors.update(generated)
        return [vectors[text] for text in texts]


def rank_evidence(
    client: OpenAI, role: str, question: str, candidates: list[KnowledgeChunk]
) -> list[KnowledgeChunk]:
    if not candidates:
        return []
    query = f"{role}\n{question}"
    documents = [f"{chunk.title}\n{chunk.summary}" for chunk in candidates]
    query_vector, *document_vectors = _embed(client, [query, *documents])
    # OpenAI embeddings are unit-normalized, so the dot product is cosine similarity.
    matches = [
        (sum(a * b for a, b in zip(query_vector, vector, strict=True)), chunk)
        for chunk, vector in zip(candidates, document_vectors, strict=True)
    ]
    return [chunk for _, chunk in sorted(matches, key=lambda match: (-match[0], match[1].id))[:MAX_RESULTS]]


def evidence_result(question_id: str, ranked: list[KnowledgeChunk]) -> EvidenceResult:
    return EvidenceResult(
        question_id=question_id,
        status="available" if len(ranked) >= MIN_EVIDENCE else "insufficient",
        sources=ranked,
    )

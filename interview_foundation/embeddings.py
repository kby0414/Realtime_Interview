from collections.abc import Sequence
from hashlib import sha256
from math import isfinite

from openai import OpenAI

from .chunking import token_count
from .config import RAG, TEST_RAG, RagSettings
from .keywords import keyword_terms


def validate_vector(vector: Sequence[float], dimensions: int) -> list[float]:
    if len(vector) != dimensions:
        raise ValueError(f"Expected {dimensions} embedding values.")
    values = [float(value) for value in vector]
    if not all(isfinite(value) and abs(value) <= 3.4e38 for value in values) or not any(values):
        raise ValueError("Cosine search requires a finite, nonzero float32 vector.")
    return values


def validate_inputs(texts: Sequence[str], settings: RagSettings) -> None:
    if not texts or len(texts) > settings.embedding_batch_size:
        raise ValueError("The embedding batch size is out of range.")
    if any(not text.strip() or token_count(text) > settings.embedding_max_tokens for text in texts):
        raise ValueError("An embedding input is empty or exceeds its token limit.")


class TestEmbeddings:
    def __init__(self, settings: RagSettings = TEST_RAG):
        if settings.embedding_model != TEST_RAG.embedding_model:
            raise ValueError("Test vectors require the dedicated test embedding model identifier.")
        self.settings = settings
        self.used_tokens = 0
        self.requests = 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        validate_inputs(texts, self.settings)
        vectors = []
        for text in texts:
            vector = [0.0] * self.settings.embedding_dimensions
            for term in keyword_terms(text) or [text]:
                key = int.from_bytes(sha256(term.encode("utf-8")).digest()[:8], "little")
                vector[key % len(vector)] += 1.0
            vectors.append(vector)
        return vectors

    def close(self) -> None:
        pass


class OpenAIEmbeddings:
    def __init__(self, api_key: str, settings: RagSettings = RAG, *, enabled: bool = False):
        if not enabled:
            raise ValueError("Remote embeddings must be explicitly enabled.")
        if not api_key.strip() or settings.embedding_model == TEST_RAG.embedding_model:
            raise ValueError("An OpenAI API key and a production embedding model are required.")
        self.settings = settings
        self.used_tokens = 0
        self.requests = 0
        self.client = OpenAI(
            api_key=api_key, base_url="https://api.openai.com/v1", timeout=15.0, max_retries=2,
        )

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        validate_inputs(texts, self.settings)
        self.requests += 1
        response = self.client.embeddings.create(
            model=self.settings.embedding_model, dimensions=self.settings.embedding_dimensions,
            encoding_format="float", input=list(texts),
        )
        self.used_tokens += response.usage.total_tokens
        items = {item.index: item.embedding for item in response.data}
        if response.model != self.settings.embedding_model or len(response.data) != len(texts) or set(items) != set(range(len(texts))):
            raise ValueError("The embedding response does not match its model or input indices.")
        return [validate_vector(items[index], self.settings.embedding_dimensions) for index in range(len(texts))]

    def close(self) -> None:
        self.client.close()

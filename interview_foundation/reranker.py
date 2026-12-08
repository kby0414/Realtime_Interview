from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
from pathlib import Path
from time import perf_counter

from .config import PROJECT_DIR, RAG, RagSettings


@dataclass(frozen=True)
class Prediction:
    scores: list[float]
    input_tokens: list[int]
    device: str
    load_ms: float
    prediction_ms: float
    gpu_peak_mib: float | None
    input_limit: int


@lru_cache(maxsize=2)
def _load_model(path: Path, device: str, input_limit: int):
    from sentence_transformers import CrossEncoder
    from torch.nn import Identity

    if not (path / "model.safetensors").is_file():
        raise FileNotFoundError("Download the official local reranker files first.")
    return CrossEncoder(
        str(path), device=device, local_files_only=True, trust_remote_code=False, token=False,
        model_kwargs={"use_safetensors": True}, max_length=input_limit, activation_fn=Identity(),
    )


class LocalReranker:
    def __init__(self, *, settings: RagSettings = RAG, device: str = "auto", model_path: Path | None = None):
        self.settings = settings
        self.device = device
        self.model_path = model_path or (
            PROJECT_DIR / "models" / settings.reranker_model.rsplit("/", 1)[-1] / settings.reranker_revision
        )

    def predict(self, query: str, texts: list[str]) -> Prediction:
        import torch

        device = "cuda" if self.device == "auto" and torch.cuda.is_available() else self.device
        if device == "auto":
            device = "cpu"
        if not texts or len(texts) > self.settings.rerank_top_k:
            raise ValueError("The reranker candidate count is outside its configured range.")
        started = perf_counter()
        model = _load_model(self.model_path.resolve(), device, self.settings.reranker_max_tokens)
        if device == "cuda":
            torch.cuda.synchronize()
        load_ms = (perf_counter() - started) * 1000
        pairs = [(query, text) for text in texts]
        token_lengths = [
            len(model.tokenizer(first, second, truncation=False, verbose=False)["input_ids"]) for first, second in pairs
        ]
        if device == "cuda":
            torch.cuda.reset_peak_memory_stats()
        started = perf_counter()
        scores = model.predict(
            pairs, batch_size=self.settings.rerank_top_k, show_progress_bar=False, activation_fn=torch.nn.Identity()
        )
        if device == "cuda":
            torch.cuda.synchronize()
        prediction_ms = (perf_counter() - started) * 1000
        values = [float(score) for score in scores]
        if len(values) != len(texts) or not all(isfinite(value) for value in values):
            raise ValueError("The reranker returned invalid scores.")
        peak = torch.cuda.max_memory_allocated() / (1024 ** 2) if device == "cuda" else None
        return Prediction(values, token_lengths, device, load_ms, prediction_ms, peak, model.max_length)

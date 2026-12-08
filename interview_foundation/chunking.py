import os
import re
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha1, sha256
from pathlib import Path

from tiktoken import get_encoding

from .config import PROJECT_DIR, RAG, RagSettings
from .job_parser import LABELS, _section


TOKENIZER = "cl100k_base"
VOCAB_URL = "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken"
VOCAB_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
TOKEN_CACHE = PROJECT_DIR / ".cache" / "tiktoken"


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def tokenizer():
    directory = Path(os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(TOKEN_CACHE)))
    vocabulary = directory / sha1(VOCAB_URL.encode("ascii"), usedforsecurity=False).hexdigest()
    if not vocabulary.is_file() or sha256(vocabulary.read_bytes()).hexdigest() != VOCAB_SHA256:
        raise ValueError("The public cl100k_base vocabulary is missing or corrupt. See README setup.")
    return get_encoding(TOKENIZER)


def token_count(text: str) -> int:
    return len(tokenizer().encode_ordinary(text))


def chunking_profile(settings: RagSettings) -> str:
    params = f"{settings.chunking_version}:{TOKENIZER}:{settings.chunk_tokens}:{settings.overlap_tokens}"
    return f"{settings.chunking_version}-{digest(params)[:12]}"


def index_profile(settings: RagSettings) -> str:
    params = f"{chunking_profile(settings)}:{settings.embedding_model}:{settings.embedding_dimensions}:cosine"
    return "rag-" + digest(params)[:16]


@dataclass(frozen=True)
class ChunkSlice:
    id: str
    index: int
    section: str
    start: int
    end: int
    text: str
    search_text: str
    tokens: int
    overlap: int
    content_hash: str


def _bounded_end(start: int, end: int, fits) -> int:
    if fits(end):
        return end
    low, high = start, end
    while low + 1 < high:
        middle = (low + high) // 2
        if fits(middle):
            low = middle
        else:
            high = middle
    return low


def split_document(
    document_id: str, version: int, title: str, text: str, settings: RagSettings = RAG,
) -> list[ChunkSlice]:
    if not text.strip():
        return []
    profile = chunking_profile(settings)
    section_offsets = [0]
    sections = ["문서 도입"]
    for match in re.finditer(r"(?m)^[^\r\n]+", text):
        section = _section(match.group())
        if section is not None and section[0] in LABELS:
            section_offsets.append(match.start())
            sections.append(LABELS[section[0]][0])

    title_end = _bounded_end(0, min(len(title), settings.chunk_tokens * 4), lambda end: (
        token_count(title[:end]) <= max(1, min(64, settings.chunk_tokens // 5))
    ))
    title = title[:title_end].strip()
    boundaries = sorted(set(section_offsets + [m.end() for m in re.finditer(r"\n+|[.!?。！？](?=\s|$)", text)]))
    spaces = [match.end() for match in re.finditer(r"\s+", text)]
    chunks: list[ChunkSlice] = []
    start = 0
    while start < len(text):
        section = sections[bisect_right(section_offsets, start) - 1]
        prefix = f"제목: {title}\n섹션: {section}\n" if title else f"섹션: {section}\n"
        bound = min(len(text), start + settings.chunk_tokens * 12)
        end = _bounded_end(start, bound, lambda stop: token_count(prefix + text[start:stop]) <= settings.chunk_tokens)
        if end <= start:
            raise ValueError("The chunk token limit leaves no room for text after its context.")
        if end < len(text):
            minimum = start + (end - start) * 2 // 3
            for choices in (boundaries, spaces):
                index = bisect_right(choices, end) - 1
                if (index >= 0 and choices[index] > max(minimum, chunks[-1].end if chunks else start)
                        and token_count(prefix + text[start:choices[index]]) <= settings.chunk_tokens):
                    end = choices[index]
                    break
        if chunks and end <= chunks[-1].end:
            start = chunks[-1].end
            continue
        raw = text[start:end]
        search_text = prefix + raw
        if raw.strip():
            content_hash = digest(search_text)
            chunk_id = "chunk-" + digest(f"{document_id}:{version}:{profile}:{start}:{end}:{content_hash}")[:32]
            shared = text[start:chunks[-1].end] if chunks and start < chunks[-1].end else ""
            chunks.append(ChunkSlice(
                chunk_id, len(chunks), section, start, end, raw, search_text,
                token_count(search_text), token_count(shared), content_hash,
            ))
        if end == len(text):
            break
        maximum = min(end - start - 1, settings.overlap_tokens * 12)
        width = _bounded_end(0, max(0, maximum), lambda size: token_count(text[end - size:end]) <= settings.overlap_tokens)
        next_start = end - width
        space = bisect_right(spaces, next_start)
        if (space < len(spaces) and spaces[space] < end and spaces[space] - next_start <= width // 2
                and token_count(text[spaces[space]:end]) <= settings.overlap_tokens):
            next_start = spaces[space]
        start = next_start
    return chunks

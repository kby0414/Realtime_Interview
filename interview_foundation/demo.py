from contextlib import closing
from pathlib import Path

from .config import RAG
from .schemas import DocumentChunk
from .storage import connect, migrate, search_keywords
from .vector_store import COLLECTIONS, CollectionName, VectorIndex


DEMO_EMBEDDING_MODEL = "step1-fixture-v1"
DEMO_SETTINGS = RAG.model_copy(update={"embedding_model": DEMO_EMBEDDING_MODEL})
COLLECTED_AT = "2026-12-08T00:00:00Z"
COMPANIES = (("demo-a", "가상 기업 A"), ("demo-b", "가상 기업 B"))
POSTINGS = (
    ("demo-a-vision", "demo-a", "비전 개발자", "https://a.example.com/jobs/vision"),
    ("demo-a-platform", "demo-a", "플랫폼 개발자", "https://a.example.com/jobs/platform"),
    ("demo-b-vision", "demo-b", "비전 분석가", "https://b.example.com/jobs/vision"),
)


def fixture_vector(axis: int = 0) -> list[float]:
    vector = [0.0] * RAG.embedding_dimensions
    vector[axis] = 1.0
    return vector


def demo_chunks() -> list[DocumentChunk]:
    fixtures = (
        ("a-about", "company", "demo-a", None, "https://a.example.com/about",
         "기업 소개", "객체 검출 서비스를 개발합니다. Python OpenCV", "컴퓨터 비전", "Python, OpenCV"),
        ("a-vision", "job_posting", "demo-a", "demo-a-vision", POSTINGS[0][3],
         "비전 개발자", "객체 검출 경험과 Python OpenCV YOLO 활용 능력이 필요합니다.", "컴퓨터 비전", "Python, OpenCV, YOLO"),
        ("a-platform", "job_posting", "demo-a", "demo-a-platform", POSTINGS[1][3],
         "플랫폼 개발자", "플랫폼 모니터링 및 객체 저장소의 Python 자동화를 담당합니다.", "플랫폼", "Python"),
        ("b-vision", "job_posting", "demo-b", "demo-b-vision", POSTINGS[2][3],
         "비전 분석가", "객체 검출 모델을 Python OpenCV YOLO로 평가합니다.", "컴퓨터 비전", "Python, OpenCV, YOLO"),
        ("common-vision", "professional", None, None, "https://example.com/vision",
         "직무 공통 자료", "객체 검출 데이터의 품질을 OpenCV와 YOLO로 확인합니다.", "컴퓨터 비전", "OpenCV, YOLO"),
    )
    return [DocumentChunk.model_validate({
        "id": f"demo:{name}:v1:0",
        "position": 0,
        "text": text,
        "document": {
            "id": f"demo:{name}", "version": 1, "source_type": source_type,
            "company_id": company_id, "job_posting_id": posting_id, "source_url": url,
            "collected_at": COLLECTED_AT, "title": title, "job_category": role, "technology": skills,
        },
    }) for name, source_type, company_id, posting_id, url, title, text, role, skills in fixtures]


def seed_demo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    sqlite_path = path / "demo.sqlite3"
    sqlite_path.touch(exist_ok=True)
    migrate(sqlite_path)
    chunks = demo_chunks()
    with connect(sqlite_path) as db:
        db.executemany(
            "INSERT INTO companies(id, name) VALUES (?, ?) ON CONFLICT(id) DO NOTHING", COMPANIES
        )
        db.executemany(
            "INSERT INTO job_postings(id, company_id, title, url) VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            POSTINGS,
        )
        for chunk in chunks:
            doc = chunk.document
            db.execute("""
                INSERT INTO documents(id, source_type, company_id, job_posting_id, job_category, technology)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING
            """, (doc.id, doc.source_type, doc.company_id, doc.job_posting_id, doc.job_category, doc.technology))
            db.execute("""
                INSERT INTO document_versions(document_id, version, source_url, collected_at, title, raw_text)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(document_id, version) DO NOTHING
            """, (doc.id, doc.version, str(doc.source_url), doc.collected_at.isoformat(), doc.title, chunk.text))
            db.execute("""
                INSERT INTO document_chunks(chunk_id, document_id, document_version, position, text)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT(chunk_id) DO NOTHING
            """, (chunk.id, doc.id, doc.version, chunk.position, chunk.text))

    with closing(VectorIndex(path / "chroma_db", settings=DEMO_SETTINGS)) as index:
        for chunk in chunks:
            axis = int(chunk.document.job_posting_id == "demo-a-platform")
            index.upsert(chunk, fixture_vector(axis), model=DEMO_EMBEDDING_MODEL)


def inspect_demo(
    path: Path, query: str, collection: CollectionName, company_id: str | None, posting_id: str | None
) -> dict:
    if not (path / "demo.sqlite3").is_file() or not (path / "chroma_db").is_dir():
        raise FileNotFoundError("Run the demo command before inspecting it.")
    collections = {}
    with connect(path / "demo.sqlite3", read_only=True) as db:
        keywords = search_keywords(db, query, company_id=company_id, job_posting_id=posting_id)
    with closing(VectorIndex(path / "chroma_db", settings=DEMO_SETTINGS)) as index:
        for name in COLLECTIONS.values():
            stored = index.collection(name).get(include=["embeddings", "documents", "metadatas"])
            vectors = stored["embeddings"]
            collections[name] = [
                {"id": item_id, "text": doc, "metadata": meta, "dimensions": len(vector)}
                for item_id, doc, meta, vector in zip(
                    stored["ids"], stored["documents"], stored["metadatas"], vectors, strict=True
                )
            ]
        similar = index.search(
            collection, fixture_vector(), model=DEMO_EMBEDDING_MODEL, company_id=company_id,
            job_posting_id=posting_id,
        )
    return {
        "collections": collections,
        "keyword_results": [dict(row) for row in keywords],
        "vector_query": {"collection": collection, "fixture_axis": 0},
        "vector_results": [
            {"id": item_id, "distance": distance}
            for item_id, distance in zip(similar["ids"][0], similar["distances"][0], strict=True)
        ],
    }

import sqlite3
from contextlib import closing
from pathlib import Path

from .chunking import digest, index_profile
from .config import RAG_DEMO_PATH, TEST_RAG
from .embeddings import TestEmbeddings
from .job_ingest import collect_text
from .rag_index import index_document, inspect_chunks
from .rag_models import SearchScope
from .rag_search import search
from .reranker import LocalReranker
from .storage import connect, migrate
from .vector_store import VectorIndex


VISION_COMPANY = "가상 기업 모아비전"
VISION_POSTING = "STEP 3 실습용 비전 엔지니어"
ROLE = "컴퓨터 비전"
DEMO_QUERIES = (
    ("TensorRT 배포 지연 조건을 어떻게 검증하나요?", "TensorRT FP16 배포 롤백"),
    ("조명이 변할 때 객체검출 품질을 어떻게 점검하나요?", "역광 오탐 분리"),
    ("OpenCV 영상처리 입력 누락을 어떻게 가려내나요?", "OpenCV 입력 프레임 누락"),
)


def _job_text() -> str:
    groups = {
        "주요 업무": (
            "YOLO 객체검출 결과를 조명과 카메라 각도별로 수집합니다.",
            "역광 오탐 분리 절차로 밝은 구간과 어두운 구간의 검출 결과를 비교합니다.",
            "영상 처리 과정의 ROI를 기록하고 FPS 30 이상 조건을 확인합니다.",
            "Python으로 검출 지표를 집계하고 15분 단위로 오류 유형을 기록합니다.",
        ),
        "필수 자격": (
            "Python과 OpenCV로 영상처리 파이프라인을 구현한 경력 2년 이상.",
            "C++, C#, .NET 및 SQL로 서비스·데이터베이스 연동을 검증한 경험.",
            "기록에 남은 객체를 검토하고 QA 담당자에게 비교 표를 전달한 경험.",
            "TensorRT 사용 경험과 PyTorch 출력 텐서의 형태를 비교할 수 있는 역량.",
        ),
        "우대 사항": (
            "TensorRT FP16 배포 롤백 기준과 지연 시간의 P95 40ms 이하 측정 경험.",
            "모델 교체 후 저장된 동일 영상으로 처리량과 오탐률을 재검증한 경험.",
            "GPU 메모리와 신뢰도 임계값을 배포 전후로 기록하고 비교한 경험.",
            "PyTorch 기준 모델과 최적화 엔진의 변환 오차를 분석한 경험.",
        ),
        "요구 기술": (
            "OpenCV 입력 프레임 누락 검출에 타임스탬프와 프레임 번호를 활용합니다.",
            "카메라 장치의 실제 입력과 OpenCV 디코더의 출력 수를 대조합니다.",
            "네트워크 지연, 프레임 드롭, 잘린 입력을 별도의 지표로 기록합니다.",
            "SQL 집계로 입력 손실 원인을 샘플링하고 YOLO로 검출 결과를 재확인합니다.",
        ),
    }
    sites = ("실내", "물류", "생산", "야간", "역광", "전시", "실외")
    body = [f"기업명: {VISION_COMPANY}", f"공고 제목: {VISION_POSTING}", "직무: 비전 엔지니어", f"직무 분류: {ROLE}"]
    for label, descriptions in groups.items():
        body.extend(("", label))
        for place in sites:
            body.append(f"- {place} 검증 시나리오. " + " ".join(descriptions))
    return "\n".join(body)


def _sample_posting(path: Path, company: str, title: str, text: str) -> tuple[str, str]:
    with connect(path, read_only=True) as db:
        existing = db.execute("""
            SELECT p.id AS posting_id, d.id AS document_id
            FROM job_postings AS p JOIN companies AS c ON c.id=p.company_id
            JOIN documents AS d ON d.job_posting_id=p.id
            WHERE p.title=? AND c.name=? AND d.source_type='job_posting'
        """, (title, company)).fetchone()
    if existing:
        return existing["posting_id"], existing["document_id"]
    result = collect_text(path, lambda: (text, False))
    if result["validation_status"] != "format_validated":
        raise ValueError("The synthetic posting did not pass its format checks.")
    return result["job_posting_id"], result["document_id"]


def _reference(db: sqlite3.Connection, title: str, text: str, source: str, company_id: str | None, role: str) -> None:
    document_id = "step3-fixture-" + digest(title)[:16]
    db.execute("""
        INSERT INTO documents(id, source_type, company_id, job_category)
        VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING
    """, (document_id, source, company_id, role))
    db.execute("""
        INSERT INTO document_versions(
            document_id, version, source_url, collected_at, title, raw_text, raw_format,
            extracted_text, processed_text, content_hash, source_kind, validation_status, index_status
        ) VALUES (?, 1, '', '2026-12-08T00:00:00+00:00', ?, ?, 'text', ?, ?, ?, ?, 'format_validated', 'pending')
        ON CONFLICT(document_id, version) DO NOTHING
    """, (document_id, title, text, text, text, digest(text),
          "company_about" if source == "company" else "professional_knowledge"))


def seed_rag_demo(
    root: Path = RAG_DEMO_PATH, *, previous: Path | None = RAG_DEMO_PATH.parent / "step2_demo" / "postings.sqlite3",
) -> SearchScope:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "postings.sqlite3"
    if not path.exists():
        path.touch(exist_ok=False)
        if previous is not None and previous.is_file():
            with closing(sqlite3.connect(previous.resolve().as_uri() + "?mode=ro", uri=True)) as source:
                with closing(sqlite3.connect(path)) as target:
                    source.backup(target)
    migrate(path)
    text = _job_text()
    posting_id, document_id = _sample_posting(path, VISION_COMPANY, VISION_POSTING, text)
    foreign_name, foreign_title = "가상 기업 샘물QA", "STEP 3 실습용 영상 QA"
    foreign_posting, _ = _sample_posting(path, foreign_name, foreign_title, (
        f"기업명: {foreign_name}\n공고 제목: {foreign_title}\n직무: QA 엔지니어\n직무 분류: 소프트웨어 QA\n"
        "주요 업무\nYOLO로 객체를 검출하고 Python, OpenCV, TensorRT 결과를 비교합니다.\n"
        "자격 요건\nC++과 SQL로 재현 기록을 작성한 경력 3년 이상"
    ))
    with connect(path, read_only=True) as db:
        max_version = db.execute("SELECT MAX(version) FROM document_versions WHERE document_id=?", (document_id,)).fetchone()[0]
    if max_version == 1:
        result = collect_text(path, lambda: (text.replace("FPS 30", "FPS 45"), False), posting_id=posting_id)
        if result["document_version"] != 2:
            raise ValueError("The synthetic posting update did not create version 2.")
    with connect(path) as db:
        company_id = db.execute("SELECT company_id FROM job_postings WHERE id=?", (posting_id,)).fetchone()[0]
        foreign_company = db.execute("SELECT company_id FROM job_postings WHERE id=?", (foreign_posting,)).fetchone()[0]
        _reference(db, "모아비전의 영상 품질 검증 소개", "사업 소개\n산업용 카메라의 조명별 영상과 검출 품질을 비교합니다.",
                   "company", company_id, ROLE)
        _reference(db, "샘물QA의 테스트 서비스 소개", "YOLO 객체 검출의 오류 재현 및 TensorRT FPS 확인.",
                   "company", foreign_company, ROLE)
        _reference(db, "가상 비전 전문 지식: 영상 입력 진단",
                   "OpenCV에서 지연과 입력 손실 원인을 분리하며 영상 처리 전에 FPS와 타임스탬프를 기록합니다.",
                   "professional", None, ROLE)
        _reference(db, "가상 비전 전문 지식: 배포 모니터링",
                   "TensorRT의 가속 성능은 데이터 분포별 P95 지연과 정확도를 함께 측정해 확인합니다.",
                   "professional", None, ROLE)
        _reference(db, "가상 QA 전문 지식: 회귀 시험",
                   "SQL과 Python으로 OpenCV, YOLO, TensorRT 회귀 시험을 자동화합니다.", "professional", None, "소프트웨어 QA")
        documents = db.execute("""
            SELECT document_id, version FROM document_versions WHERE validation_status='format_validated'
            ORDER BY document_id, version
        """).fetchall()
    profile = index_profile(TEST_RAG)
    with closing(VectorIndex(root / "chroma_db" / profile, settings=TEST_RAG, profile=profile)) as store:
        provider = TestEmbeddings()
        for item in documents:
            state = index_document(path, item["document_id"], item["version"], settings=TEST_RAG, store=store, embedder=provider)
            if state["vector_status"] != "indexed":
                raise ValueError(f"Demo vector indexing failed ({state['error_code']}).")
    return SearchScope(company_id=company_id, job_posting_id=posting_id, document_id=document_id,
                       document_version=1, include_company=True, professional_role=ROLE)


def _metrics(ids: list[str], relevant: set[str]) -> tuple[float, float, float]:
    first = [index for index, key in enumerate(ids[:5], 1) if key in relevant]
    return float(bool(first)), len(first) / len(relevant), 1 / first[0] if first else 0.0


def benchmark_demo(path: Path, scope: SearchScope, store: VectorIndex, device: str) -> dict:
    if scope.document_id is None:
        raise ValueError("The benchmark requires an explicit demo document ID.")
    document = inspect_chunks(path, scope.document_id, scope.document_version, TEST_RAG, None)
    rows = document["chunks"]
    ranker = LocalReranker(device=device)
    measurements: dict[str, list[tuple[float, float, float]]] = {
        key: [] for key in ("keyword", "test_vector", "rrf", "reranker")
    }
    examples, timing = [], []
    for query, marker in DEMO_QUERIES:
        relevant = {row["chunk_id"] for row in rows if marker in row["text"]}
        if not relevant:
            raise ValueError("A prelabelled benchmark passage is missing.")
        result = search(path, query, scope, settings=TEST_RAG, store=store, embedder=TestEmbeddings(), reranker=ranker)
        methods = {
            "keyword": [row.chunk_id for row in result.keyword.ranking],
            "test_vector": [row.chunk_id for row in result.vector.ranking],
            "rrf": [row.chunk_id for row in result.rrf_ranking],
        }
        if result.reranking.status == "completed":
            methods["reranker"] = [row.chunk_id for row in result.final]
        for name, ids in methods.items():
            measurements[name].append(_metrics(ids, relevant))
        examples.append({"query": query, "relevant": sorted(relevant), "top5": {key: ids[:5] for key, ids in methods.items()},
                         "stages": result.reranking.model_dump(mode="json")})
        if len(examples) == 1 and result.reranking.status == "completed":
            by_id = {row.chunk_id: row.text for row in result.candidates}
            passages = [by_id[row.chunk_id] for row in result.rrf_ranking if row.chunk_id in by_id]
            for count in (5, 10):
                if len(passages) >= count:
                    runs = ranker.predict(query, passages[:count])
                    timing.append({"candidates": count, "device": runs.device, "prediction_ms": runs.prediction_ms,
                                   "max_pair_tokens": max(runs.input_tokens), "gpu_peak_mib": runs.gpu_peak_mib})
    names = ("hit_rate_at_5", "recall_at_5", "mrr_at_5")
    return {
        "test_embedding_only": True, "queries": examples, "timing": timing,
        "metrics": {
            mode: dict(zip(names, (sum(values) / len(examples) for values in zip(*samples)), strict=True))
            if len(samples) == len(examples) else None for mode, samples in measurements.items()
        },
    }

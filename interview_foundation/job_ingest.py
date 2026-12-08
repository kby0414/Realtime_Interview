import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit
from uuid import uuid4

from .http_source import CollectionError, MAX_DOCUMENT_BYTES, PublicURL, fetch_public, parse_public_url
from .job_parser import decode_source, parse_job_document
from .schemas import CollectedPosting
from .storage import connect


def read_text_input(stream: BinaryIO) -> tuple[str, bool]:
    data = stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise CollectionError("too_large", "입력 문서는 2 MiB 이하여야 합니다.")
    return decode_source(data)


def _stable_key(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def content_hash(document: CollectedPosting) -> str:
    content = {"text": document.processed_text, "fields": document.fields.model_dump()}
    return _stable_key(json.dumps(content, ensure_ascii=False, separators=(",", ":"), sort_keys=True))


def _attempt(
    db: sqlite3.Connection, attempt_id: str, source: str, requested_url: str | None, collected_at: str,
    status: str, validation: str, *, document_id: str | None = None, version: int | None = None,
    detail: str | None = None, review: dict | None = None, reused: bool = False, resolved_url: str | None = None,
) -> None:
    db.execute("""
        INSERT INTO posting_collections (
            id, source_kind, requested_url, resolved_url, collected_at, document_id, document_version,
            collection_status, validation_status, detail_code, review_json, reused_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        attempt_id, source, requested_url, resolved_url, collected_at, document_id, version, status, validation, detail,
        json.dumps(review, ensure_ascii=False) if review is not None else None, int(reused),
    ))


def _persist(
    db: sqlite3.Connection, attempt_id: str, document: CollectedPosting, requested_url: str | None,
    posting_id: str | None,
) -> None:
    payload_hash = content_hash(document)
    fields = document.fields
    timestamp = document.collected_at.isoformat()
    source = document.source_kind
    if document.issues:
        _attempt(
            db, attempt_id, source, requested_url, timestamp, "collected", "needs_review",
            detail=document.issues[0], resolved_url=document.source_url,
            review={**document.model_dump(mode="json"), "content_hash": payload_hash},
        )
        return

    company_name = fields.company_name
    title = fields.posting_title or fields.job_title
    assert company_name and title
    origin = urlsplit(requested_url).hostname if requested_url else "manual"
    company_id = "company-" + _stable_key(f"{origin}\n{company_name.casefold()}")[:24]
    explicit_id = posting_id is not None
    if posting_id is None:
        if requested_url is None:
            matches = db.execute("""
                SELECT p.id FROM job_postings AS p JOIN documents AS d ON d.job_posting_id = p.id
                JOIN document_versions AS v ON v.document_id = d.id
                WHERE p.url LIKE 'manual:%' AND p.company_id = ? AND v.content_hash = ?
                  AND v.version = (SELECT max(version) FROM document_versions WHERE document_id = d.id)
                LIMIT 2
            """, (company_id, payload_hash)).fetchall()
            if len(matches) > 1:
                raise CollectionError("posting_ambiguous", "같은 내용의 공고가 여럿입니다. 공고 ID를 지정하세요.")
            if matches:
                posting_id = matches[0]["id"]
        posting_id = posting_id or "job-" + _stable_key(requested_url or f"manual:{payload_hash}")[:24]
        identity = requested_url or f"manual:{posting_id}"
    else:
        identity = requested_url

    existing = db.execute("""
        SELECT p.company_id, p.url, c.name, d.id AS document_id
        FROM job_postings AS p
        JOIN companies AS c ON c.id = p.company_id
        JOIN documents AS d ON d.job_posting_id = p.id AND d.source_type = 'job_posting'
        WHERE p.id = ?
    """, (posting_id,)).fetchone()
    if existing:
        if existing["name"].casefold() != company_name.casefold():
            raise CollectionError("company_conflict", "기존 공고의 기업명과 다릅니다. 다른 공고라면 새로 등록하세요.")
        if requested_url is not None and existing["url"] != requested_url:
            raise CollectionError("url_conflict", "기존 공고의 주소와 다릅니다. 다른 공고라면 새로 등록하세요.")
        company_id = existing["company_id"]
        document_id = existing["document_id"]
    else:
        if explicit_id:
            raise CollectionError("posting_not_found", "업데이트할 기존 공고를 찾을 수 없습니다.")
        document_id = "document-" + posting_id.removeprefix("job-")
        db.execute("INSERT INTO companies(id, name) VALUES (?, ?) ON CONFLICT(id) DO NOTHING", (company_id, company_name))
        db.execute("INSERT INTO job_postings(id, company_id, title, url) VALUES (?, ?, ?, ?)", (
            posting_id, company_id, title, identity,
        ))
        db.execute("""
            INSERT INTO documents(id, source_type, company_id, job_posting_id, job_category)
            VALUES (?, 'job_posting', ?, ?, ?)
        """, (document_id, company_id, posting_id, fields.job_category))

    last = db.execute("""
        SELECT version, content_hash FROM document_versions
        WHERE document_id = ? ORDER BY version DESC LIMIT 1
    """, (document_id,)).fetchone()
    reused = last is not None and last["content_hash"] == payload_hash
    version = last["version"] if last is not None else 0
    if not reused:
        version += 1
        db.execute("""
            INSERT INTO document_versions (
                document_id, version, source_url, collected_at, title, raw_text, raw_format,
                extracted_text, processed_text, content_hash, structured_json, source_kind, validation_status, index_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'format_validated', 'pending')
        """, (
            document_id, version, document.source_url or "", timestamp, title, document.raw_text, document.raw_format,
            document.extracted_text, document.processed_text, payload_hash, fields.model_dump_json(), source,
        ))
        db.execute("UPDATE job_postings SET title = ? WHERE id = ?", (title, posting_id))
        db.execute("UPDATE documents SET job_category = ? WHERE id = ?", (fields.job_category, document_id))

    _attempt(db, attempt_id, source, requested_url, timestamp, "collected", "format_validated",
             document_id=document_id, version=version, reused=reused, resolved_url=document.source_url)


def _run_collection(
    path: Path, source: str, address: str | None,
    load: Callable[[PublicURL | None], CollectedPosting], *, posting_id: str | None = None,
) -> dict:
    attempt_id = uuid4().hex
    if not path.is_file():
        raise CollectionError("database_unavailable", "SQLite 파일을 찾을 수 없습니다.")
    requested_url = None
    try:
        url = parse_public_url(address) if address is not None else None
        requested_url = url.url if url is not None else None
        document = load(url)
        with connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            _persist(db, attempt_id, document, requested_url, posting_id)
    except (CollectionError, sqlite3.Error) as exc:
        issue = exc if isinstance(exc, CollectionError) else CollectionError(
            "storage_failed", "채용공고 저장에 실패했습니다. 기존 기록은 보존되었습니다."
        )
        try:
            with connect(path) as db:
                _attempt(db, attempt_id, source, requested_url, datetime.now(UTC).isoformat(), "failed",
                         "not_validated", detail=issue.code, review={"message": str(issue)})
        except sqlite3.Error as database_error:
            raise CollectionError("database_unavailable", "실패 기록을 저장할 수 없습니다. DB 경로와 마이그레이션을 확인하세요.") from database_error
    return get_collection(path, attempt_id)


def collect_url(path: Path, value: str) -> dict:
    def download(url: PublicURL | None) -> CollectedPosting:
        assert url is not None
        page = fetch_public(url)
        is_html = page.media_type in {"text/html", "application/xhtml+xml"}
        raw, uncertain = decode_source(page.body, page.charset, html=is_html)
        return parse_job_document(raw, is_html=is_html, source_url=page.url, collected_at=datetime.now(UTC),
                                  public=True, encoding_uncertain=uncertain)

    return _run_collection(path, "public_posting", value, download)


def collect_text(
    path: Path, load_text: Callable[[], tuple[str, bool]], *, source_url: str | None = None,
    posting_id: str | None = None, hints: dict[str, str] | None = None,
) -> dict:
    def parse(url: PublicURL | None) -> CollectedPosting:
        raw, uncertain = load_text()
        if len(raw.encode("utf-8")) > MAX_DOCUMENT_BYTES:
            raise CollectionError("too_large", "입력 문서는 2 MiB 이하여야 합니다.")
        return parse_job_document(raw, is_html=False, source_url=url.url if url else None, collected_at=datetime.now(UTC),
                                  public=False, encoding_uncertain=uncertain, hints=hints)

    return _run_collection(path, "user_input", source_url, parse, posting_id=posting_id)


def get_collection(path: Path, attempt_id: str, *, include_content: bool = False) -> dict:
    with connect(path, read_only=True) as db:
        row = db.execute("""
            SELECT a.*, d.company_id, d.job_posting_id, NULLIF(v.source_url, '') AS source_url,
                   v.raw_format, v.extracted_text, v.processed_text, v.raw_text, v.content_hash,
                   v.structured_json, v.index_status
            FROM posting_collections AS a
            LEFT JOIN document_versions AS v ON v.document_id = a.document_id AND v.version = a.document_version
            LEFT JOIN documents AS d ON d.id = a.document_id
            WHERE a.id = ?
        """, (attempt_id,)).fetchone()
    if row is None:
        raise CollectionError("collection_not_found", "해당 수집 기록을 찾을 수 없습니다.")
    report = dict(row)
    review = json.loads(report.pop("review_json") or "{}")
    parsed = json.loads(report.pop("structured_json") or "null") or review.get("fields")
    report["fields"] = parsed
    report["issues"] = review.get("issues", [])
    report["message"] = review.get("message")
    report["reused_version"] = bool(report["reused_version"])
    report["semantic_review_status"] = "pending" if report["collection_status"] == "collected" else "not_started"
    report["official_source_verified"] = False
    if report["validation_status"] == "needs_review":
        report["index_status"] = "not_ready"
    for field in ("source_url", "raw_format", "content_hash", "raw_text", "extracted_text", "processed_text"):
        if report[field] is None and field in review:
            report[field] = review[field]
    if not include_content:
        for field in ("raw_text", "extracted_text", "processed_text"):
            del report[field]
    return report


def list_collections(path: Path, limit: int = 20) -> list[dict]:
    with connect(path, read_only=True) as db:
        rows = db.execute("""
            SELECT a.id, a.collected_at, a.source_kind, a.collection_status, a.validation_status, a.detail_code,
                   a.document_id, a.document_version, d.job_posting_id, v.title, v.index_status
            FROM posting_collections AS a
            LEFT JOIN documents AS d ON d.id = a.document_id
            LEFT JOIN document_versions AS v ON v.document_id = a.document_id AND v.version = a.document_version
            ORDER BY a.collected_at DESC, a.id DESC LIMIT ?
        """, (limit,)).fetchall()
    return [dict(row) for row in rows]

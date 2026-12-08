import io
import ipaddress
import json
import socket
import sqlite3
import subprocess
import sys
import unittest
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import patch

from interview_foundation import http_source, storage
from interview_foundation.http_source import CollectionError, PinnedConnection, Reply, WebDocument, parse_public_url
from interview_foundation.job_ingest import collect_text, collect_url, get_collection, read_text_input
from interview_foundation.job_parser import decode_source, parse_job_document
from interview_foundation.storage import connect, migrate


FIXTURES = Path(__file__).with_name("fixtures")
TEXT = (FIXTURES / "job_posting.txt").read_text(encoding="utf-8")
HTML = (FIXTURES / "job_posting.html").read_text(encoding="utf-8")
URL = "https://careers.example.org/jobs?id=vision"


def headers(**values) -> Message:
    result = Message()
    for name, value in values.items():
        result[name.replace("_", "-")] = value
    return result


def parse(body: str, *, html: bool = False):
    return parse_job_document(body, is_html=html, source_url=URL if html else None,
                              collected_at=datetime.now(UTC), public=html)


class PublicSourceTests(unittest.TestCase):
    def test_rejects_unsupported_invalid_credential_and_internal_urls(self):
        for value, expected in (
            ("file:///posting.txt", "invalid_url"),
            ("https://", "invalid_url"),
            ("https://careers.example.org:/posting", "invalid_url"),
            ("https://careers.example.org/a b", "invalid_url"),
            ("https://careers.example.org/a%GG", "invalid_url"),
            ("https://reader:password@careers.example.org/", "url_credentials"),
            ("https://careers.example.org/?access_token=fixture", "url_credentials"),
            ("https://careers.example.org/#access_token=fixture", "url_credentials"),
            ("http://localhost/app", "blocked_address"),
            ("http://127.0.0.1/app", "blocked_address"),
            ("http://10.0.0.2/", "blocked_address"),
            ("http://169.254.169.254/", "blocked_address"),
            ("http://192.0.2.7/", "blocked_address"),
            ("http://224.0.0.1/", "blocked_address"),
            ("http://[::1]/", "blocked_address"),
            ("http://[fc00::1]/", "blocked_address"),
            ("https://careers.example.org:8080/", "blocked_port"),
        ):
            with self.subTest(value=value), self.assertRaises(CollectionError) as failure:
                parse_public_url(value)
            self.assertEqual(failure.exception.code, expected)

    def test_url_preserves_job_identifiers_query_order_and_fragment(self):
        url = parse_public_url("HTTPS://Careers.Example.org:443/jobs?b=2&a=1#role2")
        self.assertEqual(url.url, "https://careers.example.org/jobs?b=2&a=1#role2")
        self.assertEqual(url.target, "/jobs?b=2&a=1")
        self.assertNotEqual(url.url, parse_public_url("https://careers.example.org/jobs?a=1&b=2#role2").url)
        self.assertNotEqual(url.url, parse_public_url("https://careers.example.org/jobs?b=2&a=1#role3").url)

    def test_dns_private_resolution_blocks_a_mixed_dns_answer(self):
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))
                     for ip in ("93.184.216.34", "10.0.0.1")]
        with patch.object(http_source.socket, "getaddrinfo", return_value=addresses):
            with self.assertRaises(CollectionError) as failure:
                http_source._resolve(parse_public_url(URL), monotonic() + 1)
        self.assertEqual(failure.exception.code, "blocked_address")

    def test_dns_timeout_is_bounded(self):
        release = Event()
        try:
            with patch.object(http_source.socket, "getaddrinfo", side_effect=lambda *a, **k: release.wait(1) and []):
                with self.assertRaises(CollectionError) as failure:
                    http_source._resolve(parse_public_url(URL), monotonic() + 0.05)
            self.assertEqual(failure.exception.code, "timeout")
        finally:
            release.set()

    def test_socket_dials_only_the_pinned_ip_and_checks_actual_peer(self):
        url = parse_public_url(URL)
        address = ipaddress.ip_address("93.184.216.34")
        with patch.object(http_source.socket, "socket") as factory:
            peer = factory.return_value
            peer.getpeername.return_value = ("127.0.0.1", 443)
            connection = PinnedConnection(url, address, monotonic() + 1)
            with self.assertRaises(CollectionError) as failure:
                connection.connect()
            self.assertEqual(failure.exception.code, "blocked_address")
            peer.connect.assert_called_once_with(("93.184.216.34", 443))
            peer.close.assert_called_once()

    def test_https_uses_original_host_for_tls_and_verification(self):
        url = parse_public_url(URL)
        address = ipaddress.ip_address("93.184.216.34")
        with patch.object(http_source.socket, "socket") as factory:
            peer = factory.return_value
            peer.getpeername.return_value = ("93.184.216.34", 443)
            with patch.object(http_source.ssl, "create_default_context") as context:
                connection = PinnedConnection(url, address, monotonic() + 1)
                connection.connect()
                context.return_value.wrap_socket.assert_called_once_with(peer, server_hostname=url.host)
                connection.close()

    def test_unsafe_redirect_is_rejected_before_destination_request(self):
        with patch.object(http_source, "_request", side_effect=[
            Reply(404, headers()), Reply(302, headers(Location="http://127.0.0.1/jobs")),
        ]) as request:
            with self.assertRaises(CollectionError) as failure:
                http_source.fetch_public(parse_public_url(URL))
        self.assertEqual(failure.exception.code, "blocked_address")
        self.assertEqual(request.call_count, 2)

    def test_robots_wildcard_denies_page_and_redirect_rechecks_policy(self):
        with patch.object(http_source, "_request", side_effect=[
            Reply(404, headers()),
            Reply(302, headers(Location="https://other.example.org/private/jobs")),
            Reply(200, headers(Content_Type="text/plain"), b"User-agent: *\nDisallow: /private/*\n"),
        ]) as request:
            with self.assertRaises(CollectionError) as failure:
                http_source.fetch_public(parse_public_url(URL))
        self.assertEqual(failure.exception.code, "robots_denied")
        self.assertEqual(request.call_count, 3)

    def test_reads_public_html_and_checks_media_size_and_timeout(self):
        with patch.object(http_source, "_request", side_effect=[
            Reply(404, headers()), Reply(200, headers(Content_Type="text/html; charset=utf-8"), b"<main>Job</main>"),
        ]):
            page = http_source.fetch_public(parse_public_url(URL))
        self.assertEqual((page.media_type, page.charset, page.body), ("text/html", "utf-8", b"<main>Job</main>"))
        for media, size, body, code in (
            ("application/octet-stream", None, b"", "unsupported_content"),
            ("text/html", "7", b"", "too_large"),
            ("text/html", None, b"1234567", "too_large"),
        ):
            with self.subTest(code=code), patch.object(http_source, "_resolve", return_value=[ipaddress.ip_address("93.184.216.34")]):
                with patch.object(http_source, "PinnedConnection") as conn:
                    response = conn.return_value.getresponse.return_value.__enter__.return_value
                    response.status = 200
                    response.headers = headers(Content_Type=media, **({"Content_Length": size} if size else {}))
                    response.read1.side_effect = io.BytesIO(body).read
                    with self.assertRaises(CollectionError) as failure:
                        http_source._request(parse_public_url(URL), monotonic() + 1, 6, {"text/html"})
                    self.assertEqual(failure.exception.code, code)
                    sent_headers = conn.return_value.request.call_args.kwargs["headers"]
                    self.assertTrue({"Cookie", "Authorization"}.isdisjoint(sent_headers))
        with patch.object(http_source, "_resolve", return_value=[ipaddress.ip_address("93.184.216.34")]):
            with patch.object(http_source, "PinnedConnection") as conn:
                conn.return_value.request.side_effect = TimeoutError
                with self.assertRaises(CollectionError) as failure:
                    http_source._request(parse_public_url(URL), monotonic() + 1, 6, {"text/html"})
                self.assertEqual(failure.exception.code, "timeout")


class ParsingTests(unittest.TestCase):
    def test_layout_sidebar_class_does_not_remove_the_real_job_article(self):
        result = parse("""
            <body><noscript>스크립트 안내</noscript>
            <section class="main-content with-right-sidebar" role="main"><article>
            <h1><span class="company-name">Senior Python Developer<br>Sample Company</span></h1>
            <div class="job-description"><h2>Job Title</h2>Senior Python Developer<h2>Job Description</h2></div>
            <h2>Job Description</h2><p>Responsibilities:</p><ul><li>Build Python pipelines</li></ul>
            <h2>Requirements</h2><ul><li>Five years of experience</li></ul>
            </article><aside>추천 공고</aside></section></body>
        """, html=True)
        self.assertEqual(result.issues, [])
        self.assertEqual(result.fields.job_title, "Senior Python Developer")
        self.assertEqual(result.fields.posting_title, "Senior Python Developer")
        self.assertEqual(result.fields.company_name, "Sample Company")
        self.assertEqual(result.fields.required_qualifications, ["Five years of experience"])
        self.assertNotIn("추천 공고", result.processed_text)

    def test_structured_posting_preserves_fields_and_technology(self):
        result = parse(HTML, html=True)
        self.assertEqual(result.issues, [])
        self.assertEqual(result.fields.company_name, "가상 기업 새봄")
        self.assertEqual(result.fields.job_title, "비전 AI 엔지니어")
        self.assertEqual(result.fields.experience_requirements, ["24개월"])
        self.assertIn("TensorRT 배포 & 최적화", result.fields.preferred_qualifications)
        for item in ("C++", "C#", ".NET", "SQL", "Python", "OpenCV", "YOLO", "FPS 30"):
            self.assertIn(item, result.processed_text)
        for noise in ("광고 구매", "다른 직무 추천", "메뉴 목록", "로그인 안내", "요약"):
            self.assertIn(noise, result.raw_text)
            self.assertNotIn(noise, result.extracted_text)

    def test_fallback_to_main_and_generic_body_removes_noise(self):
        content = """
        <h1 class="job-title">비전 개발자</h1><p class="company-name">가상 기업 새봄</p>
        <nav>메뉴</nav><div class="ad-banner">배너 광고</div><form>로그인 안내</form>
        <h2>주요 업무</h2><p>30 FPS 유지</p><h2>자격 요건</h2><li>Python &amp; OpenCV</li>
        <section><h2>추천 공고</h2><p>추천 본문</p></section><footer>푸터</footer>
        """
        for wrapper in ("<main>{}</main>", "<body>{}</body>"):
            with self.subTest(wrapper=wrapper):
                result = parse(wrapper.format(content), html=True)
                self.assertEqual(result.issues, [])
                self.assertEqual(result.fields.job_title, "비전 개발자")
                self.assertEqual(result.fields.responsibilities, ["30 FPS 유지"])
                self.assertEqual(result.fields.required_qualifications, ["Python & OpenCV"])
                for noise in ("배너 광고", "로그인 안내", "추천 본문", "메뉴", "푸터"):
                    self.assertNotIn(noise, result.processed_text)

    def test_direct_input_dedup_preserves_conditions_and_missing_values(self):
        result = parse(TEXT)
        self.assertEqual(len(result.fields.responsibilities), 1)
        self.assertEqual(result.raw_text.count("FPS 30"), 2)
        self.assertEqual(result.processed_text.count("FPS 30"), 1)
        self.assertIn("2년 이상", result.processed_text)
        self.assertIn("주 2회 재택", result.processed_text)
        self.assertIn("PyTorch 모델 최적화 및 TensorRT 배포 경험", result.fields.preferred_qualifications)
        missing = parse("주요 업무\n- Python 코드 검토")
        self.assertIsNone(missing.fields.company_name)
        self.assertIsNone(missing.fields.job_title)
        self.assertEqual(missing.fields.required_qualifications, [])
        self.assertIn("company_unconfirmed", missing.issues)

    def test_empty_document_and_alternate_encoding(self):
        with self.assertRaises(CollectionError) as failure:
            parse("<html><footer>푸터</footer></html>", html=True)
        self.assertEqual(failure.exception.code, "empty_document")
        body = "주요 업무: Python"
        self.assertEqual(read_text_input(io.BytesIO(body.encode("cp949"))), (body, False))
        self.assertEqual(decode_source(body.encode("utf-16"), "utf-8"), (body, False))
        self.assertEqual(decode_source(body.encode("cp949"), "unknown"), (body, True))

    def test_multiple_json_postings_are_not_guessed(self):
        payload = json.dumps([{"@type": "JobPosting", "title": title} for title in ("비전", "플랫폼")])
        result = parse(f'<script type="application/ld+json">{payload}</script><main>공고 목록</main>', html=True)
        self.assertIn("multiple_job_postings", result.issues)
        self.assertIsNone(result.fields.job_title)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "step2.sqlite3"
        self.path.touch()
        migrate(self.path)

    def submit(self, text=TEXT, **kwargs):
        return collect_text(self.path, lambda: (text, False), **kwargs)

    def test_url_collection_persists_raw_and_processed_text(self):
        with patch("interview_foundation.job_ingest.fetch_public", return_value=WebDocument(
            URL, HTML.encode("utf-8"), "text/html", "utf-8"
        )):
            result = collect_url(self.path, URL)
        report = get_collection(self.path, result["id"], include_content=True)
        self.assertEqual(result["document_version"], 1)
        self.assertEqual((report["source_url"], report["resolved_url"]), (URL, URL))
        self.assertEqual(report["raw_text"], HTML)
        self.assertNotIn("메뉴 목록", report["processed_text"])
        self.assertEqual(report["index_status"], "pending")
        self.assertFalse(report["official_source_verified"])
        with connect(self.path, read_only=True) as db:
            self.assertEqual(db.execute(
                "SELECT company_id, job_posting_id FROM documents WHERE id = ?", (report["document_id"],)
            ).fetchone()[:], (report["company_id"], report["job_posting_id"]))

    def test_duplicate_changed_versions_and_reopen(self):
        first = self.submit(source_url=URL)
        duplicate = self.submit(TEXT.replace(" 30", "   30"), source_url=URL)
        changed = self.submit(TEXT.replace("FPS 30", "FPS 45"), source_url=URL)
        self.assertEqual((first["document_version"], duplicate["document_version"], changed["document_version"]), (1, 1, 2))
        self.assertTrue(duplicate["reused_version"])
        self.assertEqual(first["content_hash"], duplicate["content_hash"])
        self.assertNotEqual(first["content_hash"], changed["content_hash"])
        self.assertEqual(first["document_id"], changed["document_id"])
        process = subprocess.run([
            sys.executable, "-B", "-X", "utf8", "-m", "interview_foundation",
            "show-posting", first["id"], "--db", str(self.path), "--include-content",
        ], capture_output=True, encoding="utf-8", check=True)
        self.assertIn("FPS 30", json.loads(process.stdout)["processed_text"])

    def test_distinct_public_urls_are_not_merged(self):
        first = self.submit(source_url=URL)
        second = self.submit(source_url=URL.replace("vision", "platform"))
        self.assertNotEqual(first["job_posting_id"], second["job_posting_id"])
        self.assertEqual(first["company_id"], second["company_id"])

    def test_manual_without_url_can_be_updated_by_returned_id(self):
        first = self.submit()
        self.assertIsNone(first["source_url"])
        changed_text = TEXT.replace("FPS 30", "FPS 45")
        second = self.submit(changed_text, posting_id=first["job_posting_id"])
        duplicate = self.submit(changed_text)
        self.assertEqual(second["document_id"], first["document_id"])
        self.assertEqual((second["document_version"], duplicate["document_version"]), (2, 2))
        self.assertTrue(duplicate["reused_version"])
        self.assertEqual(self.submit(posting_id="absent", source_url=URL)["detail_code"], "posting_not_found")

    def test_failure_and_review_are_recorded_without_exposing_credentials(self):
        bad = collect_url(self.path, "https://u:fixture-secret@careers.example.org/job")
        self.assertEqual((bad["collection_status"], bad["detail_code"]), ("failed", "url_credentials"))
        self.assertIsNone(bad["requested_url"])
        self.assertNotIn("fixture-secret", json.dumps(bad))
        with patch("interview_foundation.job_ingest.fetch_public", side_effect=CollectionError("timeout", "시간 초과")):
            self.assertEqual(collect_url(self.path, URL)["detail_code"], "timeout")
        missing = self.submit("주요 업무\n- Python 코드 검토")
        self.assertEqual(missing["validation_status"], "needs_review")
        self.assertIsNone(missing["document_id"])
        self.assertIn("Python", get_collection(self.path, missing["id"], include_content=True)["raw_text"])
        self.assertEqual(self.submit("  ")["detail_code"], "empty_document")

    def test_save_failure_rolls_back_all_entities_and_logs_status(self):
        with connect(self.path) as db:
            db.execute("""
                CREATE TRIGGER reject_version BEFORE INSERT ON document_versions
                BEGIN SELECT RAISE(ABORT, 'test'); END
            """)
        result = self.submit()
        self.assertEqual((result["collection_status"], result["detail_code"]), ("failed", "storage_failed"))
        with connect(self.path, read_only=True) as db:
            for table in ("companies", "job_postings", "documents", "document_versions"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM posting_collections").fetchone()[0], 1)

    def test_v1_data_survives_additive_migration(self):
        path = self.path.with_name("step1.sqlite3")
        path.touch()
        with patch.object(storage, "MIGRATIONS", storage.MIGRATIONS[:1]):
            self.assertEqual(migrate(path), 1)
        with connect(path) as db:
            db.execute("INSERT INTO documents(id, source_type) VALUES ('legacy', 'professional')")
            db.execute("""
                INSERT INTO document_versions(document_id, version, source_url, collected_at, title, raw_text)
                VALUES ('legacy', 1, 'https://example.org/', CURRENT_TIMESTAMP, '기존', '내용')
            """)
        self.assertEqual(migrate(path), 3)
        self.assertEqual(migrate(path), 3)
        with connect(path, read_only=True) as db:
            self.assertEqual(tuple(db.execute("SELECT title, raw_text, index_status FROM document_versions").fetchone()),
                             ("기존", "내용", None))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

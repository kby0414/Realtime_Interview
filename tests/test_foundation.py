import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import ValidationError

from interview_foundation import storage
from interview_foundation.config import RAG, RagSettings
from interview_foundation.demo import DEMO_EMBEDDING_MODEL, DEMO_SETTINGS, demo_chunks, fixture_vector, seed_demo
from interview_foundation.schemas import AgentWork, DocumentRef, GeneratedQuestion, SharedState
from interview_foundation.storage import connect, migrate, search_keywords
from interview_foundation.vector_store import VectorIndex


class StorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.path = Path(directory.name)
        cls.sqlite = cls.path / "demo.sqlite3"
        seed_demo(cls.path)

    def test_repeated_migration_keeps_documents_and_index(self):
        self.assertEqual(migrate(self.sqlite), 3)
        self.assertEqual(migrate(self.sqlite), 3)
        with connect(self.sqlite, read_only=True) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM foundation_migrations").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0], 5)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_migration_rolls_back_after_partial_failure(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "temporary.sqlite3"
            db_path.touch()
            sql = Path(tmp) / "bad.sql"
            sql.write_text("CREATE TABLE partial(id INTEGER);\nINVALID SQL;\n", encoding="utf-8")
            with patch.object(storage, "MIGRATIONS", (sql,)), self.assertRaises(sqlite3.OperationalError):
                migrate(db_path)
            with connect(db_path, read_only=True) as db:
                self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [])

    def test_keyword_languages_and_exact_scope(self):
        with connect(self.sqlite, read_only=True) as db:
            for query in ("객체", "Python", "OpenCV", "YOLO", "객체 Python OpenCV YOLO", '""'):
                with self.subTest(query=query):
                    results = search_keywords(db, query)
                    self.assertEqual(bool(results), query != '""')
            self.assertEqual(search_keywords(db, "검출모델"), [])
            scoped = search_keywords(db, "객체 Python", company_id="demo-a")
            self.assertEqual({row["company_id"] for row in scoped}, {"demo-a"})
            posting = search_keywords(db, "객체 YOLO", company_id="demo-a", job_posting_id="demo-a-vision")
            self.assertEqual([row["chunk_id"] for row in posting], ["demo:a-vision:v1:0"])
            self.assertEqual(search_keywords(db, "객체", company_id="demo-b", job_posting_id="demo-a-vision"), [])
            self.assertEqual(search_keywords(db, "YOLO", company_id="demo-b"), [])
            self.assertTrue(search_keywords(db, "YOLO로", company_id="demo-b"))

    def test_keyword_index_follows_chunk_updates_and_deletions(self):
        chunk_id = "demo:a-vision:v1:0"
        with connect(self.sqlite) as db:
            db.execute("UPDATE document_chunks SET text = ? WHERE chunk_id = ?", ("테스트갱신", chunk_id))
            self.assertEqual([row["chunk_id"] for row in search_keywords(db, "테스트갱신")], [chunk_id])
            self.assertEqual(search_keywords(db, "YOLO", job_posting_id="demo-a-vision"), [])
            db.execute("DELETE FROM document_chunks WHERE chunk_id = ?", (chunk_id,))
            self.assertEqual(search_keywords(db, "테스트갱신"), [])
            db.rollback()

    def test_vectors_survive_new_process_and_match_sqlite(self):
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c",
             "import json, sys; from pathlib import Path; "
             "from interview_foundation.demo import inspect_demo; "
             "print(json.dumps(inspect_demo(Path(sys.argv[1]), '객체 YOLO', "
             "'job_posting_documents', 'demo-a', 'demo-a-vision')))", str(self.path)],
            check=True, capture_output=True, text=True, encoding="utf-8",
        )
        payload = json.loads(result.stdout)
        self.assertEqual({k: len(v) for k, v in payload["collections"].items()}, {
            "company_documents": 1, "job_posting_documents": 3, "professional_knowledge": 1,
        })
        items = [item for group in payload["collections"].values() for item in group]
        self.assertEqual({item["dimensions"] for item in items}, {RAG.embedding_dimensions})
        with connect(self.sqlite, read_only=True) as db:
            sqlite_links = {
                (row["chunk_id"], row["document_id"], row["document_version"])
                for row in db.execute("SELECT chunk_id, document_id, document_version FROM document_chunks")
            }
        self.assertEqual(sqlite_links, {
            (item["id"], item["metadata"]["document_id"], item["metadata"]["document_version"])
            for item in items
        })
        self.assertEqual(payload["vector_results"], [{"id": "demo:a-vision:v1:0", "distance": 0.0}])
        self.assertEqual(payload["keyword_results"][0]["chunk_id"], payload["vector_results"][0]["id"])

    def test_vector_dimensions_model_and_company_scope(self):
        with closing(VectorIndex(self.path / "chroma_db", settings=DEMO_SETTINGS)) as index:
            with self.assertRaisesRegex(ValueError, "1536"):
                index.upsert(demo_chunks()[0], [1.0], model=DEMO_EMBEDDING_MODEL)
            with self.assertRaisesRegex(ValueError, "embedding model"):
                index.search("job_posting_documents", fixture_vector(), model=RAG.embedding_model)
            result = index.search(
                "job_posting_documents", fixture_vector(), model=DEMO_EMBEDDING_MODEL, company_id="demo-a"
            )
            self.assertEqual(set(result["ids"][0]), {"demo:a-vision:v1:0", "demo:a-platform:v1:0"})
            mismatched = index.search(
                "job_posting_documents", fixture_vector(), model=DEMO_EMBEDDING_MODEL,
                company_id="demo-b", job_posting_id="demo-a-vision",
            )
            self.assertEqual(mismatched["ids"], [[]])

    def test_collection_contract_blocks_reopening_with_different_model(self):
        with closing(VectorIndex(self.path / "chroma_db")) as index:
            with self.assertRaisesRegex(ValueError, "different embedding configuration"):
                index.collection("job_posting_documents")


class ContractTests(unittest.TestCase):
    def test_shared_state_round_trip_and_wrong_company(self):
        data = {
            "company": {"id": "demo-a", "name": "가상 기업 A"},
            "posting": {"id": "demo-a-vision", "company_id": "demo-a", "title": "비전",
                        "url": "https://example.com/vision"},
            "chunks": [demo_chunks()[1]],
            "work": [{"agent": "A", "stage": "analysis", "status": "succeeded", "output": {"count": 1}}],
        }
        state = SharedState.model_validate(data)
        self.assertEqual(SharedState.model_validate_json(state.model_dump_json()), state)
        with self.assertRaises(ValidationError):
            SharedState.model_validate({**data, "chunks": [demo_chunks()[3]]})

    def test_validation_rejects_bad_scope_status_and_limits(self):
        document = demo_chunks()[0].document.model_dump()
        with self.assertRaises(ValidationError):
            DocumentRef.model_validate({**document, "company_id": None})
        with self.assertRaises(ValidationError):
            AgentWork(agent="A", stage="analysis", status="needs_rework")
        with self.assertRaises(ValidationError):
            RagSettings(chunk_tokens=400, overlap_tokens=400)

    def test_questions_keep_generated_namespace_and_validate_rubrics(self):
        rubric = {
            "question_id": "generated:example", "version": "1",
            "criteria": [{"id": "a", "label": "기준", "points": 100, "full_credit": "충족", "partial_credit": "일부"}],
        }
        self.assertEqual(
            GeneratedQuestion(id="generated:example", position=1, prompt="질문", rubric=rubric).rubric.total_points,
            100,
        )
        for bad_id in ("fixed-one", "generated:another"):
            with self.assertRaises(ValidationError):
                GeneratedQuestion(id=bad_id, position=1, prompt="질문", rubric=rubric)

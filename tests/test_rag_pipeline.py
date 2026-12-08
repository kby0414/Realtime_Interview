import json
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from interview_foundation.chunking import chunking_profile, index_profile, split_document, token_count
from interview_foundation.config import CHROMA_PATH, RAG, TEST_RAG
from interview_foundation.embeddings import OpenAIEmbeddings, TestEmbeddings, validate_vector
from interview_foundation.keywords import fts_query, keyword_terms, keyword_text
from interview_foundation.rag_demo import seed_rag_demo
from interview_foundation.rag_index import index_document, inspect_chunks
from interview_foundation.rag_search import reciprocal_rank_fusion, search
from interview_foundation.reranker import Prediction
from interview_foundation.vector_store import VectorIndex


class ChunkingTests(unittest.TestCase):
    def test_empty_short_ordinary_tokens_and_context(self):
        self.assertEqual(split_document("doc", 1, "제목", " \n "), [])
        text = "주요 업무\nC++, C#, .NET을 쓰고 FPS 30을 유지합니다.\n<|endoftext|>"
        parts = split_document("doc", 1, "공고 제목", text)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].text, text)
        self.assertTrue(parts[0].search_text.startswith("제목: 공고 제목\n섹션:"))
        self.assertEqual(parts[0].tokens, token_count(parts[0].search_text))
        self.assertGreater(parts[0].tokens, token_count(text))

    def test_chunk_limits_unicode_offsets_and_versioned_identity(self):
        text = "주요 업무\n" + ("Python과 YOLO로 🧪 영상 전처리를 검증합니다. C++, C#, .NET, SQL과 2년 이상 조건.\n" * 125)
        parts = split_document("doc", 1, "영상 QA", text)
        self.assertGreater(len(parts), 5)
        self.assertTrue(all(0 < part.tokens <= 400 and 0 <= part.overlap <= 80 for part in parts))
        self.assertTrue(all(text[part.start:part.end] == part.text and "�" not in part.text for part in parts))
        self.assertTrue(all(part.text.rstrip().endswith(".") for part in parts))
        self.assertEqual(parts[0].start, 0)
        self.assertEqual(parts[-1].end, len(text))
        for previous, current in zip(parts, parts[1:]):
            self.assertLessEqual(current.start, previous.end)
            self.assertEqual(current.overlap, token_count(text[current.start:previous.end]))
        self.assertEqual(parts, split_document("doc", 1, "영상 QA", text))
        self.assertTrue({part.id for part in parts}.isdisjoint(
            part.id for part in split_document("doc", 2, "영상 QA", text)
        ))
        revised = TEST_RAG.model_copy(update={"overlap_tokens": 40})
        self.assertNotEqual(chunking_profile(TEST_RAG), chunking_profile(revised))
        self.assertNotEqual(index_profile(TEST_RAG), index_profile(revised))


class EmbeddingAndRankingTests(unittest.TestCase):
    def test_normalization_preserves_distinct_aliases_and_literals(self):
        for first, second in (("YOLO", "YOLO로"), ("객체", "객체를"), ("영상 처리", "영상처리"), ("Python", "python")):
            self.assertEqual(keyword_terms(first), keyword_terms(second))
        self.assertEqual(keyword_terms("객체검출"), ["객체", "검출"])
        self.assertEqual(keyword_text("OpenCV PyTorch TensorRT C++ C# .NET SQL"),
                         "opencv pytorch tensorrt techcpp techcsharp techdotnet sql")
        self.assertEqual(fts_query('"" * { }'), "")
        self.assertEqual(fts_query("x OR y"), '"x" OR "or" OR "y"')

    def test_rrf_scores_ties_and_first_rank_per_engine(self):
        fused = reciprocal_rank_fusion(["b", "a", "b", "z"], ["a", "b", "w"], 60)
        self.assertEqual([item.chunk_id for item in fused], ["a", "b", "w", "z"])
        self.assertAlmostEqual(fused[0].score, 1 / 62 + 1 / 61)
        self.assertEqual((fused[0].vector_rank, fused[0].keyword_rank), (2, 1))
        self.assertAlmostEqual(fused[2].score, 1 / 63)
        self.assertEqual(reciprocal_rank_fusion([], [], 60), [])

    def test_test_vectors_are_deterministic_and_never_written_to_production(self):
        embedder = TestEmbeddings()
        self.assertEqual(embedder.embed(["객체 YOLO"]), embedder.embed(["객체를 YOLO로"]))
        self.assertEqual(len(embedder.embed(["Python"])[0]), 1536)
        self.assertEqual(embedder.requests, 0)
        with self.assertRaises(ValueError):
            VectorIndex(CHROMA_PATH / "test-profile", settings=TEST_RAG)
        for vector in ([1.0], [float("nan")] * 1536, [float("inf")] * 1536, [0.0] * 1536):
            with self.subTest(first=vector[0]), self.assertRaises(ValueError):
                validate_vector(vector, 1536)

    def test_openai_requires_opt_in_validates_response_and_reports_usage(self):
        with patch("interview_foundation.embeddings.OpenAI") as factory:
            with self.assertRaises(ValueError):
                OpenAIEmbeddings("fixture")
            factory.assert_not_called()
            provider = OpenAIEmbeddings("fixture", enabled=True)
            endpoint = factory.return_value.embeddings.create
            endpoint.return_value = SimpleNamespace(
                model=RAG.embedding_model, usage=SimpleNamespace(total_tokens=7), data=[
                    SimpleNamespace(index=1, embedding=[2.0] * 1536),
                    SimpleNamespace(index=0, embedding=[1.0] * 1536),
                ],
            )
            self.assertEqual([row[0] for row in provider.embed(["Python", "YOLO"])], [1.0, 2.0])
            self.assertEqual((provider.requests, provider.used_tokens), (1, 7))
            self.assertEqual(endpoint.call_args.kwargs["dimensions"], 1536)
            self.assertEqual(factory.call_args.kwargs["max_retries"], 2)
            provider.client.embeddings.create.reset_mock()
            with self.assertRaises(ValueError):
                provider.embed(["  "])
            provider.client.embeddings.create.assert_not_called()
            endpoint.return_value.model = "wrong-model"
            with self.assertRaises(ValueError):
                provider.embed(["Python", "YOLO"])


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        cls.path = cls.root / "postings.sqlite3"
        cls.scope = seed_rag_demo(cls.root, previous=None)
        cls.profile = index_profile(TEST_RAG)

    def store(self, settings=TEST_RAG) -> VectorIndex:
        profile = index_profile(settings)
        return VectorIndex(self.root / "chroma_db" / profile, settings=settings, profile=profile)

    def test_reindex_is_idempotent_and_matches_source_after_restart(self):
        with closing(self.store()) as store:
            first = inspect_chunks(self.path, self.scope.document_id, 1, TEST_RAG, store)
            provider = TestEmbeddings()
            with patch.object(provider, "embed", wraps=provider.embed) as called:
                result = index_document(self.path, self.scope.document_id, 1, settings=TEST_RAG,
                                        store=store, embedder=provider)
            called.assert_not_called()
            self.assertEqual(result["vector_status"], "indexed")
            self.assertEqual(set(part["chunk_id"] for part in first["chunks"]), first["vectors"].keys())
        command = [
            sys.executable, "-B", "-X", "utf8", "-c",
            "from contextlib import closing; from pathlib import Path; import sys; "
            "from interview_foundation.rag_index import inspect_chunks; "
            "from interview_foundation.vector_store import VectorIndex; "
            "from interview_foundation.config import TEST_RAG; root=Path(sys.argv[1]); profile=sys.argv[2]; "
            "store=VectorIndex(root/'chroma_db'/profile,settings=TEST_RAG,profile=profile); "
            "result=inspect_chunks(root/'postings.sqlite3',sys.argv[3],1,TEST_RAG,store); "
            "assert not result['missing_vectors'] and all(v['dimensions']==1536 for v in result['vectors'].values()); "
            "store.close(); print(len(result['vectors']))",
            str(self.root), self.profile, self.scope.document_id,
        ]
        restarted = subprocess.run(command, capture_output=True, encoding="utf-8", check=True)
        self.assertEqual(int(restarted.stdout), len(first["chunks"]))

    def test_vector_failure_keeps_keyword_index_and_reuses_cached_embedding(self):
        changed = TEST_RAG.model_copy(update={"chunk_tokens": 350})
        with closing(self.store(changed)) as store:
            provider = TestEmbeddings(changed)
            with patch.object(store, "upsert", side_effect=RuntimeError):
                failed = index_document(self.path, self.scope.document_id, 1, settings=changed,
                                        store=store, embedder=provider)
            self.assertEqual((failed["keyword_status"], failed["vector_status"], failed["error_code"]),
                             ("indexed", "failed", "RuntimeError"))
            partial = search(self.path, "YOLO", self.scope, settings=changed, store=store, embedder=provider)
            self.assertEqual((partial.hybrid_status, partial.vector.status), ("partial", "unavailable"))
            self.assertTrue(partial.keyword.ranking)
            with patch.object(provider, "embed", wraps=provider.embed) as called:
                recovered = index_document(self.path, self.scope.document_id, 1, settings=changed,
                                           store=store, embedder=provider)
            called.assert_not_called()
            self.assertEqual(recovered["vector_status"], "indexed")
            self.assertNotEqual(recovered["chunking_profile"], chunking_profile(TEST_RAG))

    def test_scope_enforces_company_posting_version_and_professional_role(self):
        with closing(self.store()) as store:
            report = search(self.path, "TensorRT YOLO OpenCV", self.scope,
                            settings=TEST_RAG, store=store, embedder=TestEmbeddings())
            for item in report.candidates:
                if item.source_type == "professional":
                    self.assertIsNone(item.company_id)
                    self.assertNotIn("QA 전문", item.text)
                else:
                    self.assertEqual(item.company_id, self.scope.company_id)
                if item.source_type == "job_posting":
                    self.assertEqual((item.job_posting_id, item.document_version),
                                     (self.scope.job_posting_id, 1))
                    self.assertIsNone(item.source_url)
            self.assertEqual(report.vector.status, "ok")
            self.assertEqual(report.keyword.status, "ok")
            for item in report.index_documents:
                if item.source_type == "professional":
                    self.assertEqual(item.document_version, 1)
            version_2 = self.scope.model_copy(update={"document_version": 2})
            updated = search(self.path, "FPS 45", version_2, settings=TEST_RAG, store=store, embedder=TestEmbeddings())
            self.assertTrue(updated.final)
            self.assertTrue(all(item.document_version == 2 for item in updated.candidates if item.source_type == "job_posting"))
            invalid = self.scope.model_copy(update={"company_id": "foreign-company"})
            invalid_result = search(self.path, "TensorRT", invalid, settings=TEST_RAG, store=store, embedder=TestEmbeddings())
            self.assertEqual((invalid_result.hybrid_status, invalid_result.final), ("insufficient", []))

    def test_keyword_cases_bm25_and_blank_query(self):
        for query in ("YOLO", "YOLO로", "객체", "객체를", "객체검출", "영상 처리", "영상처리",
                      "Python", "python", "OpenCV", "PyTorch", "TensorRT", "C++", "C#", ".NET", "SQL"):
            with self.subTest(query=query):
                report = search(self.path, query, self.scope, settings=TEST_RAG)
                self.assertTrue(report.keyword.ranking)
                scores = [item.score for item in report.keyword.ranking]
                self.assertEqual(scores, sorted(scores))
                self.assertEqual(report.hybrid_status, "partial")
        blank = search(self.path, "", self.scope, settings=TEST_RAG)
        self.assertEqual((blank.hybrid_status, blank.final), ("insufficient", []))

    def test_search_marks_failed_vector_and_reports_reranker_fallback(self):
        with closing(self.store()) as store:
            provider = TestEmbeddings()
            ranker = Mock(settings=TEST_RAG)
            ranker.predict.side_effect = RuntimeError()
            with patch.object(provider, "embed", side_effect=RuntimeError):
                report = search(self.path, "TensorRT", self.scope, settings=TEST_RAG,
                                store=store, embedder=provider, reranker=ranker)
        self.assertEqual((report.hybrid_status, report.vector.status, report.reranking.status),
                         ("partial", "failed", "fallback"))
        self.assertEqual([item.chunk_id for item in report.final], [item.chunk_id for item in report.rrf_ranking[:5]])
        self.assertTrue(all(item.reranker_score is None for item in report.final))

    def test_structured_results_report_scores_and_truncation(self):
        ranker = Mock(settings=TEST_RAG)
        ranker.predict.side_effect = lambda _, texts: Prediction(
            list(range(len(texts))), [1025] * len(texts), "cpu", 0.0, 0.0, None, 1024,
        )
        with closing(self.store()) as store:
            result = search(self.path, "TensorRT", self.scope, settings=TEST_RAG,
                            store=store, embedder=TestEmbeddings(), reranker=ranker)
        decoded = json.loads(result.model_dump_json())
        self.assertEqual(decoded["reranking"]["status"], "completed")
        self.assertEqual(decoded["final"][0]["reranker_rank"], 1)
        self.assertTrue(decoded["final"][0]["reranker_truncated"])
        self.assertEqual(len({item.chunk_id for item in result.rrf_ranking}), len(result.rrf_ranking))
        self.assertLessEqual(len(result.final), 5)

    def test_index_content_mismatch_is_excluded_from_vector_results(self):
        with closing(self.store()) as store:
            details = inspect_chunks(self.path, self.scope.document_id, 1, TEST_RAG, store)
            # Preserve all SQLite rows while simulating a Chroma copy that is out of sync.
            known = [item["chunk_id"] for item in details["chunks"]]
            collection = store.collection("job_posting_documents")
            original = collection.get(ids=known, include=["documents", "embeddings"])
            try:
                collection.update(ids=original["ids"], documents=["stale contents"] * len(known),
                                  embeddings=original["embeddings"])
                report = search(self.path, "TensorRT", self.scope, settings=TEST_RAG,
                                store=store, embedder=TestEmbeddings())
                self.assertEqual(report.vector.status, "partial")
                self.assertTrue(set(known).isdisjoint(item.chunk_id for item in report.vector.ranking))
                self.assertTrue(report.keyword.ranking)
            finally:
                collection.update(ids=original["ids"], documents=original["documents"],
                                  embeddings=original["embeddings"])

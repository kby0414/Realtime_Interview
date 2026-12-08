import json
import sqlite3
from contextlib import ExitStack, closing
from os import getenv
from pathlib import Path

from dotenv import dotenv_values

from .chunking import index_profile
from .config import CHROMA_PATH, PROJECT_DIR, RAG, RAG_DEMO_DB, RAG_DEMO_PATH, TEST_RAG
from .embeddings import OpenAIEmbeddings, TestEmbeddings
from .rag_demo import benchmark_demo, seed_rag_demo
from .rag_index import index_document, inspect_chunks
from .rag_models import SearchScope
from .rag_search import search
from .reranker import LocalReranker
from .vector_store import VectorIndex


def add_rag_commands(commands) -> None:
    demo = commands.add_parser("rag-demo", help="Build the isolated synthetic RAG corpus.")
    index = commands.add_parser("rag-index", help="Prepare keyword and vector indexes for one document version.")
    inspect = commands.add_parser("rag-chunks", help="Inspect original text, chunks and vector-store consistency.")
    query = commands.add_parser("rag-search", help="Show scoped BM25, vector, RRF and reranker results.")
    benchmark = commands.add_parser("rag-benchmark", help="Measure the local reranker on prelabelled synthetic data.")
    for command in (demo, index, inspect, query, benchmark):
        command.set_defaults(rag_command=True)
    for command in (index, inspect, query):
        command.add_argument("--db", type=Path, default=RAG_DEMO_DB)
        command.add_argument("--production", action="store_true", help="Select the production index settings.")
    for command in (index, inspect):
        command.add_argument("document_id")
        command.add_argument("--version", type=int, required=True)
    for command in (index, query):
        command.add_argument("--keyword-only", action="store_true")
        command.add_argument("--enable-openai", action="store_true", help="Enable live API calls after explicit approval.")
    inspect.add_argument("--include-content", action="store_true", help="Also print original and processed full text.")
    query.add_argument("query")
    query.add_argument("--additional-query", action="append", default=[], help="Run an additional explicit search.")
    query.add_argument("--company-id", required=True)
    query.add_argument("--posting-id", required=True)
    query.add_argument("--version", type=int, required=True)
    query.add_argument("--document-id")
    query.add_argument("--include-company", action="store_true")
    query.add_argument("--professional-role")
    query.add_argument("--skip-reranker", action="store_true")
    for command in (query, benchmark):
        command.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")


def _store(settings, *, create: bool = True) -> VectorIndex | None:
    profile = index_profile(settings)
    base = CHROMA_PATH if settings.embedding_model != TEST_RAG.embedding_model else RAG_DEMO_PATH / "chroma_db"
    path = base / profile
    if not create and not (path / "chroma.sqlite3").is_file():
        return None
    return VectorIndex(path, settings=settings, profile=profile)


def _emit(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _run(args) -> int:
    if args.command == "rag-demo":
        scope = seed_rag_demo()
        _emit({"database": str(RAG_DEMO_DB), "embedding_model": TEST_RAG.embedding_model,
               "index_profile": index_profile(TEST_RAG), "scope": scope.model_dump(mode="json")})
        return 0
    if args.command == "rag-benchmark":
        scope = seed_rag_demo()
        with closing(_store(TEST_RAG)) as store:
            _emit(benchmark_demo(RAG_DEMO_DB, scope, store, args.device))
        return 0

    settings = RAG if args.production else TEST_RAG
    if args.production and args.db.resolve().is_relative_to(RAG_DEMO_PATH.resolve()):
        raise ValueError("Select the production SQLite database explicitly when using --production.")
    if args.command == "rag-chunks":
        with ExitStack() as stack:
            store = _store(settings, create=False)
            if store is not None:
                stack.enter_context(closing(store))
            result = inspect_chunks(args.db, args.document_id, args.version, settings, store)
        if not args.include_content:
            for field in ("raw_text", "extracted_text", "processed_text", "structured_json"):
                result["document"].pop(field, None)
        _emit(result)
        return 0
    if args.enable_openai and (not args.production or args.keyword_only):
        raise ValueError("--enable-openai requires --production with vector search enabled.")
    if args.production and not args.keyword_only and not args.enable_openai:
        raise ValueError("Live embeddings are disabled. Use --keyword-only or explicitly enable them after approval.")
    if args.command == "rag-search" and len(args.additional_query) > settings.max_additional_searches:
        raise ValueError("The requested number of additional searches is too high.")
    with ExitStack() as stack:
        embedder = store = None
        if not args.keyword_only:
            if args.enable_openai:
                key = getenv("OPENAI_API_KEY") or dotenv_values(PROJECT_DIR / ".env").get("OPENAI_API_KEY")
                embedder = OpenAIEmbeddings(key or "", settings, enabled=True)
            else:
                embedder = TestEmbeddings(settings)
            stack.enter_context(closing(embedder))
            store = _store(settings, create=args.command == "rag-index")
            if store is not None:
                stack.enter_context(closing(store))
        if args.command == "rag-index":
            result = index_document(args.db, args.document_id, args.version, settings=settings,
                                    store=store, embedder=embedder)
            _emit(result)
            return int(result["vector_status"] == "failed")
        scope = SearchScope(
            company_id=args.company_id, job_posting_id=args.posting_id, document_version=args.version,
            document_id=args.document_id, include_company=args.include_company, professional_role=args.professional_role,
        )
        reranker = None if args.skip_reranker else LocalReranker(settings=settings, device=args.device)
        reports = [
            search(args.db, query, scope, settings=settings, store=store, embedder=embedder, reranker=reranker)
            .model_dump(mode="json")
            for query in [args.query, *args.additional_query]
        ]
        _emit(reports[0] if len(reports) == 1 else reports)
        return 0


def run_rag_command(args) -> int:
    try:
        return _run(args)
    except ValueError as exc:
        _emit({"error": str(exc)})
        return 1
    except (OSError, sqlite3.Error) as exc:
        _emit({"error": type(exc).__name__, "detail": "Check local storage paths, migrations and setup."})
        return 1

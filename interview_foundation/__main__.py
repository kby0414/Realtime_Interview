import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from .config import CHROMA_PATH, DEMO_PATH, SQLITE_PATH
from .demo import inspect_demo, seed_demo
from .http_source import CollectionError
from .job_ingest import collect_text, collect_url, get_collection, list_collections, read_text_input
from .rag_cli import add_rag_commands, run_rag_command
from .storage import migrate
from .vector_store import COLLECTIONS, VectorIndex


def _text_from_args(args: argparse.Namespace) -> tuple[str, bool]:
    if args.text is not None:
        return args.text, False
    if args.file is None:
        return read_text_input(sys.stdin.buffer)
    if args.file.suffix.casefold() != ".txt":
        raise CollectionError("unsupported_file", "현재는 TXT 파일을 사용할 수 있습니다.")
    try:
        with args.file.open("rb") as source:
            return read_text_input(source)
    except OSError as exc:
        raise CollectionError("file_unavailable", "TXT 파일을 읽을 수 없습니다. 경로를 확인하세요.") from exc


def _print_json(result: dict | list) -> None:
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize or inspect the local interview databases.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Migrate the existing SQLite DB and initialize the production collections.")
    commands.add_parser("demo", help="Seed synthetic data in the separate local demo databases.")
    inspect = commands.add_parser("inspect", help="Show the demo documents, vector dimensions and search results.")
    inspect.add_argument("--query", default="객체 Python", help="SQLite FTS5 keyword query.")
    inspect.add_argument("--collection", choices=tuple(COLLECTIONS.values()), default="job_posting_documents")
    inspect.add_argument("--company-id", default=None)
    inspect.add_argument("--job-posting-id", default=None)
    migration = commands.add_parser("migrate", help="Apply SQLite migrations without opening ChromaDB.")
    migration.add_argument("--db", type=Path)
    migration.add_argument("--create", action="store_true", help="Allow creation at an explicit --db path.")
    url = commands.add_parser("collect-url", help="Collect one public job posting address.")
    url.add_argument("url")
    manual = commands.add_parser("collect-text", help="Register a pasted job posting or a TXT file.")
    input_mode = manual.add_mutually_exclusive_group(required=True)
    input_mode.add_argument("--text")
    input_mode.add_argument("--file", type=Path)
    input_mode.add_argument("--stdin", action="store_true")
    manual.add_argument("--source-url", help="Optional source address, recorded without fetching it.")
    manual.add_argument("--posting-id", help="Update a previously collected posting.")
    manual.add_argument("--company")
    manual.add_argument("--title")
    manual.add_argument("--category")
    records = commands.add_parser("list-postings", help="List recent collection attempts.")
    records.add_argument("--limit", type=int, default=20, choices=range(1, 101), metavar="1-100")
    show = commands.add_parser("show-posting", help="Show a collection attempt by its id.")
    show.add_argument("attempt_id")
    show.add_argument("--include-content", action="store_true", help="Include the original and processed content.")
    for command in (url, manual, records, show):
        command.add_argument("--db", type=Path, default=SQLITE_PATH)
    add_rag_commands(commands)
    args = parser.parse_args()

    if getattr(args, "rag_command", False):
        return run_rag_command(args)
    if args.command == "init":
        print(f"SQLite schema v{migrate()}: {SQLITE_PATH}")
        with closing(VectorIndex()) as index:
            for collection in COLLECTIONS.values():
                index.collection(collection)
        print(f"ChromaDB: {CHROMA_PATH}")
    elif args.command == "demo":
        seed_demo(DEMO_PATH)
        print(f"Demo data: {DEMO_PATH}")
    elif args.command == "inspect":
        results = inspect_demo(DEMO_PATH, args.query, args.collection, args.company_id, args.job_posting_id)
        _print_json(results)
    elif args.command == "migrate":
        path = args.db or SQLITE_PATH
        if args.create:
            if args.db is None:
                parser.error("--create requires an explicit --db path")
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.touch(exist_ok=False)
        print(f"SQLite schema v{migrate(path)}: {path.resolve()}")
    else:
        try:
            if args.command == "collect-url":
                result = collect_url(args.db, args.url)
            elif args.command == "collect-text":
                hints = {
                    key: value.strip() for key, value in {
                        "company_name": args.company, "job_title": args.title, "job_category": args.category,
                    }.items() if value and value.strip()
                }
                result = collect_text(
                    args.db, lambda: _text_from_args(args), source_url=args.source_url,
                    posting_id=args.posting_id, hints=hints,
                )
            elif args.command == "list-postings":
                result = list_collections(args.db, args.limit)
            else:
                result = get_collection(args.db, args.attempt_id, include_content=args.include_content)
        except CollectionError as exc:
            _print_json({"error_code": exc.code, "message": str(exc)})
            return 1
        except sqlite3.Error:
            _print_json({"error_code": "database_unavailable", "message": "SQLite 경로와 마이그레이션을 확인하세요."})
            return 1
        _print_json(result)
        if isinstance(result, dict) and result.get("collection_status") == "failed":
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

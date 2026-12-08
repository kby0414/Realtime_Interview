import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .config import RAG, SQLITE_PATH


MIGRATIONS = tuple(Path(__file__).with_name(f"schema_v{number}.sql") for number in (1, 2, 3))


@contextmanager
def connect(path: Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    path = path.resolve()
    target = path.as_uri() + "?mode=ro" if read_only else path
    with closing(sqlite3.connect(target, uri=read_only)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.row_factory = sqlite3.Row
        yield connection


def migrate(path: Path = SQLITE_PATH) -> int:
    if not path.is_file():
        raise FileNotFoundError("The SQLite file must exist before running migrations.")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS foundation_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        applied = [row["version"] for row in db.execute(
            "SELECT version FROM foundation_migrations ORDER BY version"
        )]
        if applied != list(range(1, len(applied) + 1)) or len(applied) > len(MIGRATIONS):
            raise RuntimeError("The SQLite migration history is incompatible with this version.")
        for version, file in enumerate(MIGRATIONS, start=1):
            if version in applied:
                continue
            # executescript() commits an open transaction, so execute each complete statement.
            statement = ""
            for line in file.read_text(encoding="utf-8").splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise ValueError(f"Incomplete SQL statement in {file.name}")
            db.execute("INSERT INTO foundation_migrations(version) VALUES (?)", (version,))
    return len(MIGRATIONS)


def search_keywords(
    db: sqlite3.Connection,
    query: str,
    *,
    company_id: str | None = None,
    job_posting_id: str | None = None,
    limit: int = RAG.keyword_top_k,
) -> list[sqlite3.Row]:
    if limit < 1:
        raise ValueError("The search limit must be positive.")
    terms = query.split()
    if not terms:
        return []
    # Bind a literal-token FTS query instead of accepting FTS operators from input.
    expression = " AND ".join('"' + term.replace('"', '""') + '"' for term in terms)
    conditions = ["document_chunks_fts MATCH ?"]
    parameters: list[str | int] = [expression]
    if company_id is not None:
        conditions.append("d.company_id = ?")
        parameters.append(company_id)
    if job_posting_id is not None:
        conditions.append("d.job_posting_id = ?")
        parameters.append(job_posting_id)
    parameters.append(limit)
    return db.execute(
        f"""
        SELECT c.chunk_id, c.document_id, c.document_version, c.text, d.company_id, d.job_posting_id,
               bm25(document_chunks_fts) AS rank
        FROM document_chunks_fts
        JOIN document_chunks AS c ON c.id = document_chunks_fts.rowid
        JOIN documents AS d ON d.id = c.document_id
        WHERE {" AND ".join(conditions)}
        ORDER BY rank, c.chunk_id LIMIT ?
        """,
        parameters,
    ).fetchall()

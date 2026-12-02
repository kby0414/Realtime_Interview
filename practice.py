import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter

from evaluation import EvaluationResult


RecordSource = Literal["live", "demo"]


class PracticeCriterion(BaseModel):
    criterion_id: str
    label: str
    score: int
    max_points: int


class PracticeAttempt(BaseModel):
    id: int
    question_id: str
    answer: str
    total_score: int
    max_score: int
    rubric_version: str
    created_at: datetime
    record_source: RecordSource
    criteria: list[PracticeCriterion]


class PracticeComparison(BaseModel):
    current: PracticeAttempt
    previous: PracticeAttempt | None
    demo: PracticeAttempt | None


class SavedEvaluation(EvaluationResult):
    practice: PracticeComparison


criteria_list = TypeAdapter(list[PracticeCriterion])


@contextmanager
def connect_history(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS practice_attempts (
                id INTEGER PRIMARY KEY,
                question_id TEXT NOT NULL,
                answer TEXT NOT NULL,
                total_score INTEGER NOT NULL CHECK (total_score >= 0 AND total_score <= max_score),
                max_score INTEGER NOT NULL CHECK (max_score > 0),
                rubric_version TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                criteria_json TEXT NOT NULL,
                record_source TEXT NOT NULL DEFAULT 'live' CHECK (record_source IN ('live', 'demo'))
            );
            CREATE INDEX IF NOT EXISTS practice_by_question_version_source
                ON practice_attempts (question_id, rubric_version, record_source, created_at DESC, id DESC);
        """)
        yield connection


def read_attempt(row: sqlite3.Row) -> PracticeAttempt:
    values = dict(row)
    values["criteria"] = criteria_list.validate_json(values.pop("criteria_json"))
    return PracticeAttempt.model_validate(values)


def find_comparison_record(
    connection: sqlite3.Connection, current: PracticeAttempt, source: RecordSource
) -> PracticeAttempt | None:
    row = connection.execute(
        """
        SELECT * FROM practice_attempts
        WHERE question_id = ? AND rubric_version = ? AND record_source = ? AND id < ?
        ORDER BY created_at DESC, id DESC LIMIT 1
        """,
        (current.question_id, current.rubric_version, source, current.id),
    ).fetchone()
    return read_attempt(row) if row is not None else None


def save_practice(path: Path, answer: str, result: EvaluationResult) -> PracticeComparison:
    criteria = [
        PracticeCriterion(
            criterion_id=criterion.criterion_id, label=criterion.label,
            score=criterion.score, max_points=criterion.max_points,
        )
        for criterion in result.criteria
    ]
    with connect_history(path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO practice_attempts
                (question_id, answer, total_score, max_score, rubric_version, criteria_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                result.question_id, answer, result.total_score, result.max_score,
                result.rubric_version, criteria_list.dump_json(criteria).decode("utf-8"),
            ),
        )
        row = connection.execute(
            "SELECT * FROM practice_attempts WHERE id = ?", (cursor.lastrowid,),
        ).fetchone()
        current = read_attempt(row)
        return PracticeComparison(
            current=current,
            previous=find_comparison_record(connection, current, "live"),
            demo=find_comparison_record(connection, current, "demo"),
        )


def list_practice(path: Path, question_id: str, limit: int) -> list[PracticeAttempt]:
    with connect_history(path) as connection:
        rows = connection.execute(
            """
            SELECT * FROM practice_attempts
            WHERE question_id = ?
            ORDER BY created_at DESC, id DESC LIMIT ?
            """,
            (question_id, limit),
        )
        return [read_attempt(row) for row in rows]

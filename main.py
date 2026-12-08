import logging
import sqlite3
from hashlib import sha256
from os import getenv
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from openai import APIConnectionError, APIStatusError, AsyncOpenAI, OpenAI
from agents.exceptions import AgentsException
from pydantic import BaseModel, TypeAdapter, ValidationError

from rag import EvidenceResult, Rubric, evidence_result, rank_evidence, read_candidates, read_rubric
from evaluation import EvaluationRequest, evaluate_interview
from practice import PracticeAttempt, SavedEvaluation, list_practice, save_practice
from interview_foundation.config import SQLITE_PATH


PROJECT_DIR = Path(__file__).resolve().parent
STATIC_DIR = PROJECT_DIR / "static"
QUESTIONS_FILE = PROJECT_DIR / "data" / "questions.json"
RUBRICS_FILE = PROJECT_DIR / "data" / "rubrics.json"
KNOWLEDGE_FILE = PROJECT_DIR / "data" / "knowledge.json"
HISTORY_FILE = SQLITE_PATH
AGENT_DIR = PROJECT_DIR / "Agent"
REALTIME_MODEL = "gpt-realtime-2.1-mini"
OPENAI_BASE_URL = "https://api.openai.com/v1"

app = FastAPI(title="직무별 AI 면접 연습실")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
logger = logging.getLogger(__name__)
_inflight_evaluations: set[tuple[str, bytes]] = set()


class Question(BaseModel):
    id: str
    role: str
    type: str
    difficulty: str
    prompt: str


question_list = TypeAdapter(list[Question])


@app.get("/", include_in_schema=False)
def interview_setup() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.get("/api/questions")
def list_questions() -> list[Question]:
    try:
        return question_list.validate_json(QUESTIONS_FILE.read_bytes())
    except (OSError, ValidationError) as exc:
        logger.exception("Failed to load interview questions")
        raise HTTPException(
            status_code=500, detail="질문 목록을 불러오지 못했습니다."
        ) from exc


def get_openai_key() -> str:
    key = getenv("OPENAI_API_KEY") or dotenv_values(PROJECT_DIR / ".env").get("OPENAI_API_KEY")
    if not key or not key.strip():
        raise HTTPException(status_code=503, detail="서버에 OPENAI_API_KEY를 설정해 주세요.")
    return key.strip()


def require_question(question_id: str) -> Question:
    question = next((item for item in list_questions() if item.id == question_id), None)
    if question is None:
        raise HTTPException(status_code=404, detail="선택한 질문을 찾을 수 없습니다.")
    return question


@app.get("/api/questions/{question_id}/rubric")
def get_rubric(question_id: str) -> Rubric:
    return load_question_rubric(require_question(question_id))


def load_question_rubric(question: Question) -> Rubric:
    try:
        rubric = read_rubric(RUBRICS_FILE, question.id)
    except (OSError, ValueError) as exc:
        logger.exception("Failed to load assessment rubrics")
        raise HTTPException(status_code=500, detail="평가 기준을 불러오지 못했습니다.") from exc
    if rubric is None:
        raise HTTPException(status_code=404, detail="등록된 평가 기준이 없습니다.")
    return rubric


@app.post("/api/questions/{question_id}/evidence")
def search_evidence(question_id: str) -> EvidenceResult:
    return search_question_evidence(require_question(question_id))


def search_question_evidence(question: Question) -> EvidenceResult:
    question_id = question.id
    try:
        candidates = read_candidates(KNOWLEDGE_FILE, question_id, question.role)
    except (OSError, ValueError) as exc:
        logger.exception("Failed to load evidence corpus")
        raise HTTPException(status_code=500, detail="근거 자료를 불러오지 못했습니다.") from exc

    if not candidates:
        return evidence_result(question_id, [])
    try:
        with OpenAI(api_key=get_openai_key(), base_url=OPENAI_BASE_URL, timeout=15.0, max_retries=0) as client:
            ranked = rank_evidence(client, question.role, question.prompt, candidates)
    except (APIConnectionError, APIStatusError, ValueError) as exc:
        logger.warning("Evidence ranking failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="근거 검색에 실패했습니다. 잠시 후 다시 시도해 주세요."
        ) from exc
    return evidence_result(question_id, ranked)


@app.get("/api/questions/{question_id}/history")
def get_practice_history(
    question_id: str, response: Response, limit: int = Query(10, ge=1, le=50)
) -> list[PracticeAttempt]:
    require_question(question_id)
    response.headers["Cache-Control"] = "no-store"
    try:
        return list_practice(HISTORY_FILE, question_id, limit)
    except (sqlite3.Error, ValidationError) as exc:
        logger.warning("Practice history read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="연습 기록을 읽지 못했습니다.") from exc


@app.post("/api/questions/{question_id}/evaluation")
async def evaluate_answer(
    question_id: str, submission: EvaluationRequest, response: Response
) -> SavedEvaluation:
    question = require_question(question_id)
    rubric = load_question_rubric(question)
    request_key = (question_id, sha256(submission.answer.encode("utf-8")).digest())
    if request_key in _inflight_evaluations:
        raise HTTPException(status_code=409, detail="같은 답변을 평가하는 중입니다.")

    _inflight_evaluations.add(request_key)
    try:
        evidence = await run_in_threadpool(search_question_evidence, question)
        async with AsyncOpenAI(
            api_key=get_openai_key(), base_url=OPENAI_BASE_URL, timeout=30.0, max_retries=0
        ) as client:
            result = await evaluate_interview(
                client, AGENT_DIR, question.role, question.prompt, submission.answer, rubric, evidence,
            )
        try:
            practice = await run_in_threadpool(save_practice, HISTORY_FILE, submission.answer, result)
        except (sqlite3.Error, ValidationError) as exc:
            logger.warning("Practice history write failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="답변은 채점했지만 연습 기록을 저장하지 못했습니다. 다시 시도해 주세요.",
            ) from exc
        response.headers["Cache-Control"] = "no-store"
        return SavedEvaluation(**result.model_dump(), practice=practice)
    except OSError as exc:
        logger.warning("Evaluation prompt loading failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="평가 에이전트 지침을 읽을 수 없습니다.") from exc
    except (APIConnectionError, APIStatusError, AgentsException, ValueError) as exc:
        logger.warning("Answer evaluation failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="답변 평가를 완료하지 못했습니다. 잠시 후 다시 시도해 주세요."
        ) from exc
    finally:
        _inflight_evaluations.discard(request_key)


def realtime_session_config(mode: Literal["interview", "command"]) -> dict:
    session = {"type": "realtime", "model": REALTIME_MODEL, "output_modalities": ["audio"]}
    if mode == "command":
        return {
            **session,
            "output_modalities": ["text"],
            "audio": {"input": {"turn_detection": None}},
            "instructions": (
                "한 번의 한국어 음성을 듣고 면접 연습 조작을 분류합니다. "
                "사용자가 아래 기능 중 하나를 명확히 요청할 때만 해당 도구를 한 번 호출하세요. "
                "도구에는 빈 JSON 객체만 넘기세요. 무음, 일반 답변, 애매한 요청, "
                "둘 이상의 명령, 또는 아래 기능 외의 요청에는 NO_COMMAND만 반환하세요."
            ),
            "tool_choice": "auto",
            "tools": [
                {
                    "type": "function",
                    "name": name,
                    "description": description,
                    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
                }
                for name, description in (
                    ("repeat_question", "지금 면접 질문을 음성으로 다시 읽어 달라는 요청"),
                    ("start_answer", "준비 시간을 끝내고 지금 답변을 시작하겠다는 요청"),
                    ("finish_answer", "현재 답변을 종료하고 답변 확인 화면으로 가겠다는 요청"),
                )
            ],
        }

    session["audio"] = {
        "input": {
            "transcription": {"model": "gpt-live-transcribe", "languages": ["ko"]},
            "turn_detection": {
                "type": "server_vad",
                "silence_duration_ms": 500,
                "create_response": False,
                "interrupt_response": False,
            },
        },
        "output": {"voice": "marin"},
    }
    return session


@app.post("/api/realtime/session", response_class=Response)
async def create_realtime_session(
    request: Request, mode: Literal["interview", "command"] = "interview"
) -> Response:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if content_type != "application/sdp":
        raise HTTPException(status_code=415, detail="SDP 연결 요청이 필요합니다.")

    offer = await request.body()
    if not offer.startswith(b"v=0") or len(offer) > 64 * 1024:
        raise HTTPException(status_code=400, detail="유효한 SDP 연결 요청이 아닙니다.")
    try:
        sdp = offer.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="SDP 연결 요청을 읽을 수 없습니다.") from exc

    try:
        async with AsyncOpenAI(
            api_key=get_openai_key(), base_url=OPENAI_BASE_URL, timeout=15.0, max_retries=0
        ) as client:
            answer = await client.realtime.calls.create(
                sdp=sdp,
                session=realtime_session_config(mode),
            )
            answer_sdp = answer.content
    except APIStatusError as exc:
        logger.warning("Realtime call rejected: HTTP %s, request %s", exc.status_code, exc.request_id)
        if exc.status_code in {401, 403}:
            detail = "OpenAI API 키 또는 Realtime 모델 권한을 확인해 주세요."
        elif exc.status_code == 429:
            detail = "OpenAI API 사용 한도 또는 결제 설정을 확인해 주세요."
        else:
            detail = "OpenAI에서 Realtime 연결 요청을 처리하지 못했습니다."
        raise HTTPException(status_code=502, detail=detail) from exc
    except APIConnectionError as exc:
        logger.warning("Realtime call could not reach OpenAI: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="OpenAI에 연결하지 못했습니다. 네트워크를 확인해 주세요."
        ) from exc

    return Response(answer_sdp, media_type="application/sdp", headers={"Cache-Control": "no-store"})

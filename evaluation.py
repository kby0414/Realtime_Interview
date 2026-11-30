import json
from pathlib import Path
from typing import Annotated, TypeVar

from agents import Agent, ModelSettings, OpenAIResponsesModel, RunConfig, Runner
from openai import AsyncOpenAI
from openai.types.shared import Reasoning
from pydantic import BaseModel, StrictInt, StringConstraints

from rag import EvidenceResult, Rubric


EVALUATION_MODEL = "gpt-6.1-terra"
MAX_ANSWER_LENGTH = 8000
Output = TypeVar("Output", bound=BaseModel)


class EvaluationRequest(BaseModel):
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ANSWER_LENGTH)]


class EvidenceNote(BaseModel):
    source_id: str
    criterion_ids: list[str]
    relevance: str


class EvidenceAnalysis(BaseModel):
    notes: list[EvidenceNote]
    limitations: str


class CriterionScore(BaseModel):
    criterion_id: str
    score: StrictInt
    observation: str
    deduction_reason: str
    answer_excerpt: str
    source_ids: list[str]


class AnswerScores(BaseModel):
    criteria: list[CriterionScore]
    strengths: list[str]


class Feedback(BaseModel):
    improvements: list[str]
    sample_answer: str
    review_note: str


class ScoredCriterion(CriterionScore):
    label: str
    max_points: int


class EvaluationResult(BaseModel):
    question_id: str
    rubric_version: str
    total_score: int
    max_score: int
    criteria: list[ScoredCriterion]
    strengths: list[str]
    evidence: EvidenceResult
    evidence_analysis: EvidenceAnalysis
    feedback: Feedback
    spoken_feedback: str


class InvalidEvaluation(ValueError):
    """An agent result conflicts with the rubric or supplied evidence."""


async def _run_agent(
    directory: Path, name: str, model: OpenAIResponsesModel, output_type: type[Output], payload: dict,
) -> Output:
    agent = Agent(
        name=name,
        instructions=(directory / f"{name}.md").read_text(encoding="utf-8"),
        model=model,
        model_settings=ModelSettings(store=False, reasoning=Reasoning(effort="low"), max_tokens=2500),
        output_type=output_type,
    )
    result = await Runner.run(
        agent, json.dumps(payload, ensure_ascii=False), max_turns=1,
        run_config=RunConfig(tracing_disabled=True),
    )
    return result.final_output_as(output_type, raise_if_incorrect_type=True)


def validate_evidence_analysis(analysis: EvidenceAnalysis, rubric: Rubric, evidence: EvidenceResult) -> set[str]:
    source_ids = {source.id for source in evidence.sources}
    rubric_ids = {criterion.id for criterion in rubric.criteria}
    selected = {note.source_id for note in analysis.notes}
    if len(selected) != len(analysis.notes) or not selected <= source_ids:
        raise InvalidEvaluation("Agent_a returned an invalid source ID")
    for note in analysis.notes:
        if not note.criterion_ids or not set(note.criterion_ids) <= rubric_ids or not note.relevance.strip():
            raise InvalidEvaluation("Agent_a returned an invalid criterion reference")
    return selected


def validate_scores(
    scores: AnswerScores, rubric: Rubric, selected_sources: set[str], answer: str,
) -> list[ScoredCriterion]:
    by_id = {item.criterion_id: item for item in scores.criteria}
    if len(by_id) != len(scores.criteria) or by_id.keys() != {item.id for item in rubric.criteria}:
        raise InvalidEvaluation("Agent_b must score every rubric criterion exactly once")
    normalized_answer = " ".join(answer.split())
    verified = []
    for criterion in rubric.criteria:
        score = by_id[criterion.id]
        if not 0 <= score.score <= criterion.points or not score.observation.strip():
            raise InvalidEvaluation("Agent_b returned an invalid criterion score")
        if score.score < criterion.points and not score.deduction_reason.strip():
            raise InvalidEvaluation("Agent_b must explain each deduction")
        if not set(score.source_ids) <= selected_sources:
            raise InvalidEvaluation("Agent_b used an unverified source")
        excerpt = " ".join(score.answer_excerpt.split())
        # An optional quote may be omitted even when the scored criteria are valid.
        verified_excerpt = score.answer_excerpt if excerpt and excerpt in normalized_answer else ""
        verified.append(ScoredCriterion(
            **score.model_dump(exclude={"answer_excerpt"}), answer_excerpt=verified_excerpt,
            label=criterion.label, max_points=criterion.points,
        ))
    return verified


def build_spoken_feedback(
    total_score: int, max_score: int, criteria: list[ScoredCriterion], feedback: Feedback,
) -> str:
    lines = [f"이번 면접 연습 점수는 {max_score}점 만점에 {total_score}점입니다."]
    priority = max(criteria, key=lambda item: item.max_points - item.score, default=None)
    if priority is not None and priority.score < priority.max_points:
        lines.append(f"우선 보완할 항목은 {priority.label}입니다.")
        lines.append(" ".join(priority.deduction_reason.split()))
    improvement = next((" ".join(item.split()) for item in feedback.improvements if item.strip()), "")
    if improvement:
        lines.append(improvement)
    return " ".join(line if line.endswith((".", "!", "?")) else f"{line}." for line in lines)


async def evaluate_interview(
    client: AsyncOpenAI, agent_dir: Path, role: str, question: str, answer: str,
    rubric: Rubric, evidence: EvidenceResult,
) -> EvaluationResult:
    model = OpenAIResponsesModel(model=EVALUATION_MODEL, openai_client=client)
    context = {"role": role, "question": question, "rubric": rubric.model_dump()}
    analysis = await _run_agent(agent_dir, "Agent_a", model, EvidenceAnalysis, {
        **context, "evidence": evidence.model_dump(mode="json"),
    })
    selected_ids = validate_evidence_analysis(analysis, rubric, evidence)
    selected = [source.model_dump(mode="json") for source in evidence.sources if source.id in selected_ids]
    grading_input = {
        **context, "answer": answer, "evidence": selected,
        "evidence_status": evidence.status, "evidence_analysis": analysis.model_dump(),
    }
    scores = await _run_agent(agent_dir, "Agent_b", model, AnswerScores, grading_input)
    verified = validate_scores(scores, rubric, selected_ids, answer)
    feedback = await _run_agent(agent_dir, "Agent_c", model, Feedback, {
        **grading_input,
        "verified_scores": [item.model_dump() for item in verified],
        "strengths": scores.strengths,
    })
    if not feedback.sample_answer.strip() or not any(item.strip() for item in feedback.improvements):
        raise InvalidEvaluation("Agent_c returned incomplete feedback")
    total_score = sum(item.score for item in verified)
    return EvaluationResult(
        question_id=rubric.question_id, rubric_version=rubric.version,
        total_score=total_score, max_score=rubric.total_points,
        criteria=verified, strengths=scores.strengths, evidence=evidence,
        evidence_analysis=analysis, feedback=feedback,
        spoken_feedback=build_spoken_feedback(total_score, rubric.total_points, verified, feedback),
    )

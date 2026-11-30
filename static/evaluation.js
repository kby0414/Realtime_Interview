const evaluationButton = document.querySelector("#evaluate-answer");
const evaluationStatus = document.querySelector("#evaluation-status");
const evaluationResult = document.querySelector("#evaluation-result");
const evaluationTitle = document.querySelector("#evaluation-title");
const evaluationAnswer = document.querySelector("#answer-draft");
const evaluationPlaybackButton = document.querySelector("#play-evaluation-feedback");
const evaluationAudioStatus = document.querySelector("#evaluation-audio-status");
const evaluationAudio = document.querySelector("#evaluation-audio");
const evaluationScript = document.querySelector("#evaluation-script");
const evaluationScriptDetails = document.querySelector("#evaluation-script-details");

let evaluationRequest;
let lastEvaluatedAnswer = "";
let feedbackPlayback;

function showEvaluationAudioStatus(message) {
  evaluationAudioStatus.textContent = message;
  evaluationAudioStatus.hidden = !message;
}

function stopEvaluationPlayback(message = "") {
  const playback = feedbackPlayback;
  feedbackPlayback = null;
  playback?.abort();
  evaluationPlaybackButton.textContent = "평가 음성 듣기";
  showEvaluationAudioStatus(message);
}

async function toggleEvaluationPlayback() {
  if (feedbackPlayback) {
    stopEvaluationPlayback("평가 음성 재생을 중지했습니다.");
    return;
  }
  const prompt = evaluationScript.textContent;
  if (evaluationResult.hidden || !prompt) return;
  const playback = new AbortController();
  feedbackPlayback = playback;
  evaluationPlaybackButton.textContent = "재생 중지";
  showEvaluationAudioStatus("평가 음성 연결을 준비하는 중입니다.");

  try {
    await applyInterviewSpeaker(evaluationAudio);
    if (playback.signal.aborted) return;
    await playRealtimeText({
      audio: evaluationAudio, prompt, signal: playback.signal, playbackName: "평가 음성",
      onStatus: showEvaluationAudioStatus,
    });
    if (feedbackPlayback === playback) {
      stopEvaluationPlayback("평가 음성 재생이 끝났습니다.");
    }
  } catch (error) {
    if (feedbackPlayback === playback) {
      stopEvaluationPlayback(error.message || "평가 음성을 재생하지 못했습니다. 다시 시도해 주세요.");
    }
  }
}

function updateAnswerEvaluation() {
  const answer = evaluationAnswer.value.trim();
  evaluationButton.disabled = Boolean(evaluationRequest) || !answer
    || answer.length > evaluationAnswer.maxLength || answer === lastEvaluatedAnswer;
  if (!evaluationRequest && answer !== lastEvaluatedAnswer) {
    stopEvaluationPlayback();
    evaluationResult.hidden = true;
    evaluationStatus.hidden = true;
  }
}

function resetAnswerEvaluation() {
  evaluationRequest?.abort();
  evaluationRequest = null;
  stopEvaluationPlayback();
  lastEvaluatedAnswer = "";
  evaluationAnswer.readOnly = false;
  evaluationStatus.hidden = true;
  evaluationResult.hidden = true;
  evaluationResult.querySelectorAll("details").forEach((details) => { details.open = false; });
  evaluationScript.textContent = "";
  updateAnswerEvaluation();
}

function sourceLink(source, label = source.title) {
  const link = elementWithText("a", label);
  link.href = source.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function renderAnswerEvaluation(result) {
  const sources = new Map(result.evidence.sources.map((source) => [source.id, source]));
  document.querySelector("#evaluation-score").textContent = `${result.total_score} / ${result.max_score}점`;
  document.querySelector("#evaluation-version").textContent = `평가 기준 버전 ${result.rubric_version}`;
  stopEvaluationPlayback();
  evaluationScriptDetails.open = false;
  evaluationScript.textContent = result.spoken_feedback;
  const criterionList = document.querySelector("#evaluation-criteria");
  criterionList.replaceChildren();
  for (const criterion of result.criteria) {
    const row = document.createElement("li");
    row.append(
      elementWithText("strong", `${criterion.label} · ${criterion.score}/${criterion.max_points}점`),
      elementWithText("p", criterion.observation),
    );
    if (criterion.deduction_reason) {
      row.append(elementWithText("p", `감점 근거 — ${criterion.deduction_reason}`));
    }
    if (criterion.answer_excerpt) {
      row.append(elementWithText("p", `답변에서 확인 — “${criterion.answer_excerpt}”`));
    }
    for (const sourceId of criterion.source_ids) {
      const source = sources.get(sourceId);
      if (source) {
        const reference = document.createElement("p");
        reference.append(sourceLink(source));
        row.append(reference);
      }
    }
    criterionList.append(row);
  }
  const strengths = result.strengths.length ? result.strengths : ["이 답변에서 확인된 강점이 없습니다."];
  document.querySelector("#evaluation-strengths").replaceChildren(
    ...strengths.map((item) => elementWithText("li", item)),
  );
  document.querySelector("#evaluation-improvements").replaceChildren(
    ...result.feedback.improvements.map((item) => elementWithText("li", item)),
  );
  document.querySelector("#evaluation-example").textContent = result.feedback.sample_answer;
  document.querySelector("#evaluation-review").textContent = result.feedback.review_note;
  const evidenceNotes = result.evidence_analysis.notes.flatMap((note) => {
    const source = sources.get(note.source_id);
    if (!source) return [];
    const item = document.createElement("li");
    item.append(sourceLink(source, `${source.title} · ${source.source}`), elementWithText("p", note.relevance));
    return [item];
  });
  document.querySelector("#evaluation-sources").replaceChildren(...evidenceNotes);
  const limitations = document.querySelector("#evaluation-limitations");
  limitations.textContent = [
    result.evidence.status === "insufficient" ? "등록된 참고 근거가 부족합니다." : "",
    result.evidence_analysis.limitations,
  ].filter(Boolean).join(" ");
  limitations.hidden = !limitations.textContent;
}

async function submitAnswerEvaluation(questionId) {
  if (evaluationButton.disabled || evaluationRequest) return;
  const answer = evaluationAnswer.value.trim();
  const request = new AbortController();
  evaluationRequest = request;
  evaluationAnswer.readOnly = true;
  evaluationButton.disabled = true;
  evaluationStatus.textContent = "평가 근거 확인과 답변 채점을 진행 중입니다.";
  evaluationStatus.hidden = false;
  evaluationResult.hidden = true;
  try {
    const response = await fetch(`/api/questions/${encodeURIComponent(questionId)}/evaluation`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answer }),
      signal: request.signal,
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      throw new Error(typeof data?.detail === "string" ? data.detail : "답변을 확인하고 다시 시도해 주세요.");
    }
    if (evaluationRequest !== request || request.signal.aborted) return;
    renderAnswerEvaluation(data);
    lastEvaluatedAnswer = answer;
    evaluationStatus.textContent = "답변 평가를 완료했습니다.";
    evaluationResult.hidden = false;
    evaluationTitle.focus();
  } catch (error) {
    if (evaluationRequest !== request || request.signal.aborted) return;
    evaluationStatus.textContent = error.message;
    lastEvaluatedAnswer = "";
  } finally {
    if (evaluationRequest === request) {
      evaluationRequest = null;
      evaluationAnswer.readOnly = false;
      evaluationButton.disabled = evaluationAnswer.value.trim() === lastEvaluatedAnswer;
    }
  }
}

evaluationAnswer.addEventListener("input", updateAnswerEvaluation);
evaluationPlaybackButton.addEventListener("click", toggleEvaluationPlayback);

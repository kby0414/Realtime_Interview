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
const practiceComparison = document.querySelector("#practice-comparison");
const practiceReference = document.querySelector("#practice-reference");
const practiceHistory = document.querySelector("#practice-history");
const practiceHistoryStatus = document.querySelector("#practice-history-status");
const practiceHistoryList = document.querySelector("#practice-history-list");
const retryPracticeHistory = document.querySelector("#retry-practice-history");
const agentPanelStatus = document.querySelector("#agent-panel-status");
const agentSteps = document.querySelectorAll("#agent-panel details");
const agentOutputs = document.querySelectorAll("#agent-panel .agent-output");
const practiceDate = new Intl.DateTimeFormat("ko-KR", { dateStyle: "medium", timeStyle: "short" });
const practiceDelta = new Intl.NumberFormat("ko-KR", { signDisplay: "exceptZero" });

let evaluationRequest;
let lastEvaluatedAnswer = "";
let feedbackPlayback;
let practiceHistoryQuestionId = "";
let practiceHistoryRequest;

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
    if (!evaluationResult.hidden) resetAgentPanel();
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
  practiceReference.onchange = null;
  evaluationScript.textContent = "";
  resetAgentPanel();
  updateAnswerEvaluation();
}

function resetAgentPanel() {
  agentPanelStatus.textContent = "답변을 평가하면 각 Agent의 결과를 볼 수 있습니다.";
  for (const step of agentSteps) step.open = false;
  for (const output of agentOutputs) output.hidden = true;
}

function sourceLink(source, label = source.title) {
  const link = elementWithText("a", label);
  link.href = source.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function formatPracticeAttempt(record) {
  return `${practiceDate.format(new Date(record.created_at))} · ${record.total_score}/${record.max_score}점`;
}

function setPracticeHistoryVisible(visible) {
  practiceHistory.hidden = !visible || !practiceHistoryQuestionId;
  if (practiceHistory.hidden) {
    practiceHistory.open = false;
    practiceHistoryRequest?.abort();
  }
}

function setPracticeHistoryQuestion(questionId) {
  if (questionId !== practiceHistoryQuestionId) {
    practiceHistoryRequest?.abort();
    practiceHistoryQuestionId = questionId;
    practiceHistory.open = false;
    practiceHistoryStatus.textContent = "";
    practiceHistoryList.replaceChildren();
    retryPracticeHistory.hidden = true;
  }
  setPracticeHistoryVisible(true);
}

async function loadPracticeHistory() {
  practiceHistoryRequest?.abort();
  if (!practiceHistory.open || practiceHistory.hidden) return;
  const request = new AbortController();
  practiceHistoryRequest = request;
  practiceHistoryStatus.textContent = "연습 기록을 불러오는 중입니다.";
  practiceHistoryList.replaceChildren();
  retryPracticeHistory.hidden = true;
  try {
    const records = await fetchQuestionData(practiceHistoryQuestionId, "history?limit=50", request.signal);
    if (request.signal.aborted) return;
    practiceHistoryStatus.textContent = records.length
      ? `최근 연습 기록 ${records.length}건`
      : "이 문항에 저장된 연습 기록이 없습니다.";
    for (const record of records) {
      const item = document.createElement("li");
      const details = document.createElement("details");
      const version = elementWithText("p", `평가 기준 버전 ${record.rubric_version}`);
      const answer = elementWithText("p", record.answer);
      version.className = "question-meta";
      answer.className = "transcript-text";
      details.append(elementWithText("summary", formatPracticeAttempt(record)), version, answer);
      item.append(details);
      practiceHistoryList.append(item);
    }
  } catch (error) {
    if (request.signal.aborted) return;
    practiceHistoryStatus.textContent = error.message || "연습 기록을 불러오지 못했습니다.";
    retryPracticeHistory.hidden = false;
  } finally {
    if (practiceHistoryRequest === request) practiceHistoryRequest = null;
  }
}

function renderPracticeComparison({ current, previous, demo }) {
  const references = [previous, demo].filter(Boolean);
  practiceComparison.open = false;
  practiceReference.replaceChildren(...references.map((record) => new Option(formatPracticeAttempt(record))));
  practiceReference.parentElement.hidden = references.length < 2;
  practiceReference.onchange = () => {
    showPracticeComparison(current, references[practiceReference.selectedIndex]);
  };
  practiceReference.onchange();
}

function showPracticeComparison(current, previous) {
  const status = document.querySelector("#practice-comparison-status");
  const answers = document.querySelector("#practice-answers");
  const scoreChanges = document.querySelector("#practice-score-changes");
  answers.hidden = !previous;
  scoreChanges.hidden = true;
  if (!previous) {
    status.textContent = "기록을 저장했습니다. 이 질문과 평가 기준으로 저장된 이전 기록이 없습니다.";
    return;
  }

  function showAttempt(prefix, record) {
    document.querySelector(`#${prefix}-attempt-meta`).textContent = formatPracticeAttempt(record);
    document.querySelector(`#${prefix}-attempt-answer`).textContent = record.answer;
  }

  showAttempt("previous", previous);
  showAttempt("current", current);
  status.textContent = `총점 ${previous.total_score} → ${current.total_score}점 `
    + `(${practiceDelta.format(current.total_score - previous.total_score)}점) · 평가 기준 ${current.rubric_version}`;
  const previousCriteria = new Map(previous.criteria.map((criterion) => [criterion.criterion_id, criterion]));
  const changes = current.criteria.flatMap((criterion) => {
    const before = previousCriteria.get(criterion.criterion_id);
    if (!before || before.max_points !== criterion.max_points) return [];
    return [elementWithText(
      "li",
      `${criterion.label} · ${before.score} → ${criterion.score} / ${criterion.max_points}점 `
        + `(${practiceDelta.format(criterion.score - before.score)}점)`,
    )];
  });
  document.querySelector("#practice-criterion-changes").replaceChildren(...changes);
  scoreChanges.hidden = !changes.length;
}

function renderAnswerEvaluation(result) {
  const sources = new Map(result.evidence.sources.map((source) => [source.id, source]));
  document.querySelector("#evaluation-score").textContent = `${result.total_score} / ${result.max_score}점`;
  document.querySelector("#evaluation-version").textContent = `평가 기준 버전 ${result.rubric_version}`;
  renderPracticeComparison(result.practice);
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
  renderAgentPanel(result, sources);
}

function renderAgentPanel(result, sources) {
  const criterionLabels = new Map(result.criteria.map((item) => [item.criterion_id, item.label]));
  const evidenceNotes = result.evidence_analysis.notes.flatMap((note) => {
    const source = sources.get(note.source_id);
    if (!source) return [];
    const item = document.createElement("li");
    item.append(sourceLink(source, `${source.title} · ${source.source}`), elementWithText("p", note.relevance));
    const related = note.criterion_ids.map((id) => criterionLabels.get(id)).filter(Boolean);
    if (related.length) item.append(elementWithText("p", `연결한 기준 · ${related.join(", ")}`));
    return [item];
  });
  document.querySelector("#evaluation-sources").replaceChildren(...evidenceNotes);
  const limitations = document.querySelector("#evaluation-limitations");
  limitations.textContent = [
    result.evidence.status === "insufficient" ? "등록된 참고 근거가 부족합니다." : "",
    result.evidence_analysis.limitations,
    evidenceNotes.length ? "" : "평가 기준에 연결된 참고 자료가 없습니다.",
  ].filter(Boolean).join(" ");
  limitations.hidden = !limitations.textContent;

  document.querySelector("#agent-criterion-scores").replaceChildren(...result.criteria.map((criterion) => {
    const item = document.createElement("li");
    item.append(elementWithText("strong", `${criterion.label} · ${criterion.score}/${criterion.max_points}점`));
    if (criterion.deduction_reason) item.append(elementWithText("p", criterion.deduction_reason));
    return item;
  }));
  document.querySelector("#agent-improvements").replaceChildren(
    ...result.feedback.improvements.map((item) => elementWithText("li", item)),
  );
  const review = document.querySelector("#evaluation-review");
  review.textContent = result.feedback.review_note;
  review.hidden = !review.textContent;
  for (const output of agentOutputs) output.hidden = false;
  agentPanelStatus.textContent = "평가가 완료됐습니다. 각 Agent를 펼쳐 결과를 확인하세요.";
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
  agentPanelStatus.textContent = "답변을 평가하고 있습니다.";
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
    evaluationStatus.textContent = "답변 평가를 완료하고 연습 기록을 저장했습니다.";
    evaluationResult.hidden = false;
    evaluationTitle.focus();
    if (practiceHistory.open) loadPracticeHistory();
  } catch (error) {
    if (evaluationRequest !== request || request.signal.aborted) return;
    evaluationStatus.textContent = error.message;
    agentPanelStatus.textContent = "평가 결과를 불러오지 못했습니다.";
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
practiceHistory.addEventListener("toggle", loadPracticeHistory);
retryPracticeHistory.addEventListener("click", loadPracticeHistory);

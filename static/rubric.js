const evaluationMaterials = document.querySelector("#evaluation-materials");
const rubricDrawer = document.querySelector("#rubric-drawer");
const openRubricButton = document.querySelector("#open-rubric");
const rubricQuestion = document.querySelector("#rubric-question");
const rubricStatus = document.querySelector("#rubric-status");
const rubricCriteria = document.querySelector("#rubric-criteria");
const retryRubric = document.querySelector("#retry-rubric");
const questionReferences = document.querySelector("#question-references");
const searchEvidenceButton = document.querySelector("#search-evidence");
const evidenceStatus = document.querySelector("#evidence-status");
const evidenceList = document.querySelector("#evidence-list");

let materialQuestionId = "";
let materialRequests = new AbortController();
let rubricRequested = false;
let evidenceRequested = false;
let rubricScrollPosition;

function setEvaluationMaterialsVisible(visible) {
  evaluationMaterials.hidden = !visible || !materialQuestionId;
  if (evaluationMaterials.hidden) {
    rubricDrawer.close();
    questionReferences.open = false;
  }
}

function setEvaluationQuestion(questionId, questionText) {
  if (questionId !== materialQuestionId) {
    materialRequests.abort();
    materialRequests = new AbortController();
    materialQuestionId = questionId;
    rubricRequested = false;
    evidenceRequested = false;
    rubricDrawer.close();
    questionReferences.open = false;
    rubricQuestion.textContent = questionText;
    rubricStatus.textContent = "";
    evidenceStatus.textContent = "";
    rubricCriteria.replaceChildren();
    evidenceList.replaceChildren();
    retryRubric.hidden = true;
    searchEvidenceButton.hidden = true;
  }
  setEvaluationMaterialsVisible(true);
}

async function fetchQuestionData(questionId, type, signal, options = {}) {
  const id = encodeURIComponent(questionId);
  const response = await fetch(`/api/questions/${id}/${type}`, { ...options, signal });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || "자료를 불러오지 못했습니다. 다시 시도해 주세요.");
  }
  return response.json();
}

function elementWithText(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

async function showRubric() {
  if (!rubricDrawer.open || rubricRequested || !materialQuestionId) return;
  rubricRequested = true;
  const { signal } = materialRequests;
  retryRubric.hidden = true;
  rubricStatus.textContent = "평가 기준을 불러오는 중입니다.";
  try {
    const rubric = await fetchQuestionData(materialQuestionId, "rubric", signal);
    if (signal.aborted) return;
    rubricStatus.textContent = `배점 합계 ${rubric.total_points}점 · 기준 버전 ${rubric.version}`;
    for (const criterion of rubric.criteria) {
      const item = document.createElement("li");
      item.append(
        elementWithText("strong", `${criterion.label} · ${criterion.points}점`),
        elementWithText("p", `만점 기준 — ${criterion.full_credit}`),
        elementWithText("p", `부분 점수 — ${criterion.partial_credit}`),
      );
      rubricCriteria.append(item);
    }
  } catch (error) {
    if (signal.aborted) return;
    rubricStatus.textContent = error.message;
    rubricRequested = false;
    retryRubric.hidden = false;
  }
}

async function showEvidence() {
  if (!questionReferences.open || evaluationMaterials.hidden || evidenceRequested) return;
  evidenceRequested = true;
  const { signal } = materialRequests;
  searchEvidenceButton.hidden = true;
  evidenceList.replaceChildren();
  evidenceStatus.textContent = "이 질문의 참고 자료를 검색하는 중입니다.";
  try {
    const result = await fetchQuestionData(materialQuestionId, "evidence", signal, { method: "POST" });
    if (signal.aborted) return;
    evidenceStatus.textContent = result.status === "available"
      ? `관련 근거 ${result.sources.length}개를 찾았습니다.`
      : `등록된 평가 근거가 부족합니다. 검색 결과 ${result.sources.length}개`;
    for (const source of result.sources) {
      const item = document.createElement("li");
      const link = elementWithText("a", source.source);
      link.href = source.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      item.append(
        elementWithText("strong", source.title),
        elementWithText("p", source.summary),
        link,
        elementWithText("p", source.section),
      );
      evidenceList.append(item);
    }
  } catch (error) {
    if (signal.aborted) return;
    evidenceStatus.textContent = error.message;
    evidenceRequested = false;
    searchEvidenceButton.hidden = false;
  }
}

openRubricButton.addEventListener("click", () => {
  rubricScrollPosition = { left: window.scrollX, top: window.scrollY };
  rubricDrawer.showModal();
  window.scrollTo(rubricScrollPosition);
  showRubric();
});
rubricDrawer.addEventListener("close", () => {
  if (!evaluationMaterials.hidden) {
    openRubricButton.focus({ preventScroll: true });
    window.scrollTo(rubricScrollPosition);
  }
});
retryRubric.addEventListener("click", showRubric);
questionReferences.addEventListener("toggle", showEvidence);
searchEvidenceButton.addEventListener("click", showEvidence);

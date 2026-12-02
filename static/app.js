const roleSelect = document.querySelector("#role");
const questionSelect = document.querySelector("#question");
const loadMessage = document.querySelector("#load-message");
const retryButton = document.querySelector("#retry");
const previewMeta = document.querySelector("#preview-meta");
const previewQuestion = document.querySelector("#preview-question");
const setupForm = document.querySelector("#interview-setup");
const setupFields = document.querySelector("#setup-fields");
const prepSelect = document.querySelector("#prep-seconds");
const prepInput = document.querySelector("#prep-custom");
const answerSelect = document.querySelector("#answer-seconds");
const answerInput = document.querySelector("#answer-custom");
const startButton = document.querySelector("#start-interview");
const timerPanel = document.querySelector("#interview-timer");
const timerPhase = document.querySelector("#timer-phase");
const realtimeStatus = document.querySelector("#realtime-status");
const questionAudio = document.querySelector("#question-audio");
const timerReadout = document.querySelector("#timer-readout");
const timerResult = document.querySelector("#timer-result");
const liveCaption = document.querySelector("#live-caption");
const micStatus = document.querySelector("#mic-status");
const captionText = document.querySelector("#caption-text");
const answerReview = document.querySelector("#answer-review");
const answerDraft = document.querySelector("#answer-draft");
const originalTranscript = document.querySelector("#original-transcript");
const reviewNotice = document.querySelector("#review-notice");
const repeatQuestionButton = document.querySelector("#repeat-question");
const beginAnswerButton = document.querySelector("#begin-answer");
const finishAnswerButton = document.querySelector("#finish-answer");
const voiceCommandButton = document.querySelector("#voice-command");
const cancelVoiceCommandButton = document.querySelector("#cancel-voice-command");
const voiceCommandStatus = document.querySelector("#voice-command-status");
const restartButton = document.querySelector("#restart-interview");
const resetButton = document.querySelector("#reset-interview");

let questions = [];
let attempt = null;
let countdownHandle;
let realtimeAbort;
let voiceCommand;

function getSelectedQuestion() {
  return questions.find(
    (item) => item.id === questionSelect.value && item.role === roleSelect.value,
  );
}

function showQuestion() {
  const question = getSelectedQuestion();
  previewMeta.hidden = !question;
  previewMeta.textContent = question ? `${question.type} · ${question.difficulty}` : "";
  previewQuestion.textContent = question
    ? question.prompt
    : "직무와 질문을 선택하면 여기에 표시됩니다.";
  startButton.disabled = !question;
  setEvaluationQuestion(question?.id ?? "", question?.prompt ?? "");
  setPracticeHistoryQuestion(question?.id ?? "");
}

function updateQuestionOptions() {
  const role = roleSelect.value;
  questionSelect.replaceChildren(
    new Option(role ? "질문을 선택하세요" : "직무를 먼저 선택하세요", ""),
  );

  for (const question of questions.filter((item) => item.role === role)) {
    questionSelect.add(new Option(question.prompt, question.id));
  }

  questionSelect.disabled = !role;
  showQuestion();
}

async function loadQuestions() {
  loadMessage.hidden = false;
  loadMessage.textContent = "질문 목록을 불러오는 중입니다.";
  retryButton.hidden = true;
  roleSelect.disabled = true;
  roleSelect.replaceChildren(new Option("직무를 선택하세요", ""));
  updateQuestionOptions();

  try {
    const response = await fetch("/api/questions");
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    questions = await response.json();
    if (questions.length === 0) {
      loadMessage.textContent = "등록된 면접 질문이 없습니다.";
      return;
    }

    const roles = new Set(questions.map((question) => question.role));
    for (const role of roles) {
      roleSelect.add(new Option(role, role));
    }
    roleSelect.disabled = false;
    loadMessage.hidden = true;
  } catch {
    loadMessage.textContent = "질문 목록을 불러오지 못했습니다.";
    retryButton.hidden = false;
  }
}

function updateCustomDuration(preset, input) {
  const useCustom = preset.value === "custom";
  input.parentElement.hidden = !useCustom;
  input.disabled = !useCustom;
}

function readDuration(preset, input) {
  const seconds = preset.value === "custom" ? input.valueAsNumber : Number(preset.value);
  if (!Number.isSafeInteger(seconds * 1000) || !Number.isInteger(seconds)) {
    input.setCustomValidity("초 단위 정수를 입력하세요.");
    input.reportValidity();
    return null;
  }
  return seconds;
}

function updateCountdown() {
  clearTimeout(countdownHandle);
  if (voiceCommand) return;
  const remaining = attempt.deadline - performance.now();
  if (remaining <= 0) {
    if (attempt.phase === "preparing") {
      beginAnswer(true);
    } else {
      finishAnswer("답변 시간이 종료되었습니다.", true);
    }
    return;
  }

  const seconds = Math.ceil(remaining / 1000);
  const minutesText = String(Math.floor(seconds / 60)).padStart(2, "0");
  const secondsText = String(seconds % 60).padStart(2, "0");
  timerReadout.textContent = `${minutesText}:${secondsText}`;
  countdownHandle = setTimeout(updateCountdown, remaining - (seconds - 1) * 1000);
}

function startPhase(phase, seconds) {
  const preparing = phase === "preparing";
  attempt.phase = phase;
  attempt.deadline = performance.now() + seconds * 1000;
  timerPhase.textContent = preparing ? "준비 시간" : "답변 시간";
  timerReadout.hidden = false;
  timerResult.hidden = true;
  beginAnswerButton.hidden = !preparing;
  finishAnswerButton.hidden = preparing;
  updateVoiceCommandControls();
  updateCountdown();
}

function updateVoiceCommandControls() {
  const preparing = attempt?.phase === "preparing";
  const answering = attempt?.phase === "answering";
  repeatQuestionButton.hidden = !preparing;
  repeatQuestionButton.disabled = Boolean(voiceCommand);
  beginAnswerButton.disabled = Boolean(voiceCommand);
  finishAnswerButton.disabled = Boolean(voiceCommand);
  voiceCommandButton.hidden = !preparing && !answering;
  voiceCommandButton.disabled = Boolean(voiceCommand && !voiceCommand.listening);
  voiceCommandButton.textContent = voiceCommand?.listening ? "명령 보내기" : "음성 명령";
  cancelVoiceCommandButton.hidden = !voiceCommand;
}

function showVoiceCommandStatus(message = "") {
  voiceCommandStatus.textContent = message;
  voiceCommandStatus.hidden = !message;
}

function clearVoiceCommand() {
  const current = voiceCommand;
  voiceCommand = null;
  current?.controller.abort();
  updateVoiceCommandControls();
  showVoiceCommandStatus();
}

async function repeatQuestion() {
  if (attempt?.phase !== "preparing" || voiceCommand) return;
  const current = attempt;
  const remaining = Math.max(0, current.deadline - performance.now());
  const playback = realtimeAbort;
  clearTimeout(countdownHandle);
  current.phase = "question-repeating";
  timerPhase.textContent = "질문 다시 듣기";
  realtimeStatus.textContent = "질문 음성을 다시 재생하는 중입니다.";
  realtimeStatus.hidden = false;
  timerReadout.hidden = true;
  beginAnswerButton.hidden = true;
  restartButton.disabled = true;
  updateVoiceCommandControls();
  showVoiceCommandStatus();
  timerPhase.focus();
  try {
    await current.realtime.playQuestion(current.question.prompt);
    if (playback.signal.aborted) return;
    realtimeStatus.textContent = "질문 음성 재생이 끝났습니다.";
    restartButton.disabled = false;
    startPhase("preparing", remaining / 1000);
  } catch (error) {
    if (!playback.signal.aborted) showRealtimeError(error);
  }
}

async function startVoiceCommand() {
  if (voiceCommand || !["preparing", "answering"].includes(attempt?.phase)) return;
  const current = attempt;
  const phase = current.phase;
  const remaining = Math.max(0, current.deadline - performance.now());
  const command = { controller: new AbortController(), listening: false };
  voiceCommand = command;
  clearTimeout(countdownHandle);
  restartButton.disabled = true;
  updateVoiceCommandControls();
  cancelVoiceCommandButton.focus();
  showVoiceCommandStatus("음성 명령용 마이크를 연결하는 중입니다.");
  if (phase === "answering") micStatus.textContent = "답변 마이크 일시 중지";

  let name;
  let message;
  let microphone;
  try {
    microphone = current.realtime.cloneCommandMicrophone();
    const recognition = recognizeVoiceCommand({
      microphone,
      signal: command.controller.signal,
      onListening: () => {
        command.listening = true;
        updateVoiceCommandControls();
        const examples = phase === "preparing" ? "질문 다시 읽어 줘 / 답변 시작할게" : "답변 끝낼게";
        showVoiceCommandStatus(`지금 말한 뒤 명령 보내기를 누르세요. (${examples})`);
        voiceCommandButton.focus();
      },
      onProcessing: () => {
        command.listening = false;
        updateVoiceCommandControls();
        cancelVoiceCommandButton.focus();
        showVoiceCommandStatus("음성 명령을 확인하는 중입니다.");
      },
    });
    command.submit = recognition.submit;
    name = await recognition.result;
    message = name ? "지금 단계에서 사용할 수 없는 음성 명령입니다." : "음성 명령을 인식하지 못했습니다.";
  } catch (error) {
    message = command.controller.signal.aborted
      ? "음성 명령을 취소했습니다."
      : error.message || "음성 명령을 처리하지 못했습니다.";
  } finally {
    microphone?.stop();
  }

  if (voiceCommand !== command || attempt !== current || current.phase !== phase) return;
  clearVoiceCommand();
  restartButton.disabled = false;
  current.deadline = performance.now() + remaining;
  if (phase === "preparing" && name === "repeat_question") {
    await repeatQuestion();
    return;
  }
  if (phase === "preparing" && name === "start_answer") {
    timerPhase.focus();
    await beginAnswer();
    return;
  }
  if (phase === "answering" && name === "finish_answer") {
    timerPhase.focus();
    await finishAnswer("음성 명령으로 답변을 종료했습니다.");
    return;
  }

  if (phase === "answering") {
    try {
      current.realtime.enableMicrophone();
      micStatus.textContent = "마이크 입력 중";
    } catch (error) {
      showRealtimeError(error);
      return;
    }
  }
  showVoiceCommandStatus(message);
  voiceCommandButton.focus();
  updateCountdown();
}

async function beginAnswer(preparationExpired = false) {
  if (voiceCommand) return;
  const moveFocus = document.activeElement === beginAnswerButton;
  const currentPlayback = realtimeAbort;
  clearTimeout(countdownHandle);
  attempt.phase = "answer-guidance";
  timerPhase.textContent = "답변 시작 안내";
  realtimeStatus.textContent = "답변 시작을 음성으로 안내하는 중입니다.";
  realtimeStatus.hidden = false;
  timerReadout.hidden = true;
  beginAnswerButton.hidden = true;
  restartButton.disabled = true;
  updateVoiceCommandControls();
  showVoiceCommandStatus();
  if (moveFocus) timerPhase.focus();

  try {
    const prompt = preparationExpired
      ? "준비 시간이 종료되었습니다. 지금부터 답변해 주세요."
      : "지금부터 답변해 주세요.";
    await attempt.realtime.playLine(prompt);
    if (realtimeAbort !== currentPlayback || currentPlayback.signal.aborted) return;
    attempt.realtime.enableMicrophone();
  } catch (error) {
    if (realtimeAbort !== currentPlayback || currentPlayback.signal.aborted) return;
    showRealtimeError(error);
    return;
  }
  liveCaption.hidden = false;
  realtimeStatus.hidden = true;
  micStatus.textContent = "마이크 입력 중";
  restartButton.disabled = false;
  startPhase("answering", attempt.answerSeconds);
}

function showAnswerReview(snapshot, notice = "") {
  attempt.phase = "finished";
  timerPhase.textContent = "답변 확인 및 수정";
  liveCaption.hidden = true;
  answerDraft.value = snapshot.draft;
  resetAnswerEvaluation();
  originalTranscript.textContent = snapshot.original || "확정된 전사가 없습니다.";
  const transcriptNotice = snapshot.incomplete
    ? "일부 자막이 확정되지 않았습니다. 수정란에서 내용을 확인해 주세요."
    : !snapshot.original ? "인식된 답변이 없습니다. 직접 입력하거나 다시 연습할 수 있습니다." : "";
  reviewNotice.textContent = [notice, transcriptNotice].filter(Boolean).join(" ");
  reviewNotice.hidden = !reviewNotice.textContent;
  answerReview.hidden = false;
  restartButton.disabled = false;
  setEvaluationMaterialsVisible(true);
  setPracticeHistoryVisible(true);
}

async function finishAnswer(message, timedOut = false) {
  if (attempt?.phase !== "answering" || voiceCommand) {
    return;
  }
  const moveFocus = document.activeElement === finishAnswerButton;
  const currentPlayback = realtimeAbort;
  clearTimeout(countdownHandle);
  attempt.phase = "transcribing";
  timerPhase.textContent = "답변 전사 마무리";
  timerReadout.hidden = true;
  finishAnswerButton.hidden = true;
  timerResult.textContent = message;
  timerResult.hidden = false;
  micStatus.textContent = "마이크 입력 종료 · 남은 자막을 확인하는 중";
  restartButton.disabled = true;
  updateVoiceCommandControls();
  showVoiceCommandStatus();
  if (moveFocus) timerPhase.focus();

  const snapshot = await attempt.realtime.finishTranscription();
  if (realtimeAbort !== currentPlayback || currentPlayback.signal.aborted) return;
  let notice = "";
  if (timedOut) {
    attempt.phase = "end-guidance";
    liveCaption.hidden = true;
    timerPhase.textContent = "답변 종료 안내";
    realtimeStatus.textContent = "시간 초과를 음성으로 안내하는 중입니다.";
    realtimeStatus.hidden = false;
    try {
      await attempt.realtime.playLine("답변 시간이 종료되었습니다. 변환된 답변 내용을 확인해 주세요.");
    } catch {
      notice = "종료 음성 안내를 재생하지 못했습니다. 아래에서 답변을 확인해 주세요.";
    }
    if (realtimeAbort !== currentPlayback || currentPlayback.signal.aborted) return;
    realtimeStatus.hidden = true;
  }
  currentPlayback.abort();
  showAnswerReview(snapshot, notice);
  if (document.activeElement === timerPhase) answerDraft.focus();
}

function showRealtimeError(error) {
  if (attempt.phase === "end-guidance") return;
  const wasAnswering = attempt.phase === "answering";
  clearTimeout(countdownHandle);
  realtimeAbort?.abort();
  clearVoiceCommand();
  timerReadout.hidden = true;
  realtimeStatus.hidden = true;
  beginAnswerButton.hidden = true;
  finishAnswerButton.hidden = true;
  if (wasAnswering) {
    showAnswerReview(attempt.transcript, "음성 연결이 끊겼습니다. 수신한 자막을 확인하고 수정할 수 있습니다.");
  } else {
    attempt.phase = "error";
    timerPhase.textContent = "음성 연결을 시작하지 못했습니다";
    timerResult.textContent = error.message || "다시 시작해 주세요.";
    timerResult.hidden = false;
    restartButton.disabled = false;
  }
  updateVoiceCommandControls();
}

async function restartInterview() {
  if (voiceCommand || attempt?.phase === "question-playing") return;

  clearTimeout(countdownHandle);
  realtimeAbort?.abort();
  const playback = new AbortController();
  realtimeAbort = playback;
  attempt.phase = "question-playing";
  updateVoiceCommandControls();
  showVoiceCommandStatus();
  setEvaluationMaterialsVisible(false);
  setPracticeHistoryVisible(false);
  attempt.transcript = { original: "", draft: "", incomplete: false };
  timerPhase.textContent = "질문 음성";
  realtimeStatus.textContent = "마이크 접근을 확인하는 중입니다.";
  realtimeStatus.hidden = false;
  timerReadout.hidden = true;
  timerResult.hidden = true;
  beginAnswerButton.hidden = true;
  finishAnswerButton.hidden = true;
  liveCaption.hidden = true;
  answerReview.hidden = true;
  captionText.textContent = "말하면 여기에 자막이 표시됩니다.";
  answerDraft.value = "";
  resetAnswerEvaluation();
  originalTranscript.textContent = "";
  restartButton.disabled = true;
  timerPhase.focus();

  let microphone;
  try {
    if (!window.RTCPeerConnection) throw new Error("이 브라우저에서 WebRTC를 사용할 수 없습니다.");
    const stream = await requestMicrophone();
    microphone = stream.getAudioTracks()[0];
    if (!microphone) throw new Error("사용할 수 있는 마이크가 없습니다.");
    microphone.enabled = false;
    if (playback.signal.aborted) {
      microphone.stop();
      return;
    }
    await applyInterviewSpeaker(questionAudio);
    if (playback.signal.aborted) {
      microphone.stop();
      return;
    }
    realtimeStatus.textContent = "Realtime에 연결하는 중입니다.";
    const realtime = await playRealtimeText({
      audio: questionAudio,
      microphone,
      prompt: attempt.question.prompt,
      signal: playback.signal,
      onStatus: (message) => { realtimeStatus.textContent = message; },
      onTranscript: (snapshot) => {
        attempt.transcript = snapshot;
        captionText.textContent = snapshot.draft || "말하면 여기에 자막이 표시됩니다.";
      },
      onFailure: showRealtimeError,
    });
    if (playback.signal.aborted) return;
    attempt.realtime = realtime;
    realtimeStatus.textContent = "질문 음성 재생이 끝났습니다.";
    if (attempt.prepSeconds === 0) {
      await beginAnswer();
    } else {
      startPhase("preparing", attempt.prepSeconds);
    }
  } catch (error) {
    microphone?.stop();
    if (playback.signal.aborted) return;
    showRealtimeError(error);
  } finally {
    if (realtimeAbort === playback) {
      restartButton.disabled = false;
    }
  }
}

function startInterview(event) {
  event.preventDefault();
  const question = getSelectedQuestion();
  if (attempt || !question) {
    return;
  }
  const prepSeconds = readDuration(prepSelect, prepInput);
  const answerSeconds = readDuration(answerSelect, answerInput);
  if (prepSeconds === null || answerSeconds === null) {
    return;
  }

  attempt = { question, prepSeconds, answerSeconds };
  setupFields.disabled = true;
  timerPanel.hidden = false;
  restartInterview();
}

function resetInterview() {
  clearTimeout(countdownHandle);
  realtimeAbort?.abort();
  realtimeAbort = null;
  resetAnswerEvaluation();
  attempt = null;
  clearVoiceCommand();
  timerPanel.hidden = true;
  setupFields.disabled = false;
  setEvaluationMaterialsVisible(true);
  setPracticeHistoryVisible(true);
  startButton.focus();
}

roleSelect.addEventListener("change", updateQuestionOptions);
questionSelect.addEventListener("change", showQuestion);
retryButton.addEventListener("click", loadQuestions);

for (const [preset, input] of [[prepSelect, prepInput], [answerSelect, answerInput]]) {
  preset.addEventListener("change", () => updateCustomDuration(preset, input));
  input.addEventListener("input", () => input.setCustomValidity(""));
  updateCustomDuration(preset, input);
}
setupForm.addEventListener("submit", startInterview);
repeatQuestionButton.addEventListener("click", repeatQuestion);
beginAnswerButton.addEventListener("click", () => {
  if (attempt?.phase === "preparing") {
    beginAnswer();
  }
});
finishAnswerButton.addEventListener("click", () => finishAnswer("답변을 종료했습니다."));
voiceCommandButton.addEventListener("click", () => {
  if (voiceCommand) voiceCommand.submit?.();
  else startVoiceCommand();
});
cancelVoiceCommandButton.addEventListener("click", () => voiceCommand?.controller.abort());
evaluationButton.addEventListener("click", () => {
  if (attempt?.phase === "finished") submitAnswerEvaluation(attempt.question.id);
});
restartButton.addEventListener("click", restartInterview);
resetButton.addEventListener("click", resetInterview);
window.addEventListener("pagehide", () => {
  if (attempt) resetInterview();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && (attempt?.phase === "preparing" || attempt?.phase === "answering")) {
    updateCountdown();
  }
});

loadQuestions();

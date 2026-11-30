async function exchangeRealtimeSdp(connection, signal, path = "/api/realtime/session") {
  const offer = await connection.createOffer();
  await connection.setLocalDescription(offer);
  const answer = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/sdp" },
    body: connection.localDescription.sdp,
    signal,
  });
  if (!answer.ok) {
    const error = await answer.json().catch(() => null);
    throw new Error(error?.detail || "Realtime에 연결하지 못했습니다.");
  }
  const sdp = await answer.text();
  if (!signal.aborted && connection.signalingState !== "closed") {
    await connection.setRemoteDescription({ type: "answer", sdp });
  }
}

function createTranscriptBuffer() {
  const segments = new Map();
  const seenDeltas = new Set();

  return {
    add(event) {
      if (!event.item_id) return;
      if (!segments.has(event.item_id)) {
        segments.set(event.item_id, { partial: "", final: null, failed: false });
      }
      const segment = segments.get(event.item_id);
      switch (event.type) {
        case "conversation.item.input_audio_transcription.delta":
          if (segment.final === null && !segment.failed && !seenDeltas.has(event.event_id)) {
            segment.partial += event.delta;
            if (event.event_id) seenDeltas.add(event.event_id);
          }
          break;
        case "conversation.item.input_audio_transcription.completed":
          segment.final = event.transcript;
          segment.partial = "";
          segment.failed = false;
          break;
        case "conversation.item.input_audio_transcription.failed":
          if (segment.final === null) segment.failed = true;
          break;
      }
    },
    snapshot() {
      const items = [...segments.values()];
      const join = (getText) => items.map(getText).map((text) => text.trim()).filter(Boolean).join("\n");
      return {
        original: join((item) => item.final ?? ""),
        draft: join((item) => item.final ?? item.partial),
        incomplete: items.some((item) => item.final === null),
        pending: items.some((item) => item.final === null && !item.failed),
      };
    },
  };
}

function playRealtimeText({
  audio, microphone = null, prompt, signal, playbackName = "질문 음성",
  onStatus, onTranscript, onFailure,
}) {
  return new Promise((resolve, reject) => {
    const connection = new RTCPeerConnection();
    connection.addTransceiver(microphone ?? "audio", { direction: microphone ? "sendrecv" : "recvonly" });
    const events = connection.createDataChannel("oai-events");
    const timeout = setTimeout(
      () => fail(new Error(`${playbackName} 연결 또는 재생 시간이 초과되었습니다.`)),
      60_000,
    );
    let closed = false;
    let requested = false;
    let spokenLine;
    let playback;
    let initialLineComplete = false;
    let captureStarted = false;
    let speaking = false;
    let graceEnded = false;
    let finishPromise;
    let resolveFinish;
    let graceTimer;
    let finalTimer;
    let manualCommitId;
    const transcript = createTranscriptBuffer();

    function close() {
      if (closed) return;
      closed = true;
      clearTimeout(timeout);
      clearTimeout(spokenLine?.timeout);
      clearTimeout(graceTimer);
      clearTimeout(finalTimer);
      signal.removeEventListener("abort", cancel);
      microphone?.stop();
      events.close();
      connection.close();
      audio.pause();
      audio.srcObject = null;
    }

    function fail(error) {
      if (closed) return;
      const activeLine = spokenLine;
      const finishing = resolveFinish;
      close();
      if (activeLine) {
        activeLine.reject(error);
      } else if (finishing) {
        finishing({ ...transcript.snapshot(), incomplete: true });
      } else if (initialLineComplete) {
        onFailure?.(error);
      } else {
        reject(error);
      }
    }

    function cancel() {
      if (closed) return;
      const error = new DOMException("면접 연습이 취소되었습니다.", "AbortError");
      close();
      spokenLine?.reject(error);
      if (resolveFinish) resolveFinish(transcript.snapshot());
      if (!initialLineComplete) reject(error);
    }

    function playLine(text, onPlaying) {
      if (closed || events.readyState !== "open") {
        return Promise.reject(new Error("Realtime 음성 연결을 사용할 수 없습니다."));
      }
      if (spokenLine) return Promise.reject(new Error("다른 음성이 재생 중입니다."));
      return new Promise((resolveLine, rejectLine) => {
        spokenLine = {
          resolve: resolveLine, reject: rejectLine, onPlaying,
          timeout: setTimeout(() => fail(new Error("음성 재생 시간이 초과되었습니다.")), 45_000),
        };
        try {
          events.send(JSON.stringify({
            type: "response.create",
            response: {
              conversation: "none",
              output_modalities: ["audio"],
              instructions: "사용자 메시지는 그대로 낭독할 한국어 면접 문장입니다. "
                + "문장만 처음부터 끝까지 그대로 읽으세요. "
                + "같은 뜻이어도 다른 단어로 바꾸지 마세요. 조사와 어미도 원문대로 읽으세요. "
                + "인사, 소개, 답변, 설명, 번역, 추가 질문을 절대로 하지 마세요.",
              input: [{
                type: "message",
                role: "user",
                content: [{ type: "input_text", text }],
              }],
            },
          }));
        } catch (error) {
          fail(error);
        }
      });
    }

    async function playQuestion(text, onPlaying) {
      const sentences = typeof Intl.Segmenter === "function"
        ? [...new Intl.Segmenter("ko", { granularity: "sentence" }).segment(text)]
          .map(({ segment }) => segment.trim()).filter(Boolean)
        : [text];
      // Read the scenario and the question separately so neither is skipped.
      for (const sentence of sentences) {
        await playLine(sentence, onPlaying);
      }
    }

    function enableMicrophone() {
      if (closed || microphone?.readyState !== "live") {
        throw new Error("마이크 입력을 시작할 수 없습니다.");
      }
      captureStarted = true;
      microphone.enabled = true;
    }

    function cloneCommandMicrophone() {
      if (closed || microphone?.readyState !== "live") {
        throw new Error("음성 명령에 사용할 마이크가 없습니다.");
      }
      microphone.enabled = false;
      const commandMicrophone = microphone.clone();
      commandMicrophone.enabled = false;
      return commandMicrophone;
    }

    function finish(snapshot) {
      const complete = resolveFinish;
      resolveFinish = null;
      captureStarted = false;
      clearTimeout(graceTimer);
      clearTimeout(finalTimer);
      microphone.stop();
      complete(snapshot);
    }

    function finishIfReady() {
      if (!resolveFinish || !graceEnded || speaking) return;
      const snapshot = transcript.snapshot();
      if (!snapshot.pending) finish(snapshot);
    }

    function finishTranscription() {
      if (closed) return Promise.resolve(transcript.snapshot());
      if (finishPromise) return finishPromise;
      microphone.enabled = false;
      finishPromise = new Promise((resolveAnswer) => {
        resolveFinish = resolveAnswer;
        // Let server VAD finalize trailing audio before committing a still-open turn.
        graceTimer = setTimeout(() => {
          graceEnded = true;
          if (speaking && events.readyState === "open") {
            manualCommitId = crypto.randomUUID();
            try {
              events.send(JSON.stringify({
                type: "input_audio_buffer.commit", event_id: manualCommitId,
              }));
            } catch (error) {
              fail(error);
              return;
            }
          }
          finishIfReady();
        }, 900);
        finalTimer = setTimeout(() => finish(transcript.snapshot()), 8000);
      });
      return finishPromise;
    }

    signal.addEventListener("abort", cancel, { once: true });
    if (signal.aborted) {
      cancel();
      return;
    }

    connection.addEventListener("connectionstatechange", () => {
      if (connection.connectionState === "failed") {
        fail(new Error("Realtime 음성 연결이 끊어졌습니다."));
      }
    });
    microphone?.addEventListener("ended", () => fail(new Error("마이크 입력이 끊어졌습니다.")));
    connection.addEventListener("track", ({ track, streams }) => {
      if (closed || track.kind !== "audio") return;
      audio.srcObject = streams[0] ?? new MediaStream([track]);
      playback = audio.play();
      playback.catch(() => {
        fail(new Error("브라우저에서 음성을 재생하지 못했습니다. 소리 재생 설정을 확인해 주세요."));
      });
    });
    events.addEventListener("close", () => fail(new Error("Realtime 연결이 종료되었습니다.")));
    events.addEventListener("error", () => fail(new Error("Realtime 이벤트 연결에 문제가 발생했습니다.")));

    events.addEventListener("message", async ({ data }) => {
      if (closed) return;
      try {
        const event = JSON.parse(data);
        if (event.type === "session.created" && !requested) {
          requested = true;
          onStatus(`Realtime에 연결되었습니다. ${playbackName}을 준비하는 중입니다.`);
          const playInitial = microphone ? playQuestion : playLine;
          playInitial(prompt, () => onStatus(`${playbackName}을 재생하는 중입니다.`)).then(() => {
            if (!closed) {
              initialLineComplete = true;
              clearTimeout(timeout);
              resolve({ playLine, playQuestion, enableMicrophone, cloneCommandMicrophone, finishTranscription });
            }
          }, reject);
        } else if (spokenLine && event.type === "response.created") {
          spokenLine.id = event.response.id;
        } else if (spokenLine && event.type === "output_audio_buffer.started"
            && event.response_id === spokenLine.id) {
          spokenLine.started = true;
          spokenLine.onPlaying?.();
        } else if (spokenLine && event.type === "response.done"
            && event.response.id === spokenLine.id) {
          if (event.response.status !== "completed") {
            fail(new Error("안내 음성 생성이 완료되지 않았습니다."));
          } else {
            spokenLine.completed = true;
          }
        } else if (spokenLine && event.type === "output_audio_buffer.stopped"
            && event.response_id === spokenLine.id) {
          const line = spokenLine;
          if (!line.completed || !line.started || !playback) {
            fail(new Error("안내 음성 재생을 확인하지 못했습니다."));
            return;
          }
          await playback;
          if (!closed && spokenLine === line) {
            clearTimeout(line.timeout);
            spokenLine = null;
            line.resolve();
          }
        } else if (captureStarted && (
          event.type === "input_audio_buffer.speech_started"
          || event.type === "input_audio_buffer.speech_stopped"
          || event.type === "input_audio_buffer.committed"
          || event.type.startsWith("conversation.item.input_audio_transcription.")
        )) {
          if (event.type === "input_audio_buffer.speech_started") speaking = true;
          if (event.type === "input_audio_buffer.speech_stopped"
              || event.type === "input_audio_buffer.committed") speaking = false;
          transcript.add(event);
          onTranscript(transcript.snapshot());
          finishIfReady();
        } else if (event.type === "error") {
          if (manualCommitId && event.error?.event_id === manualCommitId) return;
          fail(new Error("Realtime에서 음성을 처리하지 못했습니다."));
        }
      } catch (error) {
        fail(error);
      }
    });

    exchangeRealtimeSdp(connection, signal).catch(fail);
  });
}

function readVoiceCommand(response) {
  const calls = response.output.filter((item) => item.type === "function_call");
  if (calls.length !== 1 || calls[0].status !== "completed") return null;
  try {
    const args = JSON.parse(calls[0].arguments);
    return args && !Array.isArray(args) && typeof args === "object"
      && Object.keys(args).length === 0 ? calls[0].name : null;
  } catch {
    return null;
  }
}

function recognizeVoiceCommand({ microphone, signal, onListening, onProcessing }) {
  const connection = new RTCPeerConnection();
  const events = connection.createDataChannel("oai-events");
  connection.addTransceiver(microphone, { direction: "sendrecv" });
  let submit;

  const result = new Promise((resolve, reject) => {
    let state = "connecting";
    let responseId;
    let timer;

    function settle(error, command = null) {
      if (state === "closed") return;
      state = "closed";
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      microphone.stop();
      events.close();
      connection.close();
      if (error) reject(error);
      else resolve(command);
    }

    function abort() {
      settle(signal.reason);
    }

    function fail() {
      settle(new Error("음성 명령 연결이 끊겼습니다. 다시 시도해 주세요."));
    }

    function send(type) {
      try {
        events.send(JSON.stringify({ type }));
      } catch {
        fail();
      }
    }

    submit = () => {
      if (state !== "listening") return;
      state = "committing";
      microphone.enabled = false;
      onProcessing();
      clearTimeout(timer);
      // Give the last RTP audio packets time to reach the server before committing.
      timer = setTimeout(() => {
        timer = setTimeout(
          () => settle(new Error("음성 명령 응답 시간이 초과되었습니다.")), 15_000,
        );
        send("input_audio_buffer.commit");
      }, 300);
    };

    if (signal.aborted) {
      abort();
      return;
    }
    signal.addEventListener("abort", abort, { once: true });
    timer = setTimeout(() => settle(new Error("음성 명령 연결 시간이 초과되었습니다.")), 20_000);
    events.addEventListener("close", fail);
    events.addEventListener("error", fail);
    microphone.addEventListener("ended", fail);
    connection.addEventListener("connectionstatechange", () => {
      if (connection.connectionState === "failed") fail();
    });
    events.addEventListener("message", ({ data }) => {
      try {
        const event = JSON.parse(data);
        if (event.type === "session.created" && state === "connecting") {
          state = "listening";
          clearTimeout(timer);
          microphone.enabled = true;
          timer = setTimeout(submit, 7000);
          onListening();
        } else if (event.type === "input_audio_buffer.committed" && state === "committing") {
          state = "processing";
          send("response.create");
        } else if (event.type === "response.created" && state === "processing") {
          responseId = event.response.id;
        } else if (event.type === "response.done" && state === "processing"
            && event.response.id === responseId) {
          if (event.response.status === "completed") settle(null, readVoiceCommand(event.response));
          else settle(new Error("음성 명령을 처리하지 못했습니다."));
        } else if (event.type === "error") {
          if (event.error?.code === "input_audio_buffer_commit_empty") settle(null);
          else settle(new Error("Realtime에서 음성 명령을 처리하지 못했습니다."));
        }
      } catch (error) {
        settle(error);
      }
    });
    exchangeRealtimeSdp(connection, signal, "/api/realtime/session?mode=command").catch(settle);
  });

  return { result, submit };
}

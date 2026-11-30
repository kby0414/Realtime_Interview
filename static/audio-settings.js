const speakerDialog = document.querySelector("#speaker-settings");
const micDialog = document.querySelector("#microphone-settings");
const speakerDevice = document.querySelector("#speaker-device");
const micDevice = document.querySelector("#microphone-device");
const speakerSettingsStatus = document.querySelector("#speaker-settings-status");
const micSettingsStatus = document.querySelector("#microphone-settings-status");
const chooseSpeakerButton = document.querySelector("#choose-speaker");
const speakerTestButton = document.querySelector("#test-speaker");
const micTestButton = document.querySelector("#test-microphone");
const micLevel = document.querySelector("#microphone-test-level");
const testAudio = new Audio();
const supportsSpeakerSelection = typeof testAudio.setSinkId === "function";
const settingsKey = "realtime-interview.audio";

let audioDevices = { speaker: "", microphone: "" };
let chosenSpeaker;
let speakerTest;
let micTest;

try {
  const saved = JSON.parse(localStorage.getItem(settingsKey));
  for (const kind of Object.keys(audioDevices)) {
    if (typeof saved?.[kind] === "string") audioDevices[kind] = saved[kind];
  }
} catch {
  // Device selection still works for the current page when storage is unavailable.
}

function saveAudioDevice(kind, id) {
  audioDevices[kind] = id;
  try {
    localStorage.setItem(settingsKey, JSON.stringify(audioDevices));
  } catch {
    // Keep the selection in memory for this page.
  }
}

async function refreshDeviceList(select, kind, selectedId, defaultLabel, additionalDevice) {
  const devices = await navigator.mediaDevices?.enumerateDevices?.() ?? [];
  const matching = new Map(devices
    .filter((device) => device.kind === kind && device.deviceId && device.deviceId !== "default")
    .map((device) => [device.deviceId, device.label]));
  if (additionalDevice?.deviceId) matching.set(additionalDevice.deviceId, additionalDevice.label);

  select.replaceChildren(new Option(defaultLabel, ""));
  let index = 0;
  for (const [id, label] of matching) {
    select.add(new Option(label || `오디오 장치 ${++index}`, id));
  }
  if (selectedId && !matching.has(selectedId)) {
    select.add(new Option("이전에 선택한 장치 (현재 목록에 없음)", selectedId));
  }
  select.value = selectedId;
}

async function setAudioSink(audio, deviceId) {
  if (typeof audio.setSinkId !== "function") {
    if (deviceId) throw new Error("이 브라우저에서는 시스템 기본 스피커를 사용해 주세요.");
    return;
  }
  if (audio.sinkId !== deviceId) await audio.setSinkId(deviceId);
}

async function applyInterviewSpeaker(audio) {
  if (!supportsSpeakerSelection) return;
  try {
    await setAudioSink(audio, audioDevices.speaker);
  } catch {
    throw new Error("선택한 스피커를 사용할 수 없습니다. 스피커 설정에서 출력 장치를 다시 선택해 주세요.");
  }
}

async function requestMicrophone(deviceId = audioDevices.microphone) {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("이 브라우저에서 마이크를 사용할 수 없습니다.");
  }
  const audio = { echoCancellation: true, noiseSuppression: true };
  if (deviceId) audio.deviceId = { exact: deviceId };
  try {
    return await navigator.mediaDevices.getUserMedia({ audio, video: false });
  } catch (error) {
    if (error.name === "NotAllowedError") {
      throw new Error("브라우저에서 이 사이트의 마이크 접근을 허용해 주세요.");
    }
    throw new Error("마이크를 열 수 없습니다. 마이크 설정에서 입력 장치를 확인해 주세요.");
  }
}

async function refreshSpeakers() {
  await refreshDeviceList(speakerDevice, "audiooutput", audioDevices.speaker, "시스템 기본 스피커", chosenSpeaker);
}

async function refreshMicrophones() {
  await refreshDeviceList(micDevice, "audioinput", audioDevices.microphone, "시스템 기본 마이크");
}

function stopSpeakerTest() {
  if (!speakerTest) return;
  const context = speakerTest;
  speakerTest = null;
  testAudio.pause();
  testAudio.srcObject = null;
  context.close().catch(() => {});
  speakerTestButton.disabled = false;
}

async function playSpeakerTest() {
  stopSpeakerTest();
  try {
    const context = new AudioContext();
    speakerTest = context;
    speakerTestButton.disabled = true;
    await context.resume();
    await setAudioSink(testAudio, speakerDevice.value);
    if (speakerTest !== context) return;
    const destination = context.createMediaStreamDestination();
    const oscillator = context.createOscillator();
    const envelope = context.createGain();
    oscillator.frequency.value = 523.25;
    oscillator.connect(envelope).connect(destination);
    const now = context.currentTime;
    envelope.gain.setValueAtTime(0, now);
    envelope.gain.linearRampToValueAtTime(0.08, now + 0.03);
    envelope.gain.setValueAtTime(0.08, now + 0.35);
    envelope.gain.linearRampToValueAtTime(0, now + 0.45);
    testAudio.srcObject = destination.stream;
    oscillator.addEventListener("ended", () => {
      if (speakerTest !== context) return;
      speakerSettingsStatus.textContent = "테스트 소리 재생을 마쳤습니다.";
      stopSpeakerTest();
    }, { once: true });
    const playback = testAudio.play();
    oscillator.start();
    oscillator.stop(now + 0.5);
    await playback;
    if (speakerTest === context) speakerSettingsStatus.textContent = "테스트 소리 재생 중";
  } catch {
    if (speakerDialog.open) speakerSettingsStatus.textContent = "테스트 소리를 재생하지 못했습니다.";
    stopSpeakerTest();
  }
}

function stopMicrophoneTest() {
  if (!micTest) return;
  const test = micTest;
  micTest = null;
  cancelAnimationFrame(test.frame);
  test.stream?.getTracks().forEach((track) => track.stop());
  test.context?.close().catch(() => {});
  micLevel.value = 0;
  micTestButton.textContent = "마이크 테스트";
}

async function toggleMicrophoneTest() {
  if (micTest) {
    stopMicrophoneTest();
    micSettingsStatus.textContent = "마이크 테스트를 종료했습니다.";
    return;
  }
  const test = {};
  micTest = test;
  micTestButton.textContent = "테스트 종료";
  micSettingsStatus.textContent = "마이크 접근을 확인하는 중입니다.";
  try {
    const stream = await requestMicrophone(micDevice.value);
    if (micTest !== test) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    test.stream = stream;
    test.context = new AudioContext();
    const analyser = test.context.createAnalyser();
    test.context.createMediaStreamSource(stream).connect(analyser);
    await test.context.resume();
    if (micTest !== test) return;
    const samples = new Float32Array(analyser.fftSize);
    function updateLevel() {
      if (micTest !== test) return;
      analyser.getFloatTimeDomainData(samples);
      const power = samples.reduce((sum, sample) => sum + sample * sample, 0) / samples.length;
      micLevel.value = Math.min(1, Math.sqrt(power) * 4);
      test.frame = requestAnimationFrame(updateLevel);
    }
    updateLevel();
    micSettingsStatus.textContent = "말하면 입력 수준이 움직입니다.";
    refreshMicrophones().catch(() => {});
  } catch (error) {
    if (micTest !== test) return;
    stopMicrophoneTest();
    micSettingsStatus.textContent = error.message;
  }
}

document.querySelector("#open-speaker-settings").addEventListener("click", async () => {
  speakerDialog.showModal();
  speakerDevice.disabled = !supportsSpeakerSelection;
  chooseSpeakerButton.hidden = !supportsSpeakerSelection || !navigator.mediaDevices?.selectAudioOutput;
  speakerSettingsStatus.textContent = supportsSpeakerSelection
    ? "목록에서 이 브라우저에 허용된 출력 장치를 선택할 수 있습니다."
    : "이 브라우저에서는 Windows의 기본 출력 장치를 사용합니다.";
  try {
    if (supportsSpeakerSelection) await refreshSpeakers();
  } catch {
    speakerSettingsStatus.textContent = "출력 장치 목록을 불러오지 못했습니다.";
  }
});
speakerDevice.addEventListener("change", async () => {
  stopSpeakerTest();
  const id = speakerDevice.value;
  try {
    await setAudioSink(testAudio, id);
    if (speakerDevice.value !== id) return;
    saveAudioDevice("speaker", id);
    speakerSettingsStatus.textContent = "출력 장치를 적용했습니다.";
  } catch {
    speakerDevice.value = audioDevices.speaker;
    speakerSettingsStatus.textContent = "출력 장치를 사용할 수 없습니다. 기본 스피커나 다른 장치를 선택해 주세요.";
  }
});
chooseSpeakerButton.addEventListener("click", async () => {
  stopSpeakerTest();
  try {
    const device = await navigator.mediaDevices.selectAudioOutput();
    await setAudioSink(testAudio, device.deviceId);
    chosenSpeaker = device;
    saveAudioDevice("speaker", device.deviceId);
    await refreshSpeakers();
    speakerSettingsStatus.textContent = "출력 장치를 적용했습니다.";
  } catch {
    speakerSettingsStatus.textContent = "출력 장치를 선택하지 못했습니다.";
  }
});
speakerTestButton.addEventListener("click", playSpeakerTest);
speakerDialog.addEventListener("close", stopSpeakerTest);

document.querySelector("#open-microphone-settings").addEventListener("click", async () => {
  micDialog.showModal();
  micSettingsStatus.textContent = "장치 목록이 비어 있으면 마이크 테스트에서 접근을 허용해 주세요.";
  try {
    await refreshMicrophones();
  } catch {
    micSettingsStatus.textContent = "입력 장치 목록을 불러오지 못했습니다.";
  }
});
micDevice.addEventListener("change", () => {
  stopMicrophoneTest();
  saveAudioDevice("microphone", micDevice.value);
  micSettingsStatus.textContent = "입력 장치를 선택했습니다. 마이크 테스트로 확인할 수 있습니다.";
});
micTestButton.addEventListener("click", toggleMicrophoneTest);
micDialog.addEventListener("close", stopMicrophoneTest);
window.addEventListener("pagehide", () => {
  stopSpeakerTest();
  stopMicrophoneTest();
});

type VoiceEvent = { type: string; [key: string]: unknown };
type InputState = "collecting" | "waiting" | "listening";

const INPUT_STATES = new Set<InputState>([
  "collecting",
  "waiting",
  "listening",
]);

function parseInputState(value: unknown): InputState | null {
  return typeof value === "string" && INPUT_STATES.has(value as InputState)
    ? (value as InputState)
    : null;
}

export class VoiceClient {
  context: AudioContext | null = null;
  stream: MediaStream | null = null;
  recorder: AudioWorkletNode | null = null;
  socket: WebSocket | null = null;
  muted = false;
  closed = false;
  generation = -1;
  active = false;
  playing = new Set<AudioBufferSourceNode>();
  nextAudio = 0;
  phraseEnds = new Map<string, number>();
  timers = new Set<ReturnType<typeof setTimeout>>();
  blocked = false;
  speaking = false;
  inputState: InputState = "listening";
  voiced = 0;
  quiet = 0;
  lastSpeechEnd: number | null = null;
  firstAudio = true;
  lastQueueMetric = -Infinity;
  retries = 0;
  onEvent: (event: VoiceEvent) => void;
  onLevel: (level: number) => void;

  constructor(
    onEvent: (event: VoiceEvent) => void,
    onLevel: (level: number) => void,
  ) {
    this.onEvent = onEvent;
    this.onLevel = onLevel;
  }
  async prepare() {
    if (!navigator.mediaDevices?.getUserMedia)
      throw new Error(
        "Microphone access requires HTTPS or localhost. Open the secure interview link.",
      );
    this.context = new AudioContext();
    await this.context.resume();
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      if (this.closed) {
        this.stream.getTracks().forEach((t) => t.stop());
        return;
      }
      await this.context.audioWorklet.addModule("/pcm-worklet.js");
      this.recorder = new AudioWorkletNode(this.context, "hirerin-pcm");
      this.recorder.port.onmessage = ({ data }: { data: Float32Array }) =>
        this.frame(data);
      const source = this.context.createMediaStreamSource(this.stream),
        silent = this.context.createGain();
      silent.gain.value = 0;
      source
        .connect(this.recorder)
        .connect(silent)
        .connect(this.context.destination);
    } catch (e) {
      this.dispose();
      if ((e as DOMException).name === "NotAllowedError")
        throw new Error(
          "Microphone permission was denied. Allow microphone access in your browser’s site settings, then check again.",
        );
      if ((e as DOMException).name === "NotFoundError")
        throw new Error(
          "No microphone was found. Connect one and check again.",
        );
      throw e;
    }
  }
  setMuted(muted: boolean) {
    this.muted = muted;
    this.send({ type: "microphone", muted });
  }
  testSpeaker() {
    if (!this.context) return;
    void this.context.resume();
    const tone = this.context.createOscillator(),
      gain = this.context.createGain();
    tone.frequency.value = 520;
    gain.gain.setValueAtTime(0.08, this.context.currentTime);
    gain.gain.exponentialRampToValueAtTime(
      0.001,
      this.context.currentTime + 0.35,
    );
    tone.connect(gain).connect(this.context.destination);
    tone.start();
    tone.stop(this.context.currentTime + 0.35);
  }
  frame(samples: Float32Array) {
    if (this.closed) return;
    let energy = 0;
    for (const value of samples) energy += value * value;
    const rms = Math.sqrt(energy / samples.length);
    if (!this.active) this.onLevel(Math.min(1, rms * 8));
    if (!this.active || this.socket?.readyState !== WebSocket.OPEN) return;
    if (this.socket.bufferedAmount > 64000) {
      this.onEvent({
        type: "error",
        message:
          "Your connection is falling behind. Reconnecting; please repeat any unfinished answer.",
      });
      this.socket.close();
      return;
    }
    if (!this.muted && rms > 0.018) {
      this.quiet = 0;
      this.voiced += samples.length / 16000;
      if (this.voiced >= 0.128) {
        if (this.speaking && !this.blocked) {
          const start = performance.now();
          this.blocked = true;
          this.flush();
          const deviceLatency =
            ((this.context?.baseLatency || 0) +
              (this.context?.outputLatency || 0)) *
            1000;
          this.metric(
            "interruption_to_silence_ms",
            this.voiced * 1000 + performance.now() - start + deviceLatency,
          );
          this.send({ type: "interrupt" });
          this.onEvent({ type: "state", state: "listening" });
        } else if (
          !this.speaking &&
          (this.inputState === "waiting" || this.inputState === "collecting")
        ) {
          this.inputState = "listening";
          this.onEvent({ type: "state", state: "listening" });
        }
      }
      this.lastSpeechEnd = performance.now();
    } else {
      this.voiced = 0;
      this.quiet += samples.length / 16000;
    }
    const bytes = new ArrayBuffer(samples.length * 2),
      view = new DataView(bytes);
    samples.forEach((value, i) =>
      view.setInt16(
        i * 2,
        this.muted
          ? 0
          : Math.round(
              Math.max(-1, Math.min(1, value)) * (value < 0 ? 32768 : 32767),
            ),
        true,
      ),
    );
    this.socket.send(bytes);
  }
  connect(share: string) {
    if (this.closed) return;
    this.inputState = "listening";
    this.onEvent({
      type: "state",
      state: this.retries ? "reconnecting" : "connecting",
    });
    const url = new URL(
      `/api/candidate/${encodeURIComponent(share)}/voice`,
      location.href,
    );
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const socket = (this.socket = new WebSocket(url));
    socket.onmessage = ({ data }) => {
      if (this.socket !== socket || this.closed) return;
      let event: VoiceEvent;
      try {
        event = JSON.parse(data);
      } catch {
        socket.close();
        return;
      }
      switch (event.type) {
        case "ready":
          this.active = true;
          this.retries = 0;
          this.generation = Number(event.generation);
          this.blocked = false;
          this.inputState = parseInputState(event.state) ?? "listening";
          this.send({ type: "microphone", muted: this.muted });
          break;
        case "response":
          this.flush();
          this.generation = Number(event.generation);
          this.blocked = false;
          this.firstAudio = true;
          break;
        case "clear":
          this.flush();
          this.generation = Math.max(this.generation, Number(event.generation));
          this.blocked = true;
          break;
        case "state": {
          const generation =
            event.generation === undefined || event.generation === null
              ? this.generation
              : Number(event.generation);
          if (!Number.isFinite(generation) || generation < this.generation)
            return;
          const next = parseInputState(event.state);
          if (!next) return;
          this.inputState = next;
          if (this.speaking) return;
          this.onEvent({ type: "state", state: next });
          return;
        }
        case "audio":
          if (Number(event.generation) === this.generation && !this.blocked)
            this.play(
              String(event.pcm),
              String(event.phrase_id),
              Number(event.sample_rate || 16000),
            );
          return;
        case "phrase_end":
          if (Number(event.generation) === this.generation && !this.blocked) {
            const generation = this.generation;
            this.afterPlayback(String(event.phrase_id), () =>
              this.send({
                type: "played",
                generation,
                phrase_id: event.phrase_id,
              }),
            );
          }
          return;
        case "response_end":
          if (Number(event.generation) === this.generation && !this.blocked) {
            const generation = this.generation;
            this.afterPlayback(null, () => {
              this.speaking = false;
              this.send({
                type: "delivered",
                generation,
                turn_id: event.turn_id,
              });
              this.onEvent({ type: "state", state: this.inputState });
            });
          }
          return;
        case "completed":
          this.active = false;
          this.closed = true;
          this.dispose();
          break;
        case "unavailable":
          this.active = false;
          this.closed = true;
          this.dispose();
          break;
        case "error":
          if (event.code === "connection_conflict") {
            this.active = false;
            this.closed = true;
            this.dispose();
          }
          break;
      }
      this.onEvent(event);
    };
    socket.onclose = () => {
      if (this.socket !== socket || this.closed) return;
      this.active = false;
      this.flush();
      if (this.retries >= 8) {
        this.onEvent({
          type: "error",
          message:
            "Could not reconnect. Refresh this page to resume your saved interview.",
        });
        this.dispose();
        return;
      }
      this.onEvent({ type: "state", state: "reconnecting" });
      const wait = Math.min(8000, 500 * 2 ** this.retries++);
      this.schedule(() => this.connect(share), wait + Math.random() * 250);
    };
    socket.onerror = () => socket.close();
  }
  play(encoded: string, phraseId: string, sampleRate = 16000) {
    if (!this.context) return;
    if (![16000, 24000, 48000].includes(sampleRate)) {
      this.onEvent({
        type: "error",
        message: "The speech audio format is unsupported. Please reconnect.",
      });
      this.socket?.close();
      return;
    }
    const context = this.context,
      raw = atob(encoded),
      view = new DataView(new ArrayBuffer(raw.length));
    for (let i = 0; i < raw.length; i++) view.setUint8(i, raw.charCodeAt(i));
    const audio = context.createBuffer(1, raw.length / 2, sampleRate),
      samples = audio.getChannelData(0);
    for (let i = 0; i < samples.length; i++)
      samples[i] = view.getInt16(i * 2, true) / 32768;
    const when = Math.max(context.currentTime + 0.015, this.nextAudio);
    if (!this.firstAudio && when - this.nextAudio > 0.005)
      this.metric("playback_gap_ms", (when - this.nextAudio) * 1000);
    const queueMs = (when - context.currentTime) * 1000;
    if (queueMs > 2500) {
      this.onEvent({
        type: "error",
        message: "Playback fell behind. Reconnecting to the saved interview.",
      });
      this.socket?.close();
      return;
    }
    this.metric("playback_queue_ms", queueMs);
    const source = context.createBufferSource();
    source.buffer = audio;
    source.connect(context.destination);
    source.onended = () => {
      this.playing.delete(source);
      source.disconnect();
    };
    this.playing.add(source);
    source.start(when);
    this.nextAudio = when + audio.duration;
    this.phraseEnds.set(phraseId, this.nextAudio);
    this.speaking = true;
    if (this.firstAudio) {
      this.firstAudio = false;
      const now = performance.now(),
        latency =
          (when - context.currentTime) * 1000 +
          (context.baseLatency || 0) * 1000 +
          (context.outputLatency || 0) * 1000;
      this.metric("playback_delay_ms", latency);
      if (this.lastSpeechEnd !== null) {
        this.metric(
          "speech_end_to_audible_ms",
          now + latency - this.lastSpeechEnd,
        );
        this.lastSpeechEnd = null;
      }
      this.onEvent({ type: "state", state: "speaking" });
    }
  }
  afterPlayback(phraseId: string | null, callback: () => void) {
    const context = this.context;
    if (!context) return;
    const end = phraseId
      ? this.phraseEnds.get(phraseId) || context.currentTime
      : this.nextAudio;
    const generation = this.generation;
    const wait = () => {
      if (this.closed || generation !== this.generation || this.blocked) return;
      if (context.currentTime < end || context.state !== "running") {
        this.schedule(wait, 30);
        return;
      }
      callback();
    };
    this.schedule(wait, Math.max(0, (end - context.currentTime) * 1000) + 25);
  }
  schedule(callback: () => void, ms: number) {
    const timer = setTimeout(() => {
      this.timers.delete(timer);
      callback();
    }, ms);
    this.timers.add(timer);
  }
  metric(name: string, value: number) {
    if (name === "playback_queue_ms") {
      if (performance.now() - this.lastQueueMetric < 1000) return;
      this.lastQueueMetric = performance.now();
    }
    this.send({ type: "metric", name, value });
  }
  send(message: Record<string, unknown>) {
    if (this.socket?.readyState === WebSocket.OPEN)
      this.socket.send(JSON.stringify(message));
  }
  flush() {
    for (const timer of this.timers) clearTimeout(timer);
    this.timers.clear();
    for (const node of this.playing) {
      try {
        node.stop();
      } catch {}
      node.disconnect();
    }
    this.playing.clear();
    this.phraseEnds.clear();
    this.nextAudio = this.context?.currentTime || 0;
    this.speaking = false;
    this.inputState = "listening";
  }
  dispose() {
    this.closed = true;
    this.active = false;
    this.flush();
    this.recorder?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    this.socket?.close();
    void this.context?.close();
  }
}

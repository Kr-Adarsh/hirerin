type VoiceEvent = { type: string; [key: string]: unknown };
type InputState = "collecting" | "waiting" | "listening";
export type VoicePrepareErrorCode =
  | "insecure_context"
  | "permission_denied"
  | "no_microphone"
  | "gesture_required";

export class VoicePrepareError extends Error {
  code: VoicePrepareErrorCode;
  constructor(code: VoicePrepareErrorCode, message: string) {
    super(message);
    this.name = "VoicePrepareError";
    this.code = code;
  }
}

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
  source: MediaStreamAudioSourceNode | null = null;
  silentGain: GainNode | null = null;
  socket: WebSocket | null = null;
  muted = false;
  closed = false;
  generation = -1;
  active = false;
  playing = new Set<AudioBufferSourceNode>();
  nextAudio = 0;
  phraseEnds = new Map<string, number>();
  playbackChunks: { phraseId: string; start: number; end: number }[] = [];
  lastProgress = new Map<string, number>();
  completePhrases = new Set<string>();
  timers = new Set<ReturnType<typeof setTimeout>>();
  retryTimer: ReturnType<typeof setTimeout> | null = null;
  preparePromise: Promise<void> | null = null;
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
  private closeContext(context: AudioContext | null) {
    if (!context || context.state === "closed") return;
    void context.close().catch(() => {});
  }
  private clearRetryTimer() {
    if (this.retryTimer !== null) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
  }
  private detachSocket() {
    const existing = this.socket;
    this.socket = null;
    if (!existing) return;
    existing.onopen = null;
    existing.onmessage = null;
    existing.onclose = null;
    existing.onerror = null;
    try {
      existing.close();
    } catch {}
  }
  async prepare() {
    if (this.closed) return;
    if (this.preparePromise) return this.preparePromise;
    if (
      this.context &&
      this.context.state === "running" &&
      this.stream &&
      this.recorder
    ) {
      return;
    }
    this.preparePromise = this._prepare().finally(() => {
      this.preparePromise = null;
    });
    return this.preparePromise;
  }
  private async _prepare() {
    if (!navigator.mediaDevices?.getUserMedia)
      throw new VoicePrepareError(
        "insecure_context",
        "Microphone access requires HTTPS or localhost. Open the secure interview link.",
      );
    let context: AudioContext | null = null;
    let stream: MediaStream | null = null;
    try {
      context = new AudioContext();
      this.context = context;
      if (this.closed) {
        this.closeContext(context);
        return;
      }
      if (context.state === "suspended") {
        await Promise.race([
          context.resume().catch(() => {}),
          new Promise<void>((resolve) => setTimeout(resolve, 250)),
        ]);
      }
      if (this.closed) {
        this.closeContext(context);
        return;
      }
      if (context.state === "suspended" || context.state === "closed") {
        throw new VoicePrepareError(
          "gesture_required",
          "Browser audio playback requires a click before reconnecting.",
        );
      }
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      if (this.closed) {
        stream.getTracks().forEach((t) => t.stop());
        this.closeContext(context);
        return;
      }
      this.stream = stream;
      await context.audioWorklet.addModule("/pcm-worklet.js");
      if (this.closed) {
        stream.getTracks().forEach((t) => t.stop());
        this.closeContext(context);
        return;
      }
      const recorder = new AudioWorkletNode(context, "hirerin-pcm");
      recorder.port.onmessage = ({ data }: { data: Float32Array }) =>
        this.frame(data);
      const source = context.createMediaStreamSource(stream);
      const silent = context.createGain();
      silent.gain.value = 0;
      source.connect(recorder).connect(silent).connect(context.destination);
      this.recorder = recorder;
      this.source = source;
      this.silentGain = silent;
    } catch (e) {
      stream?.getTracks().forEach((t) => t.stop());
      this.closeContext(context);
      this.dispose();
      if (e instanceof VoicePrepareError) throw e;
      const name = (e as DOMException)?.name;
      if (name === "NotAllowedError" || name === "SecurityError")
        throw new VoicePrepareError(
          "permission_denied",
          "Microphone permission was denied. Allow microphone access in your browser’s site settings, then try again.",
        );
      if (name === "NotFoundError" || name === "DevicesNotFoundError")
        throw new VoicePrepareError(
          "no_microphone",
          "No microphone was found. Connect one and try again.",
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
    if (
      !this.active ||
      this.socket?.readyState !== WebSocket.OPEN ||
      this.context?.state === "suspended" ||
      this.context?.state === "closed"
    )
      return;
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
          this.reportPlayback();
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
    this.clearRetryTimer();
    this.detachSocket();
    this.active = false;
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
    let socketErrorCode: string | null = null;
    let socketErrorMessage = "";
    let socketErrorRetryable = false;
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
        case "phrase":
          if (Number(event.generation) !== this.generation || this.blocked)
            return;
          break;
        case "audio":
          if (Number(event.generation) === this.generation && !this.blocked)
            this.play(
              String(event.pcm),
              String(event.phrase_id),
              Number(event.sample_rate || 16000),
            );
          return;
        case "phrase_end":
          this.completePhrases.add(String(event.phrase_id));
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
              // Playback timers can fire out of order. Confirm every heard phrase
              // before delivery, which the server accepts only after its prefix.
              for (const phrase_id of this.phraseEnds.keys())
                this.send({ type: "played", generation, phrase_id });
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
          socketErrorCode = typeof event.code === "string" ? event.code : null;
          socketErrorMessage =
            typeof event.message === "string" ? event.message : "";
          socketErrorRetryable = event.retryable === true;
          if (event.code === "connection_conflict") {
            this.active = false;
            this.flush();
            if (socketErrorRetryable && this.retries < 8) {
              this.onEvent({
                ...event,
                message: "Another connection may still be closing; retrying...",
                retrying: true,
              });
              return;
            }
            if (!socketErrorRetryable) {
              this.closed = true;
              this.dispose();
              this.onEvent({ ...event, exhausted: true });
            }
            return;
          }
          break;
      }
      this.onEvent(event);
    };
    socket.onclose = (closeEvent) => {
      if (this.socket !== socket || this.closed) return;
      this.socket = null;
      this.active = false;
      this.flush();
      if (closeEvent.code === 1008 && !socketErrorRetryable) {
        this.closed = true;
        this.dispose();
        this.onEvent({
          type: "error",
          code: socketErrorCode || "policy_close",
          retryable: false,
          exhausted: true,
          message:
            socketErrorMessage ||
            "Your interview connection could not be verified. Choose Resume interview to try again.",
        });
        return;
      }
      if (this.retries >= 8) {
        this.closed = true;
        this.dispose();
        this.onEvent({
          type: "error",
          code:
            socketErrorCode === "connection_conflict"
              ? "connection_conflict_exhausted"
              : "reconnect_exhausted",
          retryable: false,
          exhausted: true,
          message:
            socketErrorCode === "connection_conflict"
              ? "Another connection may still be open. Close any other tab, then choose Resume interview."
              : "Could not reconnect automatically. Choose Resume interview to try again.",
        });
        return;
      }
      this.onEvent({
        type: "state",
        state: "reconnecting",
        reason:
          socketErrorCode === "connection_conflict"
            ? "connection_conflict"
            : undefined,
      });
      const wait = Math.min(8000, 500 * 2 ** this.retries++);
      this.clearRetryTimer();
      const timer = setTimeout(
        () => {
          if (this.retryTimer === timer) this.retryTimer = null;
          if (!this.closed) this.connect(share);
        },
        wait + Math.random() * 250,
      );
      this.retryTimer = timer;
    };
    socket.onerror = () => {
      if (this.socket === socket) socket.close();
    };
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
      if (!this.blocked) this.reportPlayback();
      this.playing.delete(source);
      source.disconnect();
    };
    this.playing.add(source);
    source.start(when);
    this.nextAudio = when + audio.duration;
    this.phraseEnds.set(phraseId, this.nextAudio);
    this.playbackChunks.push({ phraseId, start: when, end: this.nextAudio });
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
      if (
        this.closed ||
        generation !== this.generation ||
        this.blocked ||
        context.state === "closed"
      )
        return;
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
  reportPlayback() {
    const context = this.context;
    if (!context || context.state !== "running") return;
    // AudioContext time runs ahead of the output device. Never acknowledge queued audio.
    const audible =
      context.currentTime -
      (context.baseLatency || 0) -
      (context.outputLatency || 0);
    const durations = new Map<string, number>();
    for (const chunk of this.playbackChunks) {
      const duration = Math.max(0, Math.min(audible, chunk.end) - chunk.start);
      durations.set(
        chunk.phraseId,
        (durations.get(chunk.phraseId) || 0) + duration,
      );
    }
    for (const [phrase_id, duration] of durations) {
      const audio_ms = Math.floor(duration * 1000);
      if (audio_ms > (this.lastProgress.get(phrase_id) || 0)) {
        this.send({
          type: "playback_progress",
          generation: this.generation,
          phrase_id,
          audio_ms,
        });
        this.lastProgress.set(phrase_id, audio_ms);
      }
      if (
        this.completePhrases.has(phrase_id) &&
        audible >= (this.phraseEnds.get(phrase_id) || Infinity)
      )
        this.send({ type: "played", generation: this.generation, phrase_id });
    }
  }
  flush() {
    this.reportPlayback();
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
    this.playbackChunks = [];
    this.lastProgress.clear();
    this.completePhrases.clear();
    this.nextAudio = this.context?.currentTime || 0;
    this.speaking = false;
    this.inputState = "listening";
  }
  dispose() {
    this.closed = true;
    this.active = false;
    this.clearRetryTimer();
    this.flush();
    try {
      this.recorder?.disconnect();
    } catch {}
    this.recorder = null;
    try {
      this.source?.disconnect();
    } catch {}
    this.source = null;
    try {
      this.silentGain?.disconnect();
    } catch {}
    this.silentGain = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.detachSocket();
    const context = this.context;
    this.context = null;
    this.closeContext(context);
  }
}

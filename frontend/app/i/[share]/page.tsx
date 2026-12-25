"use client";
import { use, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { api, timeLabel } from "@/lib/api";
import { VoiceClient } from "@/lib/voice";
import { Brand } from "@/components/Brand";
import styles from "@/components/candidate.module.css";

type Resume = {
  id: string;
  status: string;
  deadline: string | null;
  expires_at: string;
  server_time?: string;
};
type Info = {
  role: string;
  level: string;
  duration_seconds: number;
  is_open: boolean;
  recruiter_name: string;
  consent_version: string;
  resume: Resume | null;
};
type Stage =
  | "loading"
  | "load_error"
  | "intro"
  | "ready_resume"
  | "equipment"
  | "recovering"
  | "active"
  | "done"
  | "declined"
  | "removed";

const TERMINAL_STATUSES = new Set([
  "processing",
  "completed",
  "incomplete",
  "report_failed",
]);

export default function Candidate({
  params,
}: {
  params: Promise<{ share: string }>;
}) {
  const { share } = use(params);
  const [info, setInfo] = useState<Info | null>(null);
  const [stage, setStage] = useState<Stage>("loading");
  const [consent, setConsent] = useState(false);
  const [displayName, setDisplayName] = useState("");
  const [error, setError] = useState("");
  const [responseNotice, setResponseNotice] = useState("");
  const [state, setState] = useState("ready");
  const [level, setLevel] = useState(0);
  const [mic, setMic] = useState(false);
  const [speaker, setSpeaker] = useState(false);
  const [speakerPlayed, setSpeakerPlayed] = useState(false);
  const [question, setQuestion] = useState("");
  const [welcoming, setWelcoming] = useState(false);
  const [remaining, setRemaining] = useState<number | null>(null);
  const [muted, setMuted] = useState(false);
  const [skipBusy, setSkipBusy] = useState(false);
  const [busy, setBusy] = useState(false);
  const [endConfirm, setEndConfirm] = useState(false);
  const [needsGesture, setNeedsGesture] = useState(false);
  const [recoveryNote, setRecoveryNote] = useState("");
  const [speechNotice, setSpeechNotice] = useState("");
  const [transientWarningsVisible, setTransientWarningsVisible] =
    useState(true);
  const [reconnectStopped, setReconnectStopped] = useState(false);
  const [resumedSession, setResumedSession] = useState(false);
  const [showRecoveryHint, setShowRecoveryHint] = useState(false);
  const [renderRecoveryHint, setRenderRecoveryHint] = useState(false);
  const [fadingRecoveryHint, setFadingRecoveryHint] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const voice = useRef<VoiceClient | null>(null);
  const epoch = useRef(0);
  const deadline = useRef(0);
  const offset = useRef(0);
  const previousWarnings = useRef(["", "", ""]);

  useEffect(() => {
    const warnings = [error, responseNotice, speechNotice];
    if (
      warnings.some(
        (text, index) => text && text !== previousWarnings.current[index],
      )
    )
      setTransientWarningsVisible(true);
    previousWarnings.current = warnings;
    if (stage !== "active" || (!error && !responseNotice && !speechNotice))
      return;
    const timer = window.setTimeout(
      () => setTransientWarningsVisible(false),
      5000,
    );
    return () => window.clearTimeout(timer);
  }, [error, responseNotice, speechNotice, stage]);

  function disposeClient() {
    epoch.current += 1;
    const current = voice.current;
    voice.current = null;
    current?.dispose();
  }

  function createClient(runEpoch: number) {
    const client = new VoiceClient(
      (event) => {
        if (voice.current !== client || epoch.current !== runEpoch) return;
        if (event.type === "state") {
          const nextState = String(event.state);
          setState(nextState);
          if (nextState === "connecting" || nextState === "reconnecting") {
            setReconnectStopped(false);
            if (
              nextState === "reconnecting" &&
              event.reason === "connection_conflict"
            ) {
              setError("Another connection may still be closing; retrying...");
            }
          } else {
            setError((prev) =>
              prev === "Another connection may still be closing; retrying..."
                ? ""
                : prev,
            );
          }
        }
        if (event.type === "ready" || event.type === "phrase") {
          if (typeof event.phase === "string")
            setWelcoming(event.phase === "welcome");
        }
        if (event.type === "response") setState("thinking");
        if (event.type === "phrase" && typeof event.question === "string") {
          setResponseNotice("");
          setError("");
          setSkipBusy(false);
          setQuestion(event.question);
          if (event.replay === false) setShowRecoveryHint(false);
        }
        if (event.type === "ready" || event.type === "clock") {
          const parsedDeadline = Date.parse(String(event.deadline));
          if (Number.isFinite(parsedDeadline)) {
            deadline.current = parsedDeadline;
          }
          const parsedServerTime = Date.parse(String(event.server_time));
          if (Number.isFinite(parsedServerTime)) {
            offset.current = parsedServerTime - Date.now();
          }
          if (deadline.current) {
            setRemaining(
              Math.max(0, deadline.current - Date.now() - offset.current),
            );
          }
          if (
            typeof event.current_question === "string" &&
            event.current_question.trim()
          ) {
            setQuestion(event.current_question);
          }
          if (event.type === "ready") {
            if (event.recovered === true) setShowRecoveryHint(true);
            setReconnectStopped(false);
            setError("");
            setStage("active");
            setState(
              typeof event.state === "string" &&
                ["collecting", "waiting", "listening"].includes(event.state)
                ? event.state
                : "listening",
            );
          }
        }
        if (event.type === "clear") setState("listening");
        if (event.type === "answer_saved") {
          setResponseNotice("");
          setShowRecoveryHint(false);
          setState(
            event.continuation_incomplete === true ? "listening" : "thinking",
          );
          if (event.continuation_incomplete !== true) setSpeechNotice("");
          setError("");
        }
        if (event.type === "speech_notice") {
          // Capture gaps are handled silently on the backend without warning the candidate.
          return;
        }
        if (event.type === "response_delay") {
          // Stay honest instead of silently pretending to listen when no reply was generated.
          setError("");
          setResponseNotice("Still processing your answer…");
          setShowRecoveryHint(true);
          setState("thinking");
          return;
        }
        if (event.type === "error") {
          if (event.exhausted === true) {
            setError(
              "Connection lost. Select Resume interview to continue where you left off.",
            );
            setReconnectStopped(true);
            setState("disconnected");
          } else if (event.code === "introduction_capture_failed") {
            setError(
              "We could not confirm your introduction yet. Please try Begin questions again.",
            );
          }
        }
        if (event.type === "unavailable") {
          if (voice.current === client) voice.current = null;
          setStage("removed");
          setError("");
        }
        if (event.type === "completed") {
          if (voice.current === client) voice.current = null;
          setSkipBusy(false);
          setStage("done");
          setError("");
        }
      },
      (nextLevel) => {
        if (voice.current !== client || epoch.current !== runEpoch) return;
        setLevel(nextLevel);
      },
    );
    return client;
  }

  async function beginActiveRecovery(auto = false) {
    disposeClient();
    const runEpoch = epoch.current;
    const client = createClient(runEpoch);
    voice.current = client;
    setBusy(true);
    setNeedsGesture(false);
    setRecoveryNote("");
    setReconnectStopped(false);
    if (!auto) setError("");
    try {
      await client.prepare();
      if (
        voice.current !== client ||
        epoch.current !== runEpoch ||
        client.closed
      ) {
        return;
      }
      setMic(true);
      setStage("active");
      setState("reconnecting");
      client.connect(share);
    } catch (e) {
      if (voice.current !== client || epoch.current !== runEpoch) return;
      voice.current = null;
      client.dispose();
      setMic(false);
      setStage("recovering");
      setNeedsGesture(true);
      setRecoveryNote(
        (e as Error).message ||
          "Browser permission or audio playback requires a click to resume.",
      );
    } finally {
      if (epoch.current === runEpoch) setBusy(false);
    }
  }

  async function startReadyResume() {
    disposeClient();
    const runEpoch = epoch.current;
    const client = createClient(runEpoch);
    voice.current = client;
    setBusy(true);
    setError("");
    try {
      await client.prepare();
      if (
        voice.current !== client ||
        epoch.current !== runEpoch ||
        client.closed
      ) {
        return;
      }
      setMic(true);
      setStage("active");
      setState("connecting");
      client.connect(share);
    } catch (e) {
      if (voice.current !== client || epoch.current !== runEpoch) return;
      voice.current = null;
      client.dispose();
      setMic(false);
      setError((e as Error).message);
    } finally {
      if (epoch.current === runEpoch) setBusy(false);
    }
  }

  useEffect(() => {
    disposeClient();
    const runEpoch = epoch.current;
    const controller = new AbortController();
    setStage("loading");
    setInfo(null);
    setConsent(false);
    setDisplayName("");
    setError("");
    setState("ready");
    setLevel(0);
    setMic(false);
    setSpeaker(false);
    setSpeakerPlayed(false);
    setQuestion("");
    setRemaining(null);
    setMuted(false);
    setBusy(false);
    setEndConfirm(false);
    setNeedsGesture(false);
    setRecoveryNote("");
    setReconnectStopped(false);
    setResumedSession(false);
    deadline.current = 0;
    offset.current = 0;

    api<Info>(
      `/candidate/${share}`,
      "GET",
      undefined,
      undefined,
      controller.signal,
    )
      .then((data) => {
        if (controller.signal.aborted || epoch.current !== runEpoch) return;
        setInfo(data);
        if (data.resume?.deadline) {
          const parsedDeadline = Date.parse(data.resume.deadline);
          if (Number.isFinite(parsedDeadline)) {
            deadline.current = parsedDeadline;
            const serverMs = data.resume.server_time
              ? Date.parse(data.resume.server_time)
              : NaN;
            if (Number.isFinite(serverMs)) {
              offset.current = serverMs - Date.now();
            }
            setRemaining(
              Math.max(0, deadline.current - Date.now() - offset.current),
            );
          }
        }
        if (data.resume && TERMINAL_STATUSES.has(data.resume.status)) {
          setStage("done");
        } else if (data.resume?.status === "active") {
          setConsent(true);
          setResumedSession(true);
          setShowRecoveryHint(true);
          setStage("recovering");
          void beginActiveRecovery(true);
        } else if (data.resume) {
          setConsent(true);
          setStage("ready_resume");
        } else {
          setStage("intro");
        }
      })
      .catch((e) => {
        if (controller.signal.aborted || epoch.current !== runEpoch) return;
        setError((e as Error).message);
        setStage("load_error");
      });

    return () => {
      controller.abort();
      disposeClient();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [share, loadAttempt]);

  useEffect(() => {
    const timer = setInterval(() => {
      if (deadline.current)
        setRemaining(
          Math.max(0, deadline.current - Date.now() - offset.current),
        );
    }, 250);
    return () => clearInterval(timer);
  }, []);

  async function accept() {
    setBusy(true);
    setError("");
    try {
      const created = await api<Resume>(`/candidate/${share}/consent`, "POST", {
        accepted: true,
        disclosure_version: info?.consent_version,
        display_name: displayName.trim(),
      });
      setInfo((prev) => (prev ? { ...prev, resume: created } : prev));
      setStage("equipment");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function equipment() {
    setBusy(true);
    setError("");
    disposeClient();
    const runEpoch = epoch.current;
    const client = createClient(runEpoch);
    voice.current = client;
    try {
      await client.prepare();
      if (
        voice.current !== client ||
        epoch.current !== runEpoch ||
        client.closed
      ) {
        return;
      }
      setMic(true);
    } catch (e) {
      if (voice.current !== client || epoch.current !== runEpoch) return;
      voice.current = null;
      client.dispose();
      setError((e as Error).message);
      setMic(false);
    } finally {
      if (epoch.current === runEpoch) setBusy(false);
    }
  }

  function start() {
    setError("");
    setStage("active");
    setState("connecting");
    void voice.current?.context?.resume();
    voice.current?.connect(share);
  }

  function end() {
    setState("saving your last answer");
    voice.current?.send({ type: "end" });
    setEndConfirm(false);
  }

  const recoveryHintVisible =
    stage === "active" &&
    (state === "reconnecting" ||
      (resumedSession && state === "connecting") ||
      showRecoveryHint);

  useEffect(() => {
    if (recoveryHintVisible) {
      setRenderRecoveryHint(true);
      setFadingRecoveryHint(false);
      return;
    }
    if (!renderRecoveryHint) return;
    if (
      stage !== "active" ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      setRenderRecoveryHint(false);
      setFadingRecoveryHint(false);
      return;
    }
    setFadingRecoveryHint(true);
    const timer = setTimeout(() => {
      setRenderRecoveryHint(false);
      setFadingRecoveryHint(false);
    }, 500);
    return () => clearTimeout(timer);
  }, [recoveryHintVisible, renderRecoveryHint, stage]);

  const duration = (info?.duration_seconds || 0) / 60;
  const progress =
    remaining === null || !info
      ? 0
      : Math.max(
          0,
          Math.min(1, 1 - remaining / (info.duration_seconds * 1000)),
        );
  const canRetryTurn =
    stage === "active" &&
    !reconnectStopped &&
    state !== "reconnecting" &&
    state !== "connecting";

  return (
    <div className={`${styles.shell} ${stage === "active" ? styles.room : ""}`}>
      <header className={styles.header}>
        <Brand />
        <span className="subtle">
          {info ? `${info.role} · ${info.recruiter_name}` : "Your interview"}
        </span>
        {(stage === "active" ||
          (stage === "recovering" && remaining !== null)) && (
          <div
            className={styles.timer}
            role="timer"
            aria-label="Time remaining"
          >
            {remaining === null ? "—:—" : timeLabel(remaining)} left
          </div>
        )}
      </header>
      <main
        id="main"
        className={stage === "active" ? styles.live : styles.main}
      >
        {stage === "loading" && (
          <section className={`panel ${styles.receipt}`}>
            <span className="badge">Resolving session</span>
            <h1>Getting your interview ready…</h1>
            <p>Checking whether you have an active interview to resume.</p>
          </section>
        )}
        {stage === "load_error" && (
          <section className={`panel ${styles.receipt}`}>
            <span className="badge">Unable to load</span>
            <h1>We could not open this interview link.</h1>
            <p>{error || "Please check your connection and try again."}</p>
            <button
              className="button secondary"
              onClick={() => setLoadAttempt((n) => n + 1)}
            >
              Try again
            </button>
          </section>
        )}
        {stage === "intro" && (
          <div className={styles.preparation}>
            <section className={styles.overview}>
              <span className="badge">
                {info?.recruiter_name || "Your recruiter"} is hiring
              </span>
              <h1>{info?.role || "Getting things ready…"}</h1>
              {info && (
                <>
                  <p className={styles.meta}>
                    {info.level} · about {duration} minutes · English
                  </p>
                  <p>
                    You’ll have a spoken conversation with an AI interviewer.
                    You can pause, interrupt, correct yourself or pass.
                  </p>
                  <PreparationSteps active={1} duration={duration} />
                </>
              )}
            </section>
            {info && (
              <section className={`panel ${styles.consent}`}>
                <h2>Before we begin</h2>
                <div className={styles.fact}>
                  <h3>Your voice becomes a transcript</h3>
                  <p>
                    Audio streams to Gnani for speech recognition. Groq and
                    Google Gemini process interview text. Audio is buffered
                    briefly in memory for transcription and recovery; hireRin
                    does not store recordings.
                  </p>
                </div>
                <div className={styles.fact}>
                  <h3>What we save</h3>
                  <p>
                    Your name, transcript with timestamps, consent and
                    assessment. The recruiter who owns this interview can review
                    these records.
                  </p>
                </div>
                <div className={styles.fact}>
                  <h3>How long we keep it</h3>
                  <p>
                    Records expire after 30 days, or sooner if deleted by the
                    recruiter. Provider retention follows their own settings.
                    Read the <Link href="/privacy">privacy details</Link>.
                  </p>
                </div>
                <label htmlFor="candidate-name">
                  Your name
                  <input
                    id="candidate-name"
                    autoComplete="name"
                    maxLength={120}
                    required
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    aria-describedby="candidate-name-help"
                  />
                </label>
                <small id="candidate-name-help">
                  Self-reported; no account needed.
                </small>
                <label className={`check ${styles.consentCheck}`}>
                  <input
                    type="checkbox"
                    checked={consent}
                    onChange={(e) => setConsent(e.target.checked)}
                  />
                  I agree to microphone processing and the data handling
                  described above.
                </label>
                <div className="actions">
                  <button
                    className="button"
                    disabled={
                      !consent || !displayName.trim() || busy || !info.is_open
                    }
                    onClick={accept}
                  >
                    {busy
                      ? "Saving consent…"
                      : info.is_open
                        ? "Continue to equipment check"
                        : "This interview is closed"}
                  </button>
                  <button
                    className="text-button"
                    onClick={() => setStage("declined")}
                  >
                    Decline
                  </button>
                </div>
                <p className={styles.hint}>
                  Your microphone stays off until you choose Check microphone on
                  the next screen.
                </p>
              </section>
            )}
          </div>
        )}
        {stage === "ready_resume" && (
          <section className={`panel ${styles.receipt}`}>
            <span className="badge">Consent saved</span>
            <h1>Ready to start your interview?</h1>
            <p>
              Your consent is saved and your {duration}-minute interview clock
              has not started yet.
            </p>
            <div className="actions">
              <button
                className="button"
                disabled={busy}
                onClick={startReadyResume}
              >
                {busy ? "Preparing microphone…" : "Start interview"}
              </button>
              <button
                className="button secondary"
                disabled={busy}
                onClick={() => setStage("equipment")}
              >
                Check microphone and speakers
              </button>
            </div>
          </section>
        )}
        {stage === "equipment" && (
          <div className={styles.preparation}>
            <section className={styles.overview}>
              <span className="badge">Equipment check</span>
              <h1>Check your microphone and speakers</h1>
              <p>
                This takes about a minute. Your interview clock has not started.
              </p>
              <PreparationSteps active={2} duration={duration} />
            </section>
            <section className={`panel ${styles.consent}`}>
              <h2>Test your setup</h2>
              <div className={styles.device}>
                <div className="inline spread">
                  <h3>1. Microphone</h3>
                  <span className="badge">
                    {mic ? "Connected" : "Not tested"}
                  </span>
                </div>
                <p>
                  {mic
                    ? "Say a sentence. The level should move."
                    : "Allow your browser to use your microphone."}
                </p>
                <div className={styles.meter} aria-label="Microphone level">
                  <span style={{ width: `${Math.max(2, level * 100)}%` }} />
                </div>
                <button
                  className="button secondary small"
                  disabled={busy}
                  onClick={equipment}
                >
                  {busy
                    ? "Checking…"
                    : mic
                      ? "Check again"
                      : "Check microphone"}
                </button>
              </div>
              <div className={styles.device}>
                <div className="inline spread">
                  <h3>2. Speakers</h3>
                  <span className="badge">
                    {speaker ? "Confirmed" : "Not tested"}
                  </span>
                </div>
                <p>
                  Headphones reduce echo and help the interviewer hear you
                  clearly.
                </p>
                <button
                  className="button secondary small"
                  disabled={!mic}
                  onClick={() => {
                    voice.current?.testSpeaker();
                    setSpeakerPlayed(true);
                  }}
                >
                  Play test sound
                </button>
                {speakerPlayed && (
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={speaker}
                      onChange={(e) => setSpeaker(e.target.checked)}
                    />
                    I heard the test sound
                  </label>
                )}
              </div>
              <button
                className="button full"
                disabled={!mic || !speaker}
                onClick={start}
              >
                Start interview
              </button>
              <p className={styles.hint}>
                Pressing Start begins the {duration} minute round when the
                connection is ready.
              </p>
            </section>
          </div>
        )}
        {stage === "recovering" && (
          <section className={`panel ${styles.receipt}`}>
            <span className="badge">Active interview</span>
            <h1>
              {needsGesture
                ? "Resume your interview"
                : "Reconnecting your interview…"}
            </h1>
            <p>
              {needsGesture
                ? recoveryNote
                : "Restoring your microphone and audio connection automatically."}
            </p>
            <p className={styles.hint}>
              Committed answers and your original deadline are saved on the
              server; any unsaved words spoken just before disconnecting may
              need continuing.
            </p>
            {needsGesture && (
              <div className="actions">
                <button
                  className="button"
                  disabled={busy}
                  onClick={() => beginActiveRecovery(false)}
                >
                  {busy ? "Reconnecting…" : "Resume interview"}
                </button>
              </div>
            )}
          </section>
        )}
        {stage === "active" && (
          <>
            <div className={styles.current}>
              <div
                className={`${styles.status} ${!muted && ["collecting", "waiting"].includes(state) ? styles.waiting : ""}`}
                role="status"
              >
                <span />
                {muted
                  ? "Microphone muted"
                  : welcoming && ["listening", "waiting"].includes(state)
                    ? "Ready when you are"
                    : {
                        listening: "Listening to you",
                        collecting: "Take your time…",
                        waiting: "Take your time…",
                        thinking: "Thinking about your answer",
                        speaking: "Hirerin is speaking",
                        connecting: "Connecting your interview",
                        reconnecting: "Reconnecting your saved interview",
                        disconnected: "Connection paused",
                      }[state] || state}
              </div>
              <p className={styles.hint}>
                {welcoming ? "Welcome" : "Current question"}
              </p>
              <div className="question" aria-live="polite">
                <h2>
                  {question ||
                    (resumedSession
                      ? "Reconnecting to your current question…"
                      : "Your first question will appear here.")}
                </h2>
              </div>
            </div>
            <div
              className={`${styles.wave} ${!muted && ["speaking", "listening"].includes(state) ? styles.moving : ""} ${!muted && ["collecting", "waiting"].includes(state) ? styles.resting : ""}`}
              aria-hidden
            >
              {Array.from({ length: 48 }, (_, i) => (
                <span
                  key={i}
                  style={{
                    height: `${8 + Math.round(48 * Math.abs(Math.sin((i + 1) * 1.73)) * Math.sin((Math.PI * (i + 1)) / 49))}px`,
                    animationDelay: `${-i * 53}ms`,
                  }}
                />
              ))}
            </div>
            {speechNotice && transientWarningsVisible && (
              <p className="notice" role="status">
                {speechNotice}
              </p>
            )}
            {renderRecoveryHint && (
              <p
                className={`notice ${styles.recoveryNotice} ${fadingRecoveryHint ? styles.recoveryNoticeFading : ""}`}
                aria-hidden={fadingRecoveryHint || undefined}
                onTransitionEnd={(e) => {
                  if (fadingRecoveryHint && e.propertyName === "opacity") {
                    setRenderRecoveryHint(false);
                    setFadingRecoveryHint(false);
                  }
                }}
              >
                Committed answers are saved on the server; any unsaved words may
                need continuing. If your answer was interrupted, please continue
                from where you left off. Your original clock keeps running.
              </p>
            )}
            {remaining !== null && remaining < 60000 && remaining > 0 && (
              <p className={styles.hint}>
                Less than a minute remains. The interview will end at the time
                cap.
              </p>
            )}
            {welcoming && (
              <div className="actions">
                <button
                  className="button"
                  disabled={
                    !["listening", "waiting", "collecting"].includes(state)
                  }
                  onClick={() => voice.current?.send({ type: "begin" })}
                >
                  Begin questions
                </button>
                <p className={styles.hint}>
                  Your welcome and optional introduction are unscored. The
                  interview clock is running.
                </p>
              </div>
            )}
            <div className={styles.controls}>
              <button
                className={muted ? styles.selected : ""}
                aria-pressed={muted}
                onClick={() => {
                  const next = !muted;
                  setMuted(next);
                  voice.current?.setMuted(next);
                }}
              >
                <span aria-hidden>
                  <svg
                    width="22"
                    height="22"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.7"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <rect x="9" y="2" width="6" height="12" rx="3" />
                    <path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8" />
                    {muted && <path d="m3 3 18 18" />}
                  </svg>
                </span>
                {muted ? "Unmute" : "Mute"}
              </button>
              <button onClick={() => voice.current?.send({ type: "repeat" })}>
                <span aria-hidden>
                  <svg
                    width="22"
                    height="22"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.7"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d="M20 7v5h-5M20 12a8 8 0 1 0-2 5M20 7v5" />
                  </svg>
                </span>
                Repeat question
              </button>
              {!welcoming && (
                <button
                  disabled={
                    skipBusy ||
                    state === "connecting" ||
                    state === "reconnecting" ||
                    state === "saving your last answer"
                  }
                  onClick={() => {
                    if (skipBusy) return;
                    setSkipBusy(true);
                    voice.current?.send({ type: "next_question" });
                  }}
                >
                  <span aria-hidden>
                    <svg
                      width="22"
                      height="22"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.7"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    >
                      <path d="M5 5l10 7-10 7V5zM19 5v14" />
                    </svg>
                  </span>
                  Skip question
                </button>
              )}
              <button
                className={styles.end}
                onClick={() => setEndConfirm(true)}
              >
                <span aria-hidden>
                  <svg
                    width="22"
                    height="22"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.7"
                    strokeLinecap="round"
                  >
                    <path d="m6 6 12 12M18 6 6 18" />
                  </svg>
                </span>
                End interview
              </button>
            </div>
            {endConfirm && (
              <section
                className={`panel ${styles.confirm}`}
                role="alertdialog"
                aria-modal="false"
                aria-label="End interview"
              >
                <h3>Finish your interview?</h3>
                <p>Your committed answers will be saved for review.</p>
                <div className="actions">
                  <button className="button" onClick={end}>
                    Finish &amp; save
                  </button>
                  <button
                    className="button secondary"
                    onClick={() => setEndConfirm(false)}
                  >
                    Keep talking
                  </button>
                </div>
              </section>
            )}
            <div className={styles.elapsed}>
              <div
                role="progressbar"
                aria-label="Interview elapsed time"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(progress * 100)}
              >
                <span style={{ width: `${progress * 100}%` }} />
              </div>
              <p>
                Your audio is transcribed live; no recording is stored. Say
                “give me a second” or “pass” any time.
              </p>
            </div>
          </>
        )}
        {stage === "done" && (
          <section className={`panel ${styles.receipt}`}>
            <span className={styles.receiptMark} aria-hidden>
              ✓
            </span>
            <span className="badge">Interview saved</span>
            <h1>Your interview has been saved.</h1>
            <p>
              Your committed answers are with{" "}
              {info?.recruiter_name || "the recruiter"}. They’ll review them
              when the assessment is ready.
            </p>
            <dl>
              <div>
                <dt>Report</dt>
                <dd>Prepared for the recruiter separately</dd>
              </div>
              <div>
                <dt>Retention</dt>
                <dd>30 days from creation, or sooner if deleted</dd>
              </div>
              {info?.resume && (
                <div>
                  <dt>Reference</dt>
                  <dd>{info.resume.id.slice(0, 12)}</dd>
                </div>
              )}
            </dl>
            <p>You can close this tab.</p>
          </section>
        )}
        {stage === "declined" && (
          <section className={`panel ${styles.receipt}`}>
            <span className="badge">Your choice is respected</span>
            <h1>No interview started.</h1>
            <p>
              No microphone access was requested. No audio or transcript was
              recorded.
            </p>
            <button
              className="button secondary"
              onClick={() => setStage("intro")}
            >
              Review consent again
            </button>
          </section>
        )}
        {stage === "removed" && (
          <section className={`panel ${styles.receipt}`}>
            <h1>This attempt is no longer available.</h1>
            <p>The interview was deleted. Your microphone has stopped.</p>
          </section>
        )}
        {responseNotice && stage === "active" && (
          <div
            className={transientWarningsVisible ? "notice" : undefined}
            role="status"
          >
            {transientWarningsVisible && responseNotice}{" "}
            <button
              className="text-button"
              onClick={() => {
                setResponseNotice("");
                voice.current?.send({ type: "retry" });
              }}
            >
              Retry Rin’s response
            </button>
          </div>
        )}
        {error && stage !== "load_error" && (
          <div className="error" role="alert">
            {error}{" "}
            {stage === "active" && reconnectStopped && (
              <button
                className="text-button"
                disabled={busy}
                onClick={() => beginActiveRecovery(false)}
              >
                Resume interview
              </button>
            )}
          </div>
        )}
      </main>
      <footer className={styles.footer}>
        <span>AI interview · Your answers, in your words</span>
        <Link href="/privacy">Privacy &amp; retention</Link>
      </footer>
    </div>
  );
}

function PreparationSteps({
  active,
  duration,
}: {
  active: 1 | 2;
  duration: number;
}) {
  const steps = [
    "Agree to how your data is used",
    "Check your microphone and speakers",
    "Interview",
    "Confirmation",
  ];
  return (
    <ol className={styles.steps} aria-label="Interview steps">
      {steps.map((step, i) => (
        <li key={step}>
          <span
            className={i + 1 === active ? styles.activeStep : ""}
            aria-current={i + 1 === active ? "step" : undefined}
          >
            {i + 1 < active ? "✓" : i + 1}
          </span>
          <div>
            <strong>{step}</strong>
            <small>
              {i + 1 === active
                ? "You’re here"
                : i === 2
                  ? `Up to ${duration} minutes, starting when you begin`
                  : i === 3
                    ? "A receipt of your saved interview"
                    : i === 1
                      ? "About one minute"
                      : "Saved"}
            </small>
          </div>
        </li>
      ))}
    </ol>
  );
}

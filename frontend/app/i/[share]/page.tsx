"use client";
import { use, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { api, timeLabel } from "@/lib/api";
import { VoiceClient } from "@/lib/voice";

type Resume = {
  id: string;
  status: string;
  deadline: string | null;
  expires_at: string;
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

export default function Candidate({
  params,
}: {
  params: Promise<{ share: string }>;
}) {
  const { share } = use(params);
  const [info, setInfo] = useState<Info | null>(null);
  const [stage, setStage] = useState("intro");
  const [consent, setConsent] = useState(false);
  const [displayName, setDisplayName] = useState("");
  const [error, setError] = useState("");
  const [state, setState] = useState("ready");
  const [level, setLevel] = useState(0);
  const [mic, setMic] = useState(false);
  const [speaker, setSpeaker] = useState(false);
  const [speakerPlayed, setSpeakerPlayed] = useState(false);
  const [question, setQuestion] = useState("");
  const [remaining, setRemaining] = useState<number | null>(null);
  const [muted, setMuted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [endConfirm, setEndConfirm] = useState(false);
  const voice = useRef<VoiceClient | null>(null);
  const deadline = useRef(0);
  const offset = useRef(0);
  useEffect(() => {
    api<Info>(`/candidate/${share}`)
      .then((data) => {
        setInfo(data);
        if (
          data.resume &&
          ["processing", "completed", "incomplete", "report_failed"].includes(
            data.resume.status,
          )
        ) {
          setStage("done");
        } else if (data.resume) {
          setConsent(true);
          setStage("equipment");
        }
      })
      .catch((e) => setError(e.message));
    return () => {
      voice.current?.dispose();
    };
  }, [share]);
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
      await api(`/candidate/${share}/consent`, "POST", {
        accepted: true,
        disclosure_version: info?.consent_version,
        display_name: displayName.trim(),
      });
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
    voice.current?.dispose();
    const client = new VoiceClient((event) => {
      if (event.type === "state") setState(String(event.state));
      if (event.type === "response") setState("thinking");
      if (event.type === "phrase") setQuestion(String(event.question));
      if (event.type === "ready" || event.type === "clock") {
        deadline.current = Date.parse(String(event.deadline));
        offset.current = Date.parse(String(event.server_time)) - Date.now();
        if (event.type === "ready") setState("listening");
      }
      if (event.type === "clear") setState("listening");
      if (event.type === "answer_saved") {
        setState("thinking");
        setError("");
      }
      if (event.type === "error") setError(String(event.message));
      if (event.type === "unavailable") {
        setStage("removed");
        setError("");
      }
      if (event.type === "completed") {
        setStage("done");
        setError("");
      }
    }, setLevel);
    voice.current = client;
    try {
      await client.prepare();
      setMic(true);
    } catch (e) {
      setError((e as Error).message);
      setMic(false);
    } finally {
      setBusy(false);
    }
  }
  function start() {
    setError("");
    setStage("active");
    voice.current?.context?.resume();
    voice.current?.connect(share);
  }
  function end() {
    setState("saving your last answer");
    voice.current?.send({ type: "end" });
    setEndConfirm(false);
  }
  return (
    <div className="candidate-shell">
      <header className="candidate-nav">
        <Link className="wordmark" href="/">
          <span className="brand-icon">h</span>hirerin
          <span className="brand-dot">.</span>
        </Link>
        <span className="subtle">A thoughtful first round</span>
      </header>
      <main
        id="main"
        className={`candidate-main ${stage === "active" ? "in-call" : ""}`}
      >
        {stage === "intro" && (
          <>
            <div className="eyebrow">YOUR INTERVIEW</div>
            <h1>{info?.role || "Getting things ready…"}</h1>
            {info && (
              <>
                <p>
                  {info.level} · Up to {info.duration_seconds / 60} minutes ·
                  English
                </p>
                <section className="panel consent-panel">
                  <h2>Before we begin</h2>
                  <p>
                    You’ll speak with an AI interviewer on behalf of{" "}
                    {info.recruiter_name}. It will ask questions and follow up
                    on your answers. You can pause, interrupt, correct yourself
                    or pass.
                  </p>
                  <ul className="consent-list">
                    <li>
                      Your microphone audio is streamed to Gnani for
                      transcription. Groq and Google Gemini process interview
                      text.
                    </li>
                    <li>
                      We save your name, transcript, timestamps, consent and
                      assessment. The recruiter can review them. Hirerin retains
                      no raw audio.
                    </li>
                    <li>
                      Records expire automatically after 30 days. The recruiter
                      can delete them earlier. Provider handling depends on
                      their account settings; see{" "}
                      <Link href="/privacy">privacy details</Link>.
                    </li>
                  </ul>
                  <label htmlFor="candidate-name">
                    Your name
                    <input
                      id="candidate-name"
                      aria-describedby="candidate-name-help"
                      autoComplete="name"
                      maxLength={120}
                      required
                      value={displayName}
                      onChange={(e) => setDisplayName(e.target.value)}
                    />
                  </label>
                  <small id="candidate-name-help">
                    Shown to the recruiter as self-reported. No account needed.
                  </small>
                  <label className="check consent-check">
                    <input
                      type="checkbox"
                      checked={consent}
                      onChange={(e) => setConsent(e.target.checked)}
                    />
                    I agree to microphone processing and the interview data
                    handling described above.
                  </label>
                </section>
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
                        ? "Continue to equipment check →"
                        : "This interview is closed"}
                  </button>
                  <button
                    className="text-button"
                    onClick={() => setStage("declined")}
                  >
                    Decline
                  </button>
                </div>
                <p className="subtle">
                  Microphone access starts only after consent and your
                  equipment-check action.
                </p>
              </>
            )}
          </>
        )}
        {stage === "equipment" && (
          <>
            <div className="eyebrow">
              {info?.resume ? "WELCOME BACK" : "A QUICK EQUIPMENT CHECK"}
            </div>
            <h1>
              {info?.resume ? "Your place is saved." : "Make yourself heard."}
            </h1>
            <p>
              {info?.resume
                ? "We’ll continue the same attempt. The original time cap still applies."
                : "Find a quiet spot. Headphones help when interrupting the interviewer."}
            </p>
            <section className="panel equipment">
              <div className="equipment-row">
                <span className="device-icon" aria-hidden>
                  ◉
                </span>
                <div>
                  <h3>Microphone</h3>
                  <p className="subtle">
                    {mic
                      ? "Say a few words and check the level below."
                      : "Allow your browser to use your microphone."}
                  </p>
                  <div className="mic-meter" aria-label="Microphone level">
                    <div style={{ width: `${Math.max(2, level * 100)}%` }} />
                  </div>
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
              <div className="equipment-row">
                <span className="device-icon" aria-hidden>
                  ♪
                </span>
                <div>
                  <h3>Speakers</h3>
                  <p className="subtle">
                    {speaker
                      ? "You confirmed you can hear the test sound."
                      : "Play a short sound and confirm you can hear it."}
                  </p>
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
                  className="button secondary small"
                  disabled={!mic}
                  onClick={() => {
                    voice.current?.testSpeaker();
                    setSpeakerPlayed(true);
                  }}
                >
                  Play test sound
                </button>
              </div>
            </section>
            <button
              className="button"
              disabled={!mic || !speaker}
              onClick={start}
            >
              {info?.resume ? "Resume interview" : "Start interview"} →
            </button>
            <p className="subtle">
              {info?.resume
                ? "Your original interview clock continues while you reconnect."
                : "Your interview clock starts when the connection is ready."}
            </p>
          </>
        )}
        {stage === "active" && (
          <>
            <div className="call-top">
              <div>
                <span className="eyebrow">{info?.role}</span>
                <p>Take your time. Think out loud.</p>
              </div>
              <div
                className={`timer ${remaining !== null && remaining < 60000 ? "time-warning" : ""}`}
                aria-label="Time remaining"
              >
                {remaining === null ? "—:—" : timeLabel(remaining)}
              </div>
            </div>
            <div className={`voice-orb ${state}`} aria-hidden>
              <div className="orb-inner">h</div>
              <div className="orb-ring" />
            </div>
            <div className="voice-state" role="status">
              <span className="status-dot" />
              {muted
                ? "Microphone muted"
                : {
                    listening: "Listening to you",
                    thinking: "Thinking about your answer",
                    speaking: "Hirerin is speaking",
                    connecting: "Connecting your interview",
                    reconnecting: "Reconnecting your saved interview",
                  }[state] || state}
            </div>
            <div className="question" aria-live="polite">
              <span className="eyebrow">CURRENT QUESTION</span>
              <h2>{question || "Your first question will appear here."}</h2>
            </div>
            {state === "reconnecting" && (
              <p className="notice">
                Your saved answers are safe. We’ll reconnect automatically. An
                unfinished audio fragment may need repeating.
              </p>
            )}
            {remaining !== null && remaining < 60000 && remaining > 0 && (
              <p className="subtle">
                Less than a minute remains. The interview will end at the time
                cap.
              </p>
            )}
            <div className="call-controls">
              <button
                className={`control ${muted ? "selected" : ""}`}
                onClick={() => {
                  const next = !muted;
                  setMuted(next);
                  if (voice.current) voice.current.muted = next;
                }}
                aria-pressed={muted}
              >
                {muted ? "◉ Unmute" : "◉ Mute"}
              </button>
              <button
                className="control"
                onClick={() => voice.current?.send({ type: "repeat" })}
              >
                ↻ Repeat question
              </button>
              <button
                className="control end"
                onClick={() => setEndConfirm(true)}
              >
                End interview
              </button>
            </div>
            {endConfirm && (
              <div
                className="notice"
                role="alertdialog"
                aria-label="End interview"
              >
                <p>
                  Finish now? Your committed answers will be saved for review.
                </p>
                <div className="actions">
                  <button className="button" onClick={end}>
                    Finish & save
                  </button>
                  <button
                    className="button secondary"
                    onClick={() => setEndConfirm(false)}
                  >
                    Keep going
                  </button>
                </div>
              </div>
            )}
          </>
        )}
        {stage === "done" && (
          <div className="receipt">
            <span className="receipt-mark" aria-hidden>
              ✓
            </span>
            <div className="eyebrow">INTERVIEW SAVED</div>
            <h1>
              Thank you for
              <br />
              the conversation.
            </h1>
            <p>
              Your committed answers have been saved. The recruiter will review
              your interview when the assessment is ready.
            </p>
            <p className="subtle">
              You can close this page. Your interview data expires after 30
              days.
            </p>
            {info?.resume && (
              <small>Receipt: {info.resume.id.slice(0, 12)}</small>
            )}
          </div>
        )}
        {stage === "declined" && (
          <div className="receipt">
            <div className="eyebrow">YOUR CHOICE IS RESPECTED</div>
            <h1>No interview started.</h1>
            <p>
              Your microphone was not accessed. You can close this page or
              contact the recruiter about another way to interview.
            </p>
          </div>
        )}
        {stage === "removed" && (
          <div className="receipt">
            <h1>This attempt is no longer available.</h1>
            <p>The interview was deleted. Your microphone has stopped.</p>
          </div>
        )}
        {error && (
          <div className="error" role="alert">
            {error}
            {stage === "active" && (
              <button
                className="text-button"
                onClick={() => voice.current?.send({ type: "retry" })}
              >
                Retry saved turn →
              </button>
            )}
          </div>
        )}
      </main>
      <footer className="candidate-footer">
        <span>AI interview · Your answers, in your words</span>
        <Link href="/privacy">Privacy & retention</Link>
      </footer>
    </div>
  );
}

import { Nav } from "@/components/Nav";
export default function Privacy() {
  return (
    <>
      <Nav />
      <main id="main" className="wrap prose">
        <div className="eyebrow">Privacy & retention</div>
        <h1>
          A clear record.
          <br />A limited footprint.
        </h1>
        <h2>During an interview</h2>
        <p>
          Hirerin is an AI interviewer. With your explicit consent, microphone
          audio is streamed to Gnani for speech recognition. Interview text is
          processed by Groq and Google Gemini to conduct and assess the
          interview. The application does not retain raw audio.
        </p>
        <h2>What we save</h2>
        <p>
          We save your self-reported display name, consent, the transcript,
          timestamps, question delivery status, the generated assessment,
          reviewer decisions and technical diagnostics. The recruiter who
          created your interview can review these records.
        </p>
        <h2>When it expires</h2>
        <p>
          Interview data is retained for 30 days from attempt creation and
          automatically deleted, including reports and conversation checkpoints.
          The recruiter can delete an attempt earlier. Deleted data cannot be
          recovered through Hirerin.
        </p>
        <h2>Service providers</h2>
        <p>
          No retained audio in Hirerin does not imply that speech and model
          providers retain no data. Their handling depends on the account
          configuration and provider terms. Before a public deployment, the
          operator must verify those settings and publish the actual provider
          retention details here and in candidate consent.
        </p>
        <h2>Your choice</h2>
        <p>
          You can decline before microphone access or end the interview at any
          time. No webcam, screen monitoring or cheating scores are used.
        </p>
      </main>
    </>
  );
}

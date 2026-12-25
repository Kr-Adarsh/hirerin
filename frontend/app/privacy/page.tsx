import { Nav } from "@/components/Nav";
import { PublicFooter } from "@/components/PublicFooter";
import styles from "@/components/public.module.css";

export const metadata = { title: "hireRin" };
export default function Privacy() {
  return (
    <>
      <Nav />
      <main id="main" className={`wrap ${styles.privacy}`}>
        <h1 className="d2">Privacy and retention</h1>
        <p className={styles.lead}>
          What hireRin captures, who can see it and when it is deleted. Written
          for candidates first.
        </p>
        <div className={styles.privacySections}>
          <section>
            <h2>During an interview</h2>
            <p>
              Hirerin is an AI interviewer. With your explicit consent,
              microphone audio is streamed to Gnani for speech recognition.
              Interview text is processed by Groq and Google Gemini to conduct
              and assess the interview. Audio is held briefly in memory for
              transcription and recovery, then discarded. The application does
              not store audio recordings.
            </p>
          </section>
          <section>
            <h2>What we save</h2>
            <p>
              We save your self-reported display name, consent, the transcript,
              timestamps, question delivery status, the generated assessment,
              reviewer decisions and technical diagnostics. The recruiter who
              created your interview can review these records.
            </p>
          </section>
          <section>
            <h2>Who can see it</h2>
            <p>
              The recruiter who owns the interview can review its attempts. A
              candidate link creates a private attempt; it does not grant access
              to anyone’s report.
            </p>
          </section>
          <section>
            <h2>When it expires</h2>
            <p>
              Interview data is retained for 30 days from attempt creation and
              automatically deleted, including reports and conversation
              checkpoints. The recruiter can delete an attempt earlier. Deleted
              data cannot be recovered through Hirerin.
            </p>
          </section>
          <section>
            <h2>Service providers</h2>
            <p>
              Gnani processes speech; Groq and Google Gemini process interview
              text. Their retention and data handling depend on the operator’s
              account settings and provider terms. This page does not establish
              zero retention by those providers. Ask the recruiter or service
              operator for the retention settings that apply to your interview
              before consenting if you need that information.
            </p>
          </section>
          <section>
            <h2>Your choice</h2>
            <p>
              You can decline before microphone access or end the interview at
              any time. No webcam, screen monitoring or cheating scores are
              used.
            </p>
          </section>
          <section>
            <h2>A person makes the decision</h2>
            <p>
              The assessment is advice backed by evidence. The recruiter records
              the hiring decision separately. Accent, hesitation and network
              faults are not performance criteria.
            </p>
          </section>
        </div>
      </main>
      <PublicFooter />
    </>
  );
}

import styles from "./public.module.css";

type Node = {
  x: number;
  y: number;
  width: number;
  title: string;
  lines: string[];
  tone?: "pine" | "amber";
};
function Box({ x, y, width, title, lines, tone }: Node) {
  const height = 48 + lines.length * 17;
  return (
    <g>
      <rect
        x={x}
        y={y}
        width={width}
        height={height}
        rx="10"
        fill={
          tone === "pine"
            ? "var(--pine-tint)"
            : tone === "amber"
              ? "var(--amber-tint)"
              : "var(--surface)"
        }
        stroke={
          tone === "pine"
            ? "var(--pine)"
            : tone === "amber"
              ? "var(--amber-line)"
              : "var(--line-strong)"
        }
      />
      <text
        x={x + width / 2}
        y={y + 28}
        textAnchor="middle"
        fill="var(--ink)"
        fontSize="14"
        fontWeight="600"
      >
        {title}
      </text>
      {lines.map((line, i) => (
        <text
          key={line}
          x={x + width / 2}
          y={y + 48 + i * 17}
          textAnchor="middle"
          fill="var(--ink-3)"
          fontSize="12"
        >
          {line}
        </text>
      ))}
    </g>
  );
}
function Arrow({
  path,
  marker,
  dashed = false,
}: {
  path: string;
  marker: string;
  dashed?: boolean;
}) {
  return (
    <path
      d={path}
      stroke="var(--ink-2)"
      strokeWidth="1.5"
      strokeDasharray={dashed ? "5 4" : undefined}
      fill="none"
      markerEnd={`url(#${marker})`}
    />
  );
}
function Arrowhead({ id }: { id: string }) {
  return (
    <defs>
      <marker
        id={id}
        viewBox="0 0 10 10"
        refX="9"
        refY="5"
        markerWidth="7"
        markerHeight="7"
        orient="auto-start-reverse"
      >
        <path
          d="M1 1L9 5L1 9"
          fill="none"
          stroke="var(--ink-2)"
          strokeWidth="1.6"
        />
      </marker>
    </defs>
  );
}
export function ComponentDiagram() {
  const nodes: Node[] = [
    {
      x: 20,
      y: 35,
      width: 200,
      title: "Candidate browser",
      lines: ["Consent, mic, AudioWorklet", "Clear after speech confirmation"],
    },
    {
      x: 20,
      y: 170,
      width: 200,
      title: "Recruiter browser",
      lines: ["Setup, report, decision"],
    },
    {
      x: 290,
      y: 100,
      width: 190,
      title: "HTTPS / WebSockets",
      lines: ["Caddy in deployment config", "Private attempt credential"],
    },
    {
      x: 550,
      y: 25,
      width: 220,
      title: "FastAPI voice session",
      lines: [
        "Silero speech + Smart Turn endpoint",
        "Playback acknowledgements",
        "One owner per attempt",
      ],
      tone: "pine",
    },
    {
      x: 550,
      y: 175,
      width: 220,
      title: "Interview controller",
      lines: ["LangGraph at turn boundaries", "Time, coverage, one writer"],
      tone: "pine",
    },
    {
      x: 840,
      y: 25,
      width: 200,
      title: "Gnani",
      lines: ["Streaming STT and TTS", "Buffered audio recovery"],
      tone: "amber",
    },
    {
      x: 840,
      y: 130,
      width: 200,
      title: "Groq",
      lines: ["Live interviewer (default)", "Quota-aware + Gemini fallback"],
      tone: "amber",
    },
    {
      x: 840,
      y: 235,
      width: 200,
      title: "Google Gemini",
      lines: ["Span-ID eval, audit & review", "Optional analyst: off"],
      tone: "amber",
    },
    {
      x: 550,
      y: 320,
      width: 220,
      title: "PostgreSQL",
      lines: ["Turns, consent, checkpoints", "Durable evaluation jobs"],
    },
  ];
  return (
    <figure className={`panel ${styles.diagram}`} tabIndex={0}>
      <svg
        viewBox="0 0 1060 420"
        role="img"
        aria-labelledby="components-title components-description"
        style={{ width: "100%", minWidth: 760, height: "auto" }}
      >
        <title id="components-title">Application components</title>
        <desc id="components-description">
          Browsers connect to an owned FastAPI session and interview controller.
          Speech and model providers are separate from PostgreSQL persistence.
          The optional analyst is disabled.
        </desc>
        <Arrowhead id="components-arrow" />
        {nodes.map((node) => (
          <Box key={node.title} {...node} />
        ))}
        {[
          "M220 76L290 128",
          "M220 203L290 156",
          "M480 140L550 85",
          "M660 124L660 175",
          "M770 67L840 62",
          "M770 99L840 166",
          "M660 257L660 320",
        ].map((path) => (
          <Arrow key={path} path={path} marker="components-arrow" />
        ))}
        <Arrow path="M770 235L840 273" marker="components-arrow" />
        <text x="20" y="410" fill="var(--ink-3)" fontSize="12">
          Audio frames stay outside LangGraph. The controller owns committed
          progression.
        </text>
      </svg>
      <figcaption>
        The deployment uses one asynchronous API process, PostgreSQL and Caddy
        for HTTPS and WebSockets. Each candidate has a private attempt and one
        active owner; speech and model work have separate capacity limits.
      </figcaption>
    </figure>
  );
}
export function TurnDiagram() {
  const rows = [
    { y: 64, from: 80, to: 270, label: "Speech, local acoustic endpoint" },
    {
      y: 110,
      from: 270,
      to: 460,
      label: "Save confirmed input; prepare context",
    },
    { y: 156, from: 460, to: 740, label: "Objective + latest answer" },
    {
      y: 202,
      from: 740,
      to: 270,
      label: "Structured JSON reply OR silent listen",
    },
    {
      y: 248,
      from: 270,
      to: 80,
      label: "Response audio; browser confirms playback",
    },
    {
      y: 326,
      from: 80,
      to: 270,
      label: "Continuous microphone audio; Silero confirms speech",
    },
    {
      y: 372,
      from: 270,
      to: 80,
      label: "Clear old playback; acknowledge heard audio",
    },
    {
      y: 418,
      from: 270,
      to: 740,
      label: "Cancel model / TTS, discard stale chunks",
    },
  ];
  return (
    <figure className={`panel ${styles.diagram}`} tabIndex={0}>
      <svg
        viewBox="0 0 840 450"
        role="img"
        aria-labelledby="turn-title"
        style={{ width: "100%", minWidth: 680, height: "auto" }}
      >
        <title id="turn-title">One live turn, including an interruption</title>
        <Arrowhead id="turn-arrow" />
        {[
          { x: 80, name: "Candidate" },
          { x: 270, name: "Voice session" },
          { x: 460, name: "State + controller" },
          { x: 740, name: "Model + TTS" },
        ].map(({ x, name }) => (
          <g key={name}>
            <text
              x={x}
              y="22"
              textAnchor="middle"
              fontSize="14"
              fontWeight="600"
              fill="var(--ink)"
            >
              {name}
            </text>
            <path
              d={`M${x} 34V444`}
              stroke="var(--line)"
              strokeDasharray="3 5"
            />
          </g>
        ))}
        <rect
          x="40"
          y="286"
          width="760"
          height="152"
          rx="10"
          fill="var(--mark-tint)"
          stroke="var(--amber-line)"
        />
        {rows.map(({ y, from, to, label }) => (
          <g key={label}>
            <Arrow path={`M${from} ${y}L${to} ${y}`} marker="turn-arrow" />
            <text
              x={(from + to) / 2}
              y={y - 9}
              textAnchor="middle"
              fill="var(--ink-3)"
              fontSize="12"
            >
              {label}
            </text>
          </g>
        ))}
      </svg>
      <figcaption>
        A listen action stays silent; the audio branch runs only for a spoken
        response. Only confirmed playback counts as heard. Generation fencing
        rejects stale output after resumed speech or interruption.
      </figcaption>
    </figure>
  );
}

import { useEffect, useRef, useState } from "react";
import type { Conversation, PanelProps } from "@/lib/types";

const demos = [
  ["Check slots", "Show me open slots tomorrow evening"],
  ["Book #1", "1"],
  ["Safety alert", "I have severe pain. Can someone help?"],
];
const clock = new Intl.DateTimeFormat("en-US", {
  hour: "numeric",
  minute: "2-digit",
  timeZone: "Asia/Kolkata",
});
const human = (c: Conversation) => c.state === "HUMAN_HANDOFF";
const name = (c: Conversation) => c.patient_name || c.patient_phone_e164;

export default function InboxPanel({ data, mutate }: PanelProps) {
  const [selected, select] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [demo, setDemo] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const log = useRef<HTMLDivElement>(null);
  const threads = [...data.conversations].sort(
    (a, b) => Number(human(b)) - Number(human(a)),
  );
  const current = threads.find((c) => c.id === selected) ?? threads[0];
  const last = current?.messages.at(-1)?.id;
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [current?.id, last]);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function simulate(text: string, custom = false) {
    void run(async () => {
      const result = await mutate("simulator/send", { body: text.trim() });
      select(result.conversation_id);
      if (custom) setDemo("");
    });
  }
  const draft = drafts[current?.id] ?? "";
  const reason = current?.handoff_reason;
  return (
    <section className="panel inbox">
      <div className="panelHead row">
        <svg className="icon" viewBox="0 0 24 24">
          <path d="M5 4h14q2 0 2 2v10q0 2-2 2H9l-6 4V6q0-2 2-2zM7 9h10M7 13h6" />
        </svg>
        <h2>Patient inbox</h2>
        <span className="count">{threads.length}</span>
      </div>
      {error && (
        <div role="alert" className="alert">
          {error}
        </div>
      )}
      <div className="inboxBody">
        <div className="threads scroll" aria-label="Conversations">
          {threads.length === 0 && (
            <p className="empty">No conversations yet</p>
          )}
          {threads.map((c, i) => (
            <button
              className="thread"
              key={c.id}
              aria-pressed={c.id === current.id}
              onClick={() => {
                select(c.id);
                setError("");
              }}
            >
              <span className={"avatar tint" + (i % 4)}>
                {name(c)
                  .split(" ")
                  .map((n) => n[0])
                  .slice(0, 2)
                  .join("")
                  .toUpperCase()}
              </span>
              <span className="snippet">
                <b>{name(c)}</b>
                {human(c) ? (
                  <span className="needed">Human needed</span>
                ) : (
                  <small>{c.messages.at(-1)?.body || c.state}</small>
                )}
              </span>
            </button>
          ))}
        </div>
        {!current ? (
          <div className="empty">
            <b>Your inbox is clear</b>Send a demo message below to start a
            thread.
          </div>
        ) : (
          <div className="chat">
            <div className="chatHead row">
              <div>
                <b>{name(current)}</b>
                <small>
                  {current.channel === "web_simulator"
                    ? "Simulator"
                    : "WhatsApp"}{" "}
                  · {current.patient_phone_e164}
                </small>
              </div>
              {current.state !== "CLOSED" ? (
                <button
                  className="push outline"
                  disabled={busy}
                  onClick={() =>
                    run(async () => {
                      await mutate(`conversations/${current.id}/state`, {
                        state: human(current) ? "ACTIVE" : "HUMAN_HANDOFF",
                      });
                    })
                  }
                >
                  {human(current) ? "Resume AI" : "Take over"}
                </button>
              ) : (
                <small>Closed</small>
              )}
            </div>
            {human(current) && (
              <div className="alert safety" role="alert">
                <b>
                  {reason?.startsWith("medical_red_flag:")
                    ? "Safety alert"
                    : "Human needed"}
                </b>
                {reason
                  ? reason
                      .replace("medical_red_flag:", "")
                      .replaceAll("_", " ") + " · "
                  : ""}
                AI replies paused
              </div>
            )}
            <div
              className="messages scroll"
              ref={log}
              role="log"
              aria-label="Message history"
            >
              {current.messages.map((m) => (
                <div key={m.id} className={"bubble " + m.direction}>
                  {m.body}
                  <time dateTime={m.created_at}>
                    {clock.format(new Date(m.created_at))}
                  </time>
                </div>
              ))}
            </div>
            <form
              className="composer row"
              onSubmit={(e) => {
                e.preventDefault();
                void run(async () => {
                  await mutate(`conversations/${current.id}/reply`, {
                    body: draft.trim(),
                  });
                  setDrafts((prev) => ({ ...prev, [current.id]: "" }));
                });
              }}
            >
              <input
                aria-label="Manual reply"
                placeholder="Write a reply…"
                value={draft}
                maxLength={2000}
                disabled={busy || current.state === "CLOSED"}
                onChange={(e) =>
                  setDrafts({ ...drafts, [current.id]: e.target.value })
                }
              />
              <button
                className="solid"
                aria-label="Send reply"
                disabled={busy || !draft.trim() || current.state === "CLOSED"}
              >
                <svg className="icon" viewBox="0 0 24 24">
                  <path d="M3 10 21 3l-7 18-3-8zM11 13 21 3" />
                </svg>
              </button>
            </form>
          </div>
        )}
      </div>
      <div className="sim">
        <div className="row beats">
          <b className="row">
            <svg className="icon" viewBox="0 0 24 24">
              <path d="M8 3h8m-6 0v7l-6 9q-1 2 1 2h14q2 0 1-2l-6-9V3M8 14h8" />
            </svg>
            Demo simulator
          </b>
          {demos.map(([label, text]) => (
            <button
              key={label}
              title={text}
              disabled={busy}
              onClick={() => simulate(text)}
            >
              {label}
            </button>
          ))}
        </div>
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            simulate(demo, true);
          }}
        >
          <input
            placeholder="Message as a demo patient…"
            aria-label="Simulator message"
            maxLength={2000}
            value={demo}
            disabled={busy}
            onChange={(e) => setDemo(e.target.value)}
          />
          <button className="outline" disabled={busy || !demo.trim()}>
            Send
          </button>
        </form>
      </div>
    </section>
  );
}

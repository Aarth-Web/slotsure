import { useState } from "react";
import type { PanelProps } from "@/lib/types";
import WalkInModal from "./WalkInModal";

const clock = new Intl.DateTimeFormat("en-US", {
  timeZone: "Asia/Kolkata",
  hour: "numeric",
  minute: "2-digit",
});
const day = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
const dayName = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "numeric",
  month: "short",
  weekday: "short",
});

type Props = PanelProps & { date: string; choose: (value: string) => void };

export default function SchedulePanel({ data, mutate, date, choose }: Props) {
  const [provider, setProvider] = useState("");
  const [modal, setModal] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const today = data.clinic.local_today;
  const tomorrow = new Date(Date.parse(today) + 86400000)
    .toISOString()
    .slice(0, 10);
  const appointments = data.appointments.filter(
    (a) =>
      day.format(new Date(a.start_at)) === date &&
      (!provider || provider === a.provider_id),
  );
  const loading = data.clinic.target_date !== date;

  async function cancel(id: string) {
    setBusy(id);
    setError("");
    try {
      await mutate(`appointments/${id}/cancel`, undefined);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  return (
    <section className="panel schedule">
      <div className="panelHead row">
        <svg className="icon" viewBox="0 0 24 24">
          <rect x="3" y="5" width="18" height="16" rx="3" />
          <path d="M7 3v4m10-4v4M3 10h18M7 14h3m4 0h3M7 17h3" />
        </svg>
        <h2>Schedule</h2>
        <span className="count">{loading ? "…" : appointments.length}</span>
        <button className="solid push" onClick={() => setModal(true)}>
          ＋ Walk-in
        </button>
      </div>
      <div className="filters row">
        <div className="segments">
          <button aria-pressed={date === today} onClick={() => choose(today)}>
            Today
          </button>
          <button
            aria-pressed={date === tomorrow}
            onClick={() => choose(tomorrow)}
          >
            Tomorrow
          </button>
        </div>
        <select
          className="push"
          value={provider}
          onChange={(e) => setProvider(e.target.value)}
          aria-label="Provider filter"
        >
          <option value="">All providers</option>
          {data.providers.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </div>
      <div className="dayLabel row">
        {dayName.format(new Date(date))}
        <span className="push">Patient & visit</span>
      </div>
      {error && (
        <p role="alert" className="alert">
          {error}
        </p>
      )}
      <div className="visits scroll">
        {loading ? (
          <div className="empty">Loading schedule…</div>
        ) : appointments.length === 0 ? (
          <div className="empty">
            <b>No appointments</b>Choose another day or add a walk-in.
          </div>
        ) : (
          appointments.map((a) => (
            <div className={"visit " + a.status} key={a.id}>
              <div className="times">
                <b>{clock.format(new Date(a.start_at))}</b>
                <small>{clock.format(new Date(a.end_at))}</small>
              </div>
              <div className="visitInfo">
                <strong>{a.patient_name || a.patient_phone_e164}</strong>
                <span>{a.service_name}</span>
                <small>
                  <i
                    className={
                      data.providers.findIndex((p) => p.id === a.provider_id) %
                        2 ===
                      0
                        ? "teal"
                        : "purple"
                    }
                  />
                  {a.provider_name}
                </small>
              </div>
              {a.status === "CONFIRMED" ? (
                <button
                  className="cancel"
                  aria-label={
                    "Cancel appointment for " +
                    (a.patient_name || a.patient_phone_e164)
                  }
                  disabled={!!busy}
                  onClick={() => cancel(a.id)}
                >
                  {busy === a.id ? "…" : "Cancel"}
                </button>
              ) : (
                <small>{a.status.replace("_", " ")}</small>
              )}
            </div>
          ))
        )}
      </div>
      {modal && (
        <WalkInModal
          data={data}
          mutate={mutate}
          date={date}
          provider={provider}
          close={() => setModal(false)}
          booked={(day, id) => {
            choose(day);
            if (provider) setProvider(id);
            setModal(false);
          }}
        />
      )}
    </section>
  );
}

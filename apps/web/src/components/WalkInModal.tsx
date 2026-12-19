import { useEffect, useRef, useState, type FormEvent } from "react";
import type { PanelProps } from "@/lib/types";

type Props = PanelProps & {
  date: string;
  provider: string;
  close: () => void;
  booked: (date: string, provider: string) => void;
};

export default function WalkInModal({
  data,
  mutate,
  date,
  provider,
  close,
  booked,
}: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => el.close();
  }, []);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = new FormData(e.currentTarget);
    const value = (name: string) => String(fields.get(name) ?? "").trim();
    const phone = value("phone").replace(/[\s()-]/g, "");
    const day = value("date");
    const id = value("provider");
    if (!value("patient")) return setError("Enter a patient name.");
    if (!/^(?:\d{10}|\+[1-9]\d{7,14})$/.test(phone))
      return setError(
        "Enter 10 digits or an international number with a country code.",
      );
    setBusy(true);
    setError("");
    try {
      await mutate("appointments/walkin", {
        patient_name: value("patient"),
        patient_phone_e164: phone.startsWith("+") ? phone : "+91" + phone,
        provider_id: id,
        service_id: value("service"),
        start_at: day + "T" + value("time") + ":00+05:30",
      });
      booked(day, id);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby="walk-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) close();
      }}
    >
      <form onSubmit={submit}>
        <div className="row">
          <h2 id="walk-title">Add walk-in</h2>
          <button
            type="button"
            disabled={busy}
            className="push close"
            aria-label="Close"
            onClick={close}
          >
            ×
          </button>
        </div>
        <label>
          Patient name
          <input
            name="patient"
            required
            maxLength={120}
            autoFocus
            placeholder="Full name"
          />
        </label>
        <label>
          Phone number
          <input
            name="phone"
            required
            type="tel"
            placeholder="+91 98765 43210"
          />
        </label>
        <label>
          Provider
          <select
            name="provider"
            required
            defaultValue={provider || data.providers[0]?.id}
          >
            {data.providers.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Service
          <select name="service" required>
            {data.services.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} · {s.duration_minutes} min · ₹{s.fee_inr}
              </option>
            ))}
          </select>
        </label>
        <div className="pair">
          <label>
            Date
            <input type="date" name="date" required defaultValue={date} />
          </label>
          <label>
            Start time (IST)
            <input type="time" name="time" required />
          </label>
        </div>
        {error && (
          <p role="alert" className="alert">
            {error}
          </p>
        )}
        <button
          className="solid"
          disabled={busy || !data.providers.length || !data.services.length}
        >
          {busy ? "Booking…" : "Book appointment"}
        </button>
      </form>
    </dialog>
  );
}

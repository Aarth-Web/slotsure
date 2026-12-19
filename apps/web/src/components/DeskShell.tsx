"use client";

import { useEffect, useState } from "react";
import type { DeskOverview, Mutate } from "@/lib/types";
import SchedulePanel from "./SchedulePanel";
import InboxPanel from "./InboxPanel";

async function readResponse(response: Response) {
  const data = await response.json().catch(() => null);
  if (response.status === 409)
    throw new Error(
      "This slot is unavailable. Choose another time or provider.",
    );
  if (!response.ok || !data) {
    const detail = data?.detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : (detail?.[0]?.msg ?? "Desk request failed. Please try again."),
    );
  }
  return data;
}

export default function DeskShell() {
  const [data, setData] = useState<DeskOverview>();
  const [date, setDate] = useState("");
  const [error, setError] = useState("");
  const [revision, refresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let loading = false;
    async function poll() {
      if (loading) return;
      loading = true;
      try {
        const query = date ? "?target_date=" + date : "";
        const response = await fetch("/api/desk/overview" + query, {
          cache: "no-store",
          signal: controller.signal,
        });
        const overview = await readResponse(response);
        if (!controller.signal.aborted) {
          setData(overview);
          setError("");
        }
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message);
      } finally {
        loading = false;
      }
    }
    void poll();
    const timer = setInterval(poll, 3000);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  }, [date, revision]);

  const mutate: Mutate = async (path, payload) => {
    const response = await fetch("/api/desk/" + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const result = await readResponse(response);
    refresh((n) => n + 1);
    return result;
  };

  const count = data?.handoff_count ?? 0;
  const selected = date || data?.clinic.target_date || "";
  const choose = (day: string) =>
    setDate(day === data?.clinic.local_today ? "" : day);
  return (
    <>
      <header>
        <div className="bar wrap">
          <div className="brand">
            <svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">
              <rect width="34" height="34" rx="10" fill="#007e70" />
              <path
                d="M9 14v-3h16v5H14v6h11v-2"
                fill="none"
                stroke="white"
                strokeWidth="3.4"
                strokeLinejoin="round"
              />
              <path d="M7 20h6M10 17v6" stroke="#b5fcd3" strokeWidth="2.8" />
            </svg>
            SlotSure
          </div>
          <span className="clinic">{data?.clinic.name ?? "Clinic desk"}</span>
          <div className="push row">
            <span className="sync">
              <i className={error || !data ? "offline" : ""} />
              {error ? "Reconnecting" : data ? "Live" : "Connecting"}
            </span>
            <span
              className={"handoff " + (count ? "urgent" : "")}
              aria-live="polite"
            >
              <svg className="icon" viewBox="0 0 24 24">
                <path d="M5 17h14l-2-4V9a5 5 0 0 0-10 0v4zM10 20q2 2 4 0" />
              </svg>
              {count} handoff{count === 1 ? "" : "s"}
            </span>
          </div>
        </div>
      </header>
      <main className="wrap">
        <div className="title row">
          <h1>Clinic desk</h1>
          <div className="row push">
            <span className="zone">IST</span>
            <input
              type="date"
              aria-label="Schedule date"
              value={selected}
              onChange={(e) => choose(e.target.value)}
            />
          </div>
        </div>
        {error && (
          <div className="alert row" role="alert">
            {error} {data && "Showing last synced data."}
            <button className="push" onClick={() => refresh((n) => n + 1)}>
              Retry
            </button>
          </div>
        )}
        {data ? (
          <div className="workspace">
            <SchedulePanel
              data={data}
              mutate={mutate}
              choose={choose}
              date={selected}
            />
            <InboxPanel data={data} mutate={mutate} />
          </div>
        ) : (
          !error && <p role="status">Loading the schedule and inbox…</p>
        )}
      </main>
    </>
  );
}

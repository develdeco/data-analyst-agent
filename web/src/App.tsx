import { useState } from "react";
import { api, streamEvents } from "./api/client";
import type { Role, RunEvent } from "./api/types";

// Skeleton UI: demo login + Ask with a raw event log. The full UI replaces this.
export function App() {
  const [role, setRole] = useState<Role | null>(null);
  const [question, setQuestion] = useState("");
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);

  async function login(r: Role) {
    await api("/api/session", { method: "POST", body: JSON.stringify({ user_name: "demo", role: r }) });
    setRole(r);
    setThreadId(null);
  }

  async function ask() {
    setEvents([]);
    await streamEvents("/api/ask", { question, thread_id: threadId }, (e) => {
      if (e.type === "run_started") setThreadId(e.thread_id);
      setEvents((prev) => [...prev, e]);
    });
  }

  if (!role) {
    return (
      <main>
        <h1>Lumenkin Analyst</h1>
        <button onClick={() => login("finance")}>Log in as Finance</button>
        <button onClick={() => login("regional_emea")}>Log in as Regional manager (EMEA)</button>
      </main>
    );
  }
  return (
    <main>
      <h1>Ask ({role})</h1>
      <input value={question} onChange={(e) => setQuestion(e.target.value)} size={80} />
      <button onClick={ask}>Ask</button>
      <pre>{events.map((e) => JSON.stringify(e)).join("\n")}</pre>
    </main>
  );
}

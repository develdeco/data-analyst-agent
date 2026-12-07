import type { RunEvent } from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

let expectedRole: string | null = null;

/** The role the UI is showing. Sent with every request: the session cookie is shared by all
 * tabs, so the server answers 409 when another tab has switched role since. */
export function setExpectedRole(role: string | null): void {
  expectedRole = role;
}

export const ROLE_CONFLICT_EVENT = "analyst:role-conflict";

function roleHeader(): Record<string, string> {
  return expectedRole ? { "X-Expected-Role": expectedRole } : {};
}

async function failure(resp: Response): Promise<ApiError> {
  const text = await resp.text();
  let message = text;
  try {
    const body = JSON.parse(text) as { detail?: unknown };
    if (typeof body.detail === "string") message = body.detail;
    else if (body.detail !== undefined) message = JSON.stringify(body.detail);
  } catch {
    // not JSON: keep the raw text
  }
  if (resp.status === 409) window.dispatchEvent(new Event(ROLE_CONFLICT_EVENT));
  return new ApiError(resp.status, message || resp.statusText);
}

/** POST to an SSE endpoint and call onEvent for every event (EventSource is GET-only). */
export async function streamEvents(
  path: string,
  body: unknown,
  onEvent: (e: RunEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream", ...roleHeader() },
    body: JSON.stringify(body),
    signal,
  });
  if (!resp.ok || !resp.body) throw await failure(resp);
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const flush = (chunk: string) => {
    const data = chunk
      .split("\n")
      .filter((l) => l.startsWith("data:"))
      .map((l) => l.slice(5).trimStart())
      .join("\n");
    if (data) onEvent(JSON.parse(data) as RunEvent);
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let idx: number;
    while ((idx = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      flush(chunk);
    }
  }
  if (buffer.trim()) flush(buffer);
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...roleHeader(), ...(init?.headers ?? {}) },
  });
  if (!resp.ok) throw await failure(resp);
  return (await resp.json()) as T;
}

export function errorMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

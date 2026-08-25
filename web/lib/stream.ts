import type { ChatEvent } from "./types";

// By default the browser talks same-origin (`/api/*`) and Next rewrites proxy to the bridge.
// If that proxy buffers the SSE stream, set NEXT_PUBLIC_BRIDGE_URL=http://localhost:8000 to hit
// the bridge directly (CORS is enabled there) — frames then arrive without proxy buffering.
export const BRIDGE = process.env.NEXT_PUBLIC_BRIDGE_URL ?? "";

// POST a turn to the SSE bridge and invoke `onEvent` for each streamed event. Resolves when the
// stream ends; rejects only on a transport-level failure (aborts resolve quietly).
export type Attachment = { name: string; content: string; encoding?: "text" | "base64" };

export async function streamChat(opts: {
  message: string;
  sessionId: string;
  skill?: string;
  model?: string;
  unlock?: boolean; // operator opt-in: let the skill create/modify/add files this session
  autonomous?: boolean; // let Jarvis pick/switch the skill for the task (default on server-side)
  effort?: string; // per-request reasoning depth: low | medium | high (undefined → skill default)
  resume?: boolean; // re-hydrate the stored transcript as context (first send after opening history)
  files?: Attachment[];
  endpoint?: string; // default "/api/chat"; "/api/save" for the explicit save-as-PR flow
  onEvent: (event: ChatEvent) => void;
  signal?: AbortSignal;
}): Promise<void> {
  const res = await fetch(`${BRIDGE}${opts.endpoint ?? "/api/chat"}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message: opts.message,
      session_id: opts.sessionId,
      skill: opts.skill,
      model: opts.model,
      unlock: opts.unlock,
      autonomous: opts.autonomous,
      effort: opts.effort,
      resume: opts.resume,
      files: opts.files,
    }),
    signal: opts.signal,
  });

  if (!res.ok || !res.body) {
    const detail = await res.text().catch(() => "");
    throw new Error(`bridge ${res.status} ${res.statusText}${detail ? ` — ${detail}` : ""}`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  // SSE line terminators may be \n, \r\n, or \r (spec) — a proxy that re-frames to CRLF
  // must not stall the stream forever. Normalize per chunk, carrying a trailing \r across
  // chunk boundaries so a split \r\n isn't turned into two newlines.
  let pendingCR = false;
  const normalize = (s: string): string => {
    if (pendingCR && s.startsWith("\n")) s = s.slice(1);
    pendingCR = s.endsWith("\r");
    return s.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += normalize(decoder.decode(value, { stream: true }));

      // SSE frames are separated by a blank line.
      let sep: number;
      while ((sep = buffer.indexOf("\n\n")) !== -1) {
        const frame = buffer.slice(0, sep);
        buffer = buffer.slice(sep + 2);
        // Per the spec, a frame's data: lines concatenate (joined by \n) into ONE payload —
        // parsing each line separately dropped any event a sender split across lines.
        const data = frame
          .split("\n")
          .filter((l) => l.startsWith("data:"))
          .map((l) => l.slice(5).replace(/^ /, ""))
          .join("\n")
          .trim();
        if (!data) continue;
        try {
          opts.onEvent(JSON.parse(data) as ChatEvent);
        } catch {
          /* ignore malformed frame */
        }
      }
    }
  } catch (err) {
    if ((err as Error)?.name === "AbortError") return;
    throw err;
  }
}

// Apply one streamed event to an assistant message's ordered parts, returning a new array.
export function applyToParts(parts: import("./types").Part[], event: ChatEvent) {
  const next = parts.slice();
  const last = next[next.length - 1];

  switch (event.type) {
    case "block_start":
      next.push(event.block === "thinking" ? { kind: "thinking", text: "" } : { kind: "text", text: "" });
      return next;

    case "text":
      if (last && last.kind === "text") next[next.length - 1] = { ...last, text: last.text + event.delta };
      else next.push({ kind: "text", text: event.delta });
      return next;

    case "thinking":
      if (last && last.kind === "thinking") next[next.length - 1] = { ...last, text: last.text + event.delta };
      else next.push({ kind: "thinking", text: event.delta });
      return next;

    case "tool_use":
      next.push({ kind: "tool", id: event.id, name: event.name, summary: event.summary, input: event.input });
      return next;

    case "tool_result": {
      for (let i = next.length - 1; i >= 0; i--) {
        const p = next[i];
        if (p.kind === "tool" && p.id === event.tool_id) {
          next[i] = { ...p, result: { ok: event.ok, text: event.text } };
          break;
        }
      }
      return next;
    }

    default:
      return next;
  }
}

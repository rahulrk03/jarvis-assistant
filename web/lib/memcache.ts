// Offline memory-only Q&A. While online we mirror the persistent memory files to localStorage;
// when the bridge is unreachable, JARVIS can still answer from that cache via a local keyword
// search (no API, no model — honest retrieval, clearly framed as "from memory"). This is the
// fallback that makes going offline degrade with grace instead of just erroring.

const KEY = "jarvis-memory-cache";

type MemFile = { name: string; content: string };
const STOP = new Set([
  "the", "and", "for", "with", "that", "this", "from", "your", "you", "are", "was", "what",
  "how", "why", "when", "where", "which", "into", "out", "have", "has", "had", "did", "does",
  "can", "could", "would", "should", "about", "tell", "show", "give", "any", "all", "get",
]);

function tokens(s: string): string[] {
  return (s.toLowerCase().match(/[a-z0-9]{3,}/g) ?? []).filter((w) => !STOP.has(w));
}

// Mirror the server's memory files locally (best-effort; silent if offline/unavailable).
export async function cacheMemory(): Promise<void> {
  try {
    const list = (await fetch("/api/memory").then((r) => r.json())) as { files?: { name: string }[] };
    const files: MemFile[] = [];
    for (const f of list.files ?? []) {
      try {
        const doc = (await fetch(`/api/memory/${encodeURIComponent(f.name)}`).then((r) => r.json())) as MemFile;
        if (doc?.content) files.push({ name: f.name, content: doc.content });
      } catch {
        /* skip a file that won't load */
      }
    }
    if (files.length) localStorage.setItem(KEY, JSON.stringify(files));
  } catch {
    /* offline / no bridge — keep whatever cache we already have */
  }
}

function loadCache(): MemFile[] {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(v) ? v : [];
  } catch {
    return [];
  }
}

export function hasMemoryCache(): boolean {
  return loadCache().length > 0;
}

// Split a file into blocks (paragraphs / markdown sections) so retrieval returns a focused snippet.
function blocks(content: string): string[] {
  return content
    .split(/\n\s*\n+/)
    .map((b) => b.trim())
    .filter((b) => b.length > 12);
}

// Best-matching memory snippet for a query (keyword overlap), or null if nothing relevant.
export function recallFromMemory(query: string): { name: string; snippet: string } | null {
  const q = new Set(tokens(query));
  if (q.size === 0) return null;
  let best: { name: string; snippet: string; score: number } | null = null;
  for (const file of loadCache()) {
    for (const block of blocks(file.content)) {
      const bt = tokens(block);
      if (bt.length === 0) continue;
      let hits = 0;
      for (const t of bt) if (q.has(t)) hits++;
      // Normalize so a short, on-topic block beats a long one that merely mentions a word once.
      const score = hits === 0 ? 0 : hits + hits / bt.length;
      if (score > 0 && (!best || score > best.score)) {
        best = { name: file.name, snippet: block.slice(0, 600), score };
      }
    }
  }
  return best && best.score >= 2 ? { name: best.name, snippet: best.snippet } : null;
}

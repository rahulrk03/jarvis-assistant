// Natural-language skill composition — detect when one message describes a *sequence* of steps
// ("debug the failing job, and then write up the findings") and split it so Jarvis can run them in
// order, carrying each step's findings into the next. Conservative: only splits on explicit
// sequencing phrases, so ordinary prose ("back then", "if X then Y") isn't broken apart.

const SEP = /\s*(?:\band then\b|\bafter that\b|\bfollowed by\b|,\s*then\b|;\s*then\b)\s*/i;

// Return the ordered segments if the prompt describes a chain (≥2 steps), else an empty array.
export function parseChain(prompt: string): string[] {
  const text = (prompt || "").trim();
  if (text.length < 12) return [];
  const segs = text
    .split(SEP)
    .map((s) => s.trim().replace(/^(?:and|then|,)\s+/i, "").trim())
    .filter((s) => s.length > 2);
  return segs.length >= 2 ? segs : [];
}

// Build the message for a follow-on step, carrying the previous step's result as context.
export function chainStepMessage(previousResult: string, step: string): string {
  const ctx = previousResult.trim().slice(0, 800);
  return ctx
    ? `[Continuing a multi-step task. The previous step produced:\n${ctx}\n\nNow do this next step:] ${step}`
    : step;
}

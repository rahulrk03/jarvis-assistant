"use client";

import { type ComponentPropsWithoutRef, type ReactNode, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { CopyButton, downloadText } from "./CopyButton";

// Map a code fence's language tag to a sensible download extension.
const EXT: Record<string, string> = {
  python: "py", py: "py", javascript: "js", js: "js", typescript: "ts", ts: "ts",
  tsx: "tsx", jsx: "jsx", sql: "sql", json: "json", yaml: "yml", yml: "yml",
  bash: "sh", sh: "sh", shell: "sh", html: "html", css: "css", md: "md", markdown: "md",
};

function textOf(node: ReactNode): string {
  if (node == null || node === false) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  // React element with children
  const props = (node as { props?: { children?: ReactNode } }).props;
  return props ? textOf(props.children) : "";
}

// Inline unified-diff view: green additions / red removals / muted hunk headers.
function DiffInline({ code }: { code: string }) {
  return (
    <pre className="diff-block">
      {code.split("\n").map((line, i) => {
        const c = line[0];
        const cls =
          line.startsWith("+++") || line.startsWith("---")
            ? "diff-file"
            : line.startsWith("@@")
              ? "diff-hunk"
              : c === "+"
                ? "diff-add"
                : c === "-"
                  ? "diff-del"
                  : "";
        return (
          <div key={i} className={`diff-line ${cls}`}>
            {line || " "}
          </div>
        );
      })}
    </pre>
  );
}

// One row of a side-by-side diff: a "before" cell and an "after" cell (either may be empty).
type SbsRow = { kind: "ctx" | "change" | "meta"; left?: string; right?: string; meta?: string };

// Re-shape a unified diff into aligned before/after rows. Runs of '-'/'+' within a hunk are paired
// by position; context lines appear on both sides; file/hunk headers become full-width meta rows.
function toSideBySide(code: string): SbsRow[] {
  const rows: SbsRow[] = [];
  let dels: string[] = [];
  let adds: string[] = [];
  const flush = () => {
    const n = Math.max(dels.length, adds.length);
    for (let i = 0; i < n; i++) rows.push({ kind: "change", left: dels[i], right: adds[i] });
    dels = [];
    adds = [];
  };
  for (const line of code.split("\n")) {
    if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")) {
      flush();
      rows.push({ kind: "meta", meta: line });
    } else if (line[0] === "-") {
      dels.push(line.slice(1));
    } else if (line[0] === "+") {
      adds.push(line.slice(1));
    } else {
      flush();
      const t = line.slice(1);
      rows.push({ kind: "ctx", left: t, right: t });
    }
  }
  flush();
  return rows;
}

function DiffSideBySide({ code }: { code: string }) {
  const rows = toSideBySide(code);
  return (
    <pre className="diff-block grid grid-cols-2 gap-x-3">
      {rows.map((r, i) =>
        r.kind === "meta" ? (
          <div key={i} className="diff-line diff-hunk col-span-2">
            {r.meta}
          </div>
        ) : (
          <div key={i} className="contents">
            <div className={`diff-line ${r.kind === "change" && r.left !== undefined ? "diff-del" : ""}`}>
              {r.left ?? " "}
            </div>
            <div className={`diff-line ${r.kind === "change" && r.right !== undefined ? "diff-add" : ""}`}>
              {r.right ?? " "}
            </div>
          </div>
        ),
      )}
    </pre>
  );
}

// Unified diff with a toggle between inline and side-by-side views.
function DiffView({ code }: { code: string }) {
  const [sbs, setSbs] = useState(false);
  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setSbs((v) => !v)}
        className="absolute right-1.5 top-1.5 z-10 rounded-md bg-bg-elevated/80 px-1.5 py-0.5 text-[11px] text-text-faint backdrop-blur transition-colors hover:text-text"
        title="Toggle inline / side-by-side"
      >
        {sbs ? "Inline" : "Side-by-side"}
      </button>
      {sbs ? <DiffSideBySide code={code} /> : <DiffInline code={code} />}
    </div>
  );
}

// A fenced code block with a hover toolbar (Copy + Download). Inline code is left untouched.
function Pre({ children }: ComponentPropsWithoutRef<"pre">) {
  const code = textOf(children).replace(/\n$/, "");
  // Pull the language from the inner <code class="language-xxx">
  const cls =
    (Array.isArray(children) ? children[0] : children) as { props?: { className?: string } } | undefined;
  const lang = /language-(\w+)/.exec(cls?.props?.className ?? "")?.[1] ?? "";
  const ext = EXT[lang] ?? "txt";

  const isDiff = lang === "diff" || lang === "patch";

  return (
    <div className="group relative">
      <div className="absolute right-1.5 top-1.5 z-10 flex gap-1 opacity-0 transition-opacity group-hover:opacity-100">
        <CopyButton text={code} className="bg-bg-elevated/80 backdrop-blur" />
        {!isDiff && (
          <button
            type="button"
            onClick={() => downloadText(code, `snippet.${ext}`)}
            title="Download"
            aria-label="Download code"
            className="inline-flex items-center gap-1 rounded-md bg-bg-elevated/80 px-1.5 py-0.5 text-[11px] text-text-faint backdrop-blur transition-colors hover:bg-black/[0.05] hover:text-text dark:hover:bg-white/[0.06]"
          >
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none">
              <path d="M12 4v11m0 0 4-4m-4 4-4-4M5 19h14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            .{ext}
          </button>
        )}
      </div>
      {isDiff ? <DiffView code={code} /> : <pre>{children}</pre>}
    </div>
  );
}

// Inline confidence markers ([confidence: low|medium|high]) are extracted and rendered as a chip
// at the message level — strip them from the prose here so they never show as literal text.
export const CONFIDENCE_RE = /\s*\[confidence:\s*(low|medium|high)\]/gi;

// Capability directives ([JARVIS:switch=...], [JARVIS:unlock], …) are control signals the bridge
// acts on — strip them from the prose so the literal directive never shows in the chat bubble.
export const JARVIS_DIRECTIVE_RE = /\s*\[JARVIS:[^\]]*\]/g;

// Assistant prose. Styling lives in `.prose` (globals.css); links open in a new tab.
export function Markdown({ children }: { children: string }) {
  return (
    <div className="prose">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: (props) => <a {...props} target="_blank" rel="noopener noreferrer" />,
          pre: Pre,
        }}
      >
        {children.replace(CONFIDENCE_RE, "").replace(JARVIS_DIRECTIVE_RE, "")}
      </ReactMarkdown>
    </div>
  );
}

"use client";

import { useCallback, useEffect, useState } from "react";
import { useEscape } from "@/lib/useEscape";

type FileMeta = { name: string; bytes: number; mtime: number };

// A slide-in panel to read and edit `memory/*.md` without SSH. Lists files, loads one into an
// editable textarea, saves back via PUT /api/memory/{name}. Purely an operator convenience.
export function MemoryDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [files, setFiles] = useState<FileMeta[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [content, setContent] = useState("");
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);

  const refresh = useCallback(() => {
    fetch("/api/memory")
      .then((r) => r.json())
      .then((d: { files: FileMeta[] }) => setFiles(d.files ?? []))
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (open) refresh();
  }, [open, refresh]);

  const load = useCallback((name: string) => {
    setActive(name);
    setDirty(false);
    fetch(`/api/memory/${encodeURIComponent(name)}`)
      .then((r) => r.json())
      .then((d) => setContent(d.content ?? ""))
      .catch(() => setContent(""));
  }, []);

  const save = useCallback(() => {
    if (!active) return;
    setSaving(true);
    fetch(`/api/memory/${encodeURIComponent(active)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    })
      .then((r) => r.json())
      .then(() => {
        setDirty(false);
        refresh();
      })
      .finally(() => setSaving(false));
  }, [active, content, refresh]);

  const newFile = useCallback(() => {
    const raw = window.prompt("New memory file name (e.g. notes.md):", "");
    if (!raw) return;
    const name = raw.endsWith(".md") ? raw : `${raw}.md`;
    setActive(name);
    setContent("");
    setDirty(true);
  }, []);

  useEscape(onClose, open);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-label="Memory">
      <div className="absolute inset-0 bg-black/30" onClick={onClose} />
      <div className="relative flex h-full w-[min(40rem,95vw)] flex-col border-l border-border bg-bg-elevated shadow-xl">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <span className="text-[15px] font-semibold text-text">Memory</span>
          <div className="flex items-center gap-2">
            <button onClick={newFile} className="rounded-lg px-2 py-1 text-[12px] text-text-muted hover:bg-black/[0.05] hover:text-text dark:hover:bg-white/[0.06]">
              + New
            </button>
            <button onClick={onClose} aria-label="Close" className="rounded-lg px-2 py-1 text-text-faint hover:bg-black/[0.05] hover:text-text dark:hover:bg-white/[0.06]">
              ×
            </button>
          </div>
        </div>
        <div className="flex min-h-0 flex-1">
          <ul className="w-48 shrink-0 overflow-y-auto border-r border-border py-1">
            {files.map((f) => (
              <li key={f.name}>
                <button
                  onClick={() => load(f.name)}
                  className={`block w-full truncate px-3 py-1.5 text-left text-[12.5px] transition-colors hover:bg-black/[0.04] dark:hover:bg-white/[0.05] ${
                    active === f.name ? "text-accent" : "text-text-muted"
                  }`}
                >
                  {f.name}
                </button>
              </li>
            ))}
            {files.length === 0 && <li className="px-3 py-2 text-[12px] text-text-faint">No memory files.</li>}
          </ul>
          <div className="flex min-w-0 flex-1 flex-col">
            {active ? (
              <>
                <div className="flex items-center justify-between px-3 py-2 text-[12px] text-text-faint">
                  <span className="truncate font-mono">{active}</span>
                  <button
                    onClick={save}
                    disabled={!dirty || saving}
                    className="rounded-lg bg-accent px-2.5 py-1 text-[12px] text-accent-ink transition-opacity disabled:opacity-40"
                  >
                    {saving ? "Saving…" : dirty ? "Save" : "Saved"}
                  </button>
                </div>
                <textarea
                  value={content}
                  onChange={(e) => {
                    setContent(e.target.value);
                    setDirty(true);
                  }}
                  spellCheck={false}
                  className="min-h-0 flex-1 resize-none bg-transparent px-3 pb-3 font-mono text-[12.5px] leading-relaxed text-text focus:outline-none"
                />
              </>
            ) : (
              <div className="flex flex-1 items-center justify-center text-[13px] text-text-faint">
                Select a file to view or edit.
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

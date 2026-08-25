"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { speechSupported, startListening, stopListening } from "@/lib/mic";
import { Logo } from "./Logo";

// A full-screen lock shown after idle. Resume by speaking or typing your passphrase. The passphrase
// is stored client-side only (localStorage `jarvis-passphrase`), never sent to the server. When no
// passphrase is set, any spoken phrase resumes (the original JARVIS-feel) and you can set one here.
const PASS_KEY = "jarvis-passphrase";

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9 ]/g, "").replace(/\s+/g, " ").trim();

export function LockScreen({ onUnlock }: { onUnlock: () => void }) {
  const [listening, setListening] = useState(false);
  const [typed, setTyped] = useState("");
  const [denied, setDenied] = useState(false);
  const canVoice = typeof window !== "undefined" && speechSupported();
  const passphrase = typeof window !== "undefined" ? localStorage.getItem(PASS_KEY) : null;
  const passRef = useRef(passphrase);
  passRef.current = passphrase;

  // True when the supplied phrase clears the lock: matches the passphrase, or none is configured.
  const accepts = useCallback((phrase: string) => {
    const pass = passRef.current;
    if (!pass) return true; // no passphrase configured → any phrase resumes
    const p = norm(phrase);
    return !!p && p.includes(norm(pass));
  }, []);

  // Auto-listen for a spoken resume while locked; check the transcript against the passphrase.
  // The recognizer is non-continuous — Chrome ends it after one utterance or ~8s of silence —
  // so re-arm on end, else "speak to resume" only works within the first few seconds of the lock.
  useEffect(() => {
    if (!canVoice) return;
    let alive = true;
    let retry: ReturnType<typeof setTimeout> | null = null;
    const listen = (): boolean => {
      if (!alive) return false;
      return startListening(
        (text, isFinal) => {
          if (!isFinal) return;
          if (accepts(text)) {
            alive = false;
            stopListening();
            onUnlock();
          } else {
            setDenied(true); // spoke, but it wasn't the passphrase — keep listening
          }
        },
        (err) => {
          setListening(false);
          // Clean end → keep guarding; an error (e.g. blocked mic) would loop, so stop there.
          if (alive && !err) retry = setTimeout(() => setListening(listen()), 400);
        },
      );
    };
    setListening(listen());
    return () => {
      alive = false;
      if (retry) clearTimeout(retry);
      stopListening();
    };
  }, [canVoice, onUnlock, accepts]);

  const submitTyped = () => {
    if (accepts(typed)) {
      stopListening();
      onUnlock();
    } else {
      setDenied(true);
      setTyped("");
    }
  };

  const setNewPassphrase = () => {
    const next = typed.trim();
    if (next.length < 3) return;
    localStorage.setItem(PASS_KEY, next);
    passRef.current = next;
    setTyped("");
    onUnlock();
  };

  return (
    <div className="fixed inset-0 z-[60] flex flex-col items-center justify-center gap-5 bg-bg/95 backdrop-blur-sm">
      <span className={`text-accent ${listening ? "arc-active rounded-full" : ""}`}>
        <Logo size={64} animated />
      </span>
      <div className="text-center">
        <p className="text-[16px] font-medium text-text">Session locked</p>
        <p className="mt-1 text-[13px] text-text-muted">
          {passphrase
            ? canVoice
              ? "Speak or type your passphrase to resume, sir."
              : "Type your passphrase to resume, sir."
            : canVoice
              ? "Speak to resume, sir — or set a passphrase below."
              : "Resume below, sir — or set a passphrase."}
        </p>
        {denied && <p className="mt-1 text-[12px] text-red-500">That wasn’t the passphrase, sir.</p>}
      </div>

      <div className="flex items-center gap-2">
        <input
          type="password"
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && (passphrase ? submitTyped() : setNewPassphrase())}
          placeholder={passphrase ? "Passphrase" : "Set a passphrase (optional)"}
          className="rounded-md border border-border bg-bg-elevated px-3 py-2 text-[13px] text-text outline-none focus:border-accent"
        />
        <button
          onClick={passphrase ? submitTyped : typed ? setNewPassphrase : onUnlock}
          className="rounded-full bg-accent px-5 py-2 text-[13px] text-accent-ink transition-opacity hover:opacity-90"
        >
          {passphrase ? "Resume" : typed ? "Set & resume" : "Resume"}
        </button>
      </div>
    </div>
  );
}

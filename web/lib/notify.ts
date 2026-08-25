// Browser notifications when a long turn finishes while the tab is backgrounded — so you can
// switch away and get pinged on completion instead of watching a spinner. No-ops gracefully when
// the Notification API is missing or permission was denied. Pairs with the spoken `speak()` cue.

function supported(): boolean {
  return typeof window !== "undefined" && "Notification" in window;
}

// Ask once, from a user gesture (e.g. the first send), so the prompt isn't a cold pop-up.
export function ensureNotifyPermission(): void {
  if (!supported()) return;
  if (Notification.permission === "default") {
    Notification.requestPermission().catch(() => {});
  }
}

// Fire a notification only when the tab is hidden — no point interrupting if you're looking at it.
export function notifyDone(title: string, body: string): void {
  if (!supported() || Notification.permission !== "granted") return;
  if (typeof document !== "undefined" && !document.hidden) return;
  try {
    const n = new Notification(title, { body, tag: "jarvis-turn", icon: "/icon.svg" });
    n.onclick = () => {
      window.focus();
      n.close();
    };
  } catch {
    /* some browsers throw if constructed without a service worker — ignore */
  }
}

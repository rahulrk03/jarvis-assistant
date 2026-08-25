import { useEffect } from "react";

// Escape closes the overlay — the modal behavior every drawer/dialog owes keyboard users.
export function useEscape(onClose: () => void, active = true): void {
  useEffect(() => {
    if (!active) return;
    const h = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [onClose, active]);
}

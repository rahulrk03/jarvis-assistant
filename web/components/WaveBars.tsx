"use client";

// Amplitude-driven waveform bars. When `level` (0..1, real mic RMS) is provided the bar heights
// follow the actual signal; pass `level={undefined}` to fall back to the CSS `wave` animation
// (used for the TTS-speaking indicator, where no analysable stream exists).
const SHAPE = [0.6, 1, 0.8, 0.45]; // per-bar weighting so the row looks like a waveform, not a block

export function WaveBars({
  level,
  bars = 4,
  className = "",
}: {
  level?: number;
  bars?: number;
  className?: string;
}) {
  const live = typeof level === "number";
  return (
    <span className={`flex h-4 items-center gap-[3px] ${className}`} aria-hidden>
      {Array.from({ length: bars }).map((_, i) => {
        if (!live) return <span key={i} className="wave-bar" />;
        const weight = SHAPE[i % SHAPE.length];
        // 0.2..1 scale so a bar is always visible, peaking with real amplitude.
        const scale = Math.max(0.2, Math.min(1, level * weight * 1.4));
        return (
          <span
            key={i}
            className="wave-bar"
            style={{ animation: "none", transform: `scaleY(${scale})`, transition: "transform 80ms linear" }}
          />
        );
      })}
    </span>
  );
}

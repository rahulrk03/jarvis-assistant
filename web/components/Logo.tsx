// Jarvis mark — an arc-reactor / HUD reticle inspired by Iron Man's JARVIS: a glowing core
// inside concentric rings with radial ticks. Monochrome (currentColor) so it inherits the theme.
// `animated` slowly rotates the tick ring and pulses the core (SMIL — no CSS needed).
export function Logo({ size = 22, animated = false }: { size?: number; animated?: boolean }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      {/* outer ring */}
      <circle cx="12" cy="12" r="9.6" stroke="currentColor" strokeWidth="1.2" opacity="0.5" />

      {/* radial ticks (arc-reactor segments) — rotate as a group when animated */}
      <g stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" opacity="0.85">
        {animated && (
          <animateTransform
            attributeName="transform"
            type="rotate"
            from="0 12 12"
            to="360 12 12"
            dur="14s"
            repeatCount="indefinite"
          />
        )}
        <line x1="12" y1="2.6" x2="12" y2="5.1" />
        <line x1="12" y1="18.9" x2="12" y2="21.4" />
        <line x1="2.6" y1="12" x2="5.1" y2="12" />
        <line x1="18.9" y1="12" x2="21.4" y2="12" />
        <line x1="5.2" y1="5.2" x2="7" y2="7" />
        <line x1="17" y1="17" x2="18.8" y2="18.8" />
        <line x1="18.8" y1="5.2" x2="17" y2="7" />
        <line x1="7" y1="17" x2="5.2" y2="18.8" />
      </g>

      {/* inner rings */}
      <circle cx="12" cy="12" r="5" stroke="currentColor" strokeWidth="1.5" />
      <circle cx="12" cy="12" r="4.3" stroke="currentColor" strokeWidth="0.7" opacity="0.4" />

      {/* reactor core — pulses when animated */}
      <circle cx="12" cy="12" r="2.4" fill="currentColor">
        {animated && (
          <animate attributeName="opacity" values="1;0.45;1" dur="2.4s" repeatCount="indefinite" />
        )}
        {animated && (
          <animate attributeName="r" values="2.4;2.7;2.4" dur="2.4s" repeatCount="indefinite" />
        )}
      </circle>
    </svg>
  );
}

import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Jarvis",
  description: "Chat with the Jarvis skill agents.",
};

export const viewport: Viewport = {
  themeColor: "#f5f4ee",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    // suppressHydrationWarning: the inline script below stamps the .hud class BEFORE React
    // hydrates (the standard theme-stamp pattern) — otherwise HUD users get a paper-theme
    // flash on every load while the effect-applied class waits for hydration.
    <html lang="en" suppressHydrationWarning>
      <head>
        <script
          dangerouslySetInnerHTML={{
            __html:
              'try{if(localStorage.getItem("jarvis-hud")!=="0")document.documentElement.classList.add("hud")}catch(e){}',
          }}
        />
      </head>
      <body>{children}</body>
    </html>
  );
}

/** @type {import('next').NextConfig} */

// Two build modes:
//  • default (server): proxy /api/* to the Python bridge via rewrites, so the browser talks
//    same-origin (no CORS, SSE passes straight through). Used by `npm run dev` / `npm run start`.
//  • static export (STATIC_EXPORT=1): emit a fully static site to `out/` for the Tauri desktop
//    bundle — no Node server at runtime. There's no server to rewrite, so the frontend calls the
//    bridge directly at NEXT_PUBLIC_BRIDGE_URL (the bridge enables CORS). Rewrites are disallowed
//    in export mode, so they're omitted here.
const STATIC = process.env.STATIC_EXPORT === "1";

const nextConfig = STATIC
  ? {
      output: "export",
      images: { unoptimized: true },
    }
  : {
      async rewrites() {
        const bridge = process.env.JARVIS_BRIDGE_URL || "http://localhost:8000";
        return [{ source: "/api/:path*", destination: `${bridge}/api/:path*` }];
      },
    };

export default nextConfig;

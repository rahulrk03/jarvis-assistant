// JARVIS — native macOS shell.
//
// Responsibilities (the "easy ~20%" wrapper around the existing web UI):
//   1. Optionally launch the local Python bridge on startup (when JARVIS_BRIDGE_CMD is set).
//   2. Live in the menu bar (tray icon) — click to show/hide the window.
//   3. Load the JARVIS UI served by the bridge at http://localhost:8000 (the bridge mounts the
//      built web/out at "/" alongside its /api routes, so UI + API share one origin), which runs
//      its boot sequence → "long time no see" greeting → morning briefing automatically on open.
//   4. Hide (not quit) on window close, so JARVIS stays resident. Quit from the tray menu.
//
// Bridge launch is intentionally optional + env-driven so the app builds and runs in dev without
// freezing Python first: in dev you run the bridge yourself (`uvicorn runner.server:app`); for a
// self-contained build, set JARVIS_BRIDGE_CMD to the frozen bridge (see desktop/README.md).
// Off-network DB skills won't reach RDS; laptop scope is the `assistant` + non-DB skills.
#![cfg_attr(all(not(debug_assertions), target_os = "macos"), windows_subsystem = "windows")]

use std::path::PathBuf;
use std::process::Command;

use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, TrayIconBuilder, TrayIconEvent},
    Manager, WindowEvent,
};
use tauri_plugin_deep_link::DeepLinkExt;

fn show_main(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.set_focus();
    }
}

// Path to the proactive-brief log written by notes/jarvis-brief/brief.sh.
fn brief_log_path() -> PathBuf {
    PathBuf::from(std::env::var("HOME").unwrap_or_default())
        .join("jarvis-workspace/notes/jarvis-brief/brief.log")
}

// The most recent brief block (from the last "[20…]" timestamp line to EOF).
fn latest_brief() -> String {
    let text = std::fs::read_to_string(brief_log_path()).unwrap_or_default();
    if text.trim().is_empty() {
        return "No brief yet, sir.".to_string();
    }
    match text.rfind("\n[20") {
        Some(i) => text[i..].trim().to_string(),
        None => text.trim().to_string(),
    }
}

// Focus the window and render the latest brief as an in-window overlay. Text is
// injected via textContent (serde_json-escaped), so brief content can't break out.
fn show_brief(app: &tauri::AppHandle) {
    show_main(app);
    let Some(win) = app.get_webview_window("main") else { return };
    let brief_json =
        serde_json::to_string(&latest_brief()).unwrap_or_else(|_| "\"(brief unavailable)\"".into());
    let js = format!(
        r#"(function(){{
  var id='jarvis-brief-overlay';
  var old=document.getElementById(id); if(old){{old.remove();}}
  var d=document.createElement('div'); d.id=id;
  d.style.cssText='position:fixed;inset:0;z-index:2147483647;background:rgba(8,10,18,.94);color:#eaeaf2;font:14px/1.6 -apple-system,BlinkMacSystemFont,sans-serif;padding:44px 32px;overflow:auto';
  var w=document.createElement('div'); w.style.cssText='max-width:640px;margin:0 auto';
  var h=document.createElement('div'); h.textContent='🔔 Jarvis brief'; h.style.cssText='font-size:18px;font-weight:600;margin-bottom:14px';
  var p=document.createElement('pre'); p.textContent={brief}; p.style.cssText='white-space:pre-wrap;font:inherit;margin:0';
  var b=document.createElement('button'); b.textContent='Dismiss'; b.style.cssText='margin-top:20px;padding:8px 18px;border-radius:8px;border:0;background:#3b5bdb;color:#fff;cursor:pointer;font:inherit';
  b.onclick=function(){{d.remove();}};
  w.appendChild(h); w.appendChild(p); w.appendChild(b); d.appendChild(w); document.body.appendChild(d);
}})();"#,
        brief = brief_json
    );
    let _ = win.eval(&js);
}

// Launch the bridge if JARVIS_BRIDGE_CMD is set (e.g. "/Applications/Jarvis.app/.../jarvis-bridge"
// or "uvicorn runner.server:app --port 8000"). No-op in dev — you run the bridge yourself. Failure
// is non-fatal: the UI still opens and degrades gracefully ("operating without my primary systems").
fn maybe_start_bridge() {
    let Ok(cmd) = std::env::var("JARVIS_BRIDGE_CMD") else { return };
    let parts: Vec<&str> = cmd.split_whitespace().collect();
    let Some((bin, args)) = parts.split_first() else { return };
    match Command::new(bin).args(args).spawn() {
        Ok(_) => eprintln!("[jarvis] started bridge: {cmd}"),
        Err(e) => eprintln!("[jarvis] failed to start bridge ({cmd}): {e}"),
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_deep_link::init())
        .setup(|app| {
            maybe_start_bridge();

            // Deep link: jarvis://brief → focus the window and show the latest brief.
            let handle = app.handle().clone();
            app.deep_link().on_open_url(move |event| {
                let wants_brief = event.urls().iter().any(|u| u.as_str().contains("brief"));
                if wants_brief {
                    show_brief(&handle);
                } else {
                    show_main(&handle);
                }
            });
            // Bundled macOS apps register the scheme via Info.plist (CFBundleURLTypes);
            // dev builds need a runtime registration so `open jarvis://…` routes here.
            #[cfg(debug_assertions)]
            {
                let _ = app.deep_link().register("jarvis");
            }

            // Menu-bar tray with Show / Quit.
            let show = MenuItem::with_id(app, "show", "Show Jarvis", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &quit])?;

            TrayIconBuilder::new()
                .icon(app.default_window_icon().unwrap().clone())
                .menu(&menu)
                .tooltip("Jarvis")
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => show_main(app),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click { button: MouseButton::Left, .. } = event {
                        show_main(&tray.app_handle());
                    }
                })
                .build(app)?;

            // Reveal the window once everything is wired (it starts hidden in tauri.conf.json).
            show_main(&app.handle());
            Ok(())
        })
        // Window close hides instead of quitting — JARVIS stays in the menu bar.
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running the Jarvis tauri application");
}

# App icons

Tauri needs `icon.icns` (macOS) and `icon.png` here to bundle. They're git-ignored so each build
supplies its own. Generate a full set from a single source image:

```bash
cargo tauri icon path/to/jarvis-logo.png
```

This writes `icon.icns`, `icon.png`, and the platform variants into this directory.

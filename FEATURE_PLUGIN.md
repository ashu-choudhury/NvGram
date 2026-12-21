# NVGram Plugin System — Feature Plan & Vision

## Vision

Give NVGram an **unrestricted, NVDA-style Python plugin ecosystem** where plugins are first-class citizens with full in-process power.

Official Telegram gives users cloud-hosted bots with heavy limitations. NVGram takes the opposite approach: like **NVDA add-ons**, a Python plugin runs directly inside the NVGram process with **zero artificial API walls**. A plugin can:

- Import and inspect any `nvgram.*` module directly.
- Hook into NVGram's `EventBus` and any domain event (`NewMessageReceived`, `MessageEdited`, `MessagesDeleted`, `CallStateChanged`, `ConnectionStateChanged`, `FileDownloadProgress`, etc.).
- Monkey-patch, wrap, or completely replace classes, methods, handlers, and UI widgets.
- Bundle its own pure-Python dependencies **and native shared libraries** (`.so`, `.dll`, `.dylib`, Python C extensions).
- Add custom slash commands, context-menu entries, dialogs, background tasks, audio pipelines, network transports, and storage engines.

The goal is simple: **NVGram core stays clean and reliable, while plugins can turn it into anything.**

---

## Foundation Prerequisite (Completed)

PyInstaller has been removed from the Flatpak and release pipelines (`packaging/flatpak/in.ashuchoudhury.nvgram.yml` and `.github/workflows/flatpak-release.yml`).

Why this matters for plugins:
- NVGram now runs on the Flatpak runtime's real Python interpreter (`Python 3.14.10`, `frozen: False`) instead of a frozen bundle.
- The **entire Python standard library** (`sqlite3`, `http.server`, `xml.etree`, etc.) is available to plugins automatically — nothing is stripped.
- Source files live directly in `/app/lib/pythonX.Y/site-packages/nvgram/`, giving plugin authors readable code and clean tracebacks when monkey-patching.
- Builds are faster and smaller with no duplicated Python/wx/GTK runtime.

---

## Plugin Layout & Flatpak Compatibility

### Writable Plugin Directory
Inside Flatpak, `/app` is read-only. Plugins live in the standard XDG user data directory:

- **Flatpak**: `~/.var/app/in.ashuchoudhury.nvgram/data/nvgram/plugins/`
- **Native Linux**: `~/.local/share/nvgram/plugins/`
- Resolved via `$XDG_DATA_HOME/nvgram/plugins/`.

### Folder Structure
```text
plugins/
└── my_plugin/
    ├── plugin.json              # Manifest metadata
    ├── __init__.py              # Entry module (or path declared in manifest)
    ├── lib/                     # Optional pure-Python dependencies added to sys.path
    └── native/                  # Optional native libraries (auto-discovered by OS/arch)
        ├── linux-x86_64/
        └── linux-aarch64/
```

### Manifest (`plugin.json`)
```json
{
  "id": "my_plugin",
  "name": "My Plugin",
  "version": "1.0.0",
  "description": "What this plugin does.",
  "author": "Author Name",
  "entry": "__init__:Plugin",
  "min_nvgram_version": "2.0.5",
  "enabled_by_default": true
}
```

### Phase 1 Regulations
- **Plugin ID format**: Lowercase ASCII matching `^[a-z][a-z0-9_-]{1,63}$`.
- **Two plugin sources**:
  - `builtin`: shipped inside `src/nvgram/plugins/<plugin_id>/` (can be disabled, cannot be deleted).
  - `user`: installed in `$XDG_DATA_HOME/nvgram/plugins/<plugin_id>/` (can be disabled, reloaded, or removed).
- **Override precedence**: A `user` plugin with the same `id` overrides a `builtin` plugin cleanly.
- **State persistence**: Enabled/disabled overrides are stored atomically in `<data_dir>/plugins.json` (separate from `preferences.json`).
- **Archive safety**: Pure-Python `zipfile` installer accepts flat or single-top-level-folder `.zip`/`.nvgram-plugin` archives and rejects path-traversal (`..` or absolute path) entries.
- **Load timing**: Plugins load during `NVGramApp.__init__` so they can hook auth, event bus, audio, and startup immediately; `on_main_frame_ready(main_frame)` fires once `AuthStage.READY` creates `MainFrame`.

### Native Library Bundling
Plugins may freely ship native libraries inside `<plugin>/native/<os>-<arch>/` (or `<plugin>/lib/`):
- Pure C/C++/Rust shared libraries (`.so`) loaded via `ctypes.CDLL`.
- Python C-extension wheels compiled for the matching runtime ABI (e.g. `cp314`, `x86_64` / `aarch64`, compatible glibc).
- On load, the plugin manager prepends `<plugin>/lib` and the matching `<plugin>/native/<os>-<arch>` folder to `sys.path` and exposes the directory path so the plugin can load its own binaries with no restriction.

### Installation Without External Tools
Plugin archives (`.zip` / `.nvgram-plugin`) are installed purely using Python's built-in `zipfile` and `shutil` — no dependency on host `unzip`, `git`, or `pip` inside the Flatpak sandbox.

### Flatpak Permissions Note
In-process plugins inherit the exact permissions granted to NVGram in `packaging/flatpak/in.ashuchoudhury.nvgram.yml` (currently network, PulseAudio, IPC, Wayland/X11, Notifications, Secrets, a11y/Orca, MPRIS). Files outside the sandbox are accessed via portals or explicit user overrides (`flatpak override --user --filesystem=... in.ashuchoudhury.nvgram`).

---

## Runtime Design (Unrestricted Power + Recoverability)

### Open Access, Helpful Shortcut
Plugins get passed a convenience handle (e.g., `ctx` / `app`) with direct references to live objects:
- `bus` (`EventBus`)
- `client` (`ClientService`)
- `chat_svc`, `msg_svc`, `secret_svc`, `settings_svc`, `call_svc`, `audio_svc`, `link_svc`
- `main_frame` (`MainFrame`)
- `plugin_dir` and `data_dir` (writable per-plugin storage)

This is a **convenience, not a cage**. Plugins are free to import anything else and monkey-patch any module, class, or live instance directly.

### Lifecycle Hooks
```python
class Plugin:
    def on_load(self, ctx) -> None: ...
    def on_enable(self) -> None: ...
    def on_disable(self) -> None: ...
    def on_unload(self) -> None: ...
```
- Errors during `on_load` / `on_enable` are caught, logged with full tracebacks, and isolated so one broken plugin does not prevent NVGram from starting.
- Changes can be hot-reloaded during development without restarting the client when supported by the plugin.

### Safe Mode (Essential for an Open System)
Because unrestricted plugins can modify anything, NVGram must always provide a clean escape hatch:
- `--safe-mode` CLI flag or `NVGRAM_NO_PLUGINS=1` environment variable skips loading all plugins on startup so a user can always open NVGram and disable/remove a broken plugin.

### Explicit Trust Model
Because Python plugins have full in-process access (identical to NVDA add-ons), installing or enabling a plugin is an explicit user action. The Plugin Manager UI should make it clear that plugins run with full access to NVGram.

---

## Flagship Plugin Ideas

Once the loader is in place, major features that go far beyond Telegram can be built **as plugins** instead of bloating core:

- **Multitrack Call Recording**: Record local mic and remote audio as separate tracks with export.
- **Peer-to-Peer Direct File Transfer & LAN Drop**: Bypass Telegram file-size limits with direct encrypted transfers and local network discovery.
- **Anti-Delete & Edit History Vault**: Locally archive received messages, edits, and media in SQLite.
- **NVGram-to-NVGram Double Encryption**: Extra client-side E2E layer inside regular chats and groups.
- **Custom Slash Commands & Automation Rules**: `/backup`, `/p2p`, `/translate`, auto-download rules, keyword actions.
- **External Integrations**: GitHub, CI/CD, Home Assistant, webhooks, local scripts, LLM/Whisper pipelines.
- **Custom UI, Keybindings & Sound Packs**: Override formatting, add views/dialogs, replace earcons, customize workflows.

---

## Implementation Roadmap

1. **Phase 0 — Remove PyInstaller (Done)**
   - Run NVGram directly on the Flatpak Python runtime with full stdlib and clean source layout.
2. **Phase 1 — Core Plugin Loader**
   - `PluginManager` discovery from `$XDG_DATA_HOME/nvgram/plugins/`.
   - `plugin.json` parsing and enabled/disabled state persisted in `preferences.json` (or `plugins.json`).
   - Automatic `sys.path` wiring for `<plugin>/lib/` and `<plugin>/native/<os>-<arch>/`.
   - Lifecycle hooks (`on_load`, `on_enable`, `on_disable`, `on_unload`), crash isolation, per-plugin logging, and `--safe-mode` / `NVGRAM_NO_PLUGINS=1`.
3. **Phase 2 — Plugin Manager UI**
   - Install from `.zip` / `.nvgram-plugin` or folder.
   - Enable/disable, reload, remove, open plugin folder, and view error logs.
4. **Phase 3 — Native Bundling & Showcase Plugins**
   - Document native wheel/`.so` packaging conventions for `linux-x86_64` and `linux-aarch64`.
   - Build 2–3 real first-party plugins (e.g., Anti-Delete Vault, Slash Commands, Call Recorder) to validate the architecture end to end.
5. **Phase 4 — Distribution & Ecosystem**
   - Standardized `.nvgram-plugin` package format, version checks, and optional community index/registry.

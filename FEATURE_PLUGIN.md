# NVGram Plugin System — Design and Status

Authoring guide: **[docs/PLUGIN_API.md](docs/PLUGIN_API.md)**. Reference plugin:
**[src/nvgram/plugins/message_counter/](src/nvgram/plugins/message_counter/)**.

## Vision

An **unrestricted, NVDA-style Python plugin ecosystem** where plugins are
first-class citizens with full in-process power.

Official Telegram gives users cloud-hosted bots with heavy limitations. NVGram
takes the opposite approach: like **NVDA add-ons**, a Python plugin runs directly
inside the NVGram process with no artificial API walls. A plugin can:

- Import and inspect any `nvgram.*` module directly.
- Hook NVGram's `EventBus` and any domain event.
- Monkey-patch, wrap, or completely replace classes, methods, handlers and UI
  widgets. In a Python application this is the real power of add-ons, and it is
  supported and expected here.
- Bundle its own pure-Python dependencies and native shared libraries.
- Add slash commands, dialogs, background tasks, audio pipelines, network
  transports and storage engines.

The goal is simple: **NVGram core stays clean and reliable, while plugins can turn
it into anything.**

`nvgram.api` is the convenience layer that makes the common cases short: register
an add-on, a shortcut or a hook in a few lines. It does not limit what a plugin
may reach for.

## What exists today

**API version 1.** `src/nvgram/api/` is the public import surface:
`Plugin`, `PluginContext`, `shortcut`, `hook`, every event class, the manifest,
permissions, and the version helpers. `API_VERSION` changes only when that
contract breaks.

**The loader.** `src/nvgram/core/plugin_manager.py`:
- Manifest validation: id format, required fields, `api_version`, permissions.
- `min_nvgram_version` compared numerically against the running app version; a
  plugin written for a newer app is refused with a clear message instead of
  half-loading.
- Two sources, `builtin` and `user`, with user override by id.
- Entry resolution by `module:Class`, bare module, or bare `on_load` functions.
- `lib/` and `native/<os>-<arch>/` wired into `sys.path` on load and removed on
  unload.
- Lifecycle hooks, crash isolation per plugin, and a per-plugin log file at
  `<data dir>/plugin.log` in addition to the app log.
- Safe mode through `--safe-mode` or `NVGRAM_NO_PLUGINS=1`.
- Enabled state persisted atomically to `plugins.json`, separate from
  `preferences.json`.
- Archive install from `.zip` / `.nvgram-plugin` with path traversal rejected,
  pure Python, no external tools.
- Reload from disk, remove for user plugins, refuse to remove builtins.
- `report()` returns a JSON snapshot of every plugin, its state, permissions,
  shortcuts, hooks and failures, so a UI can render it later without any of this
  being redone.
- Wired into `NVGramApp`: load during startup before TDLib connects, notify when
  `MainFrame` is ready, unload on shutdown.

**Event hooks.** `@hook(EventType)` on a method, or `ctx.on(EventType, handler)`
for dynamic registration. Subscriptions are tracked and removed on disable and
unload, so a disabled plugin receives no events and runs no code.

**Shortcuts.** `@shortcut("Ctrl+Alt+Y", "Ctrl+Alt+Shift+Y", id=..., description=...)`.
Gestures are validated at import, a gesture must include Ctrl, Alt or Win or be a
function key, the manager builds one deterministic table across all enabled
plugins, a taken gesture falls through to the next preference, and an exhausted
list is reported as a conflict rather than silently stolen. Rebinding by the user
is not built yet; the table carries `preferred` for it.

**Namespacing.** Per-plugin data directory, settings file, log file, earcon id
prefix and hook names, all derived from the plugin id, so two plugins cannot
collide by accident.

**Permissions.** `network`, `files`, `clipboard`, `telegram_read`,
`telegram_write`, `audio`, `notifications`, `secrets`, `shell`, `ui`. Parsed,
validated, stored and exposed in `report()`. Unknown names are rejected. Nothing
enforces them yet, and nothing can while plugins are in-process Python; they exist
so an install screen can state what a plugin claims to need.

**Reference plugin.** `src/nvgram/plugins/message_counter/` counts messages per
chat, persists totals, and speaks them on a shortcut. It uses only the public API,
exercises every lifecycle hook, one event hook and two shortcuts, and is the
template to copy.

**Tests.** `tests/test_plugin_manager.py` (9) and `tests/test_plugin_api.py` (21)
cover the manifest, permissions, versions, gesture resolution and conflicts, hook
delivery and teardown, settings, log files, structured failures, and the reference
plugin loading through the manager.

## What does not exist yet

- No plugin UI of any kind. Install, enable, disable, reload and remove are API
  calls with no screen; today a user drops a folder into the XDG directory.
- No registry, index, `.nvgram-plugin` file association or update channel.
- No dependency resolution and no signature or hash checking on install.
- No shortcut rebinding UI, and no wiring of the resolved table into the window's
  key handling yet: `dispatch_shortcut()` is the single call that connects them.
- Permissions are declared, not enforced.
- Hot reload during development works through `PluginManager.reload()`, which
  wipes the plugin's `__pycache__` and re-imports; patches a plugin already made
  to live objects are not undone by unloading it, which is a property of Python,
  not a missing feature.

## Plugin layout and manifest

See [docs/PLUGIN_API.md](docs/PLUGIN_API.md) for the manifest fields, folder
layout, Flatpak paths and native library conventions. The short version:

```text
plugins/<plugin_id>/
├── plugin.json      # id, name, version, entry, api_version, permissions...
├── plugin.py        # entry module
├── lib/             # pure-Python deps, added to sys.path
└── native/<os>-<arch>/   # .so / C extensions, added to sys.path
```

Inside Flatpak, user plugins live in
`~/.var/app/in.ashuchoudhury.nvgram/data/nvgram/plugins/`.

## Runtime design

`PluginContext` is a convenience handle onto live objects, not a cage: `bus`,
`client`, `auth_svc`, `chat_svc`, `msg_svc`, `secret_svc`, `settings_svc`,
`call_svc`, `audio_svc`, `link_svc`, `speech_svc`, `run_async`, plus `plugin_dir`,
`data_dir`, `lib_dir`, `native_dir`, `logger`, `settings`, `emit`, `on`, `speak`.

Failures are isolated and visible: a plugin that raises during import or a
lifecycle hook is marked `error` with a structured record (kind, phase, message,
traceback, time), written to its own log file, and reported through
`PluginManager.report()`. Other plugins and NVGram itself keep running.

Safe mode is the escape hatch for an open system: `--safe-mode` or
`NVGRAM_NO_PLUGINS=1` skips loading everything, so a broken plugin can always be
recovered without editing files by hand.

## Flagship plugin ideas

Once the ecosystem is real, features that go far beyond Telegram can be built as
plugins instead of bloating core:

- **Multitrack Call Recording**: local mic and remote audio as separate tracks.
- **Peer-to-Peer Direct File Transfer & LAN Drop**: bypass Telegram file-size
  limits with direct encrypted transfers.
- **Anti-Delete & Edit History Vault**: archive received messages, edits and
  media in SQLite.
- **NVGram-to-NVGram Double Encryption**: an extra client-side layer inside
  regular chats and groups.
- **Custom Slash Commands & Automation Rules**: `/backup`, `/p2p`, `/translate`,
  keyword actions.
- **External Integrations**: GitHub, CI/CD, Home Assistant, webhooks, LLM and
  Whisper pipelines.
- **Custom UI, Keybindings & Sound Packs**: override formatting, add views and
  dialogs, replace earcons.

## Roadmap

1. **Phase 0 — Remove PyInstaller. Done.** NVGram runs on the Flatpak runtime's
   own Python, with the full standard library available to plugins.
2. **Phase 1 — Core loader and public API. Done.** Everything in "What exists
   today" above.
3. **Phase 2 — Plugin Manager UI.** Install from archive or folder, enable,
   disable, reload, remove, open the plugin folder, show declared permissions and
   the failure log. All of it is already data in `PluginManager.report()`.
4. **Phase 3 — Native bundling and showcase plugins.** Document and template the
   `native/<os>-<arch>` conventions for both Flatpak arches, and build two or
   three real plugins to prove the architecture end to end.
5. **Phase 4 — Distribution.** Standardised `.nvgram-plugin` package format,
   version checks, an optional community index, and signing.

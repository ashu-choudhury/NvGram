# Writing an NVGram plugin

An NVGram plugin is a Python package that runs inside the NVGram process. It gets
the same power as NVDA add-ons do in a screen reader: import any module, reach
any live object, patch any class or method, bundle your own code and your own
native libraries.

`nvgram.api` is the convenience layer. It exists so that registering an add-on, a
keyboard shortcut or an event hook takes three lines instead of twenty. It is not
a boundary. A plugin may also `import nvgram.ui.chat_panel` and replace a method
on it, and that is a supported way to build an add-on, not a trick.

The complete worked example is
[`src/nvgram/plugins/message_counter/`](../src/nvgram/plugins/message_counter/),
about a hundred lines, and it is the best thing to read after this page.

## Where plugins live

| Source | Directory | Notes |
| --- | --- | --- |
| `user` | `$XDG_DATA_HOME/nvgram/plugins/<plugin_id>/` | Installed by the user, can be disabled, reloaded or removed |
| `builtin` | `src/nvgram/plugins/<plugin_id>/` | Shipped with NVGram, can be disabled, cannot be removed |

Inside the Flatpak, `$XDG_DATA_HOME` is
`~/.var/app/in.ashuchoudhury.nvgram/data`, so user plugins live in
`~/.var/app/in.ashuchoudhury.nvgram/data/nvgram/plugins/`.

A user plugin with the same `id` as a builtin one overrides it completely.

## Folder layout

```text
my_plugin/
├── plugin.json          # required manifest
├── plugin.py            # entry module, or whatever plugin.json names
├── lib/                 # optional pure-Python dependencies, added to sys.path
└── native/
    └── linux-x86_64/    # optional native libraries, added to sys.path
```

`lib/` and `native/<os>-<arch>/` are prepended to `sys.path` when the plugin
loads and removed when it unloads, so `import myvendoreddep` and
`ctypes.CDLL("libmine.so")` both work. Platform tags are `linux-x86_64`,
`linux-aarch64`, `darwin-arm64` and `windows-x86_64`.

## The manifest

```json
{
  "id": "my_plugin",
  "name": "My Plugin",
  "version": "1.0.0",
  "description": "What it does.",
  "author": "Your Name",
  "homepage": "https://example.com",
  "entry": "plugin:MyPlugin",
  "api_version": 1,
  "min_nvgram_version": "2.0.5",
  "enabled_by_default": true,
  "permissions": ["network", "notifications"]
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | `^[a-z][a-z0-9_-]{1,63}$`. Your namespace: data directory, settings file, log file, earcon ids and hook names all hang off it |
| `name` | yes | Shown to the user |
| `version` | yes | Your plugin's own version |
| `entry` | yes | `module:Class`, `module:function`, a bare module, or `__init__:Plugin` |
| `api_version` | no, default `1` | The plugin API version you wrote against. A plugin asking for a newer API than the app implements is refused at discovery with a clear message |
| `min_nvgram_version` | no | Compared numerically against the running app version, not as a string. Too old an app refuses to load the plugin and says why |
| `enabled_by_default` | no, default `true` | Whether it starts enabled on first run |
| `permissions` | no, default none | Declared capabilities, see below |
| `description`, `author`, `homepage` | no | Shown to the user |

### Permissions

Declared, validated, exposed, and not enforced yet, because an in-process Python
plugin can do anything the app can do. They are there so an install screen can
tell a user what a plugin says it needs, and so the vocabulary exists before
distribution does. Unknown names are rejected rather than ignored.

`network`, `files`, `clipboard`, `telegram_read`, `telegram_write`, `audio`,
`notifications`, `secrets`, `shell`, `ui`.

## Hello world

```python
from nvgram.api import NewMessageReceived, Plugin, hook, shortcut


class MyPlugin(Plugin):
    def on_load(self, ctx):
        super().on_load(ctx)
        ctx.logger.info("loaded, data lives in %s", ctx.data_dir)
        self.seen = 0

    @hook(NewMessageReceived)
    def on_message(self, event):
        self.seen += 1

    @shortcut("Ctrl+Alt+M", "Ctrl+Alt+Shift+M", id="count",
              description="Speak how many messages have arrived")
    def announce(self):
        self.ctx.speak(f"{self.seen} messages so far")
```

## Lifecycle

Subclass `nvgram.api.Plugin` and override what you need. Every hook is optional,
and every exception is caught and logged rather than taking NVGram down.

| Hook | When |
| --- | --- |
| `on_load(ctx)` | Once, when the plugin is loaded. `ctx` is also stored as `self.ctx` |
| `on_enable()` | When the plugin becomes active. Register dynamic work here |
| `on_main_frame_ready(main_frame)` | When the signed-in main window exists, and on later reloads of it. The earliest point where `ctx.run_async` works |
| `on_disable()` | When the plugin is being disabled or unloaded. Undo work here |
| `on_unload()` | Last, when the plugin is unloaded. Release resources here |

Plugins load during application startup, before TDLib connects, so a plugin can
hook authentication and startup. That also means the asyncio loop is not running
during `on_load`; `ctx.run_async` raises a clear error there instead of hanging.

## Event hooks

```python
from nvgram.api import MessageEdited, hook

class MyPlugin(Plugin):
    @hook(MessageEdited)
    def on_edit(self, event):
        print(event.chat_id, event.message_id)
```

The manager subscribes declared hooks at load and removes every subscription when
the plugin is disabled or unloaded, so a disabled plugin receives no events and
runs no code. For dynamic subscriptions use `ctx.on(EventType, handler)`, which is
tracked and removed the same way.

Hookable events, all re-exported from `nvgram.api`: `AuthStateChanged`,
`AuthErrorEvent`, `ConnectionStateChanged`, `UserUpdated`, `UserStatusChanged`,
`ChatUpdated`, `ChatPositionUpdated`, `ChatUnreadMarked`, `ChatDraftUpdated`,
`ChatFoldersUpdated`, `ChatOnlineCountChanged`, `ChatActionUpdated`,
`NewMessageReceived`, `MessageEdited`, `MessageSendSucceeded`,
`MessageSendFailed`, `MessagesDeleted`, `MessageInteractionUpdated`,
`SecretChatUpdated`, `CallStateChanged`, `GroupCallUpdated`,
`GroupCallParticipantsUpdated`, `FileDownloadProgress`, `PlaybackStateChanged`,
`SpeechAnnounceRequested`, `OpenUrlRequested`, `TDLibUpdateEvent`.

`ctx.emit(event)` publishes your own event, and `ctx.speak(text)` announces
through the app's speech service.

## Keyboard shortcuts

Declare, never grab:

```python
@shortcut("Ctrl+Alt+Y", "Ctrl+Alt+Shift+Y", id="toggle", description="Toggle it")
def toggle(self):
    ...
```

* Gestures are validated when the class is imported, so a typo fails loudly with
  the offending string instead of silently never firing.
* A gesture needs `Ctrl`, `Alt` or `Win`, or must be a function key, so a plugin
  cannot accidentally capture typing. `Ctrl+PageDown` and `Shift+F5` are fine,
  `M` is not.
* The first gesture is the preference, the rest are fallbacks.
* The manager builds one table across all enabled plugins. Plugins are processed
  in id order, so the result is deterministic. If your first gesture is taken,
  your next one is used and the move is reported as a fallback. If every gesture
  you offered is taken, the shortcut is left unbound and the conflict is reported
  with the plugin and shortcut that holds it. Nothing is silently stolen.
* `plugin_manager.shortcut_table` exposes the resolved table and
  `plugin_manager.dispatch_shortcut(gesture)` runs the bound handler.
* Rebinding by the user is not built yet. `preferred` in the table is what a
  rebind screen will offer later.

## Namespacing

Nothing is shared, so two plugins cannot collide by accident:

| Thing | Where |
| --- | --- |
| Data directory | `<data root>/<plugin_id>/`, created for you, `ctx.data_dir` |
| Settings | `<data_dir>/settings.json`, through `ctx.settings.get/set/delete/all`, written atomically |
| Log file | `<data_dir>/plugin.log`, also mirrored to the app log |
| Earcon ids | `ctx.earcon("ping")` returns `"<plugin_id>.ping"` |
| Hook names | `"<plugin_id>.<EventName>.<method>"`, visible in `plugin_manager.report()` |
| Anything else you namespace yourself | `ctx.namespaced("key")` returns `"<plugin_id>.key"` |

## When a plugin breaks

A plugin that raises during import, `on_load` or `on_enable` is marked `error`,
kept in the manager's state with a structured record (kind, phase, message,
traceback, timestamp), and written to its own `plugin.log`. The rest of NVGram and
every other plugin keep working.

`nvgram --safe-mode` or `NVGRAM_NO_PLUGINS=1` skips all plugin loading, so a
plugin that breaks the client can always be recovered without editing files.

Disabling is a real stop: the plugin's subscriptions are removed, its modules are
dropped from `sys.modules`, its `sys.path` entries are removed and its instance is
released. Enabling again reloads it from disk.

`plugin_manager.report()` returns the whole picture as JSON: every plugin, its
state, declared permissions, bound shortcuts, hooks and failures. A future
Plugin Manager window renders that; nothing in it needs a UI to be correct.

## Packaging and distribution

Plugins install from a `.zip` or `.nvgram-plugin` archive, either flat or with a
single top-level folder, using Python's own `zipfile` so no external tools are
needed inside the Flatpak. Archive entries with `..` or absolute paths are
rejected. `PluginManager.install_archive(path)` does the install; there is no UI
for it yet.

A registry, an index, a `.nvgram-plugin` file association, dependency resolution
and signature checking do not exist yet.

### Flatpak notes

Plugins run inside the same sandbox as NVGram and inherit its permissions: network,
PulseAudio, IPC, Wayland/X11, notifications, secrets, a11y and MPRIS. Files
outside the sandbox need a portal or an explicit
`flatpak override --user --filesystem=... in.ashuchoudhury.nvgram`.

Native code must match the runtime, not your host: the Flatpak ships CPython 3.14
and the GNOME 51 glibc, so a C extension built against your distribution's Python
will not load. Vendor pure-Python dependencies in `lib/`; there is no `pip` inside
the sandbox and `/app` is read-only.

## Compatibility

`nvgram.api` and `API_VERSION` are the stable contract. While `API_VERSION` is 1,
everything re-exported from `nvgram.api` keeps working across NVGram releases.

Everything else in NVGram is free to change between releases, because the client
is under active development. That is information for authors rather than a rule:
a plugin that imports `nvgram.ui.chat_panel` and patches it is doing something
supported and expected, and should expect to keep up with that file as it moves.
When something in `nvgram.api` does have to break, `API_VERSION` goes to 2, a
plugin declaring `"api_version": 1` keeps working on the old contract for as long
as the app can honour it, and a plugin declaring 2 is refused by an older app with
a message that says exactly that.

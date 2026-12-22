# NVGram Integrated 2.1.0

Read the [20 new features, fixes and updater guide](RELEASE-2.0.2.md).

See the [Linux roadmap and feature inventory](ROADMAP.md) for implementation status, known gaps and call-quality testing.

NVGram is a keyboard-first Telegram desktop client using Python, TDLib, wxPython and ntgcalls. Linux screen reader announcements go through the Linda/Orca D-Bus service.

## Features

- **Authentication & Security**: API ID/Hash stored in the OS keyring (`keyring`), phone + OTP, 2FA cloud password, QR code login, and Secret Chats with E2EE key fingerprint verification and self-destruct timers.
- **Inline Live Search (`Ctrl+K` / `Ctrl+F`)**: Type in the main search bar for debounced live results across local chats, contacts, `@bots`/public channels, and global messages; press `Down Arrow` to explore results and `Esc` to return.
- **Chat Organization**: Chat Folders (`Ctrl+1..9`), `Unread` filter, Archive (`Ctrl+Shift+A`), Pin (`Ctrl+Shift+P`), Mark as Unread/Read, Contacts (`Ctrl+N`), and Saved Messages (`Ctrl+Shift+S`).
- **Bot Integration**: Native `/` command popup menu, `Start Bot` action, `replyMarkupShowKeyboard` button bar, `replyMarkupInlineKeyboard` dialog (`B`), and `@bot query` inline results.
- **Unigram-Style Message Navigation**: Press `Tab` from any focused message to jump directly to its links, `/commands`, `@mentions`, `#tags`, or inline buttons (`Enter` opens URLs in browser, populates commands/mentions in the composer, or triggers bot callbacks).
- **Rich Messaging & Media**: Send text, voice notes, photos, videos, audio files, documents (`Ctrl+O`), stickers, polls/quizzes, and scheduled/silent messages. Multi-select (`Ctrl+Space`), reply preview & jump (`Alt+Up`), resumable playback (`Space`), seek (`Alt+Left`/`Alt+Right`), and playback speed (`]`).
- **Groups, Channels & Forum Topics**: Create groups/channels, join via invite link, browse Forum Topics, open Channel Post Comments, manage pinned messages (`Ctrl+Shift+N`), and edit group/channel info.
- **Voice Calls & Group Voice Chats**: 1-on-1 P2P E2EE audio calls with verification emojis, device selection, and multi-call hold/switch, plus Group Voice Chats with mute and raise-hand controls.
- **Settings**: Accessibility preferences, My Profile editor, Privacy & Security rules, Blocked Users, Notification Scopes, Active Sessions, Storage Cache optimization, and SOCKS5/HTTP/MTProto Proxy management.

---

## Linux call controls

With a private call window focused, use Ctrl+A to answer, Ctrl+M to mute or unmute, Ctrl+H to hold or resume, and Ctrl+E to decline or hang up. Ctrl+D asks Linda or Orca to read the caller, connection status, elapsed time and microphone state. The clock starts when WebRTC connects.

Closing a private call window ends that call. Closing a group window leaves the voice chat. **End Chat** asks for confirmation before ending it for everyone. Minimize the window to keep talking.

### Noise reduction and diagnostics

Open **Calls → Call audio and diagnostics** with Ctrl+Alt+D or use the filter button in either call window. Choose Off, Light, Balanced or Strong independently for the microphone and incoming voices. OK applies both settings to active calls and saves them. Start with Balanced for the mic and Light for incoming audio. Reduce the strength if quiet voices sound thin.

[SpeexDSP](https://github.com/xiph/speexdsp) processes 10 ms frames locally. Missing libraries fall back to unfiltered audio. Incoming filtering changes what you hear. Mic filtering changes what other people hear. This does not repair network loss or provide acoustic echo cancellation. **Read current diagnostics** reports the latest frame peaks and drop counters since the device opened. There is no mic preview or recording in this tool.

Use Ctrl+Shift+H to browse Telegram call history, filter missed and declined calls, load older calls, open the original chat or redial a private contact by voice.

### Desktop-wide call controls

In your Linux desktop's custom keyboard shortcuts, assign an absolute command such as `/path/to/NvGram/run-linux --call mute`. Available actions are `answer`, `decline`, `mute`, `unmute`, `hangup`, `focus` and `status`. These commands target a running private call window through the local user socket. Ambiguous targets are rejected. NVGram does not change desktop key bindings automatically.

### Navigation and local stars

Press F1 in the main window for searchable shortcut help. Use Ctrl+Shift+B on a selected message to toggle a star and Ctrl+Alt+B to browse, open or remove stars. This local feature follows the [Starred Messages suggestion](https://bugs.telegram.org/c/87/45). Only account, chat and message IDs are stored in preferences. References stay on this device across logout until removed. Previews are requested from Telegram when selected. Secret chats and self-destructing messages are excluded.

## Plugins

NVGram has an in-process Python plugin system in the style of NVDA add-ons: a
plugin can import any `nvgram` module, patch any object, hook the event bus, add
keyboard shortcuts and ship its own code and native libraries.

Write one with [docs/PLUGIN_API.md](docs/PLUGIN_API.md). Copy
[src/nvgram/plugins/message_counter/](src/nvgram/plugins/message_counter/), which
is a complete working plugin in about a hundred lines. Start with `--safe-mode`
(or `NVGRAM_NO_PLUGINS=1`) if a plugin ever breaks startup.

## Requirements

- **Python** `>= 3.11`
- **uv** (recommended package/environment manager)
- **TDLib** (`tdjson`) & **ntgcalls** (installed via `pyproject.toml`)
- **wxPython** (system GTK3 wxPython on Linux, or `wxpython>=4.2.2` on Windows/macOS)
- **ffmpeg** (optional, for decoding/encoding non-WAV audio formats)

---

## Getting Started

```bash
# Clone the repository
git clone https://github.com/ashu-choudhury/nvgram.git
cd nvgram

# Linux: install OS wxGTK / audio dependencies (example for Ubuntu/Mint; on Fedora use python3-wxpython4)
sudo apt install python3-wxgtk4.0 python3-gi libportaudio2 ffmpeg libspeexdsp1
uv sync
# Or, if your OS does not provide wxPython: uv sync --extra wx

./run-linux --check
./run-linux --test -q
uv run nvgram
```

### Offline UI/UX Preview

Launch any window or call interface without signing in to Telegram or placing a real call:

```bash
./run-linux --preview
./run-linux --preview --view call --state connected
./run-linux --preview --view group-call
# Also works directly with uv:
uv run python tools/ui_preview.py --view call --state ringing
```

On first launch, enter your Telegram `API ID` and `API Hash` from [my.telegram.org](https://my.telegram.org) (stored securely in your OS keyring), then sign in with your phone number or QR code.


For a repeatable filter check, run `.venv-linux/bin/python tools/measure_noise.py` using the distribution's ALSA speech sample or provide a mono 48 kHz PCM16 WAV path. It adds synthetic stationary noise and reports noise power change, projection onto the original speech, and processing time. This benchmark does not measure real call quality.

### Navigating chats and messages

Open a chat with Enter. In wide windows, F6 moves between the chat list and messages. Narrow windows show one pane at a time. Escape returns to the list. Ctrl+Space marks a message for a group action. Marked messages include “Selected” at the end of their text.

Press Ctrl+K, type a search term, then Tab to choose All results, Photos, Videos, Files, Audio, Voice notes or Links. Media searches cover the main chat list. Press Down from the search field to browse results and Enter to open a match. Escape from the search field clears the query and filter.

On Linux, after the Linux setup above, the source checkout can use the existing .venv-linux launcher automatically when the default Python environment lacks wxPython.

With focus in the search field or results, press Ctrl+Page Down to load the next 15 message matches. The current selection stays in place. Press Up from the search field to reach the last result. If a page fails, press Ctrl+Page Down again to retry. Private previews hide message text in results.

In the chat list, press Ctrl+Shift+U to mark the highlighted chat as read or unread without opening it. Marking a chat as read can send a read receipt. Marking it unread adds a reminder for you and does not undo a receipt. Ctrl+Shift+P toggles pinning in the current folder. In split view, Ctrl+Alt+F toggles the highlighted chat in Favorites when focus is in the sidebar and the open chat when focus is in the conversation.

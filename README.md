# NVGram

**NVGram** is a universal, futuristic, and accessibility-first Telegram desktop client built with **Python**, **TDLib** (`tdjson`), **wxPython**, **ntgcalls**, and native screen-reader bridges (**Orca D-Bus** on Linux, **NVDA / JAWS / VoiceOver** via `accessible-output3` on Windows and macOS).

---

## Vision

Most modern messaging apps treat accessibility as an afterthought—wrapping web views in heavy Electron shells that lag under screen readers, trap keyboard focus, and hide core features behind mouse-only gestures.

**NVGram's vision** is to prove that a desktop Telegram client can be **simultaneously futuristic, fast, universal across Linux, Windows, and macOS, and 100% native to assistive technologies**:

1. **Universal Cross-Platform Native UI**: One clean Python codebase rendering native GTK3 (`GtkTreeView`, `GtkMenu`) on Linux, native Win32 on Windows, and native Cocoa on macOS—with zero Electron overhead and zero AT-SPI lag via virtual list models (`DataViewVirtualListModel`).
2. **Keyboard-First & Screen-Reader Native**: Every workflow—from live inline search across chats, contacts, `@bots`, and messages, to `/` bot command menus, to `Tab`-navigable links and inline buttons inside messages—is engineered for effortless keyboard and screen-reader control.
3. **Full Core Telegram Power**: Not a stripped-down toy client. NVGram brings deep TDLib integration: Chat Folders, Contacts, Saved Messages, Bots (commands, inline keyboards, reply keyboards, `@bot` inline queries), Polls & Quizzes, Scheduled & Silent Messages, Forum Topics, Channel Comments, Group Management, End-to-End Encrypted Secret Chats, and P2P + Group Voice Calls (`ntgcalls` WebRTC).
4. **Calm, Intentional Audio & Notifications**: Official Telegram call ringtones, non-blocking voice note recording and resumable playback with speed/seek controls, startup-sync sound suppression, and native OS desktop notifications.

---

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

# Install dependencies and run tests
uv sync
uv run pytest -q

# Launch NVGram
uv run nvgram
```

On first launch, enter your Telegram `API ID` and `API Hash` from [my.telegram.org](https://my.telegram.org) (stored securely in your OS keyring), then sign in with your phone number or QR code.

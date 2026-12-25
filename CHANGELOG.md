# Changelog

All notable changes to NvGram are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.2.0] - 2026-12-25

### Added

- Accessible inline `@` mention autocomplete listbox right above the composer (supports cached/recent senders and TDLib `supergroupMembersFilterMention`, `Down`/`Up` arrow announcements, `Enter`/`Tab` insertion, `Escape` dismissal, and `textEntityTypeMentionName` UTF-16 entity tracking for users without usernames).
- Inline `/` bot command and inline bot query autocomplete using the same accessible suggestion listbox instead of blocking popup menus.
- `More Options` header menu holding secondary chat actions (`Manage / Edit Group/Channel` gated on admin rights, `Topics`, `Pinned Messages`, `Join`, `Start Bot`, `Encryption Key & Timer`, `Mute / Unmute`, `Clear Chat History` hidden on channels/public supergroups, and `Leave Group / Channel`).
- Dedicated `Pinned Messages` bar below the top header with live pinned preview and paginated `get_all_pinned_messages()` so `PinnedMessagesDialog` displays all pinned messages with sender name, preview, timestamp, `Unpin`, and `Unpin All`.
- `Edit` button in the `ProfileDialog` header (gated on owner/admin rights) opening a redesigned 4-tab `GroupManageDialog` (`Info`, `Invite Links`, `Permissions`, `Actions`) with diff-only saving, pre-filled description, public username, auto-delete timer, history visibility, forum topics toggle, primary and custom invite link management (with revoked links toggle, context menu, and Enter copy), all 14 `chatPermissions` toggles plus `Slow Mode`, and `Add Member from Contacts`.
- `More Options` header menu in `ProfileDialog` (`Start Secret Chat`, `Block / Unblock User`, `Clear Chat History`, `Leave Group / Channel`), `Show in Chat` jump button inside media/link tabs, and `Pin / Unpin` button in `TopicsDialog`.
- Exact context menu entries: Application key / `Shift+F10` shows only `Copy Invite Link` on invite links and only `Copy` on usernames in `ProfileDialog`, adds `Copy Invite Link` / `Revoke Invite Link` in `GroupManageDialog`, and adds `Copy Invite Link` directly in chat messages containing Telegram invite links.
- Shared `popup_menu_at()` helper (`src/nvgram/ui/menu_utils.py`) anchoring popup menus and opening keyboard-triggered context menus via `wx.CallAfter()` so Up/Down arrow navigation works reliably on wxGTK3 + Orca.
- `Require Ctrl+Enter to send messages`, `Hide message previews`, `Keep running in background`, and `Check for updates at startup` preferences, accessible single-window `Add SOCKS5 Proxy` dialog, resolved blocked user names, `Refresh` on Active Sessions, current-session terminate guard, and direct `Contact Telegram Support` chat launch in `SettingsDialog`.

### Changed

- Rebuilt `SettingsDialog` as a Unigram-style keyboard-navigable **Category List + Detail Panel** (`Accessibility`, `My Profile`, `Appearance`, `Privacy and Security`, `Notifications and Sounds`, `Data and Storage`, `Devices (Active Sessions)`, `Advanced`, `Help & Support`): Up/Down arrows switch categories, Enter opens the selected category and focuses its first control, and Tab/Shift+Tab moves cleanly across controls.
- Reorganized the chat header into a single Unigram-style row: `Back` → `Profile` → `Call` → `Search` → `More Options`.
- Moved `@ Mentions`, `♥ Next Reaction`, and `Latest` (renamed from `Recent`) into a dedicated bottom navigation bar above the composer.
- Consolidated the composer (`&Message:`, input box, `Attach`, `Voice Message`/`Send`) into a single horizontal row and added an explicit `Cancel` button to the reply preview banner.
- Removed every remaining `wx.TE_READONLY` text box across the UI (`ProfileDialog`, `GroupManageDialog`, `StarredDialog`, `CallAudioDialog`, and message details in `integrated.py`), replacing them with accessible `StaticText` labels or browsable/copyable lists.
- Removed `"Go"` search buttons in `ProfileDialog` media/link tabs and `StickerDialog`, replacing them with Unigram-style 250 ms debounced live search (`EVT_TEXT`), stale-result generation guards, Down-Arrow jump into results, and `Show in Chat` action labels.
- Moved `Copy Value` from the `ProfileDialog` header into the `Info` tab, moved `Slow Mode` from `GroupManageDialog`'s `Info` tab into `Permissions`, hid `(0 unread)` clutter in the folder dropdown, and upgraded message editing to check `can_be_edited` with a multiline dialog.

### Security

- Validated inline bot button URLs in `BotKeyboardDialog` before launching (blocking control characters, `user@host` spoofing, and non-`http`/`https`/`mailto` schemes).
- Hardened `updater.fetch()` (HTTPS check before connecting) and `updater.stage()` (owner-only `0o700` dir, backslash/drive-letter checks, symlink rejection, containment check, and streaming decompressed byte limit).
- Hardened `PluginManager.install_archive()` with streaming 64 MB decompressed byte limit, symlink rejection, traversal checks, and destination containment verification.
- Added security warning confirmations before opening downloaded executable/script/desktop files in `ConversationPanel` and `ProfileDialog`.
- Validated portal FileTransfer clipboard keys before invoking `gdbus`, rejected control characters in `is_telegram_url()`, escaped `.desktop` `Exec=` paths via `_quote_desktop_exec()`, and passed absolute paths to `ffmpeg -i`.
- Enforced `0o700` permissions on credential/TDLib/media and IPC directories, validated IPC payload types and Windows port range, and capped IPC URL count.
- Added `wx.NO_DEFAULT | wx.ICON_WARNING` to destructive confirmations (`Clear History`, `Leave`, `Remove Contact`, `Delete Folder`, `Delete Topic`, `Terminate Sessions`).

### Fixed

- Fixed UI lag and GTK3 layout thrashing by dirty-checking labels, accessible names, hints, visibility, enabled state, and `Layout()` calls inside `ConversationPanel._update_header()`, `_apply_pinned_preview()`, `_apply_bot_commands()`, and `_sync_jump_bar_visibility()`.
- Fixed long-message splitting errors by normalizing `\r\n`/`\r` line endings, lowering default split size to `4,000` UTF-16 code units, preferring sentence boundaries, routing `_send_quick_text()` through auto-split, recursively halving chunks on `MESSAGE_TOO_LONG`, and restoring only unsent text on partial failures.
- Fixed Up/Down arrow keys failing inside popup and context menus on wxGTK3.
- Fixed `Links` tab activation, `CreatePollDialog` quiz/multi toggles and `message_thread_id`, `StickerDialog` `message_thread_id`, `BotKeyboardDialog` callback alerts/URLs, `ConversationPanel` send-error reply/mention restore, `_on_send` pinned-bar reset, and `main_frame._search_call_users` dict handling.
- Wrapped remaining `wx.TheClipboard.Open()`/`Close()` calls in `try/finally`, guarded `wx.CallAfter` callbacks across dialogs with `IsBeingDeleted()` checks, and fixed `wxpython` Flatpak builds filling `/tmp` by using `TMPDIR="${PWD}/.tmp"`.
- Added `Unigram/` to `.gitignore`.

## [2.1.2] - 2026-12-25

### Fixed

- Automatically split text messages longer than Telegram's 4,096 UTF-16 code-unit limit at paragraph, line, or word boundaries (never splitting inside emoji surrogate pairs), attaching replies only to the first part.
- Added clear plain-English messages for `MESSAGE_TOO_LONG` and caption-length errors instead of falling back to `"That did not work. Try again."`.
- Passed the original exception object to `_show_send_error()` and logged each send failure once instead of twice.

## [2.1.1] - 2026-12-25

### Changed

- Unified the composer's Send and Voice Message actions into a single dynamic button (`Voice Message` when empty, `Send` when text is entered, `Stop and Send Recording` while recording).
- Consolidated composer attachments (`Photo, Video, or File`, `Poll / Quiz`, `Sticker`, `GIF`, `Schedule / Send Silently`, and `View Scheduled Queue`) under the `Attach` menu and removed the separate `More` button.
- Simplified the per-message context menu to a flat Unigram-style layout and removed `Remind me...`, `Toggle star`, `Delete local copy`, and the nested `More actions` submenu.
- Updated `RELEASING.md` to document `uv.lock` and `CHANGELOG.md` as required release files.

### Fixed

- Jumping to a reply target or to the newest message now consistently outranks the saved scroll anchor, and missing reply targets still announce `"That message is no longer available."` when unread messages are present.
- Saved Messages omits the redundant sender prefix, and outgoing messages with an unloaded user entry display `"You"` instead of `"User 0"`.
- Added `ClientService.my_user_id` so Saved Messages detection works across the app.
- Announced `"Message sent"` on confirmed sends, subscribed `AudioService` to `MessageSendFailed` with a `send_fail` earcon, made the `send` earcon a clearer double-tap chime, and padded earcon PCM with trailing silence so PipeWire/PulseAudio doesn't clip short chimes.
- Fixed the recording button staying on `"Stop and Send Recording"` immediately after stopping a recording, and guarded the jump announcement timer against destroyed panels.
- Updated `scripts/build-flatpak` to inject `.env` API keys into `finish-args` instead of looking for the removed `nvgram-env` module.

## [2.1.0] - 2026-12-22

### Added

- Plugin API and a plugin manager, with a reference message-counter plugin and the API documented.
- Stereo system audio sharing in calls, with a Share system audio checkbox.
- Switch to turn the GTK list accessibility patch off (`NVGRAM_NO_GTK_LIST_A11Y`).
- History read from TDLib's local database first, with one network attempt when the local answer is short.
- History prefetched by distance in pixels, and pages of a hundred messages.
- Page Up and Page Down move a hundred messages; Home and End reach the real ends of a chat.
- Scroll position remembered per chat.
- Unit tests for stereo mixing and system audio capture.

### Changed

- Message list rebuilt on TDLib's own storage instead of a fixed buffer, with edge loading announced once per fetch.
- The bot reply keyboard is no longer rebuilt when its markup has not changed.
- List roles are re-applied on a page change and while moving, instead of on every key.
- Flatpak no longer uses PyInstaller, and process identity no longer loads the GTK layer.

### Fixed

- A TDLib request leaked its pending future when the caller was cancelled.
- The credential store could lose the only copy of the credentials, and a failing vault aborted startup.
- An unreadable preferences file was overwritten by the next save.
- The screen reader proxy was not rebuilt when the reader started after NvGram.
- Duplicate `set_chat_member_status` in `ChatService`.
- ffmpeg decode and encode calls had no deadline and could park a worker thread.
- The TDLib schema subset was missing the input media types.
- Audio tests could not run without PortAudio or the ntgcalls wheel.
- A failed call action was dropped silently.
- Focus left a file's button when its download state changed.
- A rate limit was reported as a dead list instead of being waited out and announced.
- End stopped at the last loaded row rather than the newest message.
- Sent messages could stay on Sending, a live message could be added twice, and a failed send opened a modal dialog.
- Keyboard focus went nowhere when opening a read-only channel or a chat he is banned from.
- Held-back messages no longer put anything on screen or into speech.

[2.1.2]: https://github.com/ashu-choudhury/NvGram/releases/tag/v2.1.2
[2.1.1]: https://github.com/ashu-choudhury/NvGram/releases/tag/v2.1.1
[2.1.0]: https://github.com/ashu-choudhury/NvGram/releases/tag/v2.1.0

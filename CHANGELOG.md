# Changelog

All notable changes to NvGram are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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

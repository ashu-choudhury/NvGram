# Changelog

All notable changes to NvGram are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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

[2.1.0]: https://github.com/ashu-choudhury/NvGram/releases/tag/v2.1.0

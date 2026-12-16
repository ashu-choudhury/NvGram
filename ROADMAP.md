# NVGram Linux roadmap

December 2026 • English UI • Keyboard, Linda and Orca

The baseline is the code in this repository. “Present” means a service or UI path exists. “Partial” means a workflow has known gaps. “Missing” means no end-to-end implementation was found. These labels do not certify accessibility or live Telegram interoperability.

Use [Telegram release notes](https://telegram.org/blog) and [Telegram Desktop releases](https://github.com/telegramdesktop/tdesktop/releases) to refresh this list before each milestone. Check [TDLib](https://core.telegram.org/tdlib) support against the installed schema before implementing a feature. Record platform, account, permission and Premium restrictions explicitly. Keep mobile-only and bot-only features separate from Linux Desktop parity.

## 0. Voice reliability and accessibility first

- [x] Align outgoing PCM with [ntgcalls 3.0.7 AudioStreamer](https://github.com/pytgcalls/ntgcalls/blob/v3.0.7/ntgcalls/src/media/audio_streamer.cpp) and its [10 ms audio sink](https://github.com/pytgcalls/ntgcalls/blob/v3.0.7/ntgcalls/src/media/audio_sink.cpp). Send 480 mono samples per frame at 48 kHz.
- [x] Mix simultaneous participants into one time slice, buffer brief playback jitter and bound queued audio.
- [x] Enumerate devices through the actual capture driver, label selectors, report open errors, provide Resume and preserve mute.
- [x] Ignore unrelated group updates, release failed joins, keep the Linda proxy across reader restarts and correct GTK navigation after reply jumps.
- [ ] **Next release gate** Run two-account calls in both directions and a three-person overlapping speech test. Compare old and new builds on the same network. Check clipped syllables, echo, delay, speech clarity and drift after 20 minutes. Verify with wired, USB and Bluetooth devices on PipeWire and PulseAudio. Test mute and hold from the remote end. Do not record anyone without consent.
- [x] Separate microphone and incoming SpeexDSP filters, on-demand audio levels and dropout counters. Local recording and preview are excluded by request.
- [ ] Test device removal, reconnects and network loss. Evaluate echo cancellation, noise suppression and gain control with speakers and a headset.
- [x] Stop local audio on close, protect against late call updates, confirm group-wide termination, preserve participant selection, show connection duration and add private call window shortcuts.
- [x] Telegram call history with pagination and missed filtering, private voice redial, Linux custom shortcut commands, F1 searchable keyboard help, live preference updates and local starred messages.
- [ ] Restore previous application focus, test multiple call windows with Linda, report detailed failure reasons and evaluate desktop portal shortcut registration.

## Integrated 2.0.2

The [Integrated release notes](RELEASE-2.0.2.md) list 20 additions plus opt-in updates. The release is prepared locally. Public distribution and live interoperability testing are separate steps.

## Delivery order and feature inventory

| Phase | Area and current state | Work to complete | Acceptance check |
| --- | --- | --- | --- |
| 1 | Partial Linux installation and accessibility | Package wxGTK, GI, PortAudio, FFmpeg and desktop integration. Extend announcement controls, large text, contrast and Braille review. | Install on a clean Mint and Fedora desktop. Sign in and call using only the keyboard on X11 and Wayland. |
| 1 | Present phone, QR and 2FA login, profile, sessions and privacy | Add account switching, recovery, local lock, passkey support where available and individual privacy exceptions. | Switch accounts without leaking drafts, sessions or notifications. |
| 2 | Present chat folders, archive, pin, contacts, Saved Messages and search | Add shared folders, per-folder counters, saved tags and views, date, sender and media filters, recent searches and contact notes. | Find a file in older history and return to the same selected message. |
| 2 | Partial composer with drafts, replies, edit, delete, forward, reactions and scheduling | Add selected quotes, rich formatting, spoiler controls, preview settings, custom emoji, repeat scheduling, reminders and resend failed items. | Round-trip formatting and drafts across devices, including non-Latin text. |
| 2 | Partial notifications and offline behavior | Add per-account quiet hours, notification reply actions, offline outbox, reconnect status and conflict handling. | Reconnect without duplicate messages or duplicate speech. |
| 3 | Present attachments, albums, voice notes, GIFs and stickers | Add resumable transfer manager, shared media browser, searchable transcripts, video notes, streaming viewer, captions, sticker management and media editing. | Pause and resume a large file, navigate playback and announce progress without flooding speech. |
| 3 | Partial polls, links and message interactions | Add advanced polls, contact cards, location, live location, translation and accessible link previews. | Explain permissions, confirm sharing and allow cancellation. |
| 4 | Partial groups, channels, topics, comments and moderation | Add join approvals, invite administration, detailed roles, admin log, slow mode, statistics, channel direct messages, suggested posts, communities and temporary messages. | Test owner, moderator, member and read-only roles separately. |
| 4 | Partial secret chats, blocking and storage controls | Review device-specific chat support, auto-delete, reporting, content restrictions, export, cache limits and logout cleanup. | Verify expiry, protected content and cleanup with test accounts. |
| 5 | Missing camera and screen sharing, partial group voice | Add accessible video controls, PipeWire portal sharing, participant volume, speaking indicators, moderation, group conference links, reactions, comments and livestream controls. | Verify capture indicators and immediate camera, mic and sharing shutdown. |
| 6 | Partial bots, commands, keyboards and inline results | Add Web Apps with permission review, login confirmations, invoices and accessible fallback for unsupported content. | Declining a permission leaves chat usable. |
| 6 | Missing stories and most premium, business and commerce workflows | Add story viewer and publishing, privacy, live stories, business hours, quick replies, greeting and away messages, Stars, gifts, subscriptions and paid media as supported. | Test entitled and ordinary accounts, clear prices, explicit confirmation and cancellation. |
| 7 | Partial desktop integration | Add updates, crash recovery, tray controls, configurable shortcuts, localization and distribution packages. Review newly released features and document unsupported APIs. | Upgrade and roll back with test profiles, verify protocol links and keyboard-only recovery. |

## Definition of done for every row

1. Link the relevant service, UI, upstream version and issue. Split the row into independently testable actions.
2. Test success, cancellation, missing permissions, disconnect and retry. Use isolated credentials and temporary data directories.
3. Verify names, roles, states, Tab and Shift+Tab order, arrow navigation, Escape and focus restoration with Linda and Orca. Ensure errors are visible with speech disabled. Check for duplicate speech and exposed private text.
4. Run automated tests and record manual results, device and desktop versions. Update this file and the user guide. Leave unverified items open.

### Desktop navigation and search progress

- Implemented responsive chat and conversation panes, F6 pane switching and reduced selection and read-receipt refreshes. Verify speech with Linda and Orca on a live desktop.
- Added main-list message search filters for photos, videos, documents, audio, voice notes and links. Verify live Telegram results. Date and sender filters remain open.
- Added Ctrl+Page Down in the search pane using MessageService.search_messages_page and MainFrame. Automated checks cover opaque offsets, duplicate results, retry, stale searches and private previews. Verify selection and spoken feedback with live Telegram and Linda or Orca.

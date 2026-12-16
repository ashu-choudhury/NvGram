# NVGram Integrated 2.0.2 for Linux

Integrated combines the previous calling, messaging and Linda accessibility work with the following 20 additions. The updater is separate from this count.

## Navigation

1. **Favorites** — Ctrl+Alt+F toggles the current chat. Open Favorites from Navigate. Favorites stay on this device.
2. **Recent chats** — Ctrl+Alt+R lists the last 40 chats opened this session, newest first.
3. **Draft inbox** — Navigate → Drafts lists loaded chats with cloud text drafts.
4. **Mentions inbox** — Navigate → Unread mentions lists loaded chats with pending mentions and their counts.
5. **Next unread** — Ctrl+Alt+U cycles through unread main-list chats.
6. **Command palette** — Ctrl+Shift+J searches the Integrated commands and common actions. Type keywords, press Down, and choose a result.

## Reading and selecting

7. **Message finder** — Ctrl+Shift+F matches words across sender, text, media type and local date in loaded history. Use YYYY-MM-DD for a date. The chat's Search button still queries Telegram.
8. **Return from jump** — Alt+Down retraces up to 30 same-chat jumps from replies or search.
9. **Focus-free review** — Alt+1 through Alt+9 reads recent loaded messages, starting with the newest. The composer keeps focus.
10. **Message details** — Ctrl+Alt+I opens selectable text with timestamps, message ID, views and forwards where available.
11. **Range selection** — Press Ctrl+Alt+X on the first and last messages, in either order. Message → Clear selection resets the selection.
12. **Local message reminders** — Set a delay in minutes and manage reminders from Message. Due reminders are checked every 15 seconds while signed in. Overdue reminders are delivered next time this account is open. Quiet mode defers alerts.

## Writing

13. **Quick replies** — Ctrl+Alt+Q creates, inserts or deletes reusable plain-text responses. Insertion does not send.
14. **Draft statistics** — Ctrl+Alt+W reports characters, words and lines.
15. **Multiline composer** — Shift+Enter inserts a line. Preferences → Use Ctrl+Enter to send makes plain Enter insert a line too.
16. **Send when online** — Schedule a draft from Message in a private chat. Telegram determines whether the contact allows this. A rejected request restores the draft if the composer is still empty.
17. **Animated rolls** — Message → Send animated dice offers six Telegram games. Choosing Send transmits the roll.

## Preferences

18. **Timed quiet mode** — Pause message sounds, announcements and desktop alerts for 15 minutes, one hour, four hours or eight hours. Calls still ring.
19. **Hide message previews** — Suppress message bodies in chat-list previews, the drafts inbox and incoming alerts. Chat names remain visible. Explicit searches and open conversations still show content.
20. **Text size** — Enlarge the chat list, message list, search field and composer by up to eight points.

Favorites, reminder references and quick replies are stored per account in local preferences. Quick replies are plain text. Do not store passwords in them. Recent chats and jump positions live only in memory.

## Fixes

- Read current and legacy TDLib draft formats and stop delayed saves when changing chats.
- Keep search results separate from history, ignore results from other chats and remove overlapping history rows.
- Preserve draft and reply state during jumps outside the loaded history. Remove deleted messages from selection and jump history.
- Cancel a pending reply before leaving a chat with Escape. Separate modified keyboard shortcuts from bot and formatting keys.
- Refresh unread mention and reaction counters from TDLib updates.

## Linux updater

Help → Check for updates queries GitHub Releases over HTTPS. Automatic startup checks are optional and off by default. Checks contact GitHub after sign-in. The user must confirm installation. The updater accepts only newer stable releases tagged `integrated-vX.Y.Z` with a matching `nvgram-X.Y.Z-py3-none-any.whl` and GitHub SHA-256 digest. It stages only the application package under `.venv-linux/updates`. Close all windows and restart with `./run-linux`. To revert to the bundled code, run `./run-linux --rollback` and restart. Settings and Telegram data are untouched by rollback.

This is a code-only update path. Dependency or launcher changes require a fresh Linux bundle. The checksum relies on GitHub's release metadata and is not an independent publisher signature. Other installation methods offer the release page instead of altering system packages.

### Release checklist for maintainers

1. Match the versions in pyproject.toml, uv.lock and nvgram.__version__. Run `./run-linux --test -q` on a graphical desktop or isolated X display.
2. Run `./tools/build-integrated` from a clean master checkout. Test the extracted Linux bundle with the README setup steps and check `./run-linux --version`.
3. When authorized to publish, create a stable release in ashu-choudhury/NvGram with the matching Integrated tag. Attach the Linux archive, wheel and checksums. Verify that the wheel has a SHA-256 digest before announcing availability.

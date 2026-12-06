# VoxAI r45 User Guide

[中文使用说明](USER-GUIDE.zh-CN.md) · [Back to index](README.md)

Applies to VoxAI v2.0.0 r45 (`20261204-v2-r45-orb-icons`). This is a user guide. The installer, model weights, and source code are separate distribution artifacts.

## Install and start

1. Use Windows 10 or 11 (x64) with a working microphone.
2. If you install from the maintainer’s r45 offline package, **extract the entire ZIP**. Keep `Setup.exe` and all `Setup-*.bin` files together, then run `Setup.exe`. The ZIP exceeds 4 GB; use an NTFS or exFAT drive and reserve at least 12 GB of free space.
3. Select the desktop shortcut option if you want one. The r45 icon is a dark blue and purple orb. If your taskbar still shows an older shortcut, unpin it and pin the new Start menu entry. A blue-and-yellow shield is a Windows permission indicator.
4. Open VoxAI and select your microphone and recognition engine. Test a short phrase in an empty Notepad document first. Before an update, back up any data you need without including credentials, and keep those backups private.

## Four input modes

| Default shortcut | Mode | What it does |
|---|---|---|
| `F4` | Dictation | Turns speech into text without a separate editing pass. Good for notes and forms. |
| `F5` | Translation | Select a target language, record, and stop to translate. Available languages depend on the selected processing engine. |
| `F6` | Refine dictation | Edits phrasing and punctuation using the selected context and prompt. Review names, numbers, dates, and negation before using the text. |
| `F7` | Desktop Assistant / Voice Command | Give a natural-language request, such as opening Notepad or setting a five-minute timer. Follow the on-screen choices for ambiguous or confirmation-required actions. |

Shortcuts are configurable. Some laptops require `Fn` as well. You can also use the corresponding buttons in the main window. If automatic input is enabled, place the caret in the intended text field first and leave that field focused. If input confirmation is enabled, check the result before submitting it.

## Local engines, online services, and prompts

- **Speech recognition and text processing are separate.** Recognition transcribes audio. F5 and F6 can then use the selected local or online text model. For offline use, select local processing for both stages and check that the models are ready.
- **Online processing.** Set a provider, model, and your own API key only if you need an online feature. Depending on your selections, audio or transcript text may be sent to that provider. Never include credentials in a repository, issue, or screenshot.
- **Contexts and prompts.** Choose a context for general dictation, meetings, writing, or a specialty. View and edit prompts in Settings. Start with General and check the result in Notepad before switching contexts. This guide does not promise fallback behavior introduced in later builds.

## Desktop pet, system tray, and assistant

- The desktop pet’s menu provides shortcuts such as recording and showing the main window. You can reopen a minimized window from the system tray. To fully exit, choose **Exit** from the tray menu.
- Voice wake-up must be enabled first. Try a phrase listed in the app, such as “嘿，小V” (roughly “Hey, Xiao V”). A listening indicator does not mean the assistant understood or executed a command. Use the app’s stop-listening or exit controls when needed.
- File search depends on the index and search scope. Check the full path before opening a result. In Disk Management, review the proposed cleanup and confirm only items you intend to remove. Do not use deletion or cleanup as a voice-command smoke test.
- RemoteDesk integration is optional. Enable it only if you have configured it and trust the connection source; otherwise leave it off.

## Troubleshooting

| Symptom | What to try |
|---|---|
| No audio or transcript | Check Windows microphone permissions and the selected VoxAI device and engine. Test a short phrase in a quiet room. |
| Text appears but is not inserted | Check automatic input and input confirmation. Test in a normal Notepad window. If the destination does not accept input, review the result and copy it manually. |
| F6 refinement fails | Check whether the original transcript is visible. Use `F4` for plain dictation if you need to keep working. Before changing models or services, verify engine readiness and your network settings. |
| Assistant cannot open or find a file | Retry with a precise name or path and check the search scope. Use the on-screen controls to cancel or confirm risky or ambiguous actions. |

For a bug report, include the app build, Windows version, input mode, and a short example that reproduces the issue. Remove names, recordings, personal paths, and credentials.

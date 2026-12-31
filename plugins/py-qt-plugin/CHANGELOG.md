# Changelog

## 1.4.6
- Validate the selected PySide binding, Designer executable and save-sync compiler before starting the independent Designer worker, and report startup-check failures in Winc.
- Show startup error prefixes only once, with the original diagnostic and nonzero exit status preserved.
- Run UI previews independently of Winc background commands; validate the selected Qt environment before launch, retain live refresh, and avoid visible child consoles.

## 1.4.5
- Prevent the extra console window from Qt Designer's background Python worker, including Windows virtual-environment redirectors; hide uic/rcc child consoles while preserving independent Designer lifecycle.

## 1.4.4
- Fix Windows access denied launching Qt Designer from Winc background jobs. Detach the watcher from the console and output streams, without requesting Job Object breakaway; Winc permits such helpers to continue after the launcher exits normally.

## 1.4.3
- Use the standard MIT license with the plugin author's copyright.
- Protect hand-written or linked Python outputs; only matching Qt uic/rcc generated headers permit overwriting.
- Start an independent Designer worker and exit the Winc background command immediately; log detached-worker errors locally.

## 1.4.2
- Quiet successful Qt Designer launches and Designer save synchronization; errors still go to stderr and Winc run history.

## 1.4.1
- Refresh the English and Simplified Chinese overview and manifest descriptions to cover the current toolbox. No runtime changes.

## 1.4.0
- Add three Qt form templates, TS extraction/update, QM compilation and Qt Linguist. Quiet preview notifications with bounded diagnostic logging.

## 1.3.0
- Native Qt UI preview, linked binary resources, live refresh, themes, sizing, QSS and explicit custom-widget opt-in.

## 1.2.3
- Call uic/rcc with the final output path, without compilation staging or hidden commit files. Best-effort in-memory restoration on normal errors; direct writes are not crash-safe.

## 1.2.2
- Centralize compilation cache under LocalAppData; cross-volume output commits use a short-lived hidden sibling file rather than persistent drive-root directories.

## 1.2.1
- Stage generated files outside the source tree on the same volume when possible. Keep atomic replacement and unchanged-output checks.

## 1.2.0
- Rename to Python Qt Tools; add QRC compiler, incremental project build, and scoped Designer save synchronization.

## 1.1.3
- Adopt publisher ID xuqiang1015.py-qt-plugin before registry submission. Disable the old local.py-qt-uic ID to avoid duplicate save hooks.

## 1.1.2
- Correct Winc localization token syntax to %key% for all translated strings.

## 1.1.1
- Use native English and Simplified Chinese localization for plugin names, menus, toolbar and settings.

## 1.1.0
- Open local UI files in Qt Designer from file, tab and editor menus.
- Prefer selected PySide Designer or allow explicit standalone executable.

## 1.0.0
- Initial Windows release candidate: project interpreter selection, automatic PySide detection, optional binding override, save hook and manual compilation.

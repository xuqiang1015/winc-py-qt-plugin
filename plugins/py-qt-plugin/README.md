# Python Qt Tools

A Python Qt development toolbox for Winc on Windows. Use the selected PySide2 or PySide6 environment to compile UI and QRC files on save, build Qt files in batches, edit forms in Qt Designer with save synchronization, preview forms live, generate form templates, and extract, update, compile, or edit Qt translations in Linguist.

## Requirements and configuration

- Python 3.8+ on PATH for the launcher.
- In the selected project environment, install PySide2 or PySide6 (with its matching uic wrapper). No additional plugin dependencies.
- Install Winc's official Python plugin and use its **Python: Use Environment** command to choose the project's interpreter. This is distinct from the built-in Select Python Interpreter command. Alternatively use the plugin interpreter override, or a project .venv/venv.

Open the plugin's settings to set the per-project override, binding (Auto, PySide2, PySide6) or compile-on-save switch. If both bindings are installed, explicitly choose one. The toolbar or file context menu compiles the last saved contents. Automatic compile runs only for local Windows .ui files. Existing Python outputs are overwritten only if their leading comments contain the corresponding Qt uic/rcc generation header and warning. Hand-written files and linked files are refused; normal compiler errors attempt to restore previous generated output from memory. Identical direct builds attempt to restore the old timestamp; the final file is still written by the Qt tool.

The plugin reads only the Python plugin's local interpreter mapping to resolve the current UI's project, or uses the configured local interpreter. It starts Python and that environment's uic wrapper and writes the generated sibling file. There is no network usage, data transmission or automatic package installation. Review the process permission and enable only for trusted projects. The mapping is an implementation detail of the official Python plugin and may change in later versions.

## Local test

Winc → Settings → Plugins → Add Plugin → Load Development Plugin. Choose this directory. Open a trusted test project, choose its Python environment, edit an existing .ui and save. To install the package, use Add Plugin → ZIP.

Right-click a local .ui in the file tree, editor or tab and choose **Open with Qt Designer**. The plugin uses the selected PySide environment (Qt 6 wrapper, or the Qt 5 wrapper/Designer where available). To use a standalone Qt Designer, set the Designer executable override to its absolute path; this action does not require a PySide environment when overridden. See Designer synchronization below.

## Project resources and Designer synchronization (1.2.0)

- Save a local .qrc or invoke Compile Qt Resource to generate its sibling `_rc.py` (matching the default UI resource import). Open the project folder menu and choose Compile Project Qt Files for an incremental build, resources before forms. It recursively includes UI/QRC files in the opened folder while skipping hidden folders, virtual environments, build/dist, and reparse-point/symlink entries. It caches source/resource/tool/output hashes in the user-local Winc plugin cache, not in the project; no generated outputs are deleted. Changing a referenced resource invalidates its QRC cache entry. Normal failures attempt to restore previous outputs, and the final notification counts compiled, unchanged, and failed files.
- When both Compile on Save and Compile after Designer Save are enabled, Open with Qt Designer watches the one opened UI while that Designer process runs, waits for stable file changes, and compiles each observed changed revision. No global resident watcher; files independently opened in another Designer window are not watched. Closing Designer ends the watch. A standalone Designer override can still launch if there is no project Python, but cannot compile. Winc's own save hook still handles UI/QRC edits made inside Winc.
- The Winc command starts an independent, detached worker and exits immediately. The worker starts Designer and, if enabled, watches only the opened form until Designer closes. Closing Winc or ending the completed Winc action does not close Designer. Worker and save-sync errors are recorded in %LOCALAPPDATA%\winc-plugins\py-qt-tools-cache\designer.log (rotating, 256 KiB plus one backup); no success notifications are shown.


Output policy (1.2.3): Qt Tools calls the selected uic/rcc directly with the final Python path. It does not create compiler staging directories or hidden publish files. Normal compiler errors attempt to restore previous output from memory; abrupt termination or power loss can still leave partial output. Batch-only fingerprints remain in the user-local cache. Keep generated files reproducible and do not edit them manually.

## Native UI preview (1.3.0)
Right-click a local .ui file and choose Preview Qt UI. The plugin launches a separate native Qt window through the project's selected PySide interpreter; it does not run the application entry point or generate _ui.py. Linked QRC resources are compiled to temporary binary resources under LocalAppData and registered for this preview, then cleaned up. Optional live refresh watches the saved UI, linked assets and QSS; it attempts to preserve window size/position and keeps the last valid form if a refresh is invalid. Select style, theme, scaling factor, initial width/height (0 = original) and QSS path in plugin settings. Promoted widgets use their Qt base class as a placeholder by default; the optional trusted custom widget list uses semicolon-separated module:Class entries and imports project code only after the user configures this list. Do not add untrusted modules. This is a layout preview, not application behavior or business data. Only trusted UI/resource files should be previewed.

## 1.4.0: Form templates and translation tools
- Project menu → Create Qt Form: choose QDialog, QWidget or QMainWindow, class name and a project-relative folder. Creates `.ui`, a separate business `.py` class and the generated `_ui.py` using the selected binding. Existing files are never overwritten by the template operation. New template compiler output is validated in memory and created exclusively.
- Project menu → Extract Qt Translations: enter a project-relative `.ts` destination, e.g. `translations/app_zh_CN.ts`. Scans Python/UI/QML sources, skipping generated `_ui.py`/`_rc.py`, hidden folders, virtual environments and builds. Existing TS files retain translations using Qt lupdate semantics.
- Right-click a Qt Linguist `.ts`: Update Qt Translations, Compile Qt Translation (QM), or Open with Qt Linguist. Non-Qt TypeScript files are rejected. Tools must be present in the selected environment; PySide2 compatibility depends on the installed Qt 5 tools.
- Successful previews no longer emit a popup. Detailed placeholder and refresh logs are in `%LOCALAPPDATA%\winc-plugins\py-qt-tools-cache\preview.log` (bounded rotating log); the preview window still marks placeholders and failed refreshes.

### 1.4.6 startup checks and independent preview
- Designer checks the selected PySide environment, executable and (when save synchronization is enabled) uic before launching the worker. Missing dependencies are reported directly to Winc. Standalone Designer remains usable without PySide when synchronization is disabled.
- Preview validates the selected environment before launching a console-free, independent preview worker. After the Winc command exits normally, closing Winc or reaching its background command time limit does not close the preview. Live refresh continues until the preview window is closed; later errors remain in preview.log.

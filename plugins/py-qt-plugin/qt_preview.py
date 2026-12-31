"""Standalone native Qt UI preview; never compiles or imports project app code by default."""
import importlib
import importlib.util
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

spec = importlib.util.spec_from_file_location("qt_tools_shared", Path(__file__).with_name("qt_tools.py"))
tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tools)


def preview_log(message):
    """Keep normal preview activity out of Winc notification stdout."""
    handler = None
    try:
        base = Path(os.environ["LOCALAPPDATA"]) / "winc-plugins" / "py-qt-tools-cache"
        base.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(str(base / "preview.log"), maxBytes=262144,
                                      backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        handler.handle(logging.LogRecord("qt-tools-preview", logging.INFO,
                                        __file__, 0, message, (), None))
    except (OSError, KeyError):
        pass
    finally:
        if handler is not None:
            handler.close()


def setting(name, default=""):
    return os.environ.get("QT_TOOLS_PREVIEW_" + name, default)


def resource_files(ui, tree):
    result = []
    for include in tree.findall("./resources/include"):
        location = include.get("location", "").strip()
        if location and not location.startswith(":/"):
            qrc = (ui.parent / location).resolve()
            if qrc not in result:
                result.append(qrc)
    return result


def stylesheet_path(ui):
    value = setting("QSS").strip()
    return (ui.parent / value).resolve() if value else None


def signature(ui):
    """Track source and dependency revisions without reading the project at large."""
    state = []
    def add(path):
        try:
            info = path.stat()
            state.append((str(path), info.st_mtime_ns, info.st_size))
        except OSError:
            state.append((str(path), None, None))
    add(ui)
    try:
        state.append(("ui", tools.sha_file(ui)))
        tree = ET.parse(str(ui))
        for qrc in resource_files(ui, tree):
            add(qrc)
            try:
                state.append(("qrc", tools.sha_file(qrc)))
                for node in ET.parse(str(qrc)).findall(".//file"):
                    if node.text and node.text.strip():
                        add((qrc.parent / node.text.strip()).resolve())
            except (OSError, ET.ParseError):
                pass
    except (OSError, ET.ParseError):
        pass
    qss = stylesheet_path(ui)
    if qss:
        add(qss)
        if qss.is_file():
            state.append(("qss", tools.sha_file(qss)))
    return tuple(state)


def project_root(ui):
    return next((parent for parent in ui.parents
                 if any((parent / name).exists()
                        for name in (".winc", ".git", "pyproject.toml", "setup.py"))), ui.parent)


def load_custom_widgets(ui, declarations):
    """Only import modules explicitly entered in the plugin setting."""
    selected = setting("CUSTOM_WIDGETS").strip()
    if not selected:
        return {}
    result = {}
    root = str(project_root(ui))
    sys.path.insert(0, root)
    try:
        for entry in selected.split(";"):
            entry = entry.strip()
            if not entry:
                continue
            module, sep, name = entry.partition(":")
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", module) or not name.isidentifier():
                raise RuntimeError("Invalid trusted custom widget entry: " + entry)
            if name not in declarations:
                continue
            cls = getattr(importlib.import_module(module), name)
            if not isinstance(cls, type) or not issubclass(cls, QtWidgets.QWidget):
                raise RuntimeError("Custom widget is not a QWidget: " + entry)
            result[name] = cls
    finally:
        sys.path.remove(root)
    return result


class PreviewLoaderMixin:
    def initialize(self, declarations, trusted):
        self.declarations = declarations
        self.trusted = trusted
        self.placeholders = []
        self.clearPluginPaths()
        for cls in trusted.values():
            self.registerCustomWidget(cls)
        self.standard = set(self.availableWidgets())

    def createWidget(self, class_name, parent=None, name=""):
        if class_name in self.declarations and class_name not in self.trusted:
            base = self.declarations[class_name]
            visited = {class_name}
            while base in self.declarations and base not in visited:
                visited.add(base)
                base = self.declarations[base]
            if base not in self.standard or base in self.declarations:
                base = "QWidget"
            result = super().createWidget(base, parent, name)
            if result is not None:
                self.placeholders.append(class_name)
                result.setToolTip("Preview placeholder: " + class_name)
                result.setProperty("qtToolsPreviewPlaceholder", True)
                return result
        return super().createWidget(class_name, parent, name)


def load_form(ui, raw):
    tree = ET.fromstring(raw)
    declarations = {}
    for widget in tree.findall("./customwidgets/customwidget"):
        name, base = widget.findtext("class"), widget.findtext("extends")
        if name:
            declarations[name] = base or "QWidget"
    trusted = load_custom_widgets(ui, declarations)
    class Loader(PreviewLoaderMixin, QtUiTools.QUiLoader):
        pass
    loader = Loader()
    loader.initialize(declarations, trusted)
    loader.setWorkingDirectory(QtCore.QDir(str(ui.parent)))
    # Read snapshot from memory, avoiding any generation or editing in the project.
    data = QtCore.QBuffer()
    data.setData(QtCore.QByteArray(raw))
    mode = getattr(QtCore.QIODevice, "ReadOnly", None)
    if mode is None:
        mode = QtCore.QIODevice.OpenModeFlag.ReadOnly
    data.open(mode)
    try:
        widget = loader.load(data)
    finally:
        data.close()
    if widget is None:
        raise RuntimeError(loader.errorString() or "Unable to load UI.")
    return widget, list(dict.fromkeys(loader.placeholders))


def binary_rcc():
    """PySide's rcc wrapper forces Python code generation; use its matching
    underlying Qt executable for binary resources only."""
    package = importlib.util.find_spec(BINDING)
    roots = [Path(v) for v in package.submodule_search_locations or ()]
    candidates = []
    for folder in roots:
        candidates.extend([folder / "rcc.exe", folder / "Qt" / "bin" / "rcc.exe",
                           folder / "Qt" / "libexec" / "rcc.exe"])
    candidates.append(Path(sys.prefix) / "Library" / "bin" / "rcc.exe")
    info = QtCore.QLibraryInfo
    enum = getattr(info, "LibraryPath", info)
    for key in ("LibraryExecutablesPath", "BinariesPath"):
        value = getattr(enum, key, None)
        if value is not None:
            getter = getattr(info, "path", None) or info.location
            candidates.append(Path(getter(value)) / "rcc.exe")
    for item in candidates:
        if item.is_file():
            return item
    raise RuntimeError("The selected PySide environment has no binary rcc.exe.")

class ResourceSession:
    def __init__(self, ui, tree):
        self.temp = None
        self.paths = []
        linked = resource_files(ui, tree)
        if not linked:
            return
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            raise RuntimeError("LOCALAPPDATA is not available.")
        directory = Path(base) / "winc-plugins" / "py-qt-tools-cache" / "preview"
        directory.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="preview-", dir=str(directory))
        try:
            rcc = binary_rcc()
            for index, qrc in enumerate(linked):
                if not qrc.is_file():
                    raise FileNotFoundError("QRC file not found: " + str(qrc))
                target = Path(self.temp.name) / ("resource-{}.rcc".format(index))
                subprocess.run([str(rcc), "-binary", str(qrc), "-o", str(target)],
                               cwd=str(qrc.parent), check=True,
                               env=tools.compiler_environment(sys.executable),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if target.read_bytes()[:4] != b"qres":
                    raise RuntimeError("Qt rcc did not generate a binary resource.")
                self.paths.append(str(target))
        except Exception:
            self.close()
            raise

    def register(self):
        registered = []
        try:
            for path in self.paths:
                if not QtCore.QResource.registerResource(path):
                    raise RuntimeError("Couldn't register resource: " + path)
                registered.append(path)
        except Exception:
            for path in reversed(registered):
                QtCore.QResource.unregisterResource(path)
            raise

    def unregister(self):
        for path in reversed(self.paths):
            QtCore.QResource.unregisterResource(path)

    def close(self):
        if self.temp is not None:
            self.temp.cleanup()
            self.temp = None


def apply_style(app):
    style = setting("STYLE", "system")
    theme = setting("THEME", "system")
    if style != "system":
        if style.lower() not in {v.lower() for v in QtWidgets.QStyleFactory.keys()}:
            raise RuntimeError("Qt style unavailable: " + style)
        app.setStyle(style)
    elif theme in ("dark", "light"):
        app.setStyle("Fusion")
    if theme == "light":
        app.setPalette(app.style().standardPalette())
    elif theme == "dark":
        p = QtGui.QPalette()
        colors = {"Window": "#292c32", "WindowText": "#e8ebef", "Base": "#1f2228",
                  "AlternateBase": "#333740", "Text": "#e8ebef", "Button": "#333740",
                  "ButtonText": "#e8ebef", "ToolTipBase": "#333740",
                  "ToolTipText": "#e8ebef", "Highlight": "#377fcf", "HighlightedText": "#ffffff",
                  "Link": "#6aaeff", "BrightText": "#ff7a7a"}
        group = getattr(QtGui.QPalette, "ColorRole", QtGui.QPalette)
        for role, color in colors.items():
            p.setColor(getattr(group, role), QtGui.QColor(color))
        app.setPalette(p)


class PreviewController:
    def __init__(self, app, ui):
        self.app = app
        self.ui = ui
        self.window = None
        self.resources = None
        self.last = None
        self.pending = None
        self.timer = QtCore.QTimer()
        self.timer.setInterval(450)
        self.timer.timeout.connect(self.poll)
        app.aboutToQuit.connect(self.close)

    def poll(self):
        current = signature(self.ui)
        if current == self.last:
            self.pending = None
            return
        if current != self.pending:
            self.pending = current
            return
        self.reload(current)

    def reload(self, current=None):
        current = signature(self.ui) if current is None else current
        self.last, self.pending = current, None
        old = self.window
        old_resources = self.resources
        new_resources, new = None, None
        old_unregistered = False
        registered = False
        try:
            raw = self.ui.read_bytes()
            tree = ET.fromstring(raw)
            qss = stylesheet_path(self.ui)
            css = qss.read_text(encoding="utf-8-sig") if qss else ""
            new_resources = ResourceSession(self.ui, tree)
            if old_resources:
                old_resources.unregister()
                old_unregistered = True
            new_resources.register()
            registered = True
            new, placeholders = load_form(self.ui, raw)
            if signature(self.ui) != current:
                raise RuntimeError("UI or resource changed while loading; will retry after save.")
            title = new.windowTitle() or self.ui.stem
            new.setWindowTitle("Preview | " + title + (" [custom placeholders]" if placeholders else ""))
            if old is not None:
                new.resize(old.size())
                new.move(old.pos())
            else:
                width, height = int(float(setting("WIDTH", "0") or 0)), int(float(setting("HEIGHT", "0") or 0))
                if width or height:
                    new.resize(width or new.width(), height or new.height())
            self.app.setStyleSheet(css)
            new.show()
            self.window, self.resources = new, new_resources
            if old is not None:
                old.hide()
                old.deleteLater()
            if old_resources:
                old_resources.close()
            preview_log("Qt preview loaded: " + self.ui.name)
            if placeholders:
                preview_log("Custom placeholders: " + ", ".join(placeholders))
            return True
        except Exception as exc:
            if new is not None:
                new.hide()
                new.deleteLater()
            if new_resources:
                if registered:
                    new_resources.unregister()
                new_resources.close()
            if old_resources and old_unregistered:
                old_resources.register()
            if old is None:
                raise
            old.setWindowTitle("Preview | " + self.ui.stem + " [refresh failed]")
            old.setToolTip("Preview refresh failed: {}".format(exc))
            preview_log("Preview refresh failed: {}".format(exc))
            print("Preview refresh failed: {}".format(exc), file=sys.stderr, flush=True)
            return False

    def start(self):
        self.reload()
        if setting("REFRESH", "true").lower() in ("true", "1", "yes", "on"):
            self.timer.start()

    def close(self):
        self.timer.stop()
        if self.resources:
            self.resources.unregister()
            self.resources.close()
            self.resources = None


def install_qt():
    global BINDING, QtCore, QtGui, QtWidgets, QtUiTools
    BINDING = tools.current_binding()
    QtCore = importlib.import_module(BINDING + ".QtCore")
    QtGui = importlib.import_module(BINDING + ".QtGui")
    QtWidgets = importlib.import_module(BINDING + ".QtWidgets")
    QtUiTools = importlib.import_module(BINDING + ".QtUiTools")


def validate_preview(ui):
    if not ui.is_file() or ui.suffix.lower() != ".ui":
        raise RuntimeError("Choose an existing .ui file.")
    scale = setting("SCALE", "auto")
    if scale != "auto" and scale not in ("1", "1.25", "1.5", "2"):
        raise RuntimeError("Invalid preview scale: " + scale)
    return scale


def preview_preflight(ui):
    validate_preview(ui)
    if ET.parse(str(ui)).getroot().tag != "ui":
        raise RuntimeError("Choose a valid Qt UI file.")
    install_qt()
    print(BINDING)


def main():
    ui = Path(sys.argv[1]).resolve()
    scale = validate_preview(ui)
    if scale != "auto":
        os.environ["QT_SCALE_FACTOR"] = scale
    install_qt()
    if BINDING == "PySide2":
        high_dpi = getattr(QtCore.Qt, "AA_EnableHighDpiScaling", None)
        if high_dpi is not None:
            QtWidgets.QApplication.setAttribute(high_dpi, True)
    app = QtWidgets.QApplication([sys.argv[0]])
    controller = PreviewController(app, ui)
    try:
        apply_style(app)
        controller.start()
    except Exception as exc:
        QtWidgets.QMessageBox.critical(None, "Python Qt Tools", str(exc))
        raise
    try:
        exec_app = getattr(app, "exec", None) or app.exec_
        return exec_app()
    finally:
        controller.close()


def launch_selected_preview(ui):
    validate_preview(ui)
    python = tools.select_python(ui)
    env = tools.compiler_environment(python)
    script = Path(__file__).resolve()
    binding = tools.run_preflight(python, script, ui, "--preflight", env, "Qt preview")
    if binding not in tools.BINDINGS:
        raise RuntimeError("Invalid Qt preview startup check result.")
    env["QT_TOOLS_BINDING"] = binding
    tools.spawn_independent(python, script, ui, "--worker", env, "Qt preview")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        if len(sys.argv) == 3 and sys.argv[2] == "--preflight":
            preview_preflight(Path(sys.argv[1]).resolve())
            sys.exit(0)
        if len(sys.argv) == 3 and sys.argv[2] == "--worker":
            try:
                sys.exit(main())
            except Exception as exc:
                preview_log("Preview worker failed: {}".format(exc))
                raise
        if len(sys.argv) != 2:
            raise RuntimeError("Usage: qt_preview.py FILE.ui")
        launch_selected_preview(Path(sys.argv[1]).resolve())
    except Exception as exc:
        # The parent reports preflight diagnostics, including its own prefix.
        prefix = "" if len(sys.argv) == 3 and sys.argv[2] == "--preflight" else "Qt preview: "
        print(prefix + str(exc), file=sys.stderr, flush=True)
        sys.exit(1)

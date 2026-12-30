"""Create Qt form templates and run the selected binding's translation tools."""
import importlib.util
import keyword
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
FORM_TYPES = ("QDialog", "QWidget", "QMainWindow")


def require_project(path):
    path = Path(path).resolve()
    if not path.is_dir():
        raise RuntimeError("Open a project folder first.")
    return path


def inside_project(root, relative, *, extension=None):
    raw = Path(relative)
    if raw.is_absolute():
        raise RuntimeError("Use a path relative to the project.")
    if ".." in raw.parts:
        raise RuntimeError("Parent-directory traversal is not supported.")
    candidate = root / raw
    if candidate.is_symlink() or (candidate.exists() and tools.is_reparse(candidate)):
        raise RuntimeError("Linked destination is not supported.")
    result = candidate.resolve()
    if result != root and root not in result.parents:
        raise RuntimeError("The destination must remain inside the project.")
    if extension and result.suffix.lower() != extension:
        raise RuntimeError("Expected a {} file.".format(extension))
    return result


def validate_name(name):
    if (not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
            or keyword.iskeyword(name)
            or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name)):
        raise RuntimeError("Invalid Python class or Windows file name: " + name)
    return name


def ui_template(kind, name):
    root = ET.Element("ui", version="4.0")
    ET.SubElement(root, "class").text = name
    widget = ET.SubElement(root, "widget", {"class": kind, "name": name})
    geometry = ET.SubElement(ET.SubElement(widget, "property", name="geometry"), "rect")
    for k, v in [("x", 0), ("y", 0), ("width", 480), ("height", 320)]:
        ET.SubElement(geometry, k).text = str(v)
    ET.SubElement(ET.SubElement(widget, "property", name="windowTitle"), "string").text = name
    parent = widget
    if kind == "QMainWindow":
        parent = ET.SubElement(widget, "widget", {"class": "QWidget", "name": "centralwidget"})
    layout = ET.SubElement(parent, "layout", {"class": "QVBoxLayout", "name": "verticalLayout"})
    item = ET.SubElement(layout, "item")
    label = ET.SubElement(item, "widget", {"class": "QLabel", "name": "label"})
    ET.SubElement(ET.SubElement(label, "property", name="text"), "string").text = name
    ET.SubElement(root, "resources")
    ET.SubElement(root, "connections")
    # ElementTree.indent exists only on Python 3.9+, support PySide2/Python 3.8.
    if hasattr(ET, "indent"):
        ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8") + "\n"


def py_template(binding, kind, name):
    return f'''import sys
from {binding}.QtWidgets import QApplication, {kind}
from {name}_ui import Ui_{name}


class {name}({kind}):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.ui = Ui_{name}()
        self.ui.setupUi(self)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = {name}()
    window.show()
    run = getattr(app, "exec", None) or app.exec_
    sys.exit(run())
'''


def create_form(root, kind, name, relative_folder):
    root = require_project(root)
    name = validate_name(name)
    if kind not in FORM_TYPES:
        raise RuntimeError("Unknown form type: " + kind)
    binding = tools.current_binding()
    compiler = tools.open_compiler(binding)
    folder = inside_project(root, relative_folder)
    if not folder.is_dir():
        folder.mkdir(parents=True, exist_ok=True)
    ui, py, generated = (folder / (name + suffix) for suffix in (".ui", ".py", "_ui.py"))
    targets = (ui, py, generated)
    for target in targets:
        if target.exists() or target.is_symlink():
            raise FileExistsError("Existing file will not be overwritten: " + str(target))
    owned = []
    try:
        for path, content in ((ui, ui_template(kind, name)), (py, py_template(binding, kind, name))):
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                owned.append(path)
                stream.write(content)
        # A template is creating a NEW file, not recompiling an existing one.
        # Generate to stdout, validate, then create the final file exclusively.
        # This keeps the normal compiler's strict header guard intact and never
        # authorizes an empty or hand-written file left by another process.
        before = tools.dependency_fingerprint(ui)
        result = subprocess.run([str(compiler), str(ui)], cwd=str(ui.parent),
                                env=tools.compiler_environment(sys.executable),
                                capture_output=True, check=True)
        data = result.stdout
        if not tools.generated_header(data, ui):
            raise RuntimeError("Qt compiler did not produce the expected generated-file header.")
        compile(data, str(generated), "exec")
        if tools.dependency_fingerprint(ui) != before:
            raise RuntimeError("Form changed during template compilation.")
        with generated.open("xb") as stream:
            owned.append(generated)
            stream.write(data)
    except Exception:
        for path in reversed(owned):
            if path.is_file() and not path.is_symlink():
                path.unlink()
        raise
    print("Created {}: {}, {}, {}".format(kind, *(path.name for path in targets)))


def translation_tool(binding, kind):
    try:
        return tools.open_compiler(binding, kind)
    except FileNotFoundError:
        spec = importlib.util.find_spec(binding)
        candidates = []
        for value in spec.submodule_search_locations or ():
            p = Path(value)
            candidates.extend([p / (kind + ".exe"), p / "Qt" / "bin" / (kind + ".exe")])
        candidates.append(Path(sys.prefix) / "Library" / "bin" / (kind + ".exe"))
        for path in candidates:
            if path.is_file():
                return path
        raise FileNotFoundError("Qt {} not available in the selected {} environment.".format(kind, binding))


def translation_sources(root):
    sources = []
    for folder, dirs, files in os.walk(str(root), followlinks=False):
        base = Path(folder)
        dirs[:] = [n for n in sorted(dirs) if not n.startswith(".") and n.lower() not in tools.SKIP_DIRS
                   and not tools.is_reparse(base / n)]
        for name in sorted(files):
            path = base / name
            if path.suffix.lower() not in (".py", ".ui", ".qml") or tools.is_reparse(path):
                continue
            if path.name.lower().endswith(("_ui.py", "_rc.py")):
                continue
            sources.append(path)
    return sources


def restore_on_error(path, old):
    try:
        if old is not None:
            if not path.is_file() or path.read_bytes() != old:
                path.write_bytes(old)
        elif path.is_file():
            path.unlink()
    except OSError as exc:
        print("Unable to restore translation output: {}".format(exc), file=sys.stderr)


def update_translations(root, target):
    root = require_project(root)
    candidate = Path(target)
    if candidate.is_symlink() or (candidate.exists() and tools.is_reparse(candidate)):
        raise RuntimeError("Linked translation destination is not supported.")
    target = candidate.resolve()
    if root not in target.parents or target.suffix.lower() != ".ts":
        raise RuntimeError("Choose a .ts translation file inside the project.")
    if target.is_symlink() or (target.exists() and tools.is_reparse(target)):
        raise RuntimeError("Refusing to overwrite a linked translation file.")
    if target.exists():
        if not target.is_file() or ET.parse(str(target)).getroot().tag != "TS":
            raise RuntimeError("Existing destination is not a Qt Linguist TS file.")
    sources = translation_sources(root)
    if not sources:
        raise RuntimeError("No Python, UI or QML files found in the project.")
    binding = tools.current_binding()
    tool = translation_tool(binding, "lupdate")
    target.parent.mkdir(parents=True, exist_ok=True)
    old = target.read_bytes() if target.is_file() else None
    arguments = [str(path) for path in sources]
    temporary = None
    # Keep list files outside the source tree when a long Windows command line
    # needs indirection. Qt supports @list with one filename per line.
    try:
        if len(subprocess.list2cmdline([str(tool), *arguments, "-ts", str(target)])) > 24000:
            cache = Path(os.environ["LOCALAPPDATA"]) / "winc-plugins" / "py-qt-tools-cache"
            cache.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=str(cache),
                                             suffix=".lst", prefix="lupdate-", delete=False) as f:
                temporary = Path(f.name)
                for path in sources:
                    f.write(str(path) + "\n")
            arguments = ["@" + str(temporary)]
        subprocess.run([str(tool), *arguments, "-ts", str(target)],
                       cwd=str(root), env=tools.compiler_environment(sys.executable), check=True)
        parsed = ET.parse(str(target))
        if parsed.getroot().tag != "TS":
            raise RuntimeError("Compiler didn't produce a valid Qt TS translation file.")
    except Exception:
        restore_on_error(target, old)
        raise
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    print("Updated {} from {} source files.".format(target.name, len(sources)))


def release_translation(ts):
    ts = Path(ts).resolve()
    if not ts.is_file() or ts.suffix.lower() != ".ts" or ET.parse(str(ts)).getroot().tag != "TS":
        raise RuntimeError("Choose a valid Qt Linguist .ts file.")
    output = ts.with_suffix(".qm")
    if output.is_symlink() or (output.exists() and tools.is_reparse(output)):
        raise RuntimeError("Refusing to overwrite a linked translation file.")
    binding = tools.current_binding()
    tool = translation_tool(binding, "lrelease")
    old = output.read_bytes() if output.is_file() else None
    try:
        subprocess.run([str(tool), str(ts), "-qm", str(output)], cwd=str(ts.parent),
                       env=tools.compiler_environment(sys.executable), check=True)
        if not output.is_file() or not output.stat().st_size:
            raise RuntimeError("lrelease did not produce a QM file.")
    except Exception:
        restore_on_error(output, old)
        raise
    print("Compiled: " + output.name)


def open_linguist(ts):
    ts = Path(ts).resolve()
    if not ts.is_file() or ts.suffix.lower() != ".ts" or ET.parse(str(ts)).getroot().tag != "TS":
        raise RuntimeError("Choose a valid Qt Linguist .ts file.")
    tool = translation_tool(tools.current_binding(), "linguist")
    subprocess.Popen([str(tool), str(ts)], cwd=str(ts.parent),
                     env=tools.compiler_environment(sys.executable), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def worker(mode, args):
    path = Path(args[0]).resolve()
    if mode == "create-form":
        create_form(path, *args[1:])
    elif mode == "extract":
        root = require_project(path)
        update_translations(root, inside_project(root, args[1], extension=".ts"))
    elif mode == "update":
        update_translations(path, args[1])
    elif mode == "release":
        release_translation(path)
    elif mode == "linguist":
        open_linguist(path)
    else:
        raise RuntimeError("Unknown Qt project action: " + mode)


def main():
    mode, *args = sys.argv[1:]
    if mode == "--worker":
        worker(args[0], args[1:])
    else:
        if not args:
            raise RuntimeError("Choose a project or translation file.")
        path = Path(args[0]).resolve()
        python = tools.select_python(path)
        subprocess.run([str(python), "-I", str(Path(__file__).resolve()), "--worker", mode, *args],
                       cwd=str(path if path.is_dir() else path.parent),
                       env=tools.compiler_environment(python), check=True)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except Exception as exc:
        print("Python Qt Tools: " + str(exc), file=sys.stderr)
        sys.exit(1)

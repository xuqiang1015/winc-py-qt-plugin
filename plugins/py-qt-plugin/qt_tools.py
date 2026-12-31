"""Winc Python Qt Tools: compile local forms/resources using selected Python."""
import hashlib
import importlib.util
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

BINDINGS = ("PySide2", "PySide6")
SKIP_DIRS = {".git", ".hg", ".svn", ".winc", ".venv", "venv", "__pycache__",
             "node_modules", ".pytest_cache", "build", "dist", ".idea", ".vscode"}


def select_python(ui, state=None, override=None):
    override = (os.environ.get("QT_TOOLS_PYTHON", "") if override is None
                else override).strip()
    if override:
        candidate = Path(override).expanduser()
        if not candidate.is_absolute() or not candidate.is_file():
            raise RuntimeError("Invalid Python interpreter override: " + override)
        return candidate
    parents = ([ui] if ui.is_dir() else []) + list(ui.parents)
    if state is None:
        appdata = os.environ.get("LOCALAPPDATA")
        state = (Path(appdata) / "winc-plugins" / "python-environments"
                 if appdata else None)
    matches = []
    if state and state.is_file():
        for line in state.read_text(encoding="utf-8-sig").splitlines():
            root, sep, executable = line.partition("\t")
            if not sep or not root or not executable:
                continue
            project = Path(root).expanduser()
            if project.is_absolute() and project.resolve() in parents:
                matches.append((len(project.parts), executable))
    if matches:
        candidate = Path(max(matches, key=lambda item: item[0])[1]).expanduser()
        if not candidate.is_absolute() or not candidate.is_file():
            raise RuntimeError("Selected Python interpreter is missing: " + str(candidate))
        return candidate
    for folder in parents:
        for name in (".venv", "venv"):
            candidate = folder / name / "Scripts" / "python.exe"
            if candidate.is_file():
                return candidate
    raise RuntimeError("Choose Python: Use Environment in Winc, or set the plugin interpreter.")


def select_binding(installed, requested):
    if requested not in ("auto", *BINDINGS):
        raise RuntimeError("Unsupported Qt binding: " + requested)
    if requested != "auto":
        if requested not in installed:
            raise RuntimeError(requested + " is not installed in the selected environment.")
        return requested
    if len(installed) != 1:
        raise RuntimeError("Select PySide2 or PySide6 explicitly if both are installed; "
                           "install one in the selected environment if neither is present.")
    return installed[0]


def current_binding():
    installed = [v for v in BINDINGS if importlib.util.find_spec(v) is not None]
    return select_binding(installed, os.environ.get("QT_TOOLS_BINDING") or "auto")


def compiler_environment(executable):
    env = os.environ.copy()
    base = Path(executable).parent
    prefix = base.parent if base.name.lower() == "scripts" else base
    paths = [prefix, prefix / "Scripts", prefix / "Library" / "bin", base]
    env["PATH"] = os.pathsep.join([str(p) for p in paths if p.is_dir()]
                                 + [env.get("PATH", "")])
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    return env


def open_compiler(binding, kind="uic"):
    name = binding.lower() + "-" + kind + ".exe"
    candidates = [Path(sysconfig.get_path("scripts")) / name,
                  Path(sys.executable).parent / name,
                  Path(sys.prefix) / "Scripts" / name]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("Compiler not found in selected Python: " + name)


def sha_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def output_path(source):
    suffix = source.suffix.lower()
    if suffix == ".ui":
        return source.with_name(source.stem + "_ui.py")
    if suffix == ".qrc":
        return source.with_name(source.stem + "_rc.py")
    raise RuntimeError("Unsupported Qt file: " + str(source))


def dependency_fingerprint(source):
    files = [source]
    if source.suffix.lower() == ".qrc":
        # Relative resource paths are interpreted relative to the QRC file.
        tree = ET.parse(str(source))
        for node in tree.findall(".//file"):
            if node.text and node.text.strip():
                dependency = (source.parent / node.text.strip()).resolve()
                if not dependency.is_file():
                    raise FileNotFoundError("Resource file not found: " + str(dependency))
                files.append(dependency)
    return [[str(f), sha_file(f)] for f in files]


def generated_header(data, source):
    """Accept only actual Qt uic/rcc markers in the leading comment block."""
    header = []
    for line in data[:8192].decode("utf-8-sig", errors="replace").splitlines()[:32]:
        line = line.strip()
        if line and not line.startswith("#"):
            break
        header.append(line.lstrip("#").strip())
    if source.suffix.lower() == ".ui":
        return (any(line.startswith("Form generated from reading UI file ") for line in header)
                and any(line.startswith("Created by: Qt User Interface Compiler version ") for line in header)
                and any(line.startswith("WARNING! All changes made in this file will be lost") for line in header))
    return (any(line.startswith("Resource object code") for line in header)
            and any(line.startswith(("Created by: The Resource Compiler for Qt version ",
                                     "Created by: Qt Resource Compiler version ")) for line in header)
            and any(line.startswith("WARNING! All changes made in this file will be lost") for line in header))


def existing_generated(source):
    output = output_path(source)
    try:
        info = output.lstat()
    except FileNotFoundError:
        return None, None
    if is_reparse(output) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise RuntimeError("Refusing to overwrite a linked or non-regular file: " + str(output))
    data = output.read_bytes()
    if not generated_header(data, source):
        raise RuntimeError("Refusing to overwrite a file without the matching Qt compiler header: "
                           + str(output))
    return info, data


def compile_with(source, binding, tool, dependencies=None, quiet=False):
    """Invoke Qt's compiler directly with the final destination path."""
    output = output_path(source)
    if dependencies is None:
        dependencies = dependency_fingerprint(source)
    old_stat, old_bytes = existing_generated(source)
    # Recheck immediately before invoking the direct writer. All call paths
    # (save, manual, batch and Designer) share the same ownership guard.
    latest_stat, latest_bytes = existing_generated(source)
    if latest_bytes != old_bytes or (
            old_stat is not None and latest_stat is not None
            and (latest_stat.st_dev, latest_stat.st_ino, latest_stat.st_mtime_ns) !=
                (old_stat.st_dev, old_stat.st_ino, old_stat.st_mtime_ns)):
        raise RuntimeError("Output changed before compilation; save again.")
    try:
        subprocess.run([str(tool), str(source), "-o", str(output)],
                       cwd=str(source.parent), check=True,
                       env=compiler_environment(sys.executable),
                       capture_output=quiet,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not output.is_file() or not output.stat().st_size:
            raise RuntimeError("Qt compiler did not produce a nonempty file.")
        generated = output.read_bytes()
        if not generated_header(generated, source):
            raise RuntimeError("Qt compiler did not produce the expected generated-file header.")
        compile(generated, str(output), "exec")
        if dependency_fingerprint(source) != dependencies:
            raise RuntimeError("Source or resource changed during compilation; save again.")
        if old_bytes is not None and generated == old_bytes:
            # A successful identical direct build may touch the file. Preserve
            # its previous timestamps where supported to limit incremental churn.
            try:
                os.utime(str(output), ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
            except OSError:
                pass
    except Exception as error:
        # Qt uic can delete its output on a normal compilation error. Restore
        # the last good bytes in place, best effort; this is not atomic or crash-safe.
        try:
            if old_bytes is not None:
                if not output.is_file() or output.read_bytes() != old_bytes:
                    output.write_bytes(old_bytes)
                    os.utime(str(output), ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
            elif output.is_file():
                output.unlink()
        except OSError as restore_error:
            print("Could not restore previous output: {}".format(restore_error), file=sys.stderr)
        if quiet and isinstance(error, subprocess.CalledProcessError):
            detail = (error.stderr or error.stdout or b"").decode("utf-8", errors="replace").strip()
            if detail:
                raise RuntimeError("Qt compiler failed: " + detail) from error
        raise
    if not quiet:
        print("{}: {} (Python: {})".format(binding, output.name, sys.executable))
    return output


def compile_ui(ui, quiet=False):
    binding = current_binding()
    return compile_with(ui, binding, open_compiler(binding), quiet=quiet)


def compile_file(source):
    if source.suffix.lower() == ".ui":
        return compile_ui(source)
    binding = current_binding()
    return compile_with(source, binding, open_compiler(binding, "rcc"))


def is_reparse(path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) &
                                     getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024))


def discover_sources(root):
    sources = []
    for folder, dirs, files in os.walk(str(root), followlinks=False):
        base = Path(folder)
        dirs[:] = [name for name in sorted(dirs)
                   if not name.startswith(".") and name.lower() not in SKIP_DIRS
                   and not is_reparse(base / name)]
        for name in sorted(files):
            path = base / name
            if path.suffix.lower() in (".ui", ".qrc") and not is_reparse(path):
                sources.append(path)
    return sorted(sources, key=lambda p: (p.suffix.lower() != ".qrc", str(p).lower()))


def cache_path(root):
    # Store only the selected project's paths and fingerprints, outside source control.
    appdata = os.environ.get("LOCALAPPDATA")
    if not appdata:
        return None
    key = hashlib.sha256(str(root).casefold().encode("utf-8")).hexdigest()
    return Path(appdata) / "winc-plugins" / "py-qt-tools-cache" / (key + ".json")


def read_cache(path):
    if not path or not path.is_file():
        return {}
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def write_cache(path, entries):
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=str(path.parent),
                                     prefix=".cache-", delete=False) as tmp:
        temp = Path(tmp.name)
        json.dump(entries, tmp, ensure_ascii=False)
    try:
        os.replace(str(temp), str(path))
    finally:
        if temp.exists():
            temp.unlink()


def compile_batch(root):
    binding = current_binding()
    path = cache_path(root)
    previous = read_cache(path)
    entries = {}
    done = skipped = failed = 0
    tools = {}
    for source in discover_sources(root):
        key = str(source.relative_to(root))
        try:
            kind = "rcc" if source.suffix.lower() == ".qrc" else "uic"
            if kind not in tools:
                tools[kind] = open_compiler(binding, kind)
            tool = tools[kind]
            deps = dependency_fingerprint(source)
            marker = [binding, str(sys.executable), str(tool), sha_file(tool), deps]
            output = output_path(source)
            existing_generated(source)
            previous_entry = previous.get(key)
            if (isinstance(previous_entry, list) and len(previous_entry) == 2
                    and previous_entry[0] == marker and output.is_file()
                    and previous_entry[1] == sha_file(output)):
                entries[key] = previous_entry
                skipped += 1
                continue
            compile_with(source, binding, tool, deps)
            entries[key] = [marker, sha_file(output)]
            done += 1
        except Exception as exc:
            failed += 1
            print("Failed {}: {}".format(key, exc), file=sys.stderr)
    try:
        write_cache(path, entries)
    except OSError as exc:
        print("Incremental cache unavailable: {}".format(exc), file=sys.stderr)
    print("Qt project build: {} compiled, {} unchanged, {} failed".format(done, skipped, failed))
    if failed:
        raise RuntimeError("{} Qt files could not be compiled.".format(failed))


def no_console_flags():
    # Do not request Job Object breakaway or DETACHED_PROCESS: Winc's local
    # background job disallows breakaway and venv redirectors can show a console.
    return (getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def run_preflight(python, script, source, mode, env, label):
    """Probe in the selected interpreter while Winc can still report errors."""
    try:
        result = subprocess.run(
            [str(python), "-I", str(script), str(source), mode],
            cwd=str(source.parent), env=env, capture_output=True,
            encoding="utf-8", errors="replace", timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("{} startup check failed: {}".format(label, exc)) from exc
    if result.returncode:
        details = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(details or "{} startup check failed (exit {}).".format(
            label, result.returncode))
    return result.stdout.strip()


def spawn_independent(python, script, source, mode, env, label):
    """Do not retain a Winc pipe or wait for a long-lived GUI process."""
    try:
        return subprocess.Popen(
            [str(python), "-I", str(script), str(source), mode],
            cwd=str(source.parent), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=no_console_flags())
    except OSError as exc:
        raise RuntimeError("Could not launch an independent {} worker: {}".format(
            label, exc)) from exc


def select_designer(binding):
    name = binding.lower() + "-designer.exe"
    candidates = [Path(sysconfig.get_path("scripts")) / name,
                  Path(sys.executable).parent / name,
                  Path(sys.prefix) / "Scripts" / name]
    for path in candidates:
        if path.is_file():
            return path
    spec = importlib.util.find_spec(binding)
    if spec and spec.submodule_search_locations:
        for folder in spec.submodule_search_locations:
            for path in (Path(folder) / "designer.exe",
                         Path(folder) / "Qt" / "bin" / "designer.exe"):
                if path.is_file():
                    return path
    path = Path(sys.prefix) / "Library" / "bin" / "designer.exe"
    if path.is_file():
        return path
    raise FileNotFoundError("Qt Designer not found. Set the plugin's Designer executable path.")


def designer_error(message):
    """Detached workers cannot report to Winc's finished command."""
    appdata = os.environ.get("LOCALAPPDATA")
    folder = (Path(appdata) if appdata else Path.home() / "AppData" / "Local")
    log = folder / "winc-plugins" / "py-qt-tools-cache" / "designer.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(str(log), maxBytes=256 * 1024, backupCount=1,
                                      encoding="utf-8")
        try:
            handler.setFormatter(logging.Formatter("%(asctime)s [%(process)d] %(message)s"))
            record = logging.LogRecord("qt-designer", logging.ERROR, __file__, 0,
                                       message, (), None)
            handler.handle(record)
        finally:
            handler.close()
    except OSError:
        print(message, file=sys.stderr, flush=True)


def watch_designer(ui, process, interval=0.25, settle=0.6, baseline=None):
    """Watch only the form opened by this command, until its Designer exits."""
    try:
        accepted = baseline if baseline is not None else sha_file(ui)
    except OSError:
        accepted = None
    pending = accepted
    changed_at = time.monotonic()
    exit_at = None
    while True:
        now = time.monotonic()
        if process.poll() is not None and exit_at is None:
            exit_at = now
        try:
            observed = sha_file(ui)
        except OSError:
            observed = None
        if observed != pending:
            pending, changed_at = observed, now
        if observed is not None and observed != accepted and now - changed_at >= settle:
            # Attempt once for each stable revision; failed output is not published.
            accepted = observed
            try:
                compile_ui(ui, quiet=True)
            except Exception as exc:
                designer_error("Designer save compilation failed for {}: {}".format(ui, exc))
        if exit_at is not None and now - max(exit_at, changed_at) >= settle + interval:
            return
        time.sleep(interval)


def flag(name):
    return os.environ.get(name, "").lower() in ("true", "1", "yes", "on")


def validate_designer(designer):
    candidate = Path(designer).expanduser()
    if not candidate.is_absolute() or not candidate.is_file():
        raise RuntimeError("Invalid Qt Designer executable: " + str(candidate))
    return candidate


def launch_designer(ui, designer=None, interpreter=None, watch=False):
    if designer is None:
        designer = select_designer(current_binding())
        interpreter = sys.executable
    else:
        designer = validate_designer(designer)
    env = compiler_environment(interpreter) if interpreter else os.environ.copy()
    baseline = sha_file(ui) if watch else None
    process = subprocess.Popen([str(designer), str(ui)], cwd=str(ui.parent), env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,
                               close_fds=True,
                               creationflags=(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                              | getattr(subprocess, "CREATE_NO_WINDOW", 0)))
    if watch:
        watch_designer(ui, process, baseline=baseline)


def start_designer_worker(ui, designer, watch):
    """Start the watcher outside Winc's command lifetime, then return immediately."""
    if designer:
        validate_designer(designer)
    standalone = bool(designer and not watch)
    if standalone:
        python = sys.executable
    else:
        try:
            python = select_python(ui)
        except RuntimeError:
            if not designer:
                raise
            print("No project Python; Designer save synchronization disabled.", file=sys.stderr)
            python, standalone = sys.executable, True
    env = os.environ.copy() if standalone else compiler_environment(python)
    script = Path(__file__).resolve()
    env["QT_TOOLS_DESIGNER"] = str(designer or "")
    env["QT_TOOLS_DESIGNER_STANDALONE"] = "1" if standalone else "0"
    env["QT_TOOLS_WATCH"] = "true" if watch and not standalone else "false"
    if not standalone:
        # Detect missing/ambiguous bindings and missing Designer in the
        # *selected* Python, before releasing Winc's command and its stderr.
        report = run_preflight(python, script, ui, "--designer-preflight", env,
                               "Qt Designer")
        try:
            binding, resolved = json.loads(report)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("Invalid Qt Designer startup check result.") from exc
        if binding not in BINDINGS:
            raise RuntimeError("Invalid Qt Designer binding.")
        env["QT_TOOLS_BINDING"] = binding
        env["QT_TOOLS_DESIGNER"] = str(validate_designer(resolved))
    spawn_independent(python, script, ui, "--open-designer", env, "Qt Designer")


def designer_preflight(designer, watch):
    binding = current_binding()
    # A discoverable package can still fail to import due to missing DLLs.
    importlib.import_module(binding + ".QtCore")
    resolved = validate_designer(designer or select_designer(binding))
    if watch:
        open_compiler(binding)
    print(json.dumps([binding, str(resolved)]))


def main():
    if len(sys.argv) < 2:
        raise RuntimeError("Usage: qt_tools.py FILE.ui|FILE.qrc|PROJECT [--batch|--designer]")
    source = Path(sys.argv[1]).resolve()
    mode = sys.argv[2] if len(sys.argv) == 3 else ""
    if mode in ("--batch", "--batch-worker"):
        if not source.is_dir():
            raise RuntimeError("Open a project folder first.")
    else:
        if source.suffix.lower() not in (".ui", ".qrc"):
            return
        if not source.is_file():
            raise FileNotFoundError(source)
        if mode in ("--designer", "--open-designer", "--designer-preflight") and source.suffix.lower() != ".ui":
            raise RuntimeError("Qt Designer opens .ui files.")
    watch = flag("QT_TOOLS_WATCH") and flag("QT_TOOLS_AUTO")
    designer = os.environ.get("QT_TOOLS_DESIGNER", "").strip() or None
    if mode == "--compile":
        compile_file(source)
    elif mode == "--batch-worker":
        compile_batch(source)
    elif mode == "--designer-preflight":
        designer_preflight(designer, watch)
    elif mode == "--open-designer":
        try:
            interpreter = None if flag("QT_TOOLS_DESIGNER_STANDALONE") else sys.executable
            launch_designer(source, designer, interpreter, watch=watch)
        except Exception as exc:
            designer_error("Qt Designer worker failed for {}: {}".format(source, exc))
            raise
    elif mode == "--designer":
        start_designer_worker(source, designer, watch)
    elif mode in ("", "--batch"):
        python = select_python(source)
        worker_mode = {"--batch": "--batch-worker", "": "--compile"}[mode]
        subprocess.run([str(python), "-I", str(Path(__file__).resolve()),
                        str(source), worker_mode], check=True,
                       cwd=str(source if source.is_dir() else source.parent),
                       env=compiler_environment(python))
    else:
        raise RuntimeError("Unknown mode: " + mode)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except Exception as exc:
        # The synchronous probe returns the original error to the parent,
        # which adds the Winc-facing prefix exactly once.
        prefix = "" if len(sys.argv) == 3 and sys.argv[2] == "--designer-preflight" else "Python Qt Tools: "
        print(prefix + str(exc), file=sys.stderr)
        sys.exit(1)

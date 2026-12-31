import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(os.environ.get("TEST_QT_PLUGIN_DIR",
    Path(__file__).resolve().parents[1] / "plugins" / "py-qt-plugin"))

def load(name):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

tools = load("qt_tools")
preview = load("qt_preview")
UI = ('<ui version="4.0"><class>Form</class><widget class="QWidget" name="Form">'
      '<property name="windowTitle"><string>{}</string></property>'
      '</widget><resources/><connections/></ui>')

class LauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.ui = self.base / "form.ui"
        self.ui.write_text(UI.format("Preflight test"), encoding="utf-8")
        self.env = dict(os.environ, QT_TOOLS_PYTHON=sys.executable, QT_TOOLS_BINDING="auto",
                        QT_TOOLS_DESIGNER="", QT_TOOLS_WATCH="true", QT_TOOLS_AUTO="true",
                        QT_TOOLS_PREVIEW_SCALE="auto", QT_TOOLS_PREVIEW_CUSTOM_WIDGETS="",
                        QT_TOOLS_PREVIEW_QSS="", LOCALAPPDATA=str(self.base / "local"))

    def test_designer_missing_binding_is_returned_to_winc(self):
        binding = tools.current_binding()
        missing = next(v for v in tools.BINDINGS if v != binding)
        if importlib.util.find_spec(missing):
            self.skipTest("Requires environment with only one binding")
        result = subprocess.run([sys.executable, "-I", str(PLUGIN / "qt_tools.py"),
                                 str(self.ui), "--designer"],
                                env=dict(self.env, QT_TOOLS_BINDING=missing),
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.decode("utf-8").strip(),
                         "Python Qt Tools: " + missing + " is not installed in the selected environment.")

    def test_designer_missing_executable_preflight_aborts_worker(self):
        with patch.object(tools, "select_python", return_value=Path(sys.executable)), \
             patch.object(tools, "run_preflight",
                          side_effect=RuntimeError("Qt Designer not found")) as probe, \
             patch.object(tools, "spawn_independent") as spawn:
            with self.assertRaisesRegex(RuntimeError, "Qt Designer not found"):
                tools.start_designer_worker(self.ui, None, True)
        probe.assert_called_once()
        spawn.assert_not_called()
        with patch.object(tools, "select_designer",
                          side_effect=FileNotFoundError("Qt Designer not found")):
            with self.assertRaisesRegex(FileNotFoundError, "Qt Designer not found"):
                tools.designer_preflight(None, False)

    def test_real_designer_preflight_pins_binding_and_path(self):
        result = subprocess.run([sys.executable, "-I", str(PLUGIN / "qt_tools.py"),
                                 str(self.ui), "--designer-preflight"],
                                env=self.env, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        binding, path = json.loads(result.stdout)
        self.assertEqual(binding, tools.current_binding())
        self.assertTrue(Path(path).is_file())
        self.assertTrue(Path(path).is_absolute())

    def test_preview_missing_binding_and_bad_ui_report_to_winc(self):
        binding = tools.current_binding()
        missing = next(v for v in tools.BINDINGS if v != binding)
        if not importlib.util.find_spec(missing):
            result = subprocess.run([sys.executable, "-I", str(PLUGIN / "qt_preview.py"),
                                     str(self.ui)], env=dict(self.env, QT_TOOLS_BINDING=missing),
                                    capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr.decode("utf-8").strip(),
                             "Qt preview: " + missing + " is not installed in the selected environment.")
        self.ui.write_text("<not-a-ui/>", encoding="utf-8")
        result = subprocess.run([sys.executable, "-I", str(PLUGIN / "qt_preview.py"),
                                 str(self.ui)], env=self.env, capture_output=True, timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr.decode("utf-8").strip(), "Qt preview: Choose a valid Qt UI file.")

    def test_preview_spawns_no_window_with_detached_streams(self):
        binding = tools.current_binding()
        with patch.object(preview.tools, "select_python", return_value=Path(sys.executable)), \
             patch.object(preview.tools, "run_preflight", return_value=binding) as probe, \
             patch.object(preview.tools.subprocess, "Popen") as spawn:
            preview.launch_selected_preview(self.ui)
        probe.assert_called_once()
        spawn.assert_called_once()
        args, kw = spawn.call_args
        self.assertEqual(args[0][-2:], [str(self.ui), "--worker"])
        self.assertEqual(kw["env"]["QT_TOOLS_BINDING"], binding)
        for key in ("stdin", "stdout", "stderr"):
            self.assertEqual(kw[key], subprocess.DEVNULL)
        self.assertTrue(kw["close_fds"])
        if os.name == "nt":
            self.assertTrue(kw["creationflags"] & subprocess.CREATE_NO_WINDOW)
            self.assertFalse(kw["creationflags"] & subprocess.CREATE_BREAKAWAY_FROM_JOB)
            self.assertFalse(kw["creationflags"] & subprocess.DETACHED_PROCESS)
        spawn.return_value.wait.assert_not_called()

    @unittest.skipUnless(os.name == "nt" and os.environ.get("TEST_NATIVE_PREVIEW") == "1",
                         "Requires interactive Windows desktop")
    def test_native_preview_survives_winc_style_job_and_refreshes(self):
        # The preview itself is the real Qt widget, not a mocked GUI. Winc's
        # background process job has neither BREAKAWAY nor KILL_ON_JOB_CLOSE.
        import ctypes as c
        from ctypes import wintypes as w
        import _winapi
        k = c.WinDLL("kernel32", use_last_error=True)
        u = c.WinDLL("user32", use_last_error=True)
        k.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
        k.CreateJobObjectW.restype = w.HANDLE
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        k.AssignProcessToJobObject.restype = w.BOOL
        k.ResumeThread.argtypes = [w.HANDLE]
        k.ResumeThread.restype = w.DWORD
        k.CloseHandle.argtypes = [w.HANDLE]
        k.CloseHandle.restype = w.BOOL
        u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
        u.IsWindowVisible.argtypes = [w.HWND]
        u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        u.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
        u.GetWindowThreadProcessId.restype = w.DWORD
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.OpenProcess.restype = w.HANDLE
        k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        k.WaitForSingleObject.restype = w.DWORD
        callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        u.EnumWindows.argtypes = [callback, w.LPARAM]
        token = "Winc146-" + self.base.name
        self.ui.write_text(UI.format(token), encoding="utf-8")
        def find_window(title):
            matches = []
            @callback
            def visit(hwnd, _):
                b = c.create_unicode_buffer(256)
                u.GetWindowTextW(hwnd, b, len(b))
                if u.IsWindowVisible(hwnd) and b.value == title:
                    matches.append(hwnd)
                return True
            u.EnumWindows(visit, 0)
            return matches[0] if matches else None
        def wait_for(predicate, timeout=15):
            deadline = time.monotonic()+timeout
            while time.monotonic()<deadline:
                value = predicate()
                if value:
                    return value
                time.sleep(.1)
            return None
        env = dict(self.env, QT_QPA_PLATFORM="windows", QT_TOOLS_PREVIEW_REFRESH="true",
                   QT_TOOLS_PREVIEW_STYLE="system", QT_TOOLS_PREVIEW_THEME="system")
        job = k.CreateJobObjectW(None, None)
        self.assertTrue(job)
        hp = ht = None
        try:
            command = subprocess.list2cmdline([sys.executable, "-I",
                                               str(PLUGIN / "qt_preview.py"), str(self.ui)])
            hp, ht, _, _ = _winapi.CreateProcess(None, command, None, None, False,
                                      0x4 | subprocess.CREATE_NO_WINDOW,
                                      env, str(self.base), subprocess.STARTUPINFO())
            self.assertTrue(k.AssignProcessToJobObject(job, hp))
            self.assertNotEqual(k.ResumeThread(ht), 0xffffffff)
            self.assertEqual(_winapi.WaitForSingleObject(hp, 15000), 0)
            self.assertEqual(_winapi.GetExitCodeProcess(hp), 0)
        finally:
            if hp is not None and _winapi.GetExitCodeProcess(hp) == 259:
                _winapi.TerminateProcess(hp, 1)
                _winapi.WaitForSingleObject(hp, 2000)
            if ht is not None:
                _winapi.CloseHandle(ht)
            if hp is not None:
                _winapi.CloseHandle(hp)
            k.CloseHandle(job)
        initial = "Preview | " + token
        refreshed = initial + "-refreshed"
        worker = None
        try:
            first = wait_for(lambda: find_window(initial))
            self.assertTrue(first, "Preview did not survive job close")
            pid = w.DWORD()
            u.GetWindowThreadProcessId(first, c.byref(pid))
            worker = k.OpenProcess(0x00100000, False, pid.value)  # SYNCHRONIZE only
            self.assertTrue(worker, "Could not observe the preview worker exit")
            self.ui.write_text(UI.format(token+"-refreshed"), encoding="utf-8")
            self.assertTrue(wait_for(lambda: find_window(refreshed)), "Detached preview did not refresh")
        finally:
            for title in (initial, refreshed):
                hwnd = find_window(title)
                if hwnd:
                    u.PostMessageW(hwnd, 0x10, 0, 0)
            try:
                self.assertTrue(wait_for(lambda: not find_window(initial) and not find_window(refreshed)))
                # Window destruction precedes process exit. Wait for release
                # of the temporary working directory before test cleanup.
                if worker:
                    self.assertEqual(k.WaitForSingleObject(worker, 15000), 0,
                                     "Preview worker did not exit after closing its window")
            finally:
                if worker:
                    k.CloseHandle(worker)
        self.assertFalse(self.ui.with_name("form_ui.py").exists())

if __name__ == "__main__":
    unittest.main(verbosity=2)

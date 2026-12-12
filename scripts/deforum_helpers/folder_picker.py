# Copyright (C) 2023 Deforum LLC
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, version 3 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

# Contact the authors: https://deforum.github.io/

"""Native "select folder" dialog on the machine that runs Forge (Windows only, standard library only).

Forge offers no picker and its embedded Python has no tkinter, so the dialog is the Windows IFileOpenDialog through
ctypes. It runs in a child process of its own (``python -I folder_picker.py <start folder>``): the server thread never
touches COM or a window, and a dialog that is abandoned is killed with its process.

The server side only serves requests of a browser on the same machine, one dialog at a time. It never lists, creates or
opens anything: it returns the one directory the user picked.
"""

import json
import os
import subprocess
import sys
import threading

ROUTE = "/deforum_ui/pick-folder"
DIALOG_TIMEOUT_SECONDS = 600
_LOCAL_CLIENTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip")
_one_dialog = threading.Lock()


def is_local_request(client_host, headers):
    """True only for a browser on this machine talking to Forge directly (no proxy, share tunnel or other origin)."""
    from urllib.parse import urlsplit
    headers = {str(k).lower(): str(v) for k, v in dict(headers or {}).items()}
    if client_host not in _LOCAL_CLIENTS or any(name in headers for name in _PROXY_HEADERS):
        return False
    try:
        if urlsplit("//" + headers.get("host", "")).hostname not in _LOCAL_HOSTS:
            return False
        origin = headers.get("origin")
        return origin is None or urlsplit(origin).hostname in _LOCAL_HOSTS
    except ValueError:
        return False


def existing_start_folder(*candidates):
    """First candidate that is, or lies below, an existing directory ('' when none does)."""
    for path in candidates:
        if not path or not os.path.isabs(path) or path.startswith(('\\\\', '//')):
            continue
        current = os.path.normpath(path)
        while True:
            if os.path.isdir(current):
                return current
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
    return ""


def run_dialog(start_folder):
    """Show the dialog in a child process. Returns the chosen directory, or None when the user cancelled."""
    done = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), start_folder],
                          capture_output=True, timeout=DIALOG_TIMEOUT_SECONDS,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode != 0:
        raise RuntimeError(done.stderr.decode("utf-8", "replace").strip() or f"exit code {done.returncode}")
    return json.loads(done.stdout.decode("ascii"))["path"]


def pick_folder(initial, default_root, allowed, dialog=run_dialog):
    """Answer of the route: {"path": str|None} or {"error": str}."""
    if not allowed:
        return {"error": "Folder selection is only available in a browser on the computer that runs Forge. "
                         "Type or paste the path instead."}
    if not _one_dialog.acquire(blocking=False):
        return {"error": "A folder dialog is already open."}
    try:
        initial = str(initial or "").strip().strip('"')
        path = dialog(existing_start_folder(initial, default_root))
        if path is not None and not (os.path.isabs(path) and os.path.isdir(path)):
            return {"error": "The selection is not a folder on this computer."}
        return {"path": path}
    except subprocess.TimeoutExpired:
        return {"error": "The folder dialog was closed after waiting too long."}
    except Exception as exc:
        print(f"Deforum: the folder dialog failed: {exc}")
        return {"error": "The folder dialog could not be shown; type or paste the path instead."}
    finally:
        _one_dialog.release()


def picker_supported():
    return os.name == "nt"


def register_route(app, enabled, default_root):
    """``enabled()``: the server configuration allows a dialog at all. ``default_root()``: absolute default root."""
    from fastapi import Body, Request

    if any(getattr(route, "path", None) == ROUTE for route in app.routes):
        return

    def pick(request: Request, body: dict = Body(...)):  # sync: waits in the thread pool, not on the event loop
        client = request.client.host if request.client else None
        allowed = enabled() and is_local_request(client, request.headers)
        return pick_folder(body.get("initial"), default_root() if allowed else "", allowed)

    app.add_api_route(ROUTE, pick, methods=["POST"])


# ---- child process: the dialog itself ----------------------------------------------------------------------------------

def _show_native_dialog(start_folder):
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

        def __init__(self, text):
            super().__init__()
            ctypes.oledll.ole32.CLSIDFromString(text, ctypes.byref(self))

    ole32, shell32, user32 = ctypes.oledll.ole32, ctypes.oledll.shell32, ctypes.windll.user32
    ole32.CoInitialize(None)

    def method(obj, index, *argtypes):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)
        function = proto(table[index])
        return lambda *args: function(obj, *args)

    dialog = ctypes.c_void_p()
    clsid = GUID("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")  # FileOpenDialog
    iid = GUID("{D57C7288-D4AD-4768-BE02-9D969532D960}")    # IFileOpenDialog
    ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(dialog))
    options = wintypes.DWORD()
    method(dialog, 10, ctypes.POINTER(wintypes.DWORD))(ctypes.byref(options))          # GetOptions
    method(dialog, 9, wintypes.DWORD)(options.value | 0x20 | 0x40 | 0x8)   # pick folders, file system only, keep cwd
    method(dialog, 17, wintypes.LPCWSTR)("Select Output Root")                          # SetTitle
    if start_folder:
        item_iid = GUID("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")  # IShellItem
        item = ctypes.c_void_p()
        try:
            shell32.SHCreateItemFromParsingName(wintypes.LPCWSTR(start_folder), None, ctypes.byref(item_iid),
                                                ctypes.byref(item))
            method(dialog, 12, ctypes.c_void_p)(item)                                   # SetFolder
        except OSError:
            pass
    # An invisible topmost owner keeps the dialog in front of the browser.
    user32.CreateWindowExW.restype = wintypes.HWND
    owner = wintypes.HWND(user32.CreateWindowExW(0x00000008 | 0x00000080, "STATIC", None, 0x80000000,
                                                 0, 0, 0, 0, None, None, None, None))
    user32.SetForegroundWindow(owner)
    try:
        method(dialog, 3, wintypes.HWND)(owner)                                         # Show
    except OSError as exc:
        if (getattr(exc, "winerror", 0) & 0xFFFFFFFF) == 0x800704C7:  # cancelled by the user
            return None
        raise
    finally:
        user32.DestroyWindow(owner)
    result = ctypes.c_void_p()
    method(dialog, 20, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(result))           # GetResult
    name = ctypes.c_void_p()
    method(result, 5, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(0x80058000, ctypes.byref(name))  # SIGDN_FILESYSPATH
    try:
        return ctypes.wstring_at(name)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(name)


if __name__ == "__main__":
    print(json.dumps({"path": _show_native_dialog(sys.argv[1] if len(sys.argv) > 1 else "")}))

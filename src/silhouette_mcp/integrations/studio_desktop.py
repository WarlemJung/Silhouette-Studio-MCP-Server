"""Windows desktop workflow for importing and saving a Studio document."""

from __future__ import annotations

import ctypes
import ntpath
import os
import re
import shutil
import subprocess
import time
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Callable, TypeVar

import pywintypes
import win32api
import win32con
import win32gui
import win32process

from ..config.settings import logger
from ..core.exceptions import SilhouetteRuntimeError, SilhouetteValueError
from ..persistence.storage import _LOCK

T = TypeVar("T")
_STUDIO_TITLE = re.compile(r"^Silhouette Studio(?:®)?(?:\s*:\s*(.*))?$", re.IGNORECASE)


def _wait(check: Callable[[], T | None], seconds: float, failure: str) -> T:
    deadline = time.monotonic() + seconds
    while True:
        result = check()
        if result is not None:
            return result
        if time.monotonic() >= deadline:
            raise SilhouetteRuntimeError(failure)
        time.sleep(0.15)


def _windows() -> list[int]:
    handles: list[int] = []
    win32gui.EnumWindows(lambda hwnd, _: handles.append(hwnd) or True, None)
    return [hwnd for hwnd in handles if win32gui.IsWindowVisible(hwnd)]


def _studio_windows(exe: Path) -> list[int]:
    matches = []
    for hwnd in _windows():
        if not _STUDIO_TITLE.fullmatch(win32gui.GetWindowText(hwnd)):
            continue
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        try:
            process = win32api.OpenProcess(
                win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid
            )
            try:
                image = win32process.GetModuleFileNameEx(process, 0)
            finally:
                process.Close()
            if Path(image) == exe:
                matches.append(hwnd)
        except pywintypes.error:
            continue
    return matches


def _unique(handles: list[int], label: str) -> int | None:
    if len(handles) > 1:
        raise SilhouetteRuntimeError(f"Multiple {label} windows matched. Leave one Studio window open and retry.")
    return handles[0] if handles else None


def _command(hwnd: int, shortcut: str) -> None:
    # Resolve the live native menu command from its shortcut, independent of menu language.
    get_menu_string = ctypes.WinDLL("user32").GetMenuStringW
    get_menu_string.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT]

    def find(menu: int) -> list[int]:
        ids = []
        for index in range(win32gui.GetMenuItemCount(menu)):
            submenu = win32gui.GetSubMenu(menu, index)
            if submenu:
                ids.extend(find(submenu))
                continue
            caption = ctypes.create_unicode_buffer(512)
            get_menu_string(menu, index, caption, len(caption), win32con.MF_BYPOSITION)
            text = caption.value
            state = win32gui.GetMenuState(menu, index, win32con.MF_BYPOSITION)
            if (
                text.partition("\t")[2].replace(" ", "").casefold() == shortcut.casefold()
                and not state & (win32con.MF_DISABLED | win32con.MF_GRAYED)
            ):
                ids.append(win32gui.GetMenuItemID(menu, index))
        return ids

    menu = win32gui.GetMenu(hwnd)
    commands = find(menu) if menu and win32gui.IsWindowEnabled(hwnd) else []
    if len(commands) != 1 or commands[0] <= 0:
        raise SilhouetteRuntimeError(f"Studio's {shortcut} menu command is missing, disabled or ambiguous.")
    win32gui.PostMessage(hwnd, win32con.WM_COMMAND, commands[0], 0)


def _owned_dialogs(owner: int) -> list[int]:
    return [
        hwnd for hwnd in _windows()
        if win32gui.GetWindow(hwnd, win32con.GW_OWNER) == owner
        and win32gui.GetClassName(hwnd) == "#32770"
    ]


def _dialog_filename(field: int) -> str:
    # GetWindowText cannot read another process's edit control. WM_GETTEXT can.
    get_text = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
    get_text.argtypes = [
        wintypes.HWND, wintypes.UINT, ctypes.c_size_t, wintypes.LPWSTR,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
    ]
    get_text.restype = ctypes.c_ssize_t
    text = ctypes.create_unicode_buffer(1024)
    result = ctypes.c_size_t()
    if not get_text(
        field, win32con.WM_GETTEXT, len(text), text, win32con.SMTO_ABORTIFHUNG, 2000,
        ctypes.byref(result),
    ):
        raise SilhouetteRuntimeError("Windows did not return the dialog's current filename.")
    return text.value


def _launch_file_dialog(owner: int, shortcut: str, expected_stem: str) -> int:
    if _owned_dialogs(owner):
        raise SilhouetteRuntimeError("Studio already has a dialog open. Close it before retrying.")

    if not expected_stem:
        _command(owner, shortcut)
        return _wait(
            lambda: _unique(_owned_dialogs(owner), "Studio dialog"),
            10,
            f"Studio did not show a file dialog for {shortcut}.",
        )

    # Xojo can update the document title before it accepts Save As. Observe the
    # modal first on every pass, and retry only while the imported tab is active.
    attempts = 0
    next_attempt = time.monotonic() + 0.75
    expected_titles = {expected_stem.casefold(), f"{expected_stem}.dxf".casefold(),
                       f"{expected_stem}.svg".casefold()}

    def find_or_request() -> int | None:
        nonlocal attempts, next_attempt
        title = _STUDIO_TITLE.fullmatch(win32gui.GetWindowText(owner))
        if not title or (title.group(1) or "").casefold() not in expected_titles:
            raise SilhouetteRuntimeError("The imported Studio tab changed before its save dialog opened.")
        dialog = _unique(_owned_dialogs(owner), "Studio dialog")
        if dialog:
            return dialog
        now = time.monotonic()
        if attempts < 4 and now >= next_attempt and win32gui.IsWindowEnabled(owner):
            _command(owner, shortcut)
            attempts += 1
            next_attempt = now + (2 ** attempts)
            logger.debug("Requested Studio Save As (attempt %d)", attempts)
        return None

    return _wait(find_or_request, 25, f"Studio did not show a file dialog for {shortcut}.")


def _file_dialog(owner: int, shortcut: str, path: Path, *, expected_stem: str = "") -> int:
    dialog = _launch_file_dialog(owner, shortcut, expected_stem)
    controls: list[int] = []
    win32gui.EnumChildWindows(dialog, lambda hwnd, _: controls.append(hwnd) or True, None)
    field = _unique(
        [hwnd for hwnd in controls if win32gui.GetClassName(hwnd) == "Edit"
         and win32gui.IsWindowVisible(hwnd)
         and (win32gui.GetDlgCtrlID(hwnd) in (1001, 1148)
              or win32gui.GetDlgCtrlID(win32gui.GetParent(hwnd)) == 1148)],
        "filename field",
    )
    accept = _unique(
        [hwnd for hwnd in controls if win32gui.GetClassName(hwnd) == "Button"
         and win32gui.GetDlgCtrlID(hwnd) == win32con.IDOK and win32gui.IsWindowVisible(hwnd)],
        "file confirmation button",
    )
    if not field or not accept or not win32gui.IsWindowEnabled(accept):
        raise SilhouetteRuntimeError("Studio's dialog does not expose the expected filename and OK controls.")
    if expected_stem and Path(_dialog_filename(field)).stem.casefold() != expected_stem.casefold():
        raise SilhouetteRuntimeError("Studio's save dialog does not refer to the confirmed import tab.")
    # WM_SETTEXT is marshalled by Windows. No global keyboard, clipboard or clicks.
    result = win32gui.SendMessageTimeout(
        field, win32con.WM_SETTEXT, 0, str(path), win32con.SMTO_ABORTIFHUNG, 2000
    )
    if not result or not result[-1]:
        raise SilhouetteRuntimeError("Windows did not accept the filename.")
    win32gui.PostMessage(dialog, win32con.WM_COMMAND, win32con.IDOK, accept)
    return dialog


def _destination(output: Path, name: str) -> Path | None:
    if not name:
        return None
    if not re.fullmatch(r"[\w -]{1,80}\.studio3", name, re.IGNORECASE) or name.startswith(" "):
        raise SilhouetteValueError("save_as must be a .studio3 filename using letters, digits, spaces, '-' or '_'.")
    path = output / name
    is_reserved = getattr(ntpath, "isreserved", None)
    reserved = is_reserved(name) if is_reserved else PureWindowsPath(name).is_reserved()
    if reserved or os.path.lexists(path):
        raise SilhouetteValueError(f"Invalid or existing Studio3 destination: '{path}'.")
    return path


def _native_save_finished(dialog: int, path: Path, hwnd: int) -> bool | None:
    # A closed dialog, the exact document title and the native header are
    # independent signals that the requested local file was written by Studio.
    if win32gui.IsWindow(dialog) or _owned_dialogs(hwnd):
        return None
    match = _STUDIO_TITLE.fullmatch(win32gui.GetWindowText(hwnd))
    if not match or (match.group(1) or "").casefold() not in {path.stem.casefold(), path.name.casefold()}:
        return None
    if not path.is_file() or path.stat().st_size <= 16:
        return None
    with path.open("rb") as file:
        return True if file.read(10) == b"silhouette" else None


def open_document(exe: Path, source: Path, output: Path, save_as: str) -> dict:
    """Open a uniquely named copy to distinguish the import from any existing tab."""
    exe = exe.resolve()
    output = output.resolve()
    if str(output).startswith("\\\\"):
        raise SilhouetteValueError("Desktop automation requires a local output folder.")
    with _LOCK:
        target = _destination(output, save_as)
        try:
            available = _studio_windows(exe)
            if not available:
                subprocess.Popen(
                    [str(exe)], cwd=exe.parent,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            hwnd = _wait(
                lambda: _unique(_studio_windows(exe), "Silhouette Studio"),
                25,
                "Studio did not expose a window in the current Windows desktop session.",
            )
            with TemporaryDirectory(prefix="studio-import-", dir=output) as directory:
                folder = Path(directory)
                staging = folder / f"{folder.name}{source.suffix.lower()}"
                shutil.copyfile(source, staging)
                open_dialog = _file_dialog(hwnd, "Ctrl+O", staging)

                def imported() -> int | None:
                    if win32gui.IsWindow(open_dialog):
                        return None
                    matches = []
                    for window in _studio_windows(exe):
                        title = _STUDIO_TITLE.fullmatch(win32gui.GetWindowText(window))
                        if title and title.group(1) in (staging.stem, staging.name):
                            matches.append(window)
                    window = _unique(matches, "imported document")
                    return window if window and win32gui.IsWindowEnabled(window) else None

                document = _wait(imported, 15, "Studio did not confirm the imported tab. Inspect the app for an import dialog.")
                response = {
                    "opened": str(source),
                    "method": "Studio Windows desktop",
                    "document_confirmed": True,
                    "homologated_import": False,
                }
                if target:
                    if os.path.lexists(target):
                        raise SilhouetteValueError(f"Studio3 destination already exists: '{target}'.")
                    save_dialog = _file_dialog(document, "Ctrl+Shift+S", target, expected_stem=staging.stem)
                    _wait(
                        lambda: _native_save_finished(save_dialog, target, document),
                        15,
                        "Studio did not confirm a native save. Inspect its save dialog and the destination before retrying.",
                    )
                    response["studio3_path"] = str(target)
                return response
        except (OSError, pywintypes.error) as exc:
            raise SilhouetteRuntimeError(f"Studio desktop automation failed: {exc}") from exc

"""Exercise the Windows desktop adapter without opening a real application."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from silhouette_mcp.core.exceptions import SilhouetteRuntimeError, SilhouetteValueError
from silhouette_mcp.integrations import silhouette_studio


@pytest.fixture
def desktop(monkeypatch):
    # Load a fresh copy so the injected Win32 boundary also works on Linux CI.
    api = SimpleNamespace(error=OSError)
    for name in ("pywintypes", "win32api", "win32con", "win32gui", "win32process"):
        monkeypatch.setitem(sys.modules, name, api)
    path = Path(silhouette_studio.__file__).with_name("studio_desktop.py")
    spec = importlib.util.spec_from_file_location("silhouette_mcp.integrations._desktop_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_live_menu_command_must_be_unique(desktop, monkeypatch):
    class MenuText:
        def __call__(self, menu, index, caption, *_):
            caption.value = "Abrir\tCtrl+O" if menu == 20 else ""

    events = []
    gui = SimpleNamespace(
        GetMenu=lambda hwnd: 10,
        IsWindowEnabled=lambda hwnd: True,
        GetMenuItemCount=lambda menu: 1,
        GetSubMenu=lambda menu, index: 20 if menu == 10 else 0,
        GetMenuState=lambda *args: 0,
        GetMenuItemID=lambda *args: 1861,
        PostMessage=lambda *args: events.append(args),
    )
    monkeypatch.setattr(desktop.ctypes, "WinDLL", lambda _: SimpleNamespace(GetMenuStringW=MenuText()), raising=False)
    monkeypatch.setattr(desktop, "win32gui", gui)
    monkeypatch.setattr(desktop, "win32con", SimpleNamespace(
        MF_BYPOSITION=1024, MF_DISABLED=2, MF_GRAYED=1, WM_COMMAND=273,
    ))
    desktop._command(7, "Ctrl+O")
    assert events == [(7, 273, 1861, 0)]
    with pytest.raises(SilhouetteRuntimeError, match="disabled or ambiguous"):
        desktop._command(7, "Ctrl+Shift+S")


def test_dialog_uses_its_own_controls(desktop, monkeypatch, tmp_path):
    events = []
    dialogs = iter([[], [22]])
    gui = SimpleNamespace(
        EnumChildWindows=lambda hwnd, cb, arg: [cb(control, arg) for control in (31, 32)],
        GetClassName=lambda hwnd: "Edit" if hwnd == 31 else "Button",
        IsWindowVisible=lambda hwnd: True,
        IsWindowEnabled=lambda hwnd: True,
        GetDlgCtrlID=lambda hwnd: 1148 if hwnd == 31 else 1,
        SendMessageTimeout=lambda *args: (1, 1),
        PostMessage=lambda *args: events.append(args),
    )
    monkeypatch.setattr(desktop, "win32gui", gui)
    monkeypatch.setattr(desktop, "win32con", SimpleNamespace(IDOK=1, WM_SETTEXT=12, SMTO_ABORTIFHUNG=2, WM_COMMAND=273))
    monkeypatch.setattr(desktop, "_owned_dialogs", lambda hwnd: next(dialogs))
    monkeypatch.setattr(desktop, "_command", lambda *args: events.append(args))
    assert desktop._file_dialog(12, "Ctrl+O", tmp_path / "source.dxf") == 22
    assert events == [(12, "Ctrl+O"), (22, 273, 1, 32)]
    monkeypatch.setattr(desktop, "_owned_dialogs", lambda hwnd: [22])
    with pytest.raises(SilhouetteRuntimeError, match="already has a dialog"):
        desktop._file_dialog(12, "Ctrl+O", tmp_path / "source.dxf")

    monkeypatch.setattr(desktop, "_launch_file_dialog", lambda *args: 22)
    monkeypatch.setattr(desktop, "_dialog_filename", lambda field: "other.studio3")
    with pytest.raises(SilhouetteRuntimeError, match="does not refer"):
        desktop._file_dialog(12, "Ctrl+Shift+S", tmp_path / "out.studio3", expected_stem="imported")


def test_save_retries_until_studio_accepts_command(desktop, monkeypatch):
    attempts = []
    clock = [0.0]
    gui = SimpleNamespace(
        GetWindowText=lambda hwnd: "Silhouette Studio: imported",
        IsWindowEnabled=lambda hwnd: True,
    )
    monkeypatch.setattr(desktop, "win32gui", gui)
    monkeypatch.setattr(
        desktop, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)),
    )
    monkeypatch.setattr(desktop, "_owned_dialogs", lambda hwnd: [22] if len(attempts) == 2 else [])
    monkeypatch.setattr(desktop, "_command", lambda *args: attempts.append(args))
    assert desktop._launch_file_dialog(12, "Ctrl+Shift+S", "imported") == 22
    assert attempts == [(12, "Ctrl+Shift+S")] * 2

    attempts.clear()
    gui.GetWindowText = lambda hwnd: "Silhouette Studio: another-tab"
    with pytest.raises(SilhouetteRuntimeError, match="tab changed"):
        desktop._launch_file_dialog(12, "Ctrl+Shift+S", "imported")
    assert attempts == []


def test_confirm_and_save_round_trip(desktop, monkeypatch, tmp_path):
    from contextlib import nullcontext

    source = tmp_path / "original.dxf"
    source.write_bytes(b"local-dxf")
    titles = {7: "Silhouette Studio: Existing"}
    copied = []

    def file_dialog(hwnd, shortcut, path, *, expected_stem=""):
        if shortcut == "Ctrl+O":
            assert path != source and path.read_bytes() == source.read_bytes()
            copied.append(path)
            titles[hwnd] = f"Silhouette Studio: {path.stem}"
        else:
            assert expected_stem == copied[-1].stem
            path.write_bytes(b"silhouette05" + bytes(40))
            titles[hwnd] = f"Silhouette Studio: {path.stem}"
        return 22

    monkeypatch.setattr(desktop, "_LOCK", nullcontext())
    monkeypatch.setattr(desktop, "_studio_windows", lambda exe: [7])
    monkeypatch.setattr(desktop, "_file_dialog", file_dialog)
    monkeypatch.setattr(desktop, "_owned_dialogs", lambda hwnd: [])
    monkeypatch.setattr(desktop, "win32gui", SimpleNamespace(
        IsWindow=lambda hwnd: False,
        IsWindowEnabled=lambda hwnd: True,
        GetWindowText=titles.__getitem__,
    ))

    exe = tmp_path / "Silhouette Studio.exe"
    confirmed = desktop.open_document(exe, source, tmp_path, "")
    assert confirmed["document_confirmed"] and "studio3_path" not in confirmed
    result = desktop.open_document(exe, source, tmp_path, "proof.studio3")
    assert result["document_confirmed"] and not result["homologated_import"]
    assert Path(result["studio3_path"]).read_bytes().startswith(b"silhouette")
    assert all(not path.exists() for path in copied)
    assert source.read_bytes() == b"local-dxf"
    with pytest.raises(SilhouetteValueError, match="existing"):
        desktop.open_document(exe, source, tmp_path, "proof.studio3")
    with pytest.raises(SilhouetteValueError, match="filename"):
        desktop.open_document(exe, source, tmp_path, "../other.studio3")

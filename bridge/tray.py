"""Cross-platform Menu Bar / System Tray integration for ContactsCraft (macOS, Windows, Linux)."""

import json
import os
import threading
import urllib.request
import webbrowser
from typing import Callable, Optional


def _resolve_tray_icon_image(icon_path: Optional[str] = None):
    from PIL import Image, ImageDraw

    candidates = [
        icon_path,
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "assets",
            "app-icon",
            "hicolor",
            "64x64",
            "apps",
            "contactscraft.png",
        ),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            try:
                return Image.open(path).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
            except Exception:
                pass

    # Clean fallback indigo badge if icon file is unavailable.
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(79, 70, 229, 255))
    draw.ellipse((22, 16, 42, 36), fill=(255, 255, 255, 255))
    draw.chord((14, 34, 50, 56), start=180, end=360, fill=(255, 255, 255, 255))
    return img


def _fetch_health_status(base_url: str) -> str:
    try:
        with urllib.request.urlopen(f"{base_url}/health", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("is_syncing"):
            return "ContactsCraft · Syncing…"
        pending = int(data.get("pending_changes") or 0)
        if pending > 0:
            return f"ContactsCraft · {pending} pending"
        return "ContactsCraft · Idle"
    except Exception:
        return "ContactsCraft · Offline"


def _trigger_sync_request(base_url: str) -> None:
    try:
        req = urllib.request.Request(f"{base_url}/sync", data=b"{}", method="POST")
        req.add_header("Content-Type", "application/json")
        urllib.request.urlopen(req, timeout=120.0).close()
    except Exception:
        pass


def build_tray_icon(
    base_url: str,
    on_open: Optional[Callable[[], None]] = None,
    on_quit: Optional[Callable[[], None]] = None,
    icon_path: Optional[str] = None,
):
    """Create a pystray.Icon instance or return None if pystray/display is unavailable."""
    try:
        import pystray  # type: ignore[import-not-found]
    except ImportError:
        return None

    status_lock = threading.Lock()
    status_state = {"label": _fetch_health_status(base_url)}
    sync_in_progress = threading.Event()
    stop_poll = threading.Event()
    image = _resolve_tray_icon_image(icon_path)

    def _get_label() -> str:
        with status_lock:
            return status_state["label"]

    def _set_label(label: str) -> None:
        with status_lock:
            status_state["label"] = label

    def _open_action(_icon, _item):
        if on_open is not None:
            on_open()
        else:
            webbrowser.open(base_url)

    def _sync_action(icon_ref, _item):
        if sync_in_progress.is_set():
            return
        sync_in_progress.set()
        _set_label("ContactsCraft · Syncing…")
        try:
            icon_ref.update_menu()
        except Exception:
            pass

        def _run():
            try:
                _trigger_sync_request(base_url)
                _set_label(_fetch_health_status(base_url))
            finally:
                sync_in_progress.clear()
                try:
                    icon_ref.update_menu()
                except Exception:
                    pass

        threading.Thread(target=_run, daemon=True).start()

    def _quit_action(icon_ref, _item):
        stop_poll.set()
        try:
            icon_ref.stop()
        except Exception:
            pass
        if on_quit is not None:
            on_quit()

    menu = pystray.Menu(
        pystray.MenuItem(lambda _item: _get_label(), None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open ContactsCraft", _open_action, default=True),
        pystray.MenuItem("Sync Now", _sync_action),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit ContactsCraft", _quit_action),
    )
    icon = pystray.Icon("ContactsCraft", image, "ContactsCraft", menu)

    def _poll_status() -> None:
        while not stop_poll.wait(15.0):
            if sync_in_progress.is_set():
                continue
            latest = _fetch_health_status(base_url)
            changed = False
            with status_lock:
                if latest != status_state["label"]:
                    status_state["label"] = latest
                    changed = True
            if changed:
                try:
                    icon.update_menu()
                except Exception:
                    pass

    threading.Thread(target=_poll_status, daemon=True).start()
    icon._contactscraft_stop_poll = stop_poll  # type: ignore[attr-defined]
    return icon


def run_tray_loop(
    base_url: str,
    on_open: Optional[Callable[[], None]] = None,
    on_quit: Optional[Callable[[], None]] = None,
    icon_path: Optional[str] = None,
) -> bool:
    """Run the Menu Bar / System Tray icon on the calling thread. Returns False if unavailable."""
    icon = build_tray_icon(base_url, on_open=on_open, on_quit=on_quit, icon_path=icon_path)
    if icon is None:
        return False
    try:
        icon.run()
        return True
    except Exception:
        return False
    finally:
        stop_poll = getattr(icon, "_contactscraft_stop_poll", None)
        if stop_poll is not None:
            stop_poll.set()

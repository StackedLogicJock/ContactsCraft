"""Desktop launcher entry point for packaged ContactsCraft builds."""

import os
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import Optional


def _default_state_dir() -> str:
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/ContactsCraft")
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        return os.path.join(base, "ContactsCraft")
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "ContactsCraft")


def _load_env_file(path: str) -> None:
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except Exception:
        pass


def _configure_environment() -> None:
    is_frozen = bool(getattr(sys, "frozen", False))
    if is_frozen and not os.environ.get("CONTACTSCRAFT_STATE_DIR"):
        state_dir = _default_state_dir()
        os.makedirs(state_dir, exist_ok=True)
        os.environ["CONTACTSCRAFT_STATE_DIR"] = state_dir

    # Load user-supplied .env from state dir first, then optional bundled defaults.
    if os.environ.get("CONTACTSCRAFT_STATE_DIR"):
        _load_env_file(os.path.join(os.environ["CONTACTSCRAFT_STATE_DIR"], ".env"))
    if is_frozen and hasattr(sys, "_MEIPASS"):
        _load_env_file(os.path.join(sys._MEIPASS, ".env"))

    if not os.environ.get("CONTACTSCRAFT_FRONTEND_DIR"):
        if is_frozen and hasattr(sys, "_MEIPASS"):
            bundle_app = os.path.join(sys._MEIPASS, "app")
        else:
            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            bundle_app = os.path.join(repo_root, "app", "dist")
        if os.path.isfile(os.path.join(bundle_app, "index.html")):
            os.environ["CONTACTSCRAFT_FRONTEND_DIR"] = bundle_app


def _wait_for_server(
    url: str,
    server_thread: Optional[threading.Thread] = None,
    timeout_seconds: float = 15.0,
) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if server_thread is not None and not server_thread.is_alive():
            return False
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def _resolve_icon_path() -> Optional[str]:
    is_frozen = bool(getattr(sys, "frozen", False))
    candidates = []
    if is_frozen and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "assets", "contactscraft.png"))
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(
        os.path.join(repo_root, "assets", "app-icon", "hicolor", "64x64", "apps", "contactscraft.png")
    )
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def main() -> None:
    _configure_environment()
    if "--check" in sys.argv[1:]:
        import bridge.server  # noqa: F401
        import bridge.tray  # noqa: F401
        print("ContactsCraft bundle check OK")
        return

    import uvicorn
    from bridge.server import app
    from bridge.tray import build_tray_icon, run_tray_loop

    host = "127.0.0.1"
    port = int(os.environ.get("CONTACTSCRAFT_PORT", "8765"))
    base_url = f"http://{host}:{port}"
    tray_only = "--tray" in sys.argv[1:] or os.environ.get("CONTACTSCRAFT_TRAY") == "1"
    no_tray = "--no-tray" in sys.argv[1:] or os.environ.get("CONTACTSCRAFT_NO_TRAY") == "1"
    icon_path = _resolve_icon_path()

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    if not _wait_for_server(f"{base_url}/health", server_thread=thread):
        print(f"ContactsCraft backend failed to start on {base_url} (port may already be in use).", file=sys.stderr)
        server.should_exit = True
        thread.join(timeout=2.0)
        return

    def _stop_server() -> None:
        server.should_exit = True

    if tray_only:
        started = run_tray_loop(base_url, on_quit=_stop_server, icon_path=icon_path)
        if started:
            server.should_exit = True
            thread.join(timeout=5.0)
            return

    try:
        import webview  # type: ignore[import-not-found]

        tray_icon = None
        if not no_tray and sys.platform != "darwin":
            # On Windows/Linux, pystray can run alongside pywebview in a background thread.
            tray_icon = build_tray_icon(
                base_url,
                on_open=lambda: webbrowser.open(base_url),
                on_quit=_stop_server,
                icon_path=icon_path,
            )
            if tray_icon is not None:
                threading.Thread(target=tray_icon.run, daemon=True).start()

        webview.create_window("ContactsCraft", base_url, width=1280, height=840, min_size=(960, 640))
        webview.start()
        if tray_icon is not None:
            try:
                stop_poll = getattr(tray_icon, "_contactscraft_stop_poll", None)
                if stop_poll is not None:
                    stop_poll.set()
                tray_icon.stop()
            except Exception:
                pass
        server.should_exit = True
        thread.join(timeout=5.0)
    except ImportError:
        webbrowser.open(base_url)
        if not no_tray and run_tray_loop(base_url, on_quit=_stop_server, icon_path=icon_path):
            server.should_exit = True
            thread.join(timeout=5.0)
            return
        try:
            while thread.is_alive():
                thread.join(timeout=0.5)
        except KeyboardInterrupt:
            server.should_exit = True
            thread.join(timeout=5.0)


if __name__ == "__main__":
    main()

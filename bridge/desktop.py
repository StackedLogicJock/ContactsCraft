"""Desktop launcher entry point for packaged ContactsCraft builds."""

import os
import sys
import threading
import time
import urllib.request
import webbrowser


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


def _wait_for_server(url: str, timeout_seconds: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.15)


def main() -> None:
    _configure_environment()
    if "--check" in sys.argv[1:]:
        import bridge.server  # noqa: F401
        print("ContactsCraft bundle check OK")
        return

    import uvicorn
    from bridge.server import app

    host = "127.0.0.1"
    port = int(os.environ.get("CONTACTSCRAFT_PORT", "8765"))
    base_url = f"http://{host}:{port}"

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    _wait_for_server(f"{base_url}/health")

    try:
        import webview  # type: ignore[import-not-found]

        webview.create_window("ContactsCraft", base_url, width=1280, height=840, min_size=(960, 640))
        webview.start()
        server.should_exit = True
    except ImportError:
        webbrowser.open(base_url)
        try:
            while thread.is_alive():
                thread.join(timeout=0.5)
        except KeyboardInterrupt:
            server.should_exit = True


if __name__ == "__main__":
    main()

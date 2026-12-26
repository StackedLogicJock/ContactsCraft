import base64
import datetime
import hashlib
import html
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Dict, Optional

import httpx

_OAUTH_STATES: Dict[str, Dict[str, Any]] = {}
_ACTIVE_SERVERS: Dict[str, HTTPServer] = {}
_OAUTH_LOCK = threading.Lock()


def _pkce_pair() -> tuple:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _resolve_oauth_config(provider: str, payload: Dict[str, Any], saved: Dict[str, Any]) -> Dict[str, str]:
    if provider == "google":
        client_id = (
            payload.get("client_id")
            or saved.get("client_id")
            or os.environ.get("GOOGLE_OAUTH_CLIENT_ID")
            or os.environ.get("GOOGLE_CLIENT_ID")
            or ""
        ).strip()
        client_secret = (
            payload.get("client_secret")
            or saved.get("client_secret")
            or os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET")
            or os.environ.get("GOOGLE_CLIENT_SECRET")
            or ""
        ).strip()
        return {"client_id": client_id, "client_secret": client_secret, "tenant_id": ""}
    client_id = (
        payload.get("client_id")
        or saved.get("client_id")
        or os.environ.get("MICROSOFT_CLIENT_ID")
        or os.environ.get("M365_OAUTH_CLIENT_ID")
        or os.environ.get("M365_CLIENT_ID")
        or os.environ.get("AZURE_CLIENT_ID")
        or ""
    ).strip()
    client_secret = (
        payload.get("client_secret")
        or saved.get("client_secret")
        or os.environ.get("MICROSOFT_CLIENT_SECRET")
        or os.environ.get("M365_CLIENT_SECRET")
        or os.environ.get("AZURE_CLIENT_SECRET")
        or ""
    ).strip()
    tenant_id = (
        payload.get("tenant_id")
        or saved.get("tenant_id")
        or os.environ.get("MICROSOFT_TENANT_ID")
        or os.environ.get("M365_TENANT_ID")
        or os.environ.get("AZURE_TENANT_ID")
        or "common"
    ).strip() or "common"
    return {"client_id": client_id, "client_secret": client_secret, "tenant_id": tenant_id}


def get_oauth_status(provider: str) -> Dict[str, Any]:
    with _OAUTH_LOCK:
        entry = _OAUTH_STATES.get(provider)
        if not entry:
            return {"provider": provider, "status": "idle"}
        return {
            "provider": provider,
            "status": entry.get("status", "idle"),
            "detail": entry.get("detail"),
            "redirect_uri": entry.get("redirect_uri"),
        }


def start_loopback_oauth(
    provider: str,
    payload: Dict[str, Any],
    saved_creds: Dict[str, Any],
    on_tokens: Callable[[Dict[str, Any]], None],
) -> Dict[str, Any]:
    cfg = _resolve_oauth_config(provider, payload, saved_creds)
    if not cfg["client_id"]:
        setup_url = (
            "https://console.cloud.google.com/apis/credentials"
            if provider == "google"
            else "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade"
        )
        env_hint = "GOOGLE_CLIENT_ID" if provider == "google" else "M365_CLIENT_ID"
        return {
            "ok": False,
            "status": "needs_client_id",
            "provider": provider,
            "setup_url": setup_url,
            "detail": (
                f"No OAuth Client ID configured for {provider}. Set {env_hint} in your environment "
                "or enter a Client ID under Advanced / Manual Credentials, then click Sign in with Browser again."
            ),
        }

    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)

    class _CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            got_state = (qs.get("state") or [""])[0]
            err = (qs.get("error") or [""])[0]
            code = (qs.get("code") or [""])[0]
            if err or got_state != state or not code:
                msg = err or ("Invalid OAuth state" if got_state != state else "Missing authorization code")
                with _OAUTH_LOCK:
                    _OAUTH_STATES[provider] = {"status": "error", "detail": msg}
                body = f"<html><body style='font-family:system-ui;padding:32px'><h2>Sign-in failed</h2><p>{html.escape(msg)}</p></body></html>"
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            try:
                token_url = (
                    "https://oauth2.googleapis.com/token"
                    if provider == "google"
                    else f"https://login.microsoftonline.com/{cfg['tenant_id']}/oauth2/v2.0/token"
                )
                form: Dict[str, str] = {
                    "client_id": cfg["client_id"],
                    "code": code,
                    "code_verifier": verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                }
                if cfg["client_secret"]:
                    form["client_secret"] = cfg["client_secret"]
                if provider == "m365":
                    form["scope"] = "offline_access User.Read Contacts.ReadWrite"
                resp = httpx.post(token_url, data=form, timeout=15.0)
                resp.raise_for_status()
                tok = resp.json()
                creds: Dict[str, Any] = {
                    "auth_method": "oauth_browser",
                    "client_id": cfg["client_id"],
                    "access_token": tok.get("access_token", ""),
                }
                if cfg["client_secret"]:
                    creds["client_secret"] = cfg["client_secret"]
                refresh_tok = tok.get("refresh_token") or (
                    None if payload.get("add_new") else saved_creds.get("refresh_token")
                )
                if refresh_tok:
                    creds["refresh_token"] = refresh_tok
                expires_in = tok.get("expires_in")
                if expires_in is not None:
                    try:
                        expires_at = time.time() + float(expires_in)
                        creds["expires_at"] = expires_at
                        creds["expiry"] = datetime.datetime.fromtimestamp(
                            expires_at, tz=datetime.timezone.utc
                        ).isoformat()
                    except (TypeError, ValueError):
                        pass
                access_tok = creds.get("access_token", "")
                if provider == "google":
                    creds["token_uri"] = token_url
                    creds["scopes"] = ["https://www.googleapis.com/auth/contacts"]
                    if access_tok:
                        try:
                            me_resp = httpx.get(
                                "https://people.googleapis.com/v1/people/me",
                                params={"personFields": "emailAddresses"},
                                headers={"Authorization": f"Bearer {access_tok}"},
                                timeout=8.0,
                            )
                            if me_resp.is_success:
                                emails = me_resp.json().get("emailAddresses") or []
                                if emails and emails[0].get("value"):
                                    creds["email"] = str(emails[0]["value"]).strip()
                        except Exception:
                            pass
                elif provider == "m365":
                    creds["tenant_id"] = cfg["tenant_id"]
                    creds["scopes"] = ["offline_access", "User.Read", "Contacts.ReadWrite"]
                    if access_tok:
                        try:
                            me_resp = httpx.get(
                                "https://graph.microsoft.com/v1.0/me",
                                params={"$select": "mail,userPrincipalName"},
                                headers={"Authorization": f"Bearer {access_tok}"},
                                timeout=8.0,
                            )
                            if me_resp.is_success:
                                me_json = me_resp.json()
                                found_email = me_json.get("mail") or me_json.get("userPrincipalName")
                                if found_email:
                                    creds["email"] = str(found_email).strip()
                        except Exception:
                            pass
                on_tokens(creds)
                with _OAUTH_LOCK:
                    _OAUTH_STATES[provider] = {"status": "connected", "detail": "Browser sign-in completed."}
                body = "<html><body style='font-family:system-ui;padding:32px'><h2>Connected to ContactsCraft</h2><p>You may close this tab and return to ContactsCraft.</p></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))
            except Exception as exc:
                with _OAUTH_LOCK:
                    _OAUTH_STATES[provider] = {"status": "error", "detail": f"Token exchange failed: {exc}"}
                body = f"<html><body style='font-family:system-ui;padding:32px'><h2>Token exchange failed</h2><p>{html.escape(str(exc))}</p></body></html>"
                self.send_response(500)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))
            finally:
                threading.Thread(target=self.server.shutdown, daemon=True).start()

    with _OAUTH_LOCK:
        prev_server = _ACTIVE_SERVERS.pop(provider, None)
    if prev_server is not None:
        try:
            prev_server.shutdown()
            prev_server.server_close()
        except Exception:
            pass

    server = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://localhost:{port}/callback"

    if provider == "google":
        params = {
            "client_id": cfg["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "https://www.googleapis.com/auth/contacts",
            "access_type": "offline",
            "prompt": "consent",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
        auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{urllib.parse.urlencode(params)}"
    else:
        params = {
            "client_id": cfg["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "response_mode": "query",
            "scope": "offline_access User.Read Contacts.ReadWrite",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
        auth_url = f"https://login.microsoftonline.com/{cfg['tenant_id']}/oauth2/v2.0/authorize?{urllib.parse.urlencode(params)}"

    with _OAUTH_LOCK:
        _ACTIVE_SERVERS[provider] = server
        _OAUTH_STATES[provider] = {"status": "pending", "detail": "Waiting for browser sign-in...", "redirect_uri": redirect_uri}

    def _serve() -> None:
        timer = threading.Timer(300.0, server.shutdown)
        timer.daemon = True
        timer.start()
        try:
            server.serve_forever()
        finally:
            timer.cancel()
            with _OAUTH_LOCK:
                if _ACTIVE_SERVERS.get(provider) is server:
                    _ACTIVE_SERVERS.pop(provider, None)
            server.server_close()

    threading.Thread(target=_serve, daemon=True).start()
    if payload.get("open_browser", True):
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass

    return {
        "ok": True,
        "status": "pending",
        "provider": provider,
        "auth_url": auth_url,
        "redirect_uri": redirect_uri,
        "state": state,
    }

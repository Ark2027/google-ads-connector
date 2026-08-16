from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from google_auth_oauthlib.flow import Flow


ROOT = Path(__file__).resolve().parents[1]
CLIENT_SECRET_PATH = ROOT / "config" / "google_ads_oauth_client.json"
CREDENTIALS_PATH = ROOT / "config" / "google_ads_user_credentials.json"
URL_PATH = ROOT / "config" / "google_ads_oauth_url.txt"
STATUS_PATH = ROOT / "config" / "google_ads_oauth_status.json"
SCOPE = "https://www.googleapis.com/auth/adwords"


def clear_proxy_env() -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(name, None)
    os.environ["NO_PROXY"] = "*"
    os.environ["no_proxy"] = "*"


class OAuthHandler(BaseHTTPRequestHandler):
    server: "OAuthServer"

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        if params.get("state", [""])[0] != self.server.oauth_state:
            self.server.error = "OAuth state mismatch."
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"OAuth state mismatch. You can close this tab.")
            return
        if "error" in params:
            self.server.error = params["error"][0]
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"Google authorization failed. You can close this tab.")
            return
        code = params.get("code", [""])[0]
        if not code:
            self.server.error = "OAuth callback did not include a code."
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"OAuth callback did not include a code. You can close this tab.")
            return
        try:
            clear_proxy_env()
            self.server.flow.fetch_token(code=code)
            credentials = self.server.flow.credentials
            CREDENTIALS_PATH.write_text(credentials.to_json(), encoding="utf-8")
            STATUS_PATH.write_text(
                json.dumps({"status": "ok", "credentials_path": str(CREDENTIALS_PATH)}, indent=2),
                encoding="utf-8",
            )
            self.server.success = True
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Google Ads OAuth token saved locally. You can close this tab.")
        except Exception as exc:
            self.server.error = f"{type(exc).__name__}: {exc}"
            STATUS_PATH.write_text(json.dumps({"status": "error", "message": self.server.error}, indent=2), encoding="utf-8")
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"Token exchange failed. You can close this tab.")


class OAuthServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], handler_class: type[OAuthHandler], flow: Flow, oauth_state: str) -> None:
        super().__init__(server_address, handler_class)
        self.flow = flow
        self.oauth_state = oauth_state
        self.success = False
        self.error = ""


def run(port: int) -> int:
    clear_proxy_env()
    if not CLIENT_SECRET_PATH.exists():
        STATUS_PATH.write_text(json.dumps({"status": "error", "message": f"Missing {CLIENT_SECRET_PATH}"}, indent=2), encoding="utf-8")
        return 1
    state = secrets.token_urlsafe(32)
    redirect_uri = f"http://127.0.0.1:{port}/oauth2callback"
    flow = Flow.from_client_secrets_file(str(CLIENT_SECRET_PATH), scopes=[SCOPE], redirect_uri=redirect_uri)
    authorization_url, _ = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true", state=state)
    URL_PATH.write_text(authorization_url, encoding="utf-8")
    STATUS_PATH.write_text(json.dumps({"status": "waiting", "url_path": str(URL_PATH), "redirect_uri": redirect_uri}, indent=2), encoding="utf-8")

    server = OAuthServer(("127.0.0.1", port), OAuthHandler, flow, state)
    while not server.success and not server.error:
        server.handle_request()
    return 0 if server.success else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8799)
    args = parser.parse_args()
    try:
        return run(args.port)
    except Exception as exc:
        STATUS_PATH.write_text(json.dumps({"status": "error", "message": f"{type(exc).__name__}: {exc}"}, indent=2), encoding="utf-8")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

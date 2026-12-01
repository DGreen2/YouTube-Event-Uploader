"""Google sign-in for the DJGreen Event Uploader.

The uploader's built-in sign-in aborts if anything other than the final Google redirect reaches its
local listener. This waits for the real callback (matching state, with a code), ignoring stray requests,
and saves the token where the uploader looks for it.

Run directly (python sign_in.py) or used by the launcher for the account selector's "New Account" button.
"""
import os
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import truststore

truststore.inject_into_ssl()

from oauth2client.client import flow_from_clientsecrets
from oauth2client.file import Storage

from ytuploader import consts
from ytuploader.youtube import YOUTUBE_UPLOAD_SCOPE, get_secrets, PREFIXES, SUFFIXES


def sign_in():
    """Open the Google sign-in in the browser and save the token. Raises on failure."""
    secrets_file = get_secrets(PREFIXES, SUFFIXES)
    if not secrets_file:
        raise RuntimeError("client_secrets.json not found (see README.md)")
    flow = flow_from_clientsecrets(secrets_file, scope=YOUTUBE_UPLOAD_SCOPE)
    flow.user_agent = consts.long_name

    result = {"state": secrets.token_urlsafe(16)}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            ok = q.get("state", [None])[0] == result["state"] and ("code" in q or "error" in q)
            if ok:
                result["query"] = q
                msg = "Sign-in complete. You can close this tab and return to the uploader."
            else:
                msg = "Waiting for Google sign-in..."
                print(f"(ignored stray request: {self.path.split('?')[0]})")
            body = f"<!doctype html><meta charset='utf-8'><p>{msg}</p>".encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    class OwnPortServer(HTTPServer):
        # On Windows, address reuse lets a second copy bind a port another copy (e.g. a sign-in window left open)
        # already listens on, and that copy then receives Google's redirect. Never share the port.
        allow_reuse_address = False

    try:
        server = OwnPortServer(("localhost", 8081), Handler)
    except OSError:
        server = OwnPortServer(("localhost", 0), Handler)
    redirect = f"http://localhost:{server.server_address[1]}/"

    flow.redirect_uri = redirect
    url = flow.step1_get_authorize_url() + "&state=" + result["state"]
    print("Opening browser for Google sign-in...")
    webbrowser.open(url, new=1)
    try:
        while "query" not in result:
            server.handle_request()
    finally:
        server.server_close()

    q = result["query"]
    if "code" not in q:
        raise RuntimeError(f"Google sign-in failed: {q.get('error')}")
    credentials = flow.step2_exchange(q["code"][0])
    os.makedirs(consts.app_folder, exist_ok=True)
    Storage(consts.youtube_oauth_file).put(credentials)
    print("Signed in. Token saved.")


if __name__ == "__main__":
    sign_in()
    print("You can start the uploader now.")

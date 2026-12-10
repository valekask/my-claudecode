"""A tiny fake web app for login tests (stdlib only).

Two login styles:
  same-host  GET /app without a session → 302 /signin.jsp (form on the app host, like fna-ui embedded auth)
  idp        GET /idp-app without a session → 302 to the IdP on another host name (127.0.0.1 vs localhost),
             which posts back to /login/callback?code=… on the app host (like Keycloak)
Logged-in pages show a "User menu" button. A wrong password re-renders the form with an error.
Also serves /rest/environment → {"profiles": [...]}, and /open → 200 for reachability.
Identity (D37): a logged-in page puts a bearer token in localStorage.access_token (like fna-ui).
  /userinfo/                         bearer only (401 without) → {username, email, permissions, isAdmin}
  /rest/settings/application/<login> bearer only → {"roles": [...]}
  /me-cookie                         cookie session only → {"perms": "PERM_X, PERM_Y"}
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

FORM = """<!doctype html><html><body><h1>Sign in</h1>{err}
<form method="post" action="{action}"><label>Username <input name="u" type="text"></label>
<label>Password <input name="p" type="password"></label><button type="submit">Sign in</button></form></body></html>"""
TOKEN = "tok-fake-4411"  # test-only bearer token
APP = ("<!doctype html><html><body><script>localStorage.setItem('access_token', '" + TOKEN + "')</script>"
       "<nav><button>User menu</button></nav><main>Workspaces</main></body></html>")


class FakeApp:
    def __init__(self, user="agent", password="pw-ok", profiles=("a", "b"),
                 permissions=("PERM_B", "PERM_A"), roles=("ROLE_PLATFORM",)):
        self.user, self.password, self.profiles = user, password, list(profiles)
        self.permissions, self.roles = list(permissions), list(roles)
        self.posts = 0
        app = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body="", headers=()):
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                data = body.encode()
                self.send_header("Content-Type", "application/json" if body.startswith("{") else "text/html")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _logged_in(self):
                return "sid=ok" in (self.headers.get("Cookie") or "")

            def _bearer(self):
                return self.headers.get("Authorization") == f"Bearer {TOKEN}"

            def do_GET(self):
                u = urlsplit(self.path)
                host = (self.headers.get("Host") or "").split(":")[0]
                if u.path == "/userinfo/":
                    if not self._bearer():
                        return self._send(401, '{"error": "unauthorized"}')
                    return self._send(200, json.dumps({"username": app.user, "email": "agent@example.test",
                                                       "permissions": app.permissions, "isAdmin": False}))
                if u.path == f"/rest/settings/application/{app.user}":
                    if not self._bearer():
                        return self._send(401, '{"error": "unauthorized"}')
                    return self._send(200, json.dumps({"roles": app.roles}))
                if u.path == "/me-cookie":
                    if not self._logged_in():
                        return self._send(401, '{"error": "unauthorized"}')
                    return self._send(200, json.dumps({"perms": "PERM_X, PERM_Y"}))
                if u.path == "/rest/environment":
                    return self._send(200, json.dumps({"profiles": app.profiles}))
                if u.path == "/open":
                    return self._send(200, "<p>ok</p>")
                if u.path == "/app":
                    if self._logged_in():
                        return self._send(200, APP)
                    return self._send(302, headers=[("Location", "/signin.jsp")])
                if u.path == "/signin.jsp":
                    return self._send(200, FORM.format(err="", action="/signin"))
                if u.path == "/idp-app":
                    if self._logged_in():
                        return self._send(200, APP)
                    back = f"http://localhost:{app.port}/login/callback"
                    return self._send(302, headers=[("Location",
                                                     f"http://127.0.0.1:{app.port}/idp/auth?r={quote(back)}")])
                if u.path == "/idp/auth" and host == "127.0.0.1":
                    r = parse_qs(u.query).get("r", [""])[0]
                    return self._send(200, FORM.format(err="", action=f"/idp/login?r={quote(r)}"))
                if u.path == "/login/callback":
                    if parse_qs(u.query).get("code") == ["good"]:
                        return self._send(302, headers=[("Set-Cookie", "sid=ok; Path=/"), ("Location", "/idp-app")])
                    return self._send(200, "<p>callback failed</p>")
                return self._send(404, "<p>not found</p>")

            def do_POST(self):
                app.posts += 1
                n = int(self.headers.get("Content-Length") or 0)
                q = parse_qs(self.rfile.read(n).decode())
                ok = q.get("u") == [app.user] and q.get("p") == [app.password]
                u = urlsplit(self.path)
                if u.path == "/signin":
                    if ok:
                        return self._send(302, headers=[("Set-Cookie", "sid=ok; Path=/"), ("Location", "/app")])
                    return self._send(200, FORM.format(err='<div class="alert error">Invalid username or password.</div>',
                                                       action="/signin"))
                if u.path == "/idp/login":
                    r = parse_qs(u.query).get("r", [""])[0]
                    if ok:
                        return self._send(302, headers=[("Location", r + "?code=good")])
                    return self._send(200, FORM.format(err='<span id="input-error">Invalid username or password.</span>',
                                                       action=f"/idp/login?r={quote(r)}"))
                return self._send(404, "<p>not found</p>")

        self.server = ThreadingHTTPServer(("0.0.0.0", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

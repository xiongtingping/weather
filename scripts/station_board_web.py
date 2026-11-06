#!/usr/bin/env python3
"""The station board as a live public website (user 2026-11-03 「我想要的不是快照，
是部署上线成网站」; ngrok tunnel, public, no login).

A read-only gateway on 127.0.0.1, published by a Cloudflare quick tunnel
(launchd ``com.weather.station_board_tunnel``: ``cloudflared tunnel --url``;
2026-11-06 user 「Cloudflare 隧道」, after ngrok's free plan ran out of
bandwidth).  A quick tunnel's address is random and changes whenever the job
restarts: the current one is the ``trycloudflare.com`` line of
~/Library/Logs/station_board_tunnel.log.  It serves exactly two things:

    GET /                    the station board page, rebuilt whenever the
                             dashboard render rewrites tmp/cal_dashboard.html
                             (``publish_station_board_site.board_page``: every
                             other section hidden, the embedded payload cut to
                             what the board reads)
    GET /api/station-day     the board's read, passed to the local control
                             service with only ``station`` and ``token_only``

Everything else is 404 or 405.  The control service itself -- the live switch,
the lane switches -- is never reachable from here, and ``force`` is dropped so a
visitor cannot make it rebuild on demand.

Behind a password (user 2026-11-06 「把篮子计算器改为实盘下单器」「加口令后开放」), the
order tool's four calls pass through too -- the account's holdings for a day,
a manual buy, a sell quote and a sell -- sent on as the board's own order
origin; nothing else of the control service.  The password lives in
``~/.config/weather/station_board_password`` (made on first start, mode 600);
a login sets a signed HttpOnly SameSite=Strict cookie for 30 days, and every
authed call must also carry ``X-Board-Auth`` (a custom header no other site's
form or link can send).  Five wrong passwords lock logins for fifteen minutes.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import publish_station_board_site as site  # noqa: E402

HOST, PORT = "127.0.0.1", 8794
SOURCE = ROOT / "tmp" / "cal_dashboard.html"
VERSION = ROOT / "tmp" / "cal_dashboard_version.js"
UPSTREAM = "http://127.0.0.1:8788/api/station-day"
UPSTREAM_TIMEOUT_SEC = 60.0
# No proxies, and no proxy lookup: the upstream is this machine, and urllib's
# default opener asks macOS for the system proxy (``_scproxy``), which killed
# the process outright under launchd -- an empty reply, no traceback.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

LIVE_SHIM = """<script id="station-board-web-shim">
// The public site: the board's reads go to this server, which passes them to
// the local control service; nothing else of that service is reachable.
window.__BOARD_VERSION_URL__ = "/version.js";  // the page's hot update asks here (user 「加上自动重载」)
(function(){
  const realFetch = window.fetch.bind(window);
  window.fetch = function(input, init){
    const url = typeof input === "string" ? input : (input && input.url) || "";
    if(!url.startsWith("http://127.0.0.1:8788/")) return realFetch(input, init);
    const u = new URL(url);
    if(u.pathname === "/api/station-day"){
      u.searchParams.delete("force");
      return realFetch("/api/station-day?" + u.searchParams.toString());
    }
    if(ORDER_PATHS.includes(u.pathname)){
      const h = new Headers((init && init.headers) || {});
      h.set("X-Board-Auth", "1");
      return realFetch(u.pathname + u.search, {...(init || {}), headers: h, credentials: "same-origin"})
        .then(r => { if(r.status === 401) setAuthed(false); return r; });
    }
    return Promise.resolve(new Response(JSON.stringify({error: "公开网站：这个接口不开放"}),
      {status: 403, headers: {"Content-Type": "application/json"}}));
  };
  // The order tool shows its account and order buttons only once logged in.
  const ORDER_PATHS = ["/api/station-day-holdings", "/api/manual-maker-orders", "/api/manual-basket-order",
                       "/api/manual-basket-sell", "/api/manual-basket-sell-quote", "/api/manual-maker-cancel"];
  let authed = false;
  const setAuthed = on => {
    authed = !!on;
    document.documentElement.classList.toggle("sb-authed", authed);
    const b = document.getElementById("sb-login");
    if(b) b.textContent = authed ? "🔓 已登录下单 · 退出" : "🔒 登录下单";
  };
  const post = (path, body) => realFetch(path, {method: "POST", credentials: "same-origin",
    headers: {"Content-Type": "application/json", "X-Board-Auth": "1"}, body: JSON.stringify(body || {})})
    .then(r => r.json().then(j => ({ok: r.ok, ...j})));
  const form = () => {
    let f = document.getElementById("sb-login-form");
    if(f){ f.remove(); return; }
    f = document.createElement("form");
    f.id = "sb-login-form";
    f.innerHTML = '<input type="password" autocomplete="current-password" placeholder="下单口令" required>'
      + '<button type="submit">登录</button><div class="sb-login-msg"></div>';
    f.addEventListener("submit", ev => {
      ev.preventDefault();
      const input = f.querySelector("input"), msg = f.querySelector(".sb-login-msg");
      msg.textContent = "核对中…";
      post("/api/login", {password: input.value}).then(j => {
        if(j.ok && j.authed){ setAuthed(true); f.remove(); }
        else { msg.textContent = j.error || "口令不对"; input.select(); }
      }).catch(() => { msg.textContent = "网关没有答复"; });
    });
    document.body.appendChild(f);
    f.querySelector("input").focus();
  };
  const mount = () => {
    const b = document.createElement("button");
    b.id = "sb-login"; b.type = "button";
    b.addEventListener("click", () => authed
      ? post("/api/logout").then(() => setAuthed(false))
      : form());
    document.body.appendChild(b);
    setAuthed(false);
    realFetch("/api/auth", {credentials: "same-origin"}).then(r => r.json()).then(j => setAuthed(j.authed)).catch(() => {});
  };
  if(document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount); else mount();
})();
</script>
<style id="station-board-web-login">
#sb-login{position:fixed;right:16px;bottom:16px;z-index:61;padding:7px 12px;border-radius:8px;font:inherit;font-size:13px;
  cursor:pointer;border:1px solid var(--line);background:var(--card);color:var(--text);box-shadow:0 2px 8px rgba(0,0,0,.18)}
html.sb-authed #sb-login{border-color:#e5534b;color:#e5534b}
#sb-login-form{position:fixed;right:16px;bottom:58px;z-index:61;display:flex;flex-wrap:wrap;gap:6px;width:250px;padding:10px;
  border-radius:10px;border:1px solid var(--line);background:var(--card);box-shadow:0 4px 16px rgba(0,0,0,.22)}
#sb-login-form input{flex:1;min-width:0;padding:5px 8px;border-radius:6px;border:1px solid var(--line);background:var(--bg);color:var(--text);font:inherit}
#sb-login-form button{padding:5px 10px;border-radius:6px;border:1px solid var(--accent);background:var(--accent);color:#fff;font:inherit;cursor:pointer}
#sb-login-form .sb-login-msg{flex-basis:100%;font-size:12px;color:var(--muted);min-height:1em}
</style>"""

# The order tool behind a password (see the module note).
AUTH_DIR = Path.home() / ".config" / "weather"
PASSWORD_FILE = AUTH_DIR / "station_board_password"
SECRET_FILE = AUTH_DIR / "station_board_cookie_secret"
COOKIE = "sb_auth"
SESSION_SEC = 30 * 24 * 3600
LOCK_AFTER, LOCK_SEC = 5, 15 * 60
ORDER_ORIGIN = "http://127.0.0.1:8791"  # the board's own order origin in live_control_server.MANUAL_ORDER_ORIGINS
CONTROL = "http://127.0.0.1:8788"
ORDER_GET = {"/api/station-day-holdings", "/api/manual-maker-orders"}
ORDER_POST = {"/api/manual-basket-order", "/api/manual-basket-sell", "/api/manual-basket-sell-quote",
              "/api/manual-maker-cancel"}
MAX_BODY = 64 * 1024
ORDER_TIMEOUT_SEC = 180.0
_FAILS: list[float] = []
_FAILS_LOCK = threading.Lock()


def _private(path: Path, make) -> str:
    """A file only this user can read, made once."""

    if not path.exists():
        AUTH_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(make() + "\n")
    os.chmod(path, 0o600)
    return path.read_text(encoding="utf-8").strip()


def _password() -> str:
    return _private(PASSWORD_FILE, lambda: secrets.token_urlsafe(12))


def _secret() -> bytes:
    return _private(SECRET_FILE, lambda: secrets.token_hex(32)).encode()


def _sign(expiry: int) -> str:
    return f"{expiry}.{hmac.new(_secret(), str(expiry).encode(), hashlib.sha256).hexdigest()}"


def _cookie_ok(header: str | None) -> bool:
    for part in (header or "").split(";"):
        name, _sep, value = part.strip().partition("=")
        if name != COOKIE:
            continue
        expiry, _dot, _mac = value.partition(".")
        if expiry.isdigit() and int(expiry) > time.time() and hmac.compare_digest(value, _sign(int(expiry))):
            return True
    return False


def _locked(now: float) -> bool:
    with _FAILS_LOCK:
        _FAILS[:] = [t for t in _FAILS if now - t < LOCK_SEC]
        return len(_FAILS) >= LOCK_AFTER


def _login(password: str) -> bool:
    now = time.time()
    if _locked(now):
        return False
    good = hmac.compare_digest(password.encode(), _password().encode())
    if not good:
        with _FAILS_LOCK:
            _FAILS.append(now)
    return good


_PAGE: dict[str, object] = {"mtime": None, "body": b"", "gzip": b""}
_PAGE_LOCK = threading.Lock()


def page_bytes() -> bytes:
    """The page, rebuilt when the render has rewritten its source."""

    mtime = SOURCE.stat().st_mtime
    with _PAGE_LOCK:
        if _PAGE["mtime"] != mtime:
            _PAGE["body"] = site.board_page(SOURCE.read_text(encoding="utf-8"), LIVE_SHIM).encode("utf-8")
            _PAGE["gzip"] = gzip.compress(_PAGE["body"], 6)  # type: ignore[arg-type]
            _PAGE["mtime"] = mtime
        return _PAGE["body"]  # type: ignore[return-value]


def page_gzip() -> bytes:
    """The page, gzipped once per render (8.5 MB -> 1.3 MB)."""

    page_bytes()
    with _PAGE_LOCK:
        return _PAGE["gzip"]  # type: ignore[return-value]


#: Below this a response goes as it is: gzip's header and a compress call
#: cost more than they save on a version stamp or an auth answer.
GZIP_MIN_BYTES = 1024


def upstream_query(query: str) -> str | None:
    """Only a four-letter station and ``token_only``; anything else is refused."""

    params = urllib.parse.parse_qs(query or "")
    station = str((params.get("station") or [""])[0]).strip().upper()
    if not re.fullmatch(r"[A-Z]{4}", station):
        return None
    kept = {"station": station}
    if str((params.get("token_only") or ["0"])[0]) == "1":
        kept["token_only"] = "1"
    return urllib.parse.urlencode(kept)


class Handler(BaseHTTPRequestHandler):
    server_version = "station-board"

    def _send(self, status: int, body: bytes, content_type: str, cache: str = "no-store",
              *, gzipped: bytes | None = None) -> None:
        # 2026-11-06 (ngrok 「Network bandwidth exceeded」): the page (8.5 MB)
        # and each station-day answer (1.3 MB) went uncompressed -- ~4.7 GB in
        # one day against the free plan's monthly allowance.
        if "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) >= GZIP_MIN_BYTES:
            body = gzipped if gzipped is not None else gzip.compress(body, 6)
            encoded = True
        else:
            encoded = False
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if encoded:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802 -- http.server's name
        path, _sep, query = self.path.partition("?")
        try:
            if path in ("/", "/index.html"):
                self._send(200, page_bytes(), "text/html; charset=utf-8", gzipped=page_gzip())
            elif path == "/api/station-day":
                kept = upstream_query(query)
                if kept is None:
                    self._json(400, {"error": "station 必须是四个字母的机场代码"})
                    return
                try:
                    with _OPENER.open(f"{UPSTREAM}?{kept}", timeout=UPSTREAM_TIMEOUT_SEC) as response:
                        self._send(response.status, response.read(), "application/json; charset=utf-8")
                except urllib.error.HTTPError as exc:
                    self._send(exc.code, exc.read(), "application/json; charset=utf-8")
            elif path == "/api/auth":
                self._json(200, {"authed": _cookie_ok(self.headers.get("Cookie"))})
            elif path in ORDER_GET:
                if self._authed():
                    self._control("GET", f"{path}?{query}", None)
            elif path == "/version.js":
                # The render's version of the page template; an open page reloads when it moves.
                self._send(200, VERSION.read_bytes(), "text/javascript; charset=utf-8")
            elif path == "/healthz":
                self._send(200, b"ok", "text/plain")
            else:
                self._json(404, {"error": "not found"})
        except (urllib.error.URLError, TimeoutError) as exc:
            self._json(502, {"error": f"看板数据服务暂不可用：{type(exc).__name__}"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001 -- one request, never the server
            self._json(500, {"error": f"{type(exc).__name__}"})

    do_HEAD = do_GET

    def _authed(self) -> bool:
        """Logged in, and asked by this site's own script (the custom header)."""

        if self.headers.get("X-Board-Auth") != "1" or not _cookie_ok(self.headers.get("Cookie")):
            self._json(401, {"error": "请先登录下单（右下角）"})
            return False
        return True

    def _control(self, method: str, target: str, body: bytes | None) -> None:
        """One order-tool call, passed to the control service as the board's own origin."""

        request = urllib.request.Request(f"{CONTROL}{target}", data=body, method=method,
                                         headers={"Origin": ORDER_ORIGIN, "Content-Type": "application/json"})
        try:
            with _OPENER.open(request, timeout=ORDER_TIMEOUT_SEC) as response:
                self._send(response.status, response.read(), "application/json; charset=utf-8")
        except urllib.error.HTTPError as exc:
            self._send(exc.code, exc.read(), "application/json; charset=utf-8")
        except (urllib.error.URLError, TimeoutError) as exc:
            self._json(502, {"error": f"控制服务暂不可用：{type(exc).__name__}"})

    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        path = self.path.partition("?")[0]
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._json(413, {"error": "请求太大"})
                return
            body = self.rfile.read(length) if length else b""
            if self.headers.get("X-Board-Auth") != "1":
                self._json(403, {"error": "只接受本站页面的请求"})
                return
            if path == "/api/login":
                try:
                    password = str((json.loads(body or b"{}") or {}).get("password") or "")
                except (json.JSONDecodeError, AttributeError):
                    password = ""
                if _locked(time.time()):
                    self._json(429, {"error": "错误次数太多，15 分钟后再试"})
                elif _login(password):
                    expiry = int(time.time()) + SESSION_SEC
                    payload = json.dumps({"authed": True}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Set-Cookie", f"{COOKIE}={_sign(expiry)}; Max-Age={SESSION_SEC}; Path=/; HttpOnly; Secure; SameSite=Strict")
                    self.end_headers()
                    self.wfile.write(payload)
                    sys.stderr.write(f"{self.log_date_time_string()} login ok\n")
                else:
                    sys.stderr.write(f"{self.log_date_time_string()} login refused\n")
                    self._json(403, {"error": "口令不对"})
            elif path == "/api/logout":
                payload = json.dumps({"authed": False}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Set-Cookie", f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Strict")
                self.end_headers()
                self.wfile.write(payload)
            elif path in ORDER_POST:
                if self._authed():
                    sys.stderr.write(f"{self.log_date_time_string()} order call {path}\n")
                    self._control("POST", path, body)
            else:
                self._json(405, {"error": "这个接口不开放"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001 -- one request, never the server
            self._json(500, {"error": f"{type(exc).__name__}"})

    def _refuse(self) -> None:
        self._json(405, {"error": "只读网站"})

    do_PUT = do_DELETE = do_PATCH = _refuse

    def log_message(self, fmt: str, *args) -> None:  # one line per request, to stderr
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))


def main() -> int:
    _password(), _secret()  # made before the first visitor, mode 600
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"station board: http://{HOST}:{PORT}/", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

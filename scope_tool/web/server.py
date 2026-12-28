"""本機 HTTP 伺服器（stdlib，僅綁 127.0.0.1）。

- 靜態檔白名單（`/`、`/js`、`/css`、`/static`）不驗 token；
  `/rpc`、`/wave`、`/fft`、`/screenshot` 驗 token（`?k=`）。
- `POST /rpc/<method>`：body 為 kwargs JSON（需帶齊 params 所有鍵），保留鍵 request_id。
- `/wave`、`/fft` 轉給 `analysis_api.wave_bytes / fft_bytes`
  （L1b 提供：wave_bytes(analysis,ch,t0,t1,px,gen)、fft_bytes(analysis,id,f0,f1,px,log:bool)；
  過期丟帶 .code=="STALE" 的例外，server 轉 409）。
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socket import SHUT_WR
from typing import Any
from urllib.parse import parse_qs, urlsplit

from scope_tool.web.analysis_params import validate_params
from scope_tool.web.api import CONTRACT_PATH, STATIC
from scope_tool.web.jobs import BadRequestError, Jobs, dumps, map_error

# Windows 的 mimetypes 讀登錄檔，.js 可能變 text/plain，故寫死
MIME = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
    ".ico": "image/x-icon", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8",
}
_STATIC_PREFIX = {"js": "js", "css": "css", "static": ""}  # URL 第一段 → static/ 下的子目錄
_HTTP = {"STALE": 409, "BAD_REQUEST": 400, "FORBIDDEN": 403, "NOT_FOUND": 404}
MAX_BODY = 8 * 1024 * 1024


class _MissingAnalysis:
    """analysis_api 尚未存在時的退化物件：任何分析方法都回明確錯誤。"""

    def __getattr__(self, name: str) -> Any:
        return lambda **_: (_ for _ in ()).throw(RuntimeError("分析服務（analysis_api）尚未安裝"))


class Server:
    def __init__(self, api: Any, analysis: Any, jobs: Jobs, token: str | None = None,
                 port: int = 0, analysis_mod: Any = None) -> None:
        self.api, self.analysis, self.jobs = api, analysis or _MissingAnalysis(), jobs
        self.token = token or secrets.token_urlsafe(16)
        if analysis_mod is None:
            try:
                from scope_tool.web import analysis_api as analysis_mod  # L1b 提供
            except ImportError:
                pass
        self.amod = analysis_mod
        self.methods = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["methods"]
        handler = type("Handler", (_Handler,), {"srv": self})
        ThreadingHTTPServer.daemon_threads = True
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/?k={self.token}"

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="http").start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # --------------------------------------------------------------- RPC
    def rpc(self, name: str, body: Any) -> dict[str, Any]:
        """回傳信封 dict；不存在的方法由呼叫端先擋（404）。"""
        try:
            if not isinstance(body, dict):
                raise BadRequestError("body 必須是 JSON 物件")
            body = dict(body)
            rid = body.pop("request_id", None)
            if name == "wait_events":
                if set(body) != {"since", "timeout"}:
                    raise BadRequestError("wait_events 需要 since、timeout")
                return {"ok": True, "result": self.jobs.events.wait(int(body["since"]), float(body["timeout"]))}
            m = self.methods[name]
            want = {p["name"] for p in m["params"]}
            if set(body) != want:
                raise BadRequestError(f"參數鍵不符：缺 {sorted(want - set(body))}，多 {sorted(set(body) - want)}")
            validate_params(name, body)  # 型別／null／列舉；在登記 request_id 與碰儀器之前擋掉
            owner = self.api if m["owner"] == "Api" else self.analysis
            fn = getattr(owner, name)
            with self.jobs.request(rid, body):
                if m["job"] and m["owner"] == "Analysis":  # Api 的工作型方法自行 submit
                    return {"ok": True, "result": self.jobs.submit(name, lambda: fn(**body), lock=m["lock"])}
                return {"ok": True, "result": fn(**body)}
        except BaseException as e:  # noqa: BLE001
            return {"ok": False, "error": map_error(e)}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60  # ponytail: 只限閒置逾時，慢送仍可拖延，非整個請求的期限。
    srv: Server

    log_message = lambda *a: None  # noqa: E731 — 安靜

    # ----------------------------------------------------------- 輸出
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, dumps(obj), "application/json; charset=utf-8")

    def _err(self, code: str, message: str, http: int | None = None) -> None:
        self._json({"ok": False, "error": {"code": code, "message": message, "retryable": False}},
                   http or _HTTP.get(code, 500))

    def _auth(self, q: dict[str, list[str]], *, post: bool = False) -> bool:
        k = (q.get("k") or [""])[0]
        if hmac.compare_digest(k.encode(), self.srv.token.encode()):
            return True
        reject = self._reject_post if post else self._err
        reject("FORBIDDEN", "token 錯誤")
        return False

    def _reject_post(self, code: str, message: str, http: int | None = None) -> None:
        """先送錯誤，半關閉寫入，再限時丟棄已在途的資料以免重設連線吃掉回應。"""
        self.close_connection = True
        with suppress(OSError):
            self._err(code, message, http)
            self.connection.shutdown(SHUT_WR)
            deadline = time.monotonic() + 1.0
            while (remaining := deadline - time.monotonic()) > 0:
                self.connection.settimeout(remaining)
                if not self.connection.recv(64 * 1024):
                    break

    def handle_expect_100(self) -> bool:
        """POST 先驗證再由 do_POST 邀請用戶端上傳。"""
        return self.command == "POST" or super().handle_expect_100()

    # ----------------------------------------------------------- 路由
    def do_GET(self) -> None:  # noqa: N802
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        parts = [p for p in u.path.split("/") if p]
        head = parts[0] if parts else ""
        try:
            if head in ("wave", "fft"):
                if self._auth(q):
                    self._binary(head, q)
            elif head == "screenshot":
                if self._auth(q):
                    self._shot()
            else:
                self._static(parts)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:  # noqa: N802
        u = urlsplit(self.path)
        parts = [p for p in u.path.split("/") if p]
        if len(parts) != 2 or parts[0] != "rpc":
            return self._reject_post("NOT_FOUND", "路徑不存在")
        if not self._auth(parse_qs(u.query), post=True):
            return
        name = parts[1]
        if name != "wait_events" and name not in self.srv.methods:
            return self._reject_post("NOT_FOUND", f"方法不存在：{name}")
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._reject_post("BAD_REQUEST", "Content-Length 格式不合法")
        if n < 0:
            return self._reject_post("BAD_REQUEST", "Content-Length 不可為負數")
        if n > MAX_BODY:
            return self._reject_post("BAD_REQUEST", "body 超過 8 MB", 413)
        try:
            if self.headers.get("Expect", "").lower() == "100-continue" and self.request_version >= "HTTP/1.1":
                super().handle_expect_100()
            raw = self.rfile.read(n)  # 使用連線的閒置逾時
        except TimeoutError:
            return self._reject_post("BAD_REQUEST", "讀取 body 逾時", 408)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return
        if len(raw) != n:
            return self._reject_post("BAD_REQUEST", "body 長度不足")
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            return self._err("BAD_REQUEST", "body 不是合法 JSON", 200)
        try:
            self._json(self.srv.rpc(name, body))
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _static(self, parts: list[str]) -> None:
        if not parts:
            f = STATIC / "index.html"
        elif parts[0] in _STATIC_PREFIX and len(parts) > 1:
            f = STATIC / _STATIC_PREFIX[parts[0]] / "/".join(parts[1:])
        else:
            return self._err("NOT_FOUND", "路徑不存在")
        try:
            f = f.resolve()
            f.relative_to(STATIC.resolve())  # 擋 ../
            ctype = MIME[f.suffix.lower()]
            if any(p.startswith(".") for p in f.relative_to(STATIC.resolve()).parts):
                raise KeyError
            data = f.read_bytes()
        except (ValueError, KeyError, OSError):
            return self._err("NOT_FOUND", "檔案不存在")
        self._send(200, data, ctype)

    def _binary(self, kind: str, q: dict[str, list[str]]) -> None:
        mod = self.srv.amod
        fn = getattr(mod, "wave_bytes" if kind == "wave" else "fft_bytes", None)
        if fn is None:
            return self._err("UNEXPECTED", "分析服務尚未安裝", 500)
        try:
            g = {k: v[0] for k, v in q.items()}
            args = ((g["ch"], float(g["t0"]), float(g["t1"]), int(g["px"]), int(g["gen"])) if kind == "wave"
                    else (g["id"], float(g["f0"]), float(g["f1"]), int(g["px"]), g["log"] == "1"))
            data = fn(self.srv.analysis, *args)
        except (KeyError, ValueError) as e:  # 參數缺漏／格式錯（分析層 ValueError 同）
            return self._err("BAD_REQUEST", f"參數錯誤：{e}")
        except Exception as e:  # noqa: BLE001
            err = map_error(e)
            return self._err(err["code"], err["message"])
        self._send(200, data, "application/octet-stream")

    def _shot(self) -> None:
        data = self.srv.api._last_screenshot()
        if data is None:
            return self._err("NOT_FOUND", "尚無截圖")
        self._send(200, data, "image/bmp" if data[:2] == b"BM" else "image/png")


if __name__ == "__main__":
    from scope_tool.web.server_http_check import _self_check
    _self_check(Server, _Handler)

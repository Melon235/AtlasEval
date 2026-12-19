"""One local page, one offline export, one JSON endpoint for explicit actions."""

import base64
import hashlib
import json
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from ..external.protocol import parse
from .workspace import Workspace

ASSETS = Path(__file__).parent
SCRIPTS = ("icons.js", "core.js", "analytics.js", "office.js", "app.js")
MAX_BODY = 512 * 1024


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def page(workspace: Workspace, token=None):
    def load(name):
        return (ASSETS / name).read_text(encoding="utf-8")

    data = _json(
        {**workspace.state(), "token": token, "library": bool(token and workspace.library)}
    ).replace("<", r"\u003c")
    script = "".join(load(path) + "\n" for path in SCRIPTS)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    # Payload is inert data. Only this exact bundled script is executable.
    return (
        load("shell.html")
        .replace("__CONNECT__", "'self'" if token else "'none'")
        .replace("__HASH__", digest)
        .replace("__STYLES__", load("style.css"))
        .replace("__SCRIPTS__", script)
        .replace("__DATA__", data)
    ).encode()


class Server(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, workspace: Workspace, port: int, *, preview_host: str | None = None):
        self.workspace = workspace
        self.gate = threading.Lock()
        self.token = secrets.token_urlsafe(24)
        address = "0.0.0.0" if preview_host else "127.0.0.1"
        super().__init__((address, port), Handler)
        self.origins = {f"http://{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")}
        if preview_host:
            self.origins.add(f"https://{preview_host}")


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "AtlasEval"
    sys_version = ""
    timeout = 15

    def log_message(self, *args):
        pass  # No request arguments or data in web server logs.

    def _send(self, code, data=b"", mime="application/json; charset=utf-8", *, download=False):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        if download:
            self.send_header("Content-Disposition", 'attachment; filename="AtlasEval-Studio.html"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _valid_host(self):
        return self.headers.get("Host") in {urlsplit(o).netloc for o in self.server.origins}

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._valid_host():
            return self._send(403)
        path = self.path.partition("?")[0]
        if path == "/favicon.ico":
            return self._send(204)
        if path not in ("/", "/index.html", "/snapshot.html"):
            return self._send(404)
        if path == "/snapshot.html":
            if self.headers.get("X-AtlasEval") != self.server.token:
                return self._error(403, "请在工作区中执行导出。")
            if not self.server.gate.acquire(blocking=False):
                return self._error(409, "另一个操作正在执行，请稍后重试。")
            try:
                content = page(self.server.workspace.verified_snapshot())
            except Exception as exc:
                print(f"Studio export rejected ({type(exc).__name__})", file=sys.stderr)
                return self._error(
                    422,
                    "工作区为空、记录已变更或未通过核验。请检查源文件和复评记录，重新启动服务后再导出。",
                )
            finally:
                self.server.gate.release()
            return self._send(200, content, "text/html; charset=utf-8", download=True)
        content = page(self.server.workspace, self.server.token)
        self._send(200, content, "text/html; charset=utf-8")

    def _error(self, code, message):
        self._send(code, _json({"error": message}).encode())

    def do_POST(self):
        if self.path != "/api/action":
            return self._send(404)
        if (
            not self._valid_host()
            or self.headers.get("Origin") not in self.server.origins
            or self.headers.get("X-AtlasEval") != self.server.token
        ):
            return self._error(403, "工作区连接已变更，请刷新页面。")
        if (
            self.headers.get_content_type() != "application/json"
            or "Transfer-Encoding" in self.headers
        ):
            return self._error(415, "仅接受单条 JSON 请求。")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_BODY:
            return self._error(413, "请求为空或超过大小限制。")
        try:
            request = parse(self.rfile.read(length))
        except (ValueError, RecursionError):
            return self._error(400, "请求格式错误。")
        if not self.server.gate.acquire(blocking=False):
            return self._error(409, "另一个评测操作正在执行，请稍后重试。")
        try:
            result = self.server.workspace.perform(request)
            body = _json(result).encode()
        except (ValueError, TypeError, KeyError, OSError, AttributeError, RecursionError) as exc:
            action = request.get("kind") if isinstance(request, dict) else None
            if not isinstance(action, str):
                action = None
            messages = {
                "catalog": "无法读取启动时指定的结果目录。",
                "mount": "未能核验所选结果。请检查目录是否完整，以及封存证据是否发生变化。",
                "verify": "无法核验。请检查封存目录是否完整、原始记录是否发生变化。",
                "regrade": "无法复评。请使用新的量表版本，确认三项权重总和为 100，并检查原始证据。",
                "replay": "无法回放。请检查工具协议、每行 JSON、调用编号和最后的 finish 交付。",
            }
            message = messages.get(action, "无法创建评测，请检查名称、任务和对照程序。")
            if not isinstance(exc, ValidationError):
                print(f"Studio action rejected ({type(exc).__name__})", file=sys.stderr)
            return self._error(422, message)
        except Exception as exc:
            print(f"Studio action failed ({type(exc).__name__})", file=sys.stderr)
            return self._error(500, "评测未完成，请检查本地服务和输出目录。")
        finally:
            self.server.gate.release()
        self._send(200, body)

"""Loopback-only desktop launcher and HTTP adapter for the bundled console."""

import base64
import hashlib
import json
import mimetypes
import re
import select
import threading
import time
import webbrowser
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qsl, urlencode, urlsplit

from .browser_host import BrowserHost, HostError
from .protocol import DspError


class ConnectionChanged(HostError):
    """A different connection now owns this local console."""


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, grace=3.0):
        super().__init__(("127.0.0.1", 0), ConsoleHandler)
        self.origin = "http://%s:%d" % self.server_address
        self.authority = urlsplit(self.origin).netloc
        self.host = BrowserHost()
        self.lock = self.host.lock
        self.tabs = set()
        self.release = None
        self.grace = grace
        self.stopping = threading.Event()

    def attach(self, tab):
        with self.lock:
            if tab in self.tabs or self.stopping.is_set():
                raise HostError("Tab already open or service is stopping", 409)
            self.tabs.add(tab)
            if self.release:
                self.release.cancel()
                self.release = None
        return tab

    def detach(self, tab):
        with self.lock:
            self.tabs.discard(tab)
            if not self.tabs and not self.stopping.is_set():
                timer = threading.Timer(self.grace, lambda: self._expire(timer))
                timer.daemon = True
                self.release = timer
                timer.start()

    def _expire(self, timer):
        with self.lock:
            if self.tabs or self.release is not timer:
                return
            self.release = None
            devices = self.host.forget_all()
        self._close_devices(devices)

    def _require_tab(self, payload):
        tab = payload.get("tab")
        if self.stopping.is_set() or not isinstance(tab, str) or tab not in self.tabs:
            raise HostError("The browser tab is disconnected. Reload the console.", 409)

    def _require_selection(self, payload):
        self._require_tab(payload)
        device = self.host.selected
        if (payload.get("identity") != self.host.identity or
                payload.get("deviceId", device.device_id) != device.device_id):
            raise ConnectionChanged("The connection changed. Reload the console.", 409)

    def _close_devices(self, devices):
        with ExitStack() as stack:
            for device in devices:
                stack.callback(self.host.close, device)

    def _request(self, device, action, payload):
        retired = False
        try:
            with device.lock:
                with self.lock:
                    if action == "device-meters":
                        self._require_tab(payload)
                        if self.host.devices.get(device.device_id) is not device:
                            raise HostError("The DSP is not connected.", 404)
                    else:
                        self._require_selection(payload)
                link_closed = False
                reading_meters = action == "device-meters" or payload.get("operation") == "meters"
                try:
                    if action == "device-meters":
                        return device.read("meters", {})
                    if payload.get("method") == "GET":
                        return device.read(payload["operation"], payload.get("query", {}))
                    if payload.get("method") == "POST":
                        return device.write(payload["operation"], payload.get("body", {}))
                    raise HostError("Unsupported DSP request method", 405)
                except DspError as exc:
                    link_closed = exc.code == "link_closed"
                    raise
                except OSError:
                    link_closed = reading_meters
                    raise
                finally:
                    if link_closed or (device.session and device.session._needs_reconnect):
                        with self.lock:
                            retired = self.host.forget(device)
        finally:
            if retired:
                self.host.close(device)

    def dispatch(self, action, payload):
        with self.lock:
            self._require_tab(payload)
            host = self.host
            if action == "describe":
                return host.describe()
            if action == "targets":
                return host.list_targets(payload.get("transport"))
            if action == "devices":
                return host.list_devices()
            if action == "device-meters":
                device = host.device(payload.get("id"))
            else:
                self._require_selection(payload)
                device = host.selected
                if action == "select":
                    return host.select(payload.get("id"))
                if action == "quit":
                    self.stopping.set()
                    devices = host.forget_all()

        if action in ("request", "device-meters"):
            return self._request(device, action, payload)
        if action == "connect":
            return host.connect(payload, authorize=lambda: self._require_selection(payload))
        if action == "disconnect":
            return host.disconnect(authorize=lambda: self._require_selection(payload))
        if action == "quit":
            try:
                self._close_devices(devices)
            finally:
                threading.Thread(target=self.shutdown, daemon=True).start()
            return dict(ok=True)
        raise HostError("Unknown local service operation", 404)

    def server_close(self):
        self.stopping.set()
        with self.lock:
            if self.release:
                self.release.cancel()
            devices = self.host.forget_all()
        try:
            self._close_devices(devices)
        finally:
            super().server_close()


class ConsoleHandler(BaseHTTPRequestHandler):
    def handle(self):
        # Closing a tab can interrupt either the request body or the response.
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def log_message(self, format, *args):
        pass

    def reply(self, status, content, mime="application/json"):
        body = (
            json.dumps(content, allow_nan=False).encode()
            if mime == "application/json" and not isinstance(content, bytes)
            else content
        )
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def authorized(self, change=False):
        if self.headers.get("Host") != self.server.authority or (
            change and self.headers.get("Origin") != self.server.origin
        ):
            self.reply(403, dict(error="This service accepts its own local console origin."))
            return False
        return True

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/host/tab/"):
            if self.authorized(change=True):
                self.tab_stream(path.removeprefix("/host/tab/"))
            return
        if not self.authorized():
            return
        name = "index.html" if path == "/" else path[1:]
        if name == "index.html":
            query = dict(parse_qsl(urlsplit(self.path).query))
            if query.get("host") != "desktop":
                self.send_response(302)
                self.send_header("Location", "/?" + urlencode({**query, "host": "desktop"}))
                self.end_headers()
                return
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.(?:js|css|html|json|png|svg)", name):
            self.reply(404, dict(error="Unknown console resource"))
            return
        item = files("dsp408_controller").joinpath("web", name)
        if not item.is_file():
            self.reply(404, dict(error="Unknown console resource"))
            return
        self.reply(200, item.read_bytes(), mimetypes.guess_type(name)[0] or "application/octet-stream")

    def do_POST(self):
        if not self.authorized(change=True):
            return
        try:
            if self.headers.get_content_type() != "application/json":
                raise HostError("Expected a JSON request", 415)
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 65536:
                raise HostError("Invalid request size", 413)
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict) or not self.path.startswith("/host/"):
                raise HostError("Invalid local service request")
            try:
                result = self.server.dispatch(self.path.removeprefix("/host/"), payload)
            except OSError as exc:
                self.reply(502, dict(error=str(exc)))
                return
            self.reply(200, result)
        except HostError as exc:
            self.reply(exc.status, dict(error=str(exc), connection_changed=isinstance(exc, ConnectionChanged)))
        except DspError as exc:
            status = 409 if exc.code.endswith(("_changed", "_stale", "_linked")) else 502
            self.reply(status, dict(error=" · ".join(filter(None, (exc.code, exc.detail)))))
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            self.reply(400, dict(error="Invalid parameter: " + str(exc)))

    def tab_stream(self, tab):
        # A WebSocket counts a background page without depending on its JS timers.
        # Browsers process control frames even when the tab is throttled or frozen.
        key = self.headers.get("Sec-WebSocket-Key", "")
        if (
            self.headers.get("Upgrade", "").lower() != "websocket"
            or self.headers.get("Sec-WebSocket-Version") != "13"
            or not re.fullmatch(r"[A-Za-z0-9+/]{22}==", key)
            or not re.fullmatch(r"[A-Za-z0-9-]{16,64}", tab)
        ):
            self.reply(400, dict(error="Invalid tab connection"))
            return
        try:
            self.server.attach(tab)
        except HostError as exc:
            self.reply(exc.status, dict(error=str(exc)))
            return
        try:
            self.protocol_version = "HTTP/1.1"
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            accept = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            self.send_header("Sec-WebSocket-Accept", base64.b64encode(accept).decode())
            self.end_headers()
            self.connection.settimeout(5)
            last_pong = next_ping = time.monotonic()
            while not self.server.stopping.is_set():
                now = time.monotonic()
                if now - last_pong > 30:
                    break
                if now >= next_ping:
                    self.wfile.write(b"\x89\x00")
                    next_ping = now + 10
                if not select.select([self.connection], [], [], 1)[0]:
                    continue
                header = self.rfile.read(2)
                if len(header) != 2 or header[0] not in (0x88, 0x89, 0x8A) or not header[1] & 128:
                    break
                length = header[1] & 127
                if length > 125:
                    break
                mask, payload = self.rfile.read(4), self.rfile.read(length)
                if len(mask) != 4 or len(payload) != length:
                    break
                decoded = bytes(value ^ mask[i % 4] for i, value in enumerate(payload))
                if header[0] == 0x88:
                    self.wfile.write(bytes((0x88, length)) + decoded)
                    break
                if header[0] == 0x89:
                    self.wfile.write(bytes((0x8A, length)) + decoded)
                else:
                    last_pong = time.monotonic()
        except (OSError, TimeoutError):
            pass
        finally:
            self.close_connection = True
            self.server.detach(tab)


def open_browser(url):
    try:
        webbrowser.open(url)
    except (webbrowser.Error, OSError):
        pass


def main():
    with ConsoleServer() as server:
        url = server.origin + "/?host=desktop"
        print(url, flush=True)
        threading.Thread(target=open_browser, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

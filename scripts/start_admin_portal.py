from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import mimetypes
import os
import posixpath
import sys
from urllib.parse import unquote, urlsplit

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_STATIC_DIR = os.path.join(_REPO_ROOT, "admin-portal")
MAX_BODY_BYTES = 160 * 1024 * 1024  # 160 MB (supports 150 MB APK uploads)
_STREAM_CHUNK_SIZE = 64 * 1024

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

_STRIPPED_REQUEST_HEADERS = _HOP_BY_HOP_HEADERS | frozenset(
    {
        "host",
        "x-forwarded-host",
        "x-forwarded-for",
        "x-forwarded-proto",
        "x-real-ip",
        "forwarded",
    }
)

_ADMIN_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def _is_proxied_path(path_only: str) -> bool:
    return path_only == "/health" or path_only == "/api" or path_only.startswith("/api/")


def _safe_resolve_static_file(static_root: str, raw_url_path: str) -> tuple[str | None, int]:
    """
    Resolve a URL path safely inside `static_root` using `os.path.commonpath`.
    Returns `(file_path, status_code)`:
    - `(abs_path, 200)` on valid file hit or SPA fallback to `index.html`.
    - `(None, 403)` on traversal attempt (`..`, null byte, backslash escape).
    - `(None, 404)` on missing static asset with an explicit file extension.
    """
    decoded = unquote(raw_url_path or "/")
    if "\x00" in decoded or "\\" in decoded:
        return None, 403
    raw_segments = decoded.split("/")
    if any(seg == ".." for seg in raw_segments):
        return None, 403

    norm_rel = posixpath.normpath(decoded).lstrip("/")
    if norm_rel in ("", "."):
        norm_rel = "index.html"

    root_abs = os.path.abspath(static_root)
    candidate = os.path.abspath(os.path.join(root_abs, *norm_rel.split("/")))
    try:
        if os.path.commonpath([root_abs, candidate]) != root_abs:
            return None, 403
    except ValueError:
        return None, 403

    if os.path.isdir(candidate):
        candidate = os.path.join(candidate, "index.html")

    if os.path.isfile(candidate):
        return candidate, 200

    # SPA fallback ONLY for extensionless routes (e.g. /devices, /overview)
    basename = os.path.basename(norm_rel)
    if "." not in basename:
        index_file = os.path.join(root_abs, "index.html")
        if os.path.isfile(index_file):
            return index_file, 200
    return None, 404


def _make_handler_class(static_dir: str, api_url: str, max_body_bytes: int = MAX_BODY_BYTES):
    parsed_api = urlsplit(api_url.rstrip("/"))
    if parsed_api.scheme not in ("http", "https") or not parsed_api.hostname:
        raise ValueError(f"Invalid --api-url: {api_url!r} (expected http://host:port or https://host:port)")

    upstream_scheme = parsed_api.scheme
    upstream_host = parsed_api.hostname
    upstream_port = parsed_api.port or (443 if upstream_scheme == "https" else 80)
    default_port = 443 if upstream_scheme == "https" else 80
    upstream_host_header = (
        upstream_host if upstream_port == default_port else f"{upstream_host}:{upstream_port}"
    )
    static_root_abs = os.path.abspath(static_dir)

    class AdminPortalProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            # Never log request headers (e.g. X-Admin-Token); keep concise method/path/status only.
            msg = format % args
            sys.stdout.write(f"[admin-portal] {self.address_string()} - {msg}\n")
            sys.stdout.flush()

        def _send_json(self, status_code: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_static_headers(self, content_type: str, content_length: int) -> None:
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(content_length))
            self.send_header("Content-Security-Policy", _ADMIN_CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")

        def _serve_static(self, path_only: str) -> None:
            if self.command not in ("GET", "HEAD"):
                self._send_json(405, {"detail": {"error_code": "E405", "message": "Method Not Allowed"}})
                return

            file_path, status = _safe_resolve_static_file(static_root_abs, path_only)
            if status == 403:
                self._send_json(403, {"detail": {"error_code": "E403", "message": "Forbidden"}})
                return
            if status != 200 or not file_path:
                self._send_json(404, {"detail": {"error_code": "E404", "message": "Not Found"}})
                return

            ctype, _ = mimetypes.guess_type(file_path)
            if not ctype:
                ctype = "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype = f"{ctype}; charset=utf-8"

            file_size = os.path.getsize(file_path)
            self.send_response(200)
            self._send_static_headers(ctype, file_size)
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(file_path, "rb") as f:
                while True:
                    chunk = f.read(_STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

        def _proxy_to_api(self) -> None:
            raw_cl = (self.headers.get("Content-Length") or "").strip()
            content_length: int | None = None
            if raw_cl:
                try:
                    content_length = int(raw_cl)
                except ValueError:
                    self._send_json(400, {"detail": {"error_code": "E001", "message": "Content-Length không hợp lệ."}})
                    return
                if content_length < 0:
                    self._send_json(400, {"detail": {"error_code": "E001", "message": "Content-Length không hợp lệ."}})
                    return
                if content_length > max_body_bytes:
                    self._send_json(
                        413,
                        {
                            "detail": {
                                "error_code": "E003",
                                "message": f"Dung lượng yêu cầu vượt quá giới hạn {max_body_bytes // (1024 * 1024)}MB.",
                            }
                        },
                    )
                    return

            # Forward headers safely: set upstream Host, NEVER inject X-Forwarded-Host / X-Forwarded-For
            out_headers: dict[str, str] = {"Host": upstream_host_header, "Connection": "close"}
            for k, v in self.headers.items():
                lk = k.lower()
                if lk in _STRIPPED_REQUEST_HEADERS:
                    continue
                if lk == "content-length":
                    continue
                out_headers[k] = v

            if content_length is not None:
                out_headers["Content-Length"] = str(content_length)

            conn_cls = http.client.HTTPSConnection if upstream_scheme == "https" else http.client.HTTPConnection
            conn = conn_cls(upstream_host, upstream_port, timeout=300)
            try:
                conn.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
                for k, v in out_headers.items():
                    conn.putheader(k, v)
                conn.endheaders()

                if content_length is not None and content_length > 0:
                    remaining = content_length
                    while remaining > 0:
                        chunk = self.rfile.read(min(_STREAM_CHUNK_SIZE, remaining))
                        if not chunk:
                            break
                        conn.send(chunk)
                        remaining -= len(chunk)

                resp = conn.getresponse()
                resp_cl = resp.getheader("Content-Length")

                self.send_response(resp.status, resp.reason)
                has_cache_control = False
                for hk, hv in resp.getheaders():
                    lhk = hk.lower()
                    if lhk in _HOP_BY_HOP_HEADERS:
                        continue
                    if lhk == "cache-control":
                        has_cache_control = True
                    self.send_header(hk, hv)
                if not has_cache_control:
                    self.send_header("Cache-Control", "no-store")

                if resp_cl is not None:
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if self.command != "HEAD":
                        while True:
                            chunk = resp.read(_STREAM_CHUNK_SIZE)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                else:
                    # Unknown upstream length (e.g. chunked): buffer safely to send clean Content-Length
                    data = b"" if self.command == "HEAD" else resp.read()
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if data:
                        self.wfile.write(data)
                self.close_connection = True
            except OSError as exc:
                self._send_json(
                    502,
                    {
                        "detail": {
                            "error_code": "E502",
                            "message": f"Không thể kết nối EduMark API ({api_url}): {exc}",
                        }
                    },
                )
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

        def _dispatch(self) -> None:
            parsed_req = urlsplit(self.path)
            path_only = parsed_req.path or "/"
            if path_only == "/healthz":
                self._send_json(200, {"status": "ok", "service": "edumark-admin-portal"})
                return
            if _is_proxied_path(path_only):
                self._proxy_to_api()
                return
            self._serve_static(path_only)

        do_GET = _dispatch
        do_HEAD = _dispatch
        do_POST = _dispatch
        do_PUT = _dispatch
        do_PATCH = _dispatch
        do_DELETE = _dispatch
        do_OPTIONS = _dispatch

    return AdminPortalProxyHandler


def create_admin_portal_server(
    port: int = 8090,
    api_url: str = "http://127.0.0.1:8008",
    static_dir: str | None = None,
    host: str = "127.0.0.1",
    max_body_bytes: int = MAX_BODY_BYTES,
) -> ThreadingHTTPServer:
    resolved_static = os.path.abspath(static_dir or _DEFAULT_STATIC_DIR)
    handler_cls = _make_handler_class(
        static_dir=resolved_static,
        api_url=api_url,
        max_body_bytes=max_body_bytes,
    )
    server = ThreadingHTTPServer((host, int(port)), handler_cls)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="EduMark AI Local Admin Portal Launcher (serves admin-portal/ on 127.0.0.1 and proxies /api/*)."
    )
    parser.add_argument("--port", type=int, default=8090, help="Local port to bind on 127.0.0.1 (default: 8090)")
    parser.add_argument(
        "--api-url",
        default=os.getenv("EDUMARK_API_URL", "http://127.0.0.1:8008"),
        help="Upstream EduMark Backend API base URL (default: http://127.0.0.1:8008)",
    )
    parser.add_argument(
        "--static-dir",
        default=_DEFAULT_STATIC_DIR,
        help="Directory containing standalone admin-portal static files (default: admin-portal/)",
    )
    args = parser.parse_args(argv)

    server = create_admin_portal_server(
        port=args.port,
        api_url=args.api_url,
        static_dir=args.static_dir,
        host="127.0.0.1",
    )
    bound_port = server.server_address[1]
    print(f"EduMark Admin Portal running at http://127.0.0.1:{bound_port}/ (proxying /api/* -> {args.api_url})")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping EduMark Admin Portal...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""A small, loopback-only HTTP file server built directly on TCP sockets."""

import argparse
import mimetypes
import re
import socket
import threading
from email.utils import formatdate
from itertools import count
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent / "www"
HEADER_LIMIT = 16 * 1024
IDLE_TIMEOUT = 5
MAX_REQUESTS = 100
REASONS = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed"}
TOKEN = re.compile(rb"[!#$%&'*+.^_\x60|~0-9A-Za-z-]+")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".js": "text/javascript; charset=utf-8"}


def read_headers(reader):
    """Read one header block. Buffered bytes for the next request stay in reader."""
    fields = {}
    remaining = HEADER_LIMIT
    while True:
        line = reader.readline(remaining + 1)
        remaining -= len(line)
        if remaining < 0 or not line.endswith(b"\r\n"):
            raise ValueError("Truncated or oversized header")
        if line == b"\r\n":
            return fields
        name, sep, value = line[:-2].partition(b":")
        if not sep or not TOKEN.fullmatch(name) or re.search(rb"[\x00-\x08\x0a-\x1f\x7f]", value):
            raise ValueError("Invalid header")
        fields.setdefault(name.lower(), []).append(value.strip(b" \t"))


def parse_request(line, reader):
    if len(line) > HEADER_LIMIT or not line.endswith(b"\r\n"):
        raise ValueError("Invalid request line")
    method, target, version = line[:-2].split(b" ")
    if not TOKEN.fullmatch(method) or version not in (b"HTTP/1.0", b"HTTP/1.1"):
        raise ValueError("Invalid method or version")
    if not target.startswith(b"/") or b"#" in target or re.search(rb"[^\x21-\x7e]", target):
        raise ValueError("Expected an origin-form target")
    headers = read_headers(reader)
    hosts = headers.get(b"host", [])
    if len(hosts) > 1 or (version == b"HTTP/1.1" and not hosts):
        raise ValueError("Host required exactly once in HTTP/1.1")
    if hosts:
        host = hosts[0].decode("ascii")
        if not re.fullmatch(r"(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?", host):
            raise ValueError("Invalid Host")
        # Validate bracketed IPs and the numeric port range.
        urlsplit("//" + host).port
    # This lab serves bodyless requests. Never treat a request body as another request.
    if b"transfer-encoding" in headers or headers.get(b"content-length", [b"0"]) != [b"0"]:
        raise ValueError("Request body unsupported")
    options = {part.strip().lower() for v in headers.get(b"connection", [])
               for part in v.split(b",")}
    persistent = b"close" not in options and (version == b"HTTP/1.1" or b"keep-alive" in options)
    return method, target, persistent


def get_file(target, root, head):
    path = target.partition(b"?")[0]
    if re.search(rb"%(?![0-9A-Fa-f]{2})", path):
        raise ValueError("Invalid URL escape")
    name = unquote(path.decode("ascii"), errors="strict")
    if re.search(r"[\x00-\x1f\x7f\\:]", name) or ".." in name.split("/"):
        raise ValueError("Invalid path")
    try:
        file = (root / (name.lstrip("/") or "index.html")).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            return None
        kind = TYPES.get(file.suffix.lower()) or mimetypes.guess_type(file.name)[0]
        if head:
            return kind, file.stat().st_size, b""
        data = file.read_bytes()
        return kind, len(data), data
    except (OSError, RuntimeError):
        return None


def respond(conn, code, resource, head, keep, number):
    if resource is None:
        body = f"{code} {REASONS[code]}\n".encode("ascii")
        kind, length = "text/plain; charset=utf-8", len(body)
    else:
        kind, length, body = resource
    lines = [
        f"HTTP/1.1 {code} {REASONS[code]}",
        f"Date: {formatdate(usegmt=True)}",
        f"Content-Type: {kind or 'application/octet-stream'}",
        f"Content-Length: {length}",
        "Cache-Control: no-store",
        "Connection: " + ("Keep-Alive" if keep else "close"),
        f"X-Connection-Id: {number}",
        f'Server-Timing: socket;desc="{number}", policy;desc="{"on" if keep else "off"}"',
    ]
    if code == 405:
        lines.append("Allow: GET, HEAD")
    header = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    conn.sendall(header if head else header + body)


def handle(conn, number, root, keep_alive, quiet):
    """Each worker owns one TCP connection and may answer many HTTP requests."""
    with conn:
        conn.settimeout(IDLE_TIMEOUT)
        try:
            with conn.makefile("rb") as reader:
                for index in range(MAX_REQUESTS):
                    line = reader.readline(HEADER_LIMIT + 1)
                    if not line:
                        break
                    head = line.startswith(b"HEAD ")
                    resource = None
                    try:
                        method, target, persistent = parse_request(line, reader)
                        keep = keep_alive and persistent and index + 1 < MAX_REQUESTS
                        if method in (b"GET", b"HEAD"):
                            resource = get_file(target, root, head)
                            code = 200 if resource is not None else 404
                        else:
                            code, keep = 405, False
                    except ValueError:
                        code, keep = 400, False
                    respond(conn, code, resource, head, keep, number)
                    if not quiet:
                        print(f"tcp={number} request={index+1} {line[:130].strip()!r} -> {code}",
                              flush=True)
                    if not keep:
                        break
        except OSError:
            # The peer closed early or the socket was idle for too long.
            return


def serve(port, root=ROOT, keep_alive=True, quiet=False):
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Document root must be a directory")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(128)
        print(f"Serving http://127.0.0.1:{listener.getsockname()[1]}/ "
              f"(keep-alive {'on' if keep_alive else 'off'})", flush=True)
        for number in count(1):
            conn, _ = listener.accept()
            threading.Thread(target=handle, args=(conn, number, root, keep_alive, quiet),
                             daemon=True).start()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080, help="TCP port, or 0 to auto-select")
    parser.add_argument("--root", type=Path, default=ROOT, help="Static file directory")
    parser.add_argument("--no-keep-alive", action="store_true", help="Close after each response")
    parser.add_argument("--quiet", action="store_true", help="Skip per-request logging")
    args = parser.parse_args()
    try:
        serve(args.port, args.root, not args.no_keep_alive, args.quiet)
    except KeyboardInterrupt:
        print("\nStopped.")

"""Integration tests against the actual TCP listener. No external packages needed."""

import socket
import unittest
from concurrent.futures import ThreadPoolExecutor

from lab import ROOT, server


def request(path="/", method="GET", version="1.1", extra=""):
    return f"{method} {path} HTTP/{version}\r\nHost: localhost\r\n{extra}\r\n".encode("ascii")


def response(reader, head=False):
    status = reader.readline().decode().strip()
    code = int(status.split()[1])
    fields = {}
    while True:
        line = reader.readline()
        if line == b"\r\n":
            break
        key, value = line.decode("ascii").split(":", 1)
        fields[key.lower()] = value.strip()
    body = b"" if head else reader.read(int(fields["content-length"]))
    return code, fields, body


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = cls.enterClassContext(server("on"))

    def connect(self, port=None):
        sock = self.enterContext(socket.create_connection(("127.0.0.1", port or self.port), timeout=4))
        return sock, self.enterContext(sock.makefile("rb"))

    def send(self, data, head=False):
        sock, reader = self.connect()
        sock.sendall(data)
        return response(reader, head)

    def test_index_and_query(self):
        for path in ("/", "/index.html?x=123", "/%69ndex.html"):
            code, fields, body = self.send(request(path))
            self.assertEqual(code, 200)
            self.assertEqual(fields["content-type"], "text/html; charset=utf-8")
            self.assertEqual(body, (ROOT / "index.html").read_bytes())
            self.assertEqual(int(fields["content-length"]), len(body))

    def test_head_has_length_and_no_body_even_on_error(self):
        for path, expected in [("/images/01.svg", 200), ("/absent", 404)]:
            sock, reader = self.connect()
            sock.sendall(request(path, "HEAD") + request(path, extra="Connection: close\r\n"))
            code, headers, _ = response(reader, head=True)
            self.assertEqual(code, expected)
            second, fields, body = response(reader)
            self.assertEqual(second, expected)
            self.assertEqual(headers["content-type"], fields["content-type"])
            self.assertEqual(int(headers["content-length"]), len(body))
            self.assertEqual(reader.read(), b"")

    def test_file_not_found(self):
        for name in ["/missing", "/images/", "/server.py"]:
            self.assertEqual(self.send(request(name))[0], 404)

    def test_malformed_requests(self):
        for raw in [b"BAD\r\n\r\n", b"GET / HTTP/1.1\r\n\r\n",
                    b"GET / HTTP/1.1\r\nHost: \r\n\r\n", request(extra="Host: second\r\n"),
                    request(extra="X Bad: name\r\n"), request(extra="Bad-header\r\n"),
                    request(version="3.0"), request("/%xx"), request("/%00"),
                    request(extra="Transfer-Encoding: chunked\r\n"),
                    request(extra="Content-Length: 10\r\n"), request("missing-slash")]:
            with self.subTest(raw=raw):
                code, fields, _ = self.send(raw)
                self.assertEqual(code, 400)
                self.assertEqual(fields["connection"], "close")

    def test_path_restrictions(self):
        for path in ("/../server.py", "/%2e%2e/server.py", "/folder%5cfile", "/C:/file"):
            self.assertIn(self.send(request(path))[0], (400, 404))

    def test_other_methods(self):
        code, fields, _ = self.send(request(method="POST"))
        self.assertEqual((code, fields["allow"]), (405, "GET, HEAD"))

    def test_pipelined_requests_keep_order(self):
        sock, reader = self.connect()
        sock.sendall(request("/missing") + request("/images/01.svg") +
                     request(extra="cOnNeCtiOn: keep-alive, CLOSE\r\n"))
        replies = [response(reader) for _ in range(3)]
        self.assertEqual([r[0] for r in replies], [404, 200, 200])
        self.assertEqual(replies[1][2], (ROOT / "images/01.svg").read_bytes())
        self.assertEqual(len({r[1]["x-connection-id"] for r in replies}), 1)
        self.assertEqual(reader.read(), b"")

    def test_fragmented_header(self):
        sock, reader = self.connect()
        for chunk in (b"GET /images/", b"02.svg HTTP/1.1\r", b"\nHo", b"st: localhost\r\n\r\n"):
            sock.sendall(chunk)
        code, fields, _ = response(reader)
        self.assertEqual((code, fields["content-type"]), (200, "image/svg+xml"))

    def test_http_10_requires_opt_in_for_reuse(self):
        sock, reader = self.connect()
        sock.sendall(b"GET / HTTP/1.0\r\n\r\n")
        self.assertEqual(response(reader)[1]["connection"], "close")
        self.assertEqual(reader.read(), b"")
        sock, reader = self.connect()
        sock.sendall(request(version="1.0", extra="Connection: Keep-Alive\r\n"))
        self.assertEqual(response(reader)[1]["connection"].lower(), "keep-alive")
        sock.sendall(request(version="1.0"))
        self.assertEqual(response(reader)[0], 200)

    def test_forced_close(self):
        with server("off") as port:
            sock, reader = self.connect(port)
            sock.sendall(request(extra="Connection: keep-alive\r\n"))
            self.assertEqual(response(reader)[1]["connection"], "close")
            self.assertEqual(reader.read(), b"")

    def test_keep_alive_request_limit(self):
        sock, reader = self.connect()
        for n in range(100):
            sock.sendall(request(method="HEAD"))
            _, fields, _ = response(reader, head=True)
            self.assertEqual(fields["connection"].lower(), "keep-alive" if n < 99 else "close")
        self.assertEqual(reader.read(), b"")

    def test_simultaneous_clients(self):
        def get_image(i):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                with sock.makefile("rb") as reader:
                    sock.sendall(request(f"/images/{i:02}.svg"))
                    return response(reader)
        with ThreadPoolExecutor(max_workers=6) as pool:
            replies = list(pool.map(get_image, range(1, 25)))
        self.assertEqual([r[0] for r in replies], [200]*24)
        self.assertEqual(len({r[1]["x-connection-id"] for r in replies}), 24)


if __name__ == "__main__":
    unittest.main()

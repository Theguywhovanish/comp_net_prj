"""Reproduce the HTTP experiments. Run 'python lab.py --help' for tool options."""

import argparse
import csv
import http.client
import re
import shutil
import statistics
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE / "www"
PATHS = ["/"] + ["/images/" + p.name for p in sorted((ROOT / "images").glob("*.svg"))]
MODES = ("off", "on")


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def save_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as dest:
        writer = csv.DictWriter(dest, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@contextmanager
def server(mode, port=0):
    cmd = [sys.executable, str(HERE / "server.py"), "--quiet", "--port", str(port)]
    if mode == "off":
        cmd.append("--no-keep-alive")
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    try:
        status = p.stdout.readline().strip()
        match = re.search(r"127\.0\.0\.1:(\d+)", status)
        check(match, f"Server failed to start on port {port}")
        yield int(match[1])
    finally:
        p.terminate()
        p.wait(timeout=10)
        p.stdout.close()


def sequential(mode, port, out):
    """Send identical requests in both modes. Only the server policy changes."""
    rows = []
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        for path in PATHS:
            client.request("GET", path)
            local_port = client.sock.getsockname()[1]
            response = client.getresponse()
            body = response.read()
            expected = ROOT / (path[1:] or "index.html")
            check(response.status == 200 and body == expected.read_bytes(), f"Failed GET {path}")
            rows.append(dict(path=path, status=response.status, body_bytes=len(body),
                             client_port=local_port, connection_id=response.getheader("X-Connection-Id")))
    finally:
        client.close()
    n = len({r["connection_id"] for r in rows})
    check(n == len({r["client_port"] for r in rows}) == (1 if mode == "on" else len(PATHS)),
          f"Unexpected connection count for {mode}")
    save_csv(out / f"requests-{mode}.csv", rows)
    print(f"Keep-alive {mode}: {len(rows)} correct responses on {n} TCP connection(s)", flush=True)


def wireshark_tool(name):
    found = shutil.which(name)
    return found or str(Path("C:/Program Files/Wireshark") / (name + ".exe"))


def capture(args, mode, port):
    target = args.out / f"{mode}.pcapng"
    command = [wireshark_tool("dumpcap"), "-i", args.interface, "-f",
               f"host 127.0.0.1 and tcp port {port}", "-a", "duration:8", "-w", str(target)]
    check(not target.exists(), f"Refusing to overwrite {target}. Choose another --out directory.")
    proc = subprocess.Popen(command)
    try:
        deadline = time.monotonic() + 15
        while not (target.exists() and target.stat().st_size > 0):
            check(proc.poll() is None and time.monotonic() < deadline,
                  "Capture did not start. Check the loopback interface and capture permissions.")
            time.sleep(.05)
        time.sleep(.2)
        sequential(mode, port, args.out)
        check(proc.wait(timeout=20) == 0, "dumpcap failed")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait()


def analyze(out):
    for mode in MODES:
        cmd = [wireshark_tool("tshark"), "-n", "-r", str(out / f"{mode}.pcapng"),
               "-d", "tcp.port==8080,http", "-T", "fields"]
        fields = ["frame.number", "tcp.stream", "tcp.srcport", "tcp.dstport", "tcp.flags.syn",
                  "tcp.flags.ack", "http.request.method", "http.request.uri", "http.response.code"]
        data = subprocess.check_output(cmd + [a for key in fields for a in ("-e", key)], text=True)
        rows = [dict(zip(fields, line.split("\t"))) for line in data.splitlines()]
        # TShark versions differ in whether Boolean fields appear as 1/0 or True/False.
        syn = {r["tcp.stream"] for r in rows if r["tcp.flags.syn"].lower() in ("1", "true") and
               r["tcp.flags.ack"].lower() in ("0", "false") and r["tcp.dstport"] == "8080"}
        gets = [r for r in rows if r["http.request.method"] == "GET"]
        ok = [r for r in rows if r["http.response.code"] == "200"]
        check([r["http.request.uri"] for r in gets] == PATHS and len(ok) == len(PATHS),
              "Unexpected HTTP traffic or incomplete capture")
        check(syn == {r["tcp.stream"] for r in gets} and
              len(syn) == (len(PATHS) if mode == "off" else 1), "Unexpected TCP stream count")
        save_csv(out / f"frames-{mode}.csv", rows)
        print(f"{mode}: {len(rows)} frames, {len(syn)} TCP streams, {len(gets)} GET, {len(ok)} OK")


def curl_test(out):
    for mode in MODES:
        with server(mode) as port:
            url = f"http://127.0.0.1:{port}"
            log = []
            for flags, paths in [([], ["/", "/images/01.svg"]), (["-I"], ["/"]),
                                 ([], ["/missing"]), (["-H", "Host:"], ["/"])]:
                cmd = ["curl", "-q", "--noproxy", "*", "--http1.1", "-sv"] + flags
                for path in paths:
                    cmd.extend(["-o", "-", url + path])
                result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                        text=True, check=True)
                log.append("$ " + subprocess.list2cmdline(cmd) + "\n" + result.stderr)
            trace = "\n".join(log)
            check(re.findall(r"< HTTP/1.1 (\d+)", trace) == ["200", "200", "200", "404", "400"],
                  trace)
            ids = re.findall(r"< X-Connection-Id: (\d+)", trace, re.I)
            check((ids[0] == ids[1]) == (mode == "on"), "Unexpected curl socket reuse")
            (out / f"curl-{mode}.txt").write_text(trace, encoding="utf-8")
            print(f"curl {mode}: GET/GET, HEAD, 404 and 400 verified")


def ab_test(args):
    rows = []
    with server("off") as off, server("on") as on, (args.out / "ab.txt").open("w", encoding="utf-8") as log:
        for i, path in enumerate(PATHS):
            for mode in MODES[::1 if i % 2 == 0 else -1]:
                port = on if mode == "on" else off
                cmd = [args.ab, "-q", "-n", str(args.n), "-c", "1"]
                if mode == "on":
                    cmd.append("-k")
                cmd.append(f"http://127.0.0.1:{port}{path}")
                run = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
                log.write("$ ab " + " ".join(cmd[1:]) + "\n" + run.stdout + run.stderr + "\n")
                check(run.returncode == 0, run.stderr or run.stdout)
                def metric(key):
                    field = re.search(r"^" + key + r":\s*([\d.]+)", run.stdout, re.M)
                    return float(field.group(1)) if field else None
                check(metric("Complete requests") == args.n and metric("Failed requests") == 0
                      and not metric("Non-2xx responses"), run.stdout)
                check(metric("Document Length") == (ROOT / (path[1:] or "index.html")).stat().st_size,
                      "Wrong response length")
                elapsed = metric("Time taken for tests")
                check(elapsed and elapsed > 0, "Increase --n for better timer resolution")
                rows.append(dict(mode=mode, path=path, requests=args.n, seconds=elapsed,
                                 mean_ms=round(1000 * elapsed / args.n, 5),
                                 keepalive_responses=int(metric("Keep-Alive requests") or 0)))
    save_csv(args.out / "ab.csv", rows)
    for mode in MODES:
        batch = [r for r in rows if r["mode"] == mode]
        total = sum(r["mean_ms"] for r in batch)
        print(f"ab {mode}: {len(batch)*args.n} responses, sum of per-URL means {total:.2f} ms")


def browser_test(args):
    from playwright.sync_api import sync_playwright
    rows = []
    with server("off") as off, server("on") as on, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel, headless=True)
        try:
            for trial in range(args.runs + 1):
                for mode in MODES[::1 if trial % 2 == 0 else -1]:
                    port = on if mode == "on" else off
                    page = browser.new_page(viewport={"width": 1400, "height": 960})
                    replies = []
                    page.on("response", lambda r: replies.append(r))
                    page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
                    page.wait_for_function("document.querySelector('#timing').innerText.includes('ms')")
                    elapsed = page.evaluate("""() => {
                        const n = performance.getEntriesByType('navigation')[0];
                        return n.loadEventEnd - n.startTime;
                    }""")
                    count = len({r.headers["x-connection-id"] for r in replies})
                    check(len(replies) == len(PATHS) and all(r.status == 200 for r in replies),
                          "Unexpected number or status of browser requests")
                    check(page.inner_text("#loaded") == "24 / 24" and
                          page.inner_text("#connections") == str(count) and
                          page.inner_text("#policy") == "Keep-alive " + mode,
                          "Browser counters disagree with the HTTP responses")
                    if trial:
                        rows.append(dict(mode=mode, trial=trial, chrome=browser.version,
                                         requests=len(replies), connections=count,
                                         load_ms=round(elapsed, 3)))
                    page.close()
        finally:
            browser.close()
    save_csv(args.out / "browser.csv", rows)
    for mode in MODES:
        group = [r for r in rows if r["mode"] == mode]
        print(f"Chrome {mode}: median {statistics.median(r['load_ms'] for r in group):.1f} ms, "
              f"connections {sorted(set(r['connections'] for r in group))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", choices=["probe", "capture", "analyze", "curl", "ab", "browser"])
    parser.add_argument("--out", type=Path, default=HERE / "runs")
    parser.add_argument("--interface", default=r"\Device\NPF_Loopback" if sys.platform == "win32" else "lo")
    parser.add_argument("--ab", default="ab", help="Path to ApacheBench")
    parser.add_argument("--n", type=int, default=100, help="ab requests per URL and mode")
    parser.add_argument("--channel", default="chrome", help="Playwright browser channel")
    parser.add_argument("--runs", type=int, default=12, help="Measured browser loads per mode")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.experiment in ("capture", "probe"):
        for mode in MODES:
            with server(mode, 8080 if args.experiment == "capture" else 0) as port:
                if args.experiment == "capture":
                    capture(args, mode, port)
                else:
                    sequential(mode, port, args.out)
    elif args.experiment == "analyze":
        analyze(args.out)
    elif args.experiment == "curl":
        curl_test(args.out)
    elif args.experiment == "ab":
        ab_test(args)
    else:
        browser_test(args)

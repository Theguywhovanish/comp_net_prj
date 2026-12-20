# HTTP and building a web server from scratch

Run the project with Python 3.11 or newer. The server, the basic connection experiment and the integration tests use only the standard library. Run the commands from the folder containing this file.

```powershell
python server.py
```

Open [http://127.0.0.1:8080/](http://127.0.0.1:8080/) in Chrome. The gallery shows how many images loaded, how many distinct TCP connections carried the page, and how long navigation took. Click an image for a larger view. The viewer moves the loaded image into a dialog so it does not need another request.

For a side-by-side demo, keep that process running and start this in a second terminal.

```powershell
python server.py --port 8081 --no-keep-alive
```

Open [http://127.0.0.1:8081/](http://127.0.0.1:8081/) and compare the counters. Press Ctrl+C in each terminal to stop the servers. The gallery loads 24 SVGs plus one HTML file. All other page resources are inline. The page uses JavaScript for the image grid and counters.

## How the server works

1. `server.py` opens a TCP socket on the IPv4 loopback address. Each accepted socket gets a worker thread and a connection ID.
2. The worker buffers bytes until it has a request line and headers. It checks the HTTP version, Host, field syntax and message framing. The buffer preserves the next request if two arrive together.
3. The server removes the query string, decodes the URL path and checks the resolved file is inside `www/`. GET reads the bytes. HEAD uses file metadata and skips the response body, even on errors.
4. The response includes the status, date, media type, exact length, connection policy and socket ID. The gallery reads that ID through the Server-Timing field. Cache-Control is set to no-store for repeatable loads.
5. HTTP/1.1 reuses the socket unless the client asks to close it or the server disables reuse. HTTP/1.0 needs explicit keep-alive. Each connection has a five-second idle timeout and a 100-request limit.

This is a local teaching server for small static files. It only accepts origin-form URLs and bodyless requests. It has no TLS, upload handling, chunked encoding, dynamic routes or HTTP/2 implementation. HTTP/2 is covered in the report. Keep the document root limited to public demo files.

## Verify GET, HEAD and error handling

The following commands assume the first server is still running. In PowerShell, use `curl.exe` to select the curl executable. On Linux or macOS use `curl` and replace `NUL` with `/dev/null`.

```powershell
curl.exe --http1.1 -v -o NUL http://127.0.0.1:8080/ -o NUL http://127.0.0.1:8080/images/01.svg
curl.exe --http1.1 -v -I http://127.0.0.1:8080/
curl.exe --http1.1 -v http://127.0.0.1:8080/missing
curl.exe --http1.1 -v -H "Host:" http://127.0.0.1:8080/
```

The first command sends two requests from the same curl process. Compare their X-Connection-Id values. Repeat on port 8081 to see a different ID for each response. The last three commands check HEAD with 200, an absent file with 404 and a missing HTTP/1.1 Host with 400. A bodyless unsupported method returns 405 and an Allow header.

## Reproduce the measurements

Stop the manual servers first. Each independent experiment in `lab.py` starts and stops its own servers. New results go to `runs/` by default, separate from the original `evidence/` files. Use `--out another-folder` to keep multiple runs.

| Command | Purpose | Extra tools |
| --- | --- | --- |
| `python -m unittest -v` | Run the 12 integration tests against live TCP sockets | None |
| `python lab.py probe` | Verify all 25 bodies and count sockets for a sequential client | None |
| `python lab.py curl` | Record verbose client traces in both modes | curl |
| `python lab.py capture` | Capture sequential requests on port 8080 with each server policy | Wireshark dumpcap and loopback capture permission |
| `python lab.py analyze` | Check the captures, extract frame fields and count distinct streams | Wireshark TShark |
| `python lab.py ab --n 100` | Run 100 requests per URL per mode, concurrency one | ApacheBench on PATH, or supply `--ab "path/to/ab.exe"` |
| `python lab.py browser --runs 20` | Time the full page in fresh browser contexts | Chrome and Python Playwright |

For browser automation, install the optional Python client with `python -m pip install playwright`. It uses an existing Chrome installation. To test Microsoft Edge instead, add `--channel msedge`. The server itself has no third-party dependencies.

### Inspect the saved packets

Open `evidence/off.pcapng` and `evidence/on.pcapng` in Wireshark or run `python lab.py analyze --out evidence` to recompute the frame CSVs. Set TCP port 8080 to **Decode As → HTTP** if your profile does not recognize it automatically.

| Wireshark display filter | What to inspect |
| --- | --- |
| `tcp.dstport == 8080 && tcp.flags.syn == 1 && tcp.flags.ack == 0` | Initial client SYN packets. Count distinct tcp.stream values to avoid counting retries twice. |
| `http.request.method == "GET"` | All 25 requests in each file |
| `http.response.code == 200` | All 25 successful replies in each file |
| `tcp.stream == 0 && http.request` | The first stream contains one request with reuse disabled and all 25 with reuse enabled. |

The traces were recorded inside an isolated Alpine Linux guest with the same server and gallery. The Windows Npcap installation required administrator approval. The browser, curl, tests and ApacheBench ran on Windows. Reproduce the capture on any machine where Wireshark already has loopback capture access. Select another adapter with `--interface NAME` if required. On Linux the default is `lo`, on macOS use `--interface lo0`. The capture filter only accepts localhost TCP traffic on the lab port. Each mode records for eight seconds. Pick a new output directory when repeating a capture.

### Interpret the results

| Measurement | Keep-alive off | Keep-alive on |
| --- | ---: | ---: |
| Sequential requests / successful responses | 25 / 25 | 25 / 25 |
| Distinct TCP streams in Wireshark | 25 | 1 |
| Chrome connections carrying a page | 25 | 5–6 |
| Chrome median full load, 20 trials per mode | 131.85 ms | 134.20 ms |
| ApacheBench mean for the HTML file | 2.34 ms | 1.43 ms |
| Sum of 25 ApacheBench per-URL means | 55.76 ms | 34.71 ms |
| Failed ApacheBench requests | 0 / 2,500 | 0 / 2,500 |

Chrome measured navigation start through the end of the load event, including the images. It used a fresh context each time and alternated the order of the two modes after a warm-up pair. Each mode won 10 of the 20 pairs. The observed page times give no consistent speed advantage on loopback.

ApacheBench requests one URL per invocation. The script explicitly benchmarks all 25 URLs, using `-k` for reuse. Adding the individual means estimates serial request cost under repeated access. It cannot measure the browser's scheduling, script execution or rendering. See the [ApacheBench manual](https://httpd.apache.org/docs/2.4/programs/ab.html) and [Navigation Timing](https://www.w3.org/TR/navigation-timing-2/).

## Evidence and reading

- `evidence/tests.txt` and `curl-*.txt` contain test outcomes and verbose HTTP headers.
- `evidence/*.pcapng`, `requests-*.csv` and `frames-*.csv` contain the packets, client observations and decoded frame fields.
- `evidence/ab.txt`, `ab.csv` and `browser.csv` contain the benchmark output and individual measurements.
- Kurose and Ross, *Computer Networking: A Top-Down Approach*, 8th edition, §§2.2 and 2.7. See the authors' [HTTP Wireshark lab](https://www-net.cs.umass.edu/wireshark-labs/Wireshark_HTTP_v8.0.pdf).
- [RFC 9110, HTTP Semantics](https://www.rfc-editor.org/rfc/rfc9110.html), [RFC 9112, HTTP/1.1](https://www.rfc-editor.org/rfc/rfc9112.html) and [RFC 9113, HTTP/2](https://www.rfc-editor.org/rfc/rfc9113.html).

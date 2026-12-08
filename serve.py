"""Step 4. Show the dashboard in your browser, from this computer only.

Run:  python3 serve.py                 opens http://127.0.0.1:8765
      python3 serve.py --port 9000     another port
      python3 serve.py --no-open       do not open the browser

The page is served to this computer and nothing else: the server listens on 127.0.0.1, which other computers on
your network cannot reach. It hands out the page, its script and the document build_dashboard.py wrote, answers one
question ("are you this folder's dashboard?"), and refuses everything else. It reads no other file, changes nothing,
and does not use your PlusVibe key.

Leave it running while you look. After a new run of run.py, reload the page. Stop it with Ctrl+C.
"""
import hashlib
import http.server
import json
import os
import sys
import urllib.request
import webbrowser

from common import DOC, HERE, plain_output

NAME = "plusvibe-deliverability-dashboard"
COPY = hashlib.sha256(HERE.encode()).hexdigest()[:12]      # tells two copies of this folder apart without naming either
SITE = os.path.join(HERE, "site")
# the only paths that are answered, and the one file each of them reads
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/index.html": ("index.html", "text/html; charset=utf-8"),
         "/app.js": ("app.js", "text/javascript; charset=utf-8")}
NO_DATA = "No dashboard document yet. In this folder run: python3 run.py"
# The page loads nothing from anywhere else, and this header makes the browser hold it to that.
POLICY = ("default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; "
          "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Page(http.server.BaseHTTPRequestHandler):
    server_version = "dashboard"
    sys_version = ""

    def reply(self, status, kind, body):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", POLICY)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def say(self, status, **fields):
        self.reply(status, "application/json; charset=utf-8", json.dumps(fields).encode())

    def do_GET(self):
        # A page on another website can make a browser call an address on this computer. A request that was not
        # typed for this address (a different Host) is refused, so such a page cannot read your numbers.
        host = (self.headers.get("Host") or "").lower()
        if host not in self.server.names:
            return self.say(403, error="This dashboard only answers on " + self.server.url)
        path = self.path.split("?", 1)[0]
        if path == "/api/ping":
            return self.say(200, dashboard=NAME, copy=COPY)
        if path == "/api/data":
            try:
                with open(DOC, "rb") as f:
                    return self.reply(200, "application/json; charset=utf-8", f.read())
            except OSError:
                return self.say(404, error=NO_DATA)
        if path in FILES:
            name, kind = FILES[path]
            try:
                with open(os.path.join(SITE, name), "rb") as f:
                    return self.reply(200, kind, f.read())
            except OSError:
                return self.say(500, error=f"site/{name} is missing from this folder. Download the folder again.")
        self.say(404, error="Nothing here.")

    do_HEAD = do_GET

    def log_message(self, *args):     # no line per request in the terminal
        pass


class Server(http.server.ThreadingHTTPServer):
    # On Windows the usual setting would let two programs listen on one port, and the "already running" check below
    # relies on the second one being refused.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def already_running(port):
    """True when this folder's dashboard is what answers on this port. Another copy of the folder does not count."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            d = json.loads(r.read().decode())
            return d.get("dashboard") == NAME and d.get("copy") == COPY
    except Exception:
        return False


def main():
    plain_output()
    args = sys.argv[1:]
    try:
        first = int(args[args.index("--port") + 1]) if "--port" in args else 8765
    except (IndexError, ValueError):
        sys.exit("Give a number after --port, for example: python3 serve.py --port 9000")
    if not 1024 <= first <= 65500:
        sys.exit("The port has to be a number from 1024 to 65500, for example: python3 serve.py --port 9000")
    show = "--no-open" not in args
    if not os.path.exists(DOC):
        print(NO_DATA + "\nThe page will say the same until then.\n", flush=True)
    server = port = None
    for port in range(first, first + 20):
        try:
            server = Server(("127.0.0.1", port), Page)
            break
        except OSError:
            if already_running(port):
                url = f"http://127.0.0.1:{port}"
                print(f"The dashboard is already running at {url}\nReload the page to see the newest numbers.", flush=True)
                if show:
                    webbrowser.open(url)
                return
    if server is None:
        sys.exit(f"Ports {first} to {first + 19} are all in use. Try: python3 serve.py --port 9000")
    server.url = f"http://127.0.0.1:{port}"
    server.names = {f"127.0.0.1:{port}", f"localhost:{port}"}
    print(f"Dashboard: {server.url}\nOnly this computer can open it. Leave this running while you look; stop it with Ctrl+C.", flush=True)
    if show:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

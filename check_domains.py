"""Step 2. Look up what PlusVibe does not tell you, from public records.

Run:  python3 check_domains.py                 everything below
      python3 check_domains.py --limit 20000   look up at most this many recipient domains now; the rest wait for the next run

1. Your sending domains, every day you run it: the SPF, DKIM and DMARC records, the Spamhaus and SURBL blocklists,
   and where the domain's own website ends up. One row per domain per day is kept, so a new listing shows up the
   day it happens.
2. Your recipients' domains, once each: which mail system receives for them. PlusVibe labels a lead Google,
   Microsoft or Other. Many companies put a security gateway (Proofpoint, Mimecast, Barracuda) in front, and the
   system in front is the one that decides whether your email arrives.
3. When each sending domain was registered, once each, from the public registry.

No key is needed and your PlusVibe key is not used. What leaves this computer: domain names, in DNS lookups; a few
requests to each of your own sending domains' websites (six at most, and never to the site one forwards to); and
each sending domain's name to the public registry. skills/how-it-decides.md lists the rules.

Everything read here comes from strangers: a recipient's mail-server record, a website, a registry. So every
request has a time limit, every answer a size limit, and what is kept is checked first: a forwarding target is kept
only when it is a possible domain name, and names from DNS keep only letters, digits, dots and hyphens.
"""
import collections
import concurrent.futures as cf
import datetime
import html
import http.client
import ipaddress
import json
import os
import random
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from common import clean, connect, load_env, plain_output

# ---- a small DNS client -----------------------------------------------------------------------------------------
# Python cannot ask for TXT or MX records by itself, and this folder installs nothing. So these lines speak DNS to
# the DNS server this computer already uses. If none answers, the same questions go over HTTPS instead.
TYPES = {"A": 1, "CNAME": 5, "MX": 15, "TXT": 16}
OVER_HTTPS = ["https://cloudflare-dns.com/dns-query", "https://dns.google/dns-query"]
NOT_IN_A_NAME = re.compile(r"[^A-Za-z0-9_-]")                        # anything else in a name from DNS is shown as "?"


def question(name, rtype, ident):
    """The bytes of one DNS question."""
    raw = name.rstrip(".")
    try:
        raw = raw.encode("ascii")
    except UnicodeEncodeError:
        raw = raw.encode("idna")
    parts = raw.split(b".")
    if any(not p or len(p) > 63 for p in parts):
        raise ValueError("not a domain name")
    wire = b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"
    header = struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 1)        # recursion wanted, one question, one extra record
    edns = b"\x00" + struct.pack(">HHIH", 41, 1232, 0, 0)             # the extra record: answers up to 1,232 bytes are fine
    return header + wire + struct.pack(">HH", rtype, 1) + edns


def read_name(msg, off):
    """The domain name at this place in an answer, following the pointers DNS uses to save space."""
    labels, end, hops = [], None, 0
    while True:
        if len(labels) > 127:
            raise ValueError("a name with too many parts")
        n = msg[off]
        if n == 0:
            off += 1
            break
        if n & 0xC0 == 0xC0:
            if end is None:
                end = off + 2
            off = ((n & 0x3F) << 8) | msg[off + 1]
            hops += 1
            if hops > 30:
                raise ValueError("a name that points at itself")
            continue
        labels.append(NOT_IN_A_NAME.sub("?", msg[off + 1:off + 1 + n].decode("ascii", "replace")))
        off += 1 + n
    return ".".join(labels), (end if end is not None else off)


def parse(msg, ident):
    """(result code, was the answer cut short, [(type, value)]) from the bytes of a DNS answer."""
    got, flags, questions, answers = struct.unpack(">HHHH", msg[:8])
    if got != ident:
        raise ValueError("an answer to another question")
    off = 12
    for _ in range(questions):
        _, off = read_name(msg, off)
        off += 4
    out = []
    for _ in range(answers):
        _, off = read_name(msg, off)
        rtype, _, _, size = struct.unpack(">HHIH", msg[off:off + 10])
        off += 10
        data = msg[off:off + size]
        if rtype == 1 and size == 4:
            out.append(("A", ".".join(str(b) for b in data)))
        elif rtype == 5:
            out.append(("CNAME", read_name(msg, off)[0].lower()))
        elif rtype == 15:
            out.append(("MX", (struct.unpack(">H", data[:2])[0], read_name(msg, off + 2)[0].lower())))
        elif rtype == 16:
            parts, i = [], 0
            while i < size:
                parts.append(data[i + 1:i + 1 + data[i]])
                i += 1 + data[i]
            out.append(("TXT", b"".join(parts).decode("utf-8", "replace")))
        off += size
    return flags & 0xF, bool(flags & 0x0200), out


def exchange(server, packet, tcp=False):
    """Send one question to one server and return the bytes of its answer. It gives up after a few seconds, whatever arrives."""
    if server.startswith("https://"):
        req = urllib.request.Request(server, data=packet, headers={"Content-Type": "application/dns-message", "Accept": "application/dns-message"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.read(65536)
    if tcp:                                                           # an answer too long for one packet is asked again this way
        until = time.monotonic() + 8
        with socket.create_connection((server, 53), timeout=5) as s:
            s.sendall(struct.pack(">H", len(packet)) + packet)
            size = struct.unpack(">H", receive(s, 2, until))[0]
            return receive(s, size, until)
    with socket.socket(socket.AF_INET6 if ":" in server else socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(3)
        s.connect((server, 53))                                       # only packets from that server are let in
        s.send(packet)
        until = time.monotonic() + 3
        while True:
            s.settimeout(wait(until))
            msg = s.recv(4096)
            if msg[:2] == packet[:2]:
                return msg


def wait(until):
    """Seconds left before a deadline. Past it, the wait is over."""
    left = until - time.monotonic()
    if left <= 0:
        raise OSError("no answer in time")
    return left


def receive(s, size, until):
    data = b""
    while len(data) < size:
        s.settimeout(wait(until))
        chunk = s.recv(size - len(data))
        if not chunk:
            raise OSError("the connection closed early")
        data += chunk
    return data


def system_servers():
    """The DNS servers this computer is set to use."""
    found = []
    try:
        with open("/etc/resolv.conf") as f:                          # macOS and Linux
            for line in f:
                p = line.split()
                if len(p) >= 2 and p[0] == "nameserver" and not p[1].lower().startswith("fe80"):
                    found.append(p[1])
    except OSError:
        pass
    if os.name == "nt":                                              # Windows keeps them in the registry
        try:
            import winreg
            base = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters"

            def read(key):
                for value in ("NameServer", "DhcpNameServer"):
                    try:
                        found.extend(x for x in re.split(r"[ ,]+", winreg.QueryValueEx(key, value)[0] or "") if x)
                    except OSError:
                        pass

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base + r"\Interfaces") as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sub:
                        read(sub)
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
                read(k)
        except Exception:
            pass
    return list(dict.fromkeys(found))


class Dns:
    """Asks DNS questions. `how` says in words which servers are used."""

    def __init__(self):
        forced = os.environ.get("DNS_SERVER", "").strip()
        self.unasked = False                                         # lookups go over HTTPS although nobody chose that
        if forced.lower() == "https":
            self.servers, self.how = list(OVER_HTTPS), "DNS over HTTPS (DNS_SERVER=https in .env)"
        elif forced:
            self.servers, self.how = [forced], "the DNS server set as DNS_SERVER in .env"
        else:
            self.servers = [s for s in system_servers() if self.ask("example.com", "A", [s], tries=1)][:3]
            self.how = "this computer's own DNS server"
            if not self.servers:
                self.servers, self.how, self.unasked = list(OVER_HTTPS), "DNS over HTTPS (Cloudflare and Google), because this computer's own DNS server did not answer", True

    def ask(self, name, rtype, servers=None, tries=2):
        """The records of one type for a name, as [(type, value)]. An empty list means the name has none or does not
        exist. None means no server gave a usable answer, which is a failed lookup, not a "no"."""
        try:
            ident = random.randrange(65536)
            packet = question(name, TYPES[rtype], ident)
        except (ValueError, UnicodeError):
            return []                                                # not a possible domain name, so it has no records
        for attempt in range(tries):
            for server in servers or self.servers:
                try:
                    code, cut, answers = parse(exchange(server, packet), ident)
                    if cut:
                        code, cut, answers = parse(exchange(server, packet, tcp=True), ident)
                except (OSError, ValueError, IndexError, struct.error, urllib.error.URLError, http.client.HTTPException):
                    continue
                if code in (0, 3):                                   # 0: answered. 3: the name does not exist
                    return answers if code == 0 else []
            if attempt + 1 < tries:
                time.sleep(0.4)
        return None


def values(answers, rtype):
    return [v for t, v in answers or [] if t == rtype]


# ---- your sending domains ---------------------------------------------------------------------------------------
def blocklist_setup(dns):
    """Which blocklist zones to ask, and whether they answer from here.

    Spamhaus and SURBL refuse lookups that arrive through the big public DNS services (8.8.8.8, 1.1.1.1 and the like)
    and answer with an error code instead of data. So each run first asks for a name that is always listed. A list
    that fails this test is recorded as "not checked" for the day, never as "not listed".
    """
    key = os.environ.get("SPAMHAUS_DQS_KEY", "").strip()
    if key and dns.unasked:                                          # the key is part of every lookup's name, so whoever answers sees it
        print("Your Spamhaus key was not used this time: lookups are going over HTTPS to Cloudflare and Google, and the key is part of "
              "every lookup. To use it that way anyway, set DNS_SERVER=https in .env.", flush=True)
        key = ""
    zones = ([f"{key}.dbl.dq.spamhaus.net"] if key else []) + ["dbl.spamhaus.org"]
    spamhaus = next((z for z in zones if any(a.startswith("127.0.1.") for a in values(dns.ask("dbltest.com." + z, "A"), "A"))), None)
    test = values(dns.ask("test.surbl.org.multi.surbl.org", "A"), "A")
    surbl = "multi.surbl.org" if any(a.startswith("127.0.0.") and a != "127.0.0.1" for a in test) else None
    print(f"Blocklists that answer from here: Spamhaus {'yes' if spamhaus else 'NO'}"
          f"{' (with your query key)' if spamhaus and key and key in spamhaus else ''}, SURBL {'yes' if surbl else 'NO'}", flush=True)
    return spamhaus, surbl


# The name a provider publishes its DKIM key under. Google Workspace uses "google" unless the admin chose another
# name, Microsoft 365 uses selector1 and selector2. For any other host the name cannot be known from outside.
USUAL = {"Google": ["google"], "Microsoft": ["selector1", "selector2"]}
OTHERS = ["google", "selector1", "selector2", "default", "dkim", "mail", "s1", "k1", "zoho", "zmail"]


def dkim_key(text):
    """True for a published DKIM key: it carries a key (p=...) and, when it names a version, that version is DKIM1.
    Another record under the same name (a catch-all TXT record, a withdrawn key with nothing after p=) is not one."""
    tags = {}
    for tag in text.split(";"):
        k, eq, v = tag.partition("=")
        if eq:
            tags[k.strip().lower()] = v.strip()
    return bool(tags.get("p")) and tags.get("v", "DKIM1").upper() == "DKIM1"


def check_records(dns, d, host, spamhaus_zone, surbl_zone):
    """(domain, (spf, dkim, dmarc, spamhaus, surbl)). 1 is yes, 0 is no, None is "could not be checked"."""
    txt, dm = dns.ask(d, "TXT"), dns.ask("_dmarc." + d, "TXT")
    spf = None if txt is None else int(any("v=spf1" in v.lower() for v in values(txt, "TXT")))
    record = next((v for v in values(dm, "TXT") if v.strip().lower().startswith("v=dmarc1")), "")
    policy = re.search(r"(?:^|[;\s])p\s*=\s*([a-z]{1,20})", record, re.I | re.A)
    dmarc = None if dm is None else (policy.group(1).lower() if policy else "missing")
    found = failed = False
    for name in USUAL.get(host, []) + [n for n in OTHERS if n not in USUAL.get(host, [])]:
        a = dns.ask(f"{name}._domainkey.{d}", "TXT")
        if a is None:
            failed = True
        elif any(dkim_key(v) for v in values(a, "TXT")):             # the key, published here or where this name points
            found = True
            break
    dkim = 1 if found else None if (failed or host not in USUAL) else 0
    spamhaus = surbl = None
    if spamhaus_zone:
        a = dns.ask(f"{d}.{spamhaus_zone}", "A")
        if a is not None and not any(x.startswith("127.255.255.") for x in values(a, "A")):
            spamhaus = int(any(x.startswith("127.0.1.") for x in values(a, "A")))
    if surbl_zone:
        a = dns.ask(f"{d}.{surbl_zone}", "A")
        if a is not None and "127.0.0.1" not in values(a, "A"):
            surbl = int(any(x.startswith("127.0.0.") for x in values(a, "A")))
    return d, (spf, dkim, dmarc, spamhaus, surbl)


HUMAN_CHECK = re.compile(r"hcaptcha\.com|challenges\.cloudflare\.com|cf-turnstile|g-recaptcha|google\.com/recaptcha|recaptcha/api\.js|captcha-delivery\.com", re.I)
META_REFRESH = re.compile(r"""<meta[^>]+http-equiv=["']?refresh["']?[^>]*content=["']?\s*\d+\s*;\s*url=([^"'>\s]+)""", re.I)
CERTIFICATES = ssl.create_default_context()
# a possible domain name: parts of letters, digits and hyphens with dots between them, 253 characters at most
NAME = re.compile(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")


class Call(http.client.HTTPConnection):
    """One web request that cannot outstay its welcome.

    A timeout in Python covers one wait at a time, so a server that sends a byte every few seconds could hold a
    request open for hours. Here a timer cuts the connection once the whole request has taken too long (see fetch).
    Given an `address`, the connection goes to that address, so the name is not looked up a second time.
    """

    def __init__(self, name, port, secure, address=None):
        super().__init__(name, port or (443 if secure else 80), timeout=10)
        self.secure, self.address, self.late, self.line = secure, address, False, None

    def connect(self):
        # `line` is kept beside `sock` because Python lets go of `sock` while the body of an answer is still being read
        self.line = self.sock = socket.create_connection((self.address or self.host, self.port), self.timeout)
        if self.secure:
            self.line = self.sock = CERTIFICATES.wrap_socket(self.sock, server_hostname=self.host, do_handshake_on_connect=False)
            self.sock.do_handshake()
        if self.late:
            raise OSError("took too long")

    def cut(self):
        self.late = True
        try:
            if self.line is not None:
                socket.socket.shutdown(self.line, socket.SHUT_RDWR)  # whatever read is waiting on it ends now
        except (OSError, TypeError, ValueError):
            pass


def fetch(url, address=None, most=60000, seconds=20, accept="text/html,*/*", agent="Mozilla/5.0"):
    """(status, where it redirects to, the start of the answer) for one request, without following a redirect.
    None when the request failed or took more than `seconds` in all. At most `most` bytes of the answer are read."""
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return None
        call = Call(u.hostname, u.port, u.scheme == "https", address)
        host = u.hostname + (f":{u.port}" if u.port else "")
    except (ValueError, http.client.HTTPException):
        return None
    timer = threading.Timer(seconds, call.cut)
    timer.daemon = True
    timer.start()
    try:
        call.request("GET", (u.path or "/") + ("?" + u.query if u.query else ""),
                     headers={"Host": host, "User-Agent": agent, "Accept": accept, "Accept-Encoding": "identity", "Connection": "close"})
        r = call.getresponse()
        got = r.status, r.getheader("Location") or "", (b"" if 300 <= r.status < 400 else r.read(most))
        r.close()
        return None if call.late else got                            # cut off part-way: not an answer to read anything into
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        timer.cancel()
        call.close()


def site_of(url):
    """The website a web address belongs to, without a leading www: 'example.com'.
    '' when it is not a web address or its name is not a possible domain name, so that nothing a website sends
    back is kept unless it is a plain name."""
    try:
        u = urllib.parse.urlsplit(url)
        host = (u.hostname or "").rstrip(".")
        if u.scheme not in ("http", "https"):
            return ""
        if not host.isascii():
            host = host.encode("idna").decode("ascii")
    except (ValueError, UnicodeError):
        return ""
    host = host[4:] if host.startswith("www.") else host
    return host if NAME.match(host) else ""


def public(address):
    """True for an address on the open internet. An address inside a private network (10.x, 192.168.x, 127.x) is never asked."""
    try:
        return ipaddress.ip_address(address).is_global
    except ValueError:
        return False


def website(dns, d):
    """Where the domain's own website ends up, and the address of its web server.

    Returns ('itself' | 'human check' | the other site it forwards to | 'no website' | None when the check failed, address).
    Redirects are followed by hand and the check stops at the first one that leaves the domain, so the site it
    forwards to is never loaded. 'human check' is a page that shows a captcha before anything else. The whole check
    of one domain gets a minute at most.
    """
    a = dns.ask(d, "A")
    if a is None:
        return None, None
    ips = values(a, "A")
    if not ips:
        return "no website", None
    if not public(ips[0]):
        return None, ips[0]
    address, until = {d: ips[0]}, time.monotonic() + 60
    url = "https://" + d
    for _ in range(6):
        name = urllib.parse.urlsplit(url).hostname.rstrip(".")
        if name not in address:                                      # www.<domain>: its own address, looked up the same way
            address[name] = next((x for x in values(dns.ask(name, "A"), "A") if public(x)), None)
        if not address[name] or time.monotonic() > until:
            return None, ips[0]
        got = fetch(url, address[name])
        if got is None:
            if url == "https://" + d:                                # no working https: try plain http once
                url = "http://" + d
                continue
            return None, ips[0]
        status, location, body = got
        if 300 <= status < 400 and location:
            try:
                nxt = urllib.parse.urljoin(url, location)
            except ValueError:
                return None, ips[0]
            there = site_of(nxt)
            if not there:                                            # not a web address, or not a possible name
                return None, ips[0]
            if there != d:
                return there, ips[0]
            url = nxt
            continue
        text = body.decode("utf-8", "replace")
        refresh = META_REFRESH.search(text)
        if refresh:
            try:
                there = site_of(urllib.parse.urljoin(url, html.unescape(refresh.group(1))))
            except ValueError:
                there = ""
            if there and there != d:
                return there, ips[0]
        return ("human check" if HUMAN_CHECK.search(text) else "itself"), ips[0]
    return "itself", ips[0]


# ---- your recipients' domains -----------------------------------------------------------------------------------
# First match wins, tested against the domain's first-choice mail server.
RULES = [
    ("Proofpoint", r"pphosted\.com$|ppe-hosted\.com$|proofpoint"),
    ("Mimecast", r"mimecast"),
    ("Barracuda", r"barracuda|cudamail"),
    ("Cisco", r"iphmx\.com$"),
    ("Other gateways", r"trendmicro|sophos|reflexion|messagelabs|symantec|mailcontrol|forcepoint|fireeye|trellix|arsmtp|appriver|zixmail|"
                       r"hornetsecurity|spamexperts|antispamcloud|spamhero|mailprotector|securence|spamtitan|mxlogic|mailroute|vadesecure|"
                       r"mailguard|spambrella|everycloud|fortimail|mailanyone|cloudfilter|electric\.net$|mxthunder|spamina|libraesva|"
                       r"mailspamprotection|emailsecurity|mx\.avanan|mailassure|n-able|solarwindsmsp"),
    ("Outlook.com / Hotmail", r"\.olc\.protection\.outlook\.com$|hotmail|\.msn\.com$"),
    ("Microsoft 365", r"\.mail\.protection\.outlook\.com$|\.mail\.eo\.outlook\.com$|\.protection\.office365\.us$|\.mx\.microsoft$|\.protection\.outlook\.(de|cn)$"),
    ("Google", r"(^|\.)google\.com$|googlemail\.com$|(^|\.)smtp\.goog$"),
    ("Yahoo / AOL", r"yahoodns\.net$|(^|\.)aol\.com$|yahoo"),
]
REST = "Small hosts"            # Zoho, Rackspace, GoDaddy, web hosts, a company's own server
NONE = "No mail server"         # the domain is gone, or publishes no mail server
ORDER = {name: i for i, (name, _) in enumerate(RULES)}


def classify(host):
    for name, pattern in RULES:
        if re.search(pattern, host):
            return name
    return REST


def front(servers):
    """servers: [(preference, host)]. The system behind the first-choice server; a gateway wins a tie."""
    servers = [(p, h) for p, h in servers if h and h != "."]
    if not servers:
        return NONE
    best = min(p for p, _ in servers)
    return min((classify(h) for p, h in servers if p == best), key=lambda n: ORDER.get(n, 99))


def mail_system(dns, d):
    """(domain, the system in front or None when the lookup failed, 'preference host, preference host')."""
    a = dns.ask(d, "MX")
    if a is None:
        return d, None, ""
    servers = sorted(values(a, "MX"))
    return d, front(servers), ", ".join(f"{p} {h}" for p, h in servers)[:300]


# ---- when a sending domain was registered -----------------------------------------------------------------------
def registry(url):
    """(status, body) of a registry's answer, or None. A registry that points to another one is followed by hand,
    five times at most and only to https addresses."""
    for _ in range(5):
        got = fetch(url, most=1000000, seconds=30, accept="application/rdap+json", agent="domain-check")
        if got is None:
            return None
        status, location, body = got
        if not (300 <= status < 400 and location):
            return status, body
        try:
            url = urllib.parse.urljoin(url, location)
        except ValueError:
            return None
        if not url.lower().startswith("https://"):
            return None
    return None


def registry_facts(j):
    """(registration date or None, registrar) from a registry's answer, whatever shape it came in."""
    date, registrar = None, ""
    try:
        for e in j.get("events") or []:
            if e.get("eventAction") == "registration":
                try:
                    date = datetime.date.fromisoformat(str(e.get("eventDate") or "")[:10]).isoformat()
                except ValueError:
                    pass
        for ent in j.get("entities") or []:
            if "registrar" in (ent.get("roles") or []):
                for v in (ent.get("vcardArray") or [None, []])[1]:
                    if v[0] == "fn" and not registrar:
                        registrar = clean(v[3], 120)
    except (AttributeError, TypeError, IndexError, KeyError):
        pass
    return date, registrar


def registration(d):
    """(domain, registration date or None, registrar), or None when the registry could not be reached."""
    if not NAME.match(d):
        return d, None, "not found"
    tld = d.rsplit(".", 1)[-1]
    url = f"https://rdap.verisign.com/{tld}/v1/domain/{d}" if tld in ("com", "net") else f"https://rdap.org/domain/{d}"
    for attempt in range(3):
        got = registry(url)
        if got and got[0] == 404:
            return d, None, "not found"
        if got and got[0] == 200:
            try:
                return (d,) + registry_facts(json.loads(got[1]))
            except ValueError:                                       # cut short, or not what a registry sends: a later run tries again
                return None
        time.sleep(2 * (attempt + 1))
    return None


def unfailing(fn, otherwise):
    """One domain's lookup must never stop the others: anything unexpected counts as "could not be checked"."""
    def run(d):
        try:
            return fn(d)
        except Exception:
            return otherwise(d)
    return run


def usual(counts):
    """The host most of a domain's mailboxes are on. "unknown" only when none of them is known."""
    known = {h: n for h, n in counts.items() if h and h != "unknown"}
    return max(sorted(known), key=known.get) if known else "unknown"


NO_DNS = ("No DNS server answered, so nothing could be looked up and nothing was changed. Check your internet connection and run "
          "this again.\nTo build the dashboard without these checks: python3 run.py --skip-checks")


def main():
    plain_output()
    load_env()
    try:
        limit = max(0, int(sys.argv[sys.argv.index("--limit") + 1])) if "--limit" in sys.argv else 10 ** 9
    except (IndexError, ValueError):
        sys.exit("Give a number after --limit, for example: python3 check_domains.py --limit 20000")
    db = connect()
    dns = Dns()
    if dns.ask("example.com", "A") is None:                          # before anything is written: a run with no DNS must not count as a check
        sys.exit(NO_DNS)
    print(f"DNS lookups go through {dns.how}.", flush=True)
    today = datetime.date.today().isoformat()

    # 1. sending domains
    hosts, every = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
    for d, W, host, n in db.execute("SELECT domain, workspace_id, host, count(*) FROM mailboxes WHERE domain<>'' GROUP BY 1, 2, 3"):
        hosts[(d, W)][host] += n
        every[d][host] += n
    doms = {(d, W): (usual(hosts[(d, W)]), (created or "")[:10], hg, hm) for d, W, created, hg, hm in db.execute(
        "SELECT domain, workspace_id, min(created_at), round(avg(health_google), 2), round(avg(health_microsoft), 2) "
        "FROM mailboxes WHERE domain<>'' GROUP BY 1, 2")}
    names = sorted({d for d, _ in doms})
    host_of = {d: usual(c) for d, c in every.items()}
    if names:
        spamhaus_zone, surbl_zone = blocklist_setup(dns)
        print(f"Checking {len(names):,} sending domains: records, blocklists and websites...", flush=True)
        with cf.ThreadPoolExecutor(8) as ex:
            records = dict(ex.map(unfailing(lambda d: check_records(dns, d, host_of[d], spamhaus_zone, surbl_zone), lambda d: (d, (None,) * 5)), names))
        with cf.ThreadPoolExecutor(12) as ex:
            sites = dict(zip(names, ex.map(unfailing(lambda d: website(dns, d), lambda d: (None, None)), names)))
        cols = "spf,dkim,dmarc,spamhaus,surbl,web_forward,web_ip,health_google,health_microsoft".split(",")
        # a check that could not be made now keeps the value from earlier today, if there is one
        earlier = {(r[0], r[1]): r[2:] for r in db.execute("SELECT domain, workspace_id, " + ",".join(cols) + " FROM domain_checks WHERE checked_on=?", (today,))}
        rows = []
        for (d, W), (host, created, hg, hm) in doms.items():
            now, was = (*records[d], *sites[d], hg, hm), earlier.get((d, W)) or (None,) * len(cols)
            rows.append((today, d, W, host, created, *(w if v is None else v for v, w in zip(now, was))))
        db.executemany("INSERT OR REPLACE INTO domain_checks(checked_on,domain,workspace_id,host,first_mailbox_created," + ",".join(cols) + ") "
                       "VALUES(" + ",".join("?" * 14) + ")", rows)
        db.commit()
        count = lambda i, v: sum(1 for r in records.values() if r[i] == v)
        where = [s[0] for s in sites.values()]
        print(f"  Spamhaus: {count(3, 1)} listed, {count(3, None)} not checked. SURBL: {count(4, 1)} listed, {count(4, None)} not checked.")
        print(f"  SPF missing on {count(0, 0)}, DKIM not found on {count(1, 0)}, DMARC missing on {count(2, 'missing')}.")
        print(f"  Websites: {sum(1 for w in where if w not in (None, 'itself', 'human check', 'no website'))} forward to another site, "
              f"{where.count('human check')} show a human check, {where.count('itself')} show their own page, "
              f"{where.count('no website')} have none, {where.count(None)} could not be checked.", flush=True)
    else:
        print("No mailboxes in the database yet. Run refresh.py first.")

    # 2. recipient domains: looked up once, a failed lookup is tried again on the next two runs
    todo = [r[0] for r in db.execute(
        "SELECT DISTINCT l.domain FROM leads l LEFT JOIN recipient_fronts rf ON rf.domain = l.domain "
        "WHERE l.domain<>'' AND (rf.domain IS NULL OR (rf.front IS NULL AND rf.tries < 3)) ORDER BY 1")][:limit]
    if todo:
        print(f"Looking up the mail system in front of {len(todo):,} recipient domains (once each)...", flush=True)
    failed = 0
    tried = dict(db.execute("SELECT domain, coalesce(tries, 0) FROM recipient_fronts WHERE front IS NULL"))
    with cf.ThreadPoolExecutor(40) as ex:
        for i in range(0, len(todo), 4000):
            rows = list(ex.map(unfailing(lambda d: mail_system(dns, d), lambda d: (d, None, "")), todo[i:i + 4000]))
            failed += sum(1 for r in rows if r[1] is None)
            db.executemany("INSERT OR REPLACE INTO recipient_fronts(domain,front,mx,looked_up,tries) VALUES(?,?,?,?,?)",
                           [(d, f, mx, today, tried.get(d, 0) + 1) for d, f, mx in rows])
            db.commit()
            print(f"  {min(i + 4000, len(todo)):,} done", flush=True)
    tally = db.execute("SELECT coalesce(front, 'lookup failed'), count(*) FROM recipient_fronts GROUP BY 1 ORDER BY 2 DESC").fetchall()
    if tally:
        print("Recipient domains by the system in front: " + ", ".join(f"{name} {n:,}" for name, n in tally)
              + (f" ({failed:,} failed in this run and will be tried again)" if failed else ""), flush=True)

    # 3. registration dates: once per sending domain, at most 1,500 a run
    new = [r[0] for r in db.execute("SELECT DISTINCT domain FROM domain_checks WHERE domain NOT IN (SELECT domain FROM domain_facts) ORDER BY 1")][:1500]
    if new:
        with cf.ThreadPoolExecutor(6) as ex:
            got = [x for x in ex.map(unfailing(registration, lambda d: None), new) if x]
        db.executemany("INSERT OR IGNORE INTO domain_facts(domain,registered,registrar,looked_up) VALUES(?,?,?,?)", [(d, reg, who, today) for d, reg, who in got])
        db.commit()
        print(f"Registration dates: looked up {len(got):,} of {len(new):,} new sending domains ({sum(1 for g in got if g[1]):,} with a date).")
    print("Done.")


if __name__ == "__main__":
    main()

"""Step 1. Copy what PlusVibe knows about your sending into a database on this computer.

Run:  python3 refresh.py                      every workspace your key can see
      python3 refresh.py "Workspace name"     only that workspace (repeat for more)
      python3 refresh.py --full-inbox         read the whole inbox again, not only what is new

It only reads. Every request is a GET: nothing in PlusVibe is changed, paused or sent.
Your key comes from PLUSVIBE_API_KEY in the file .env in this folder (or from the environment). It is sent to
api.plusvibe.ai and nowhere else, and it is never printed. If PlusVibe's address ever answers by pointing to another
address, the run stops there: the key does not follow.

What is kept, in out/deliverability.db: campaigns, mailboxes, and one row per lead with its email address, status,
labels, the mailbox that emailed it and the first 200 characters of any bounce message. Names, phone numbers and
custom fields are not kept. All of it is written in one go at the end, so a run that stops half-way leaves the
database as it was.
skills/plusvibe-api.md explains every endpoint used here.
"""
import bisect
import concurrent.futures as cf
import datetime
import json
import os
import random
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from common import DB, TABLES, clean, connect, days, from_days, load_env, plain_output

API = "https://api.plusvibe.ai/api/v1"
NOW = datetime.datetime.now(datetime.timezone.utc)
AUTO = {"AUTOMATIC_REPLY", "OUT_OF_OFFICE"}      # PlusVibe's labels for a reply nobody typed
NOT_POSITIVE = {"NOT_INTERESTED"}                # only used when PlusVibe's own list of labels cannot be read
HOST = {"GOOGLE_WORKSPACE": "Google", "MICROSOFT365": "Microsoft", "REGULAR_ACCOUNT": "Other"}
LEADS_PER_PAGE = 5000                            # PlusVibe allows up to 10,000 leads in one answer
INBOX_PAGES = 3000                               # most inbox pages read in one run (30 messages a page)
STATS_DAYS = 89                                  # PlusVibe gives per-mailbox daily counts for 90 days at a time
KEY = ""


class Stop(Exception):
    """A problem to fix before the run can go on (the key, the plan, the connection). Its message is shown as it is."""


NO_KEY = ("No PlusVibe key found. Copy .env.example to .env in this folder and put your key after PLUSVIBE_API_KEY=\n"
          "Your key is in PlusVibe under Settings, API Access (https://app.plusvibe.ai/v2/settings/api-access/).")
BAD_KEY = ("PlusVibe did not accept the key. Check that the whole key is in .env after PLUSVIBE_API_KEY= with nothing else on the line.\n"
           "Your key is in PlusVibe under Settings, API Access (https://app.plusvibe.ai/v2/settings/api-access/). "
           "PlusVibe's documentation says the API needs the Business plan.")
NO_CERTIFICATES = ("This Python cannot check website certificates, so it cannot reach PlusVibe safely.\n"
                   "On a Mac with Python from python.org: open Applications, the Python folder, and double-click "
                   "'Install Certificates.command'. Then run this again.")
ODD_KEY = ("The key in .env has a space or a character that a PlusVibe key cannot contain. Copy it again from PlusVibe "
           "(Settings, API Access) and put it after PLUSVIBE_API_KEY= with nothing else on the line.")
MOVED = ("PlusVibe answered {path} by pointing to another address (HTTP {code}). That is not followed, because your key "
         "would travel with the request. Nothing was changed. If it keeps happening, see developer.plusvibe.ai for the "
         "current address of the API.")

# ---- bounce reasons ---------------------------------------------------------------------------------------------
# Each bounce message is sorted into one reason by its wording; the first match wins. "Blocked" means refused for
# spam, reputation or policy. A bad address, a full mailbox or a recipient that only takes internal mail is not a block.
CATEGORIES = [
    ("Sending mailbox restricted by Microsoft", re.compile(r"bad outbound sender|AS\(4200\d\)|exceeded its daily limit|5\.7\.233|5\.7\.70[58]", re.I)),
    ("Recipient setup (internal-only groups, forwarding rules)", re.compile(r"SenderNotAuthenticated|RESOLVER\.RST|UnifiedGroupAgent|group member|external senders|user rules|external forwarding|5\.7\.520|partner connector|RestrictDomains|hop count exceeded|mail loop", re.I)),
    ("Security gateway or company policy", re.compile(r"mimecast|proofpoint|barracuda|sophos|XGEMAIL|trend ?micro|messagelabs|symantec|forcepoint|ironport|fortimail|spamtitan|hornetsecurity|security policies|envelope blocked|host network not allowed|ERS-Blocked|policy restrictions|AUP#|cloudfilter", re.I)),
    ("Sending domain blocklisted or poor reputation", re.compile(r"spamhaus|surbl|uribl|\bdbl\b|blocklist|block list|blacklist|black list|listed (on|by|in|at)|blocked using|poor reputation|reputation of", re.I)),
    ("Address or domain not found", re.compile(r"RecipientNotFound|not found|does not exist|doesn't exist|no such user|unknown recipient|unknown user|user unknown|invalid recipient|marked as invalid|no mailbox|mailbox is disabled|mailbox unavailable|is inactive|Recipient address rejected: Access denied|5\.4\.1\b|no mail-enabled subscriptions|hosted tenant|couldn't be found|recipient rejected|5\.1\.1\b|5\.1\.10|Domain Name System|remote server couldn't be made|Relay access denied", re.I)),
    ("Mailbox full or temporary failure", re.compile(r"mailbox full|inbox full|inbox is full|out of storage|quota|delivery incomplete|temporary problem|message expired|try again", re.I)),
    ("Rejected as spam", re.compile(r"spam|blocked|block list|blacklist|reputation|policy|5\.7\.\d|denied|unsolicited|junk|dmarc|spf|dkim|barracuda|proofpoint|mimecast|spamhaus|surbl|AUP#", re.I)),
]
BLOCKED_CATEGORIES = {"Sending mailbox restricted by Microsoft", "Security gateway or company policy",
                      "Sending domain blocklisted or poor reputation", "Rejected as spam"}


def bounce_category(msg):
    for name, pattern in CATEGORIES:
        if pattern.search(msg):
            return name
    return "Other"


# ---- talking to PlusVibe ----------------------------------------------------------------------------------------
# PlusVibe allows 10 requests a second for each key, counts heavy endpoints for more than one, and blocks the key for
# a few seconds when that is passed: HTTP 429 with a Retry-After header (developer.plusvibe.ai, Getting Started).
# So request starts are spaced out across all threads. After a refusal nothing is sent until the time PlusVibe gave,
# and the spacing widens. It narrows again while requests go through, but never back to a spacing that was refused.
GAP = 0.3                                                    # seconds between request starts: about 3 a second
PACE = {"gap": GAP, "floor": GAP, "next": 0.0, "hold": 0.0, "refused": 0}
PACE_LOCK = threading.Lock()
SAY_LOCK = threading.Lock()


def say(line):
    """Print one whole line. Several workspaces and campaigns are read at once, and their lines must not run together."""
    with SAY_LOCK:
        print(line, flush=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """The key travels with every request, so a redirect is never followed: it would hand the key to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


PLUSVIBE = urllib.request.build_opener(NoRedirect)


def take_turn():
    """Wait for this thread's turn to send."""
    with PACE_LOCK:
        now = time.time()
        start = max(PACE["next"], now)
        PACE["next"] = start + PACE["gap"]
    if start > now:
        time.sleep(start - now)


def refused(wait):
    """PlusVibe said too many requests: hold every thread for as long as it asked, and send more slowly afterwards."""
    with PACE_LOCK:
        now = time.time()
        PACE["refused"] += 1
        if now >= PACE["hold"]:                              # several threads are refused in the same block: widen once
            PACE["floor"] = min(max(PACE["floor"], PACE["gap"] * 1.2), 1.0)
            PACE["gap"] = min(PACE["gap"] * 1.5, 2.0)
        PACE["hold"] = max(PACE["hold"], now + wait)
        PACE["next"] = max(PACE["next"], PACE["hold"])
        if PACE["refused"] in (1, 10, 100, 1000):
            say(f"  PlusVibe said too many requests ({PACE['refused']} so far): waiting {wait:.0f}s as asked, then sending "
                f"one request every {PACE['gap']:.2f}s")


def get(path, **q):
    """One read from PlusVibe. "Too many requests" is tried again after the wait PlusVibe asks for, up to 30 times; a
    connection problem or a server error gets six tries a few seconds apart. A refused key or request stops the run."""
    url = f"{API}{path}?{urllib.parse.urlencode(q)}"
    err, failed, refusals = None, 0, 0
    while failed < 6 and refusals < 30:
        take_turn()
        try:
            req = urllib.request.Request(url, headers={"x-api-key": KEY, "User-Agent": "plusvibe-deliverability-dashboard"})
            with PLUSVIBE.open(req, timeout=180) as r:
                d = json.load(r)
            with PACE_LOCK:
                PACE["gap"] = max(PACE["gap"] * 0.995, PACE["floor"])
            return d
        except urllib.error.HTTPError as e:
            body = clean(e.read()[:300].decode("utf-8", "replace"), 300)
            if 300 <= e.code < 400:
                raise Stop(MOVED.format(path=path, code=e.code))
            if e.code == 429:
                refusals += 1
                asked = (e.headers.get("Retry-After") or "").strip() if e.headers else ""
                refused((min(float(asked), 120) if asked.isdigit() else 5) + random.uniform(0, 1))
                continue
            if e.code in (400, 401, 403, 404):               # asking again will not change the answer
                if "api key" in body.lower() or e.code in (401, 403):
                    raise Stop(BAD_KEY)
                raise Stop(f"PlusVibe refused the request to {path} (HTTP {e.code}): {body}")
            err = f"HTTP {e.code} from {path}: {body}"
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLCertVerificationError):
                raise Stop(NO_CERTIFICATES)
            err = f"could not reach PlusVibe ({e.reason})"
        except Exception as e:                               # a dropped connection or a cut-off answer
            err = f"could not read PlusVibe's answer to {path} ({type(e).__name__})"
        time.sleep(2 + 4 * failed)
        failed += 1
    raise Stop(f"PlusVibe did not answer after several tries: {err}. Nothing was changed; run it again in a few minutes.")


def pages(path, limit, **q):
    """Every item of a list endpoint, page after page.

    PlusVibe pages with a cursor: each answer says whether there is more (has_more) and where the next page starts
    (next_starting_after). Its older page numbers (page, skip) are deprecated. Some endpoints answer the first page
    as a bare list, so both shapes are read.
    """
    after, firsts = None, set()
    while True:
        args = dict(q, limit=limit)
        if after:
            args["starting_after"] = after
        d = get(path, **args)
        if isinstance(d, list):
            got, more, nxt = d, len(d) >= limit, None
        elif isinstance(d, dict):
            got = next((d[k] for k in ("data", "accounts", "leads") if isinstance(d.get(k), list)), [])
            more = bool(d["has_more"]) if "has_more" in d else len(got) >= limit
            nxt = d.get("next_starting_after")
        else:
            return
        rows = dicts(got)
        if not rows:
            return
        ident = lambda x: clean(x.get("_id"), 200) or clean(x.get("id"), 200) or clean(x.get("email_acc_id"), 200)
        if ident(rows[0]) in firsts:                         # the same page came back: stop instead of going round
            return
        firsts.add(ident(rows[0]))
        yield from rows
        after = clean(nxt, 500) or ident(rows[-1])
        if not more or not after:
            return


# ---- reading what came back ---------------------------------------------------------------------------------------
# PlusVibe's answers are read as they are documented, but nothing here trusts their shape: a field that is missing or
# of another kind is left out, never allowed to stop the run. Every piece of text goes through clean() (common.py).
def dicts(v):
    """The records in a list from PlusVibe. Anything else in the list is left out."""
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def part(v, key):
    """A record inside a record, or an empty one."""
    x = v.get(key) if isinstance(v, dict) else None
    return x if isinstance(x, dict) else {}


def opt(v, most=40):
    """Cleaned text, or None when PlusVibe sent none."""
    return clean(v, most) or None


def count(v):
    """A whole number from PlusVibe, or None when it sent none."""
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v.strip()[:12])
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e12 else None


def flag(v):
    """A yes or no from PlusVibe as 1 or 0."""
    return int(v is True or v == 1 or (isinstance(v, str) and v.strip().lower() in ("true", "1", "yes")))


def optional(what, fn):
    """Run a read that the dashboard can live without. If PlusVibe refuses it, say so and carry on."""
    try:
        return fn()
    except Stop as e:
        if str(e) in (BAD_KEY, NO_CERTIFICATES):
            raise
        say(f"  could not read {what}; carrying on without it ({str(e)[:140]})")
        return []


# ---- campaign copy ----------------------------------------------------------------------------------------------
LINK = re.compile(r"href\s*=|https?://|www\.|<img", re.I)
SITE = re.compile(r"\b[a-z0-9][a-z0-9-]*\.(?:com|net|org|io|co|ai|ca|us|email|app|dev|info|biz)\b", re.I)


def copy_facts(c):
    """What a campaign's emails carry that a spam filter can key on.

    Returns (open tracking on, unsubscribe link on, sent as plain text, emails with a link or an image,
    emails that name a website in plain words). "Emails" are the written versions of each step.
    """
    texts = [f"{v.get('subject') or ''} {v.get('body') or ''}" for s in dicts(c.get("sequences")) for v in dicts(s.get("variations"))]
    texts = [re.sub(r"\{\{.*?\}\}", " ", t) for t in texts]  # merge fields are filled in per lead; they are not part of the copy
    links = sum(1 for t in texts if LINK.search(t))
    sites = sum(1 for t in texts if not LINK.search(t) and SITE.search(re.sub(r"<[^>]+>", " ", t)))
    return (flag(c.get("is_emailopened_tracking")), flag(c.get("is_unsubscribed_link")), flag(c.get("send_as_txt")), links, sites)


# ---- leads ------------------------------------------------------------------------------------------------------
def slim(x):
    """Keep only what the dashboard needs from one lead. Names, phone numbers and custom fields are dropped here."""
    return {"_id": clean(x.get("_id"), 64), "email": clean(x.get("email"), 254).lower(), "status": clean(x.get("status"), 40),
            "label": clean(x.get("label"), 80), "history": [(clean(i.get("label"), 80), clean(i.get("ts"), 40)) for i in dicts(x.get("label_history"))],
            "mx": clean(x.get("mx"), 40), "seg": clean(x.get("seg"), 40), "mailbox": clean(x.get("email_acc_name"), 254).lower(),
            "step": max(0, min(count(x.get("sent_step")) or 0, 1000)), "last": clean(x.get("last_sent_at"), 40), "created": clean(x.get("created_at"), 40),
            "bounce": clean(x.get("bounce_msg"), 200), "bounce_type": clean(x.get("bounce_type"), 40), "paused": flag(x.get("is_paused"))}


def first_sends(leads, min_wait):
    """The date of each emailed lead's first email.

    PlusVibe keeps only the time of a lead's latest email. For a lead on step 1 that is the first email, exactly.
    Leads are emailed in the order they were loaded, so for a lead on a later step the date is read off the nearest
    step-1 leads in load order, then kept between the load date and the latest date the follow-up waits allow.
    Returns {lead id: (days since 1970, exact?)}.
    """
    rows = sorted((x for x in leads if x["step"] >= 1 and days(x["last"]) is not None), key=lambda x: x["_id"])
    idx, val = [], []
    for i, x in enumerate(rows):
        if x["step"] == 1:
            idx.append(i)
            val.append(days(x["last"]))
    out = {}
    for i, x in enumerate(rows):
        last = days(x["last"])
        if x["step"] == 1:
            out[x["_id"]] = (last, 1)
            continue
        hi = last - (x["step"] - 1) * min_wait
        lo = min(days(x["created"]) or hi, hi)
        if len(idx) >= 3:
            j = bisect.bisect_left(idx, i)
            if j == 0:
                est = val[0]
            elif j == len(idx):
                est = val[-1]
            else:
                w = (i - idx[j - 1]) / (idx[j] - idx[j - 1])
                est = val[j - 1] + (val[j] - val[j - 1]) * w
        else:
            est = (lo + hi) / 2
        out[x["_id"]] = (min(max(est, lo), hi), 0)
    return out


def lead_rows(W, camps, host, leads, auto, first_in, sentiment):
    """One row per lead for the leads table, with everything worked out that the dashboard counts."""
    rows = []
    for c in camps:
        got = leads.get(c["id"]) or []
        active = c.get("status") == "ACTIVE"
        waits = [s["wait_time"] for s in dicts(c.get("sequences")) if isinstance(s.get("wait_time"), (int, float)) and 0 < s["wait_time"] <= 365]
        first = first_sends(got, min(waits) if waits else 2)
        for x in got:
            sm, e = x["mailbox"], x["email"]
            lb = ({x["label"]} | {label for label, _ in x["history"]}) - {""}
            # emailed at least once. A lead skipped after its first email still counts, as in PlusVibe's own "contacted" number
            contacted = int(x["step"] >= 1)
            # a reply a person wrote: PlusVibe set the lead to REPLIED and the labels are not all automatic ones.
            # A reply nobody has labelled counts as a person's.
            human = int(x["status"] == "REPLIED" and (not lb or bool(lb - AUTO)))
            if sentiment:                                    # PlusVibe marks every label POSITIVE, NEGATIVE or NEUTRAL
                positive = int(human and sentiment.get(x["label"]) != "NEGATIVE" and any(sentiment.get(label) == "POSITIVE" for label in lb))
            else:
                positive = int(human and x["label"] not in NOT_POSITIVE and bool(lb - AUTO - NOT_POSITIVE))
            bounced = int(x["status"] == "BOUNCED")
            cat = bounce_category(x["bounce"]) if bounced else ""
            f = first.get(x["_id"]) if contacted else None
            replied = ""
            if human:
                replied = first_in.get((c["id"], e)) or ""
                if not replied:
                    stamps = [ts for label, ts in x["history"] if ts and label not in AUTO | {""}]
                    replied = min(stamps) if stamps else ""
            rows.append((W, c["id"], e, e.split("@")[-1] if "@" in e else "", x["status"], x["paused"], x["label"], ",".join(sorted(lb)),
                         HOST.get(x["mx"], "unknown"), x["seg"], sm, sm.split("@")[-1], host.get(sm, "unknown") if sm else ("unknown" if contacted else ""),
                         x["step"], x["last"] or None, x["created"] or None, contacted, human, positive, int(e in auto or bool(lb & AUTO)),
                         bounced, int(bounced and cat in BLOCKED_CATEGORIES), x["bounce_type"], x["bounce"], cat,
                         from_days(f[0]) if f else "", f[1] if f else None, replied,
                         int(contacted and active and x["status"] == "CONTACTED" and not x["paused"])))
    return rows


# ---- one workspace ----------------------------------------------------------------------------------------------
def read_inbox(W, name, known, everything):
    """Messages that came in, newest first: who wrote, the label PlusVibe gave the message, and when.

    Only received messages are asked for, and only their previews, and the text is not kept. A normal run stops at
    the first page that holds nothing new; --full-inbox reads to the end (labels changed by hand since are picked up).
    """
    out, after = [], None
    for page in range(INBOX_PAGES):
        q = {"workspace_id": W, "email_type": "received", "preview_only": "true"}
        if after:
            q["starting_after"] = after
        d = get("/unibox/emails", **q)
        d = d if isinstance(d, dict) else {}
        data = [(i, m) for i, m in ((clean(m.get("id"), 64), m) for m in dicts(d.get("data"))) if i]
        new = data if everything else [(i, m) for i, m in data if i not in known]
        for i, m in new:
            known.add(i)
            out.append((i, W, clean(m.get("campaign_id"), 64), clean(m.get("lead"), 254).lower(), clean(m.get("label"), 80), clean(m.get("timestamp_created"), 40)))
        after = clean(d.get("next_starting_after"), 500)
        if not data or not new or not d.get("has_more") or not after:
            return out
        if (page + 1) % 100 == 0:
            say(f"  {name}: {len(out):,} inbox messages read so far")
    say(f"  {name}: stopped reading the inbox at {INBOX_PAGES:,} pages; older messages were not read")
    return out


def mailbox_days(W):
    """PlusVibe's own count for every mailbox on every day of the last 90: emails sent, replies a person wrote,
    automatic replies, bounces. Days are UTC days. A day on which the mailbox did nothing is left out."""
    end = NOW.date()
    rows = []
    for a in pages("/account/email-stats/bulk", 100, workspace_id=W, start_date=(end - datetime.timedelta(days=STATS_DAYS)).isoformat(), end_date=end.isoformat()):
        e = clean(a.get("email"), 254).lower()
        for c in dicts(a.get("chart")):
            v = [count(c.get(k)) or 0 for k in ("total_sent_count", "total_reply_count", "total_ooo_reply_count", "total_bounce_count",
                                                "total_pos_reply_count", "total_new_lead_contacted_count")]
            day = a_day(c.get("date"))
            if e and day and any(v):
                rows.append((W, e, day, *v))
    return rows


def a_day(v):
    """A date from PlusVibe as YYYY-MM-DD, or '' when it is not a date."""
    day = clean(v, 40)[:10]
    try:
        return datetime.date.fromisoformat(day).isoformat()
    except ValueError:
        return ""


def pull(ws, known, everything):
    """Read one workspace. Runs in its own thread; nothing is written to the database here."""
    W, name = ws["_id"], ws["name"]
    camps = [c for c in (dict(c, id=clean(c.get("id"), 64)) for c in pages("/campaign/list-all", 100, workspace_id=W)) if c["id"]]
    accounts = list(pages("/account/list", 200, workspace_id=W))
    tags = {clean(t.get("_id"), 64): clean(t.get("name"), 80) for t in optional("mailbox tags", lambda: list(pages("/tags/list", 100, workspace_id=W)))}
    labels = optional("the list of reply labels", lambda: get("/workspace-settings/lead-labels", workspace_id=W))
    stats = optional("the per-mailbox daily counts", lambda: mailbox_days(W))
    inbox = read_inbox(W, name, known, everything)

    def campaign_leads(c):
        if c.get("lead_count") == 0:
            return []
        got = [slim(x) for x in pages("/lead/workspace-leads", LEADS_PER_PAGE, workspace_id=W, campaign_id=c["id"])]
        say(f"  {name}: {len(got):>7,} leads read from {clean(c.get('camp_name'), 80) or c['id']}")
        return got

    with cf.ThreadPoolExecutor(4) as ex:
        leads = dict(zip((c["id"] for c in camps), ex.map(campaign_leads, camps)))
    return {"ws": ws, "camps": camps, "accounts": accounts, "tags": tags, "labels": labels if isinstance(labels, list) else [],
            "stats": stats, "inbox": inbox, "leads": leads}


def insert(db, table, rows, how="INSERT OR REPLACE"):
    """Add rows to a table. The values are in the order of the table's columns in common.py."""
    cols = [c.split()[0] for c in TABLES[table]]
    db.executemany(f"{how} INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})", rows)


def score(x):
    """A PlusVibe health score, or None when there is none (PlusVibe uses -1 for "no data")."""
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 1000 else None


def save(db, got, everything):
    """Write one workspace to the database: current-state tables are replaced, history tables are added to.
    Nothing is final until main() commits, once, after every workspace."""
    ws, camps, accounts = got["ws"], got["camps"], got["accounts"]
    W = ws["_id"]
    for t in ("campaigns", "mailboxes", "leads", "labels"):
        db.execute(f"DELETE FROM {t} WHERE workspace_id=?", (W,))
    insert(db, "workspaces", [(W, ws["name"], NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))])
    db.executemany("INSERT OR REPLACE INTO campaigns(id,workspace_id,name,status,created_at,lead_count,contacted,emails_sent,replied,bounced,"
                   "positive,provider_matching,last_lead_sent,steps,open_tracking,unsub_link,plain_text,copy_links,copy_sites) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        (c["id"], W, opt(c.get("camp_name"), 200), opt(c.get("status")), opt(c.get("created_at")), count(c.get("lead_count")),
         count(c.get("lead_contacted_count")), count(c.get("sent_count")), count(c.get("replied_count")), count(c.get("bounced_count")),
         count(c.get("positive_reply_count")), None if c.get("is_esp_match") is None else flag(c.get("is_esp_match")),
         opt(c.get("last_lead_sent")), count(c.get("sequence_steps")), *copy_facts(c)) for c in camps])
    host = {}
    for x in accounts:
        e = clean(x.get("email"), 254).lower()
        if not e:
            continue
        host[e] = HOST.get(clean(x.get("provider"), 40), "unknown")
        pl = part(x, "payload")
        hs = part(part(pl, "analytics"), "health_scores")
        names = sorted({got["tags"].get(clean(t, 64)) or "" for t in (pl.get("tags") if isinstance(pl.get("tags"), list) else [])} - {""})
        db.execute("INSERT OR REPLACE INTO mailboxes(email,workspace_id,id,domain,host,status,warmup_status,daily_limit,created_at,warmup_started,"
                   "updated_at,warmup_limit,tags,health_overall,health_google,health_microsoft,health_other,tenant_bounces_7d) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (e, W, opt(x.get("id"), 64), e.split("@")[-1], host[e], opt(x.get("status")), opt(x.get("warmup_status")), count(pl.get("daily_limit")),
                    clean(x.get("timestamp_created"), 40), opt(x.get("warmup_enb_dt")), opt(x.get("timestamp_updated")), count(part(pl, "warmup").get("limit")),
                    json.dumps(names), score(hs.get("7d_overall_warmup_health")), score(hs.get("7d_google_warmup_health")),
                    score(hs.get("7d_microsoft_warmup_health")), score(hs.get("7d_other_warmup_health")), count(hs.get("7d_tenant_threshold_bounces"))))
    labels = {}
    for x in dicts(got["labels"]):
        k = clean(x.get("key"), 80)
        if k:
            labels[k] = (clean(x.get("name"), 80) or k, clean(x.get("sentiment"), 20).upper())
    sentiment = {k: s for k, (_, s) in labels.items()}
    insert(db, "labels", [(W, k, name, s) for k, (name, s) in labels.items()])
    insert(db, "inbox", got["inbox"])
    if got["stats"]:
        db.execute("DELETE FROM mailbox_days WHERE workspace_id=? AND day>=?", (W, min(r[2] for r in got["stats"])))
        insert(db, "mailbox_days", got["stats"])
    # who sent an automatic reply, and when each lead's first real reply came in, from every message kept so far
    marks = ",".join("?" * len(AUTO))
    auto = {r[0] for r in db.execute(f"SELECT DISTINCT lead FROM inbox WHERE workspace_id=? AND label IN ({marks})", (W, *AUTO))}
    first_in = {(r[0], r[1]): r[2] for r in db.execute(
        f"SELECT campaign_id, lead, min(at) FROM inbox WHERE workspace_id=? AND label NOT IN ({marks}) AND at<>'' GROUP BY 1, 2", (W, *AUTO))}
    rows = lead_rows(W, camps, host, got["leads"], auto, first_in, sentiment)
    insert(db, "leads", rows, "INSERT")
    # the first-email date is fixed the first time a lead is seen as emailed
    db.execute("INSERT OR IGNORE INTO lead_first_contact(workspace_id, campaign_id, email, first_contact_at, exact, recorded_on) "
               "SELECT workspace_id, campaign_id, email, min(first_sent_at), min(first_sent_exact), ? "
               "FROM leads WHERE workspace_id=? AND contacted=1 AND first_sent_at<>'' GROUP BY 1, 2, 3", (NOW.strftime("%Y-%m-%d"), W))
    emailed = sum(1 for r in rows if r[16])
    print(f"  {ws['name']}: {len(camps)} campaigns, {len(accounts):,} mailboxes, {len(rows):,} leads ({emailed:,} emailed), "
          f"{len(got['inbox']):,} {'inbox messages' if everything else 'new inbox messages'}", flush=True)
    return len(rows)


def workspaces():
    """The workspaces this key can see, as [{"_id", "name"}]. One that came without a name is named after its id."""
    d = get("/authenticate")
    out = []
    for w in dicts(d.get("workspaces") if isinstance(d, dict) else None):
        wid = clean(w.get("_id"), 64)
        if wid:
            out.append({"_id": wid, "name": clean(w.get("name"), 120) or f"Workspace {wid[-6:]}"})
    return out


def main():
    global KEY
    plain_output()
    from_file = load_env()
    KEY = os.environ.get("PLUSVIBE_API_KEY", "").strip()
    if not KEY:
        sys.exit(NO_KEY)
    if not re.fullmatch(r"[\x21-\x7e]+", KEY):
        sys.exit(ODD_KEY)
    everything = "--full-inbox" in sys.argv
    only = [a for a in sys.argv[1:] if not a.startswith("--")]
    print(f"Reading PlusVibe with the key from {'.env in this folder' if 'PLUSVIBE_API_KEY' in from_file else 'the environment'}. Nothing in PlusVibe is changed.", flush=True)
    try:
        wss = workspaces()
        if only:
            missing = [n for n in only if n not in {w["name"] for w in wss}]
            if missing:
                raise Stop(f"No workspace named {', '.join(missing)}. This key can see: {', '.join(sorted(w['name'] for w in wss))}.")
            wss = [w for w in wss if w["name"] in only]
        if not wss:
            raise Stop("This key cannot see any workspace.")
        print("Workspaces: " + ", ".join(w["name"] for w in wss), flush=True)
        db = connect()
        known = {w["_id"]: {r[0] for r in db.execute("SELECT id FROM inbox WHERE workspace_id=?", (w["_id"],))} for w in wss}
        with cf.ThreadPoolExecutor(3) as ex:
            results = list(ex.map(lambda w: pull(w, known[w["_id"]], everything), wss))
    except Stop as e:
        sys.exit(str(e))
    if PACE["refused"]:
        print(f"PlusVibe asked for a pause {PACE['refused']} times; every request went through in the end.", flush=True)
    try:
        total = sum(save(db, got, everything) for got in results)
        db.commit()                                          # everything at once: a run that stops before here changes nothing
    except BaseException:
        db.rollback()
        raise
    print(f"Done: {total:,} leads saved in {DB}")


if __name__ == "__main__":
    main()

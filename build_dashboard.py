"""Step 3. Look for patterns, raise flags, test each possible cause, and write the one document the page reads.

Run:  python3 build_dashboard.py

Reads out/deliverability.db, writes out/dashboard.json, and keeps a history of every flag in the database.
Nothing leaves this computer in this step.

Every flag and verdict is a fixed rule with a stated threshold, so the same data always gives the same answer.
The numbers most rules lean on are named just below. Every other threshold sits in the rule's own lines, under a
comment that states it, and skills/how-it-decides.md lists them all in plain words. Sentences that quote a threshold
to the reader are written out in words, here and in site/app.js, and do not change by themselves.
"""
import collections
import datetime
import json
import math
import os
import re
import sys

from common import DOC, connect, days, from_days, plain_output

TODAY = datetime.date.today()
NOW = datetime.datetime.now(datetime.timezone.utc)
SYSTEMS = ["Google", "Small hosts", "Microsoft 365", "Proofpoint", "Mimecast", "Barracuda", "Cisco", "Other gateways",
           "Outlook.com / Hotmail", "Yahoo / AOL", "Unknown"]
GATEWAYS = ["Proofpoint", "Mimecast", "Barracuda", "Cisco", "Other gateways"]
# PlusVibe's own name for the security gateway in front of a lead, used until check_domains.py has looked the domain up
PV_GATEWAY = {"PROOFPOINT": "Proofpoint", "MIMECAST": "Mimecast", "BARRACUDA": "Barracuda", "CISCO": "Cisco", "IRONPORT": "Cisco"}
AGES = ["Under 1 week", "1 to 2 weeks", "2 to 3 weeks", "3 to 4 weeks", "4 weeks or more"]
STAGES = ["First 2 days", "Days 3 to 7", "Days 8 to 14", "Day 15 on"]
REG_AGES = ["Under 3 months", "3 to 6 months", "6 to 12 months", "Over a year"]
RESTRICTED = "Sending mailbox restricted by Microsoft"
BLOCKED_CATS = {RESTRICTED, "Security gateway or company policy", "Sending domain blocklisted or poor reputation", "Rejected as spam"}
THROUGH = 0.6         # a receiving system is getting through when it replies at this share of Google's rate or more
FILTERED = 1 / 3      # ... and is not getting through when it replies at under this share and automatic replies are short as well
BEHIND = 0.5          # a sender is behind when it gets under this share of the replies the other senders predict for it
IN_LINE = 0.7         # ... and in line with them at this share or more
FRESH_DAYS = 4        # an email this new is too new to say whether it will be answered
WINDOW_WEEKS = 6      # the rules judge contacts first emailed in the last six weeks, so old results do not hide a change
MIN_WINDOW = 2000     # ... when those weeks hold this many contacts; with fewer, everything on record is judged
MIN_OTHERS = 100      # a sender is compared on an email of the sequence when the other senders sent it to this many contacts
MIN_EXPECTED = 5      # and only judged once the others predict this many replies for it
FDR = 0.05            # of the senders named as behind, about this share at most are there by chance
STEPS = 8             # emails of a sequence that are told apart; a ninth or later email counts with the eighth
# where a sender's counts for one cell sit: contacts, emails, people's replies, automatic replies, then per email of the sequence
GOT, ANSWERED, DEPTH, DEPTH_AUTO, CELL = 4, 4 + STEPS, 4 + 2 * STEPS, 4 + 3 * STEPS, 4 + 4 * STEPS
MULTI = False         # more than one workspace in the database; set in main()


# ---- small helpers --------------------------------------------------------------------------------------------
def pct(r, n, d=2):
    return "no sends" if not n else f"{100 * r / n:.{d}f}%"


def num(n):
    return f"{int(round(n)):,}"


def per1000(a, n):
    return "no sends" if not n else f"{1000 * a / n:.1f}"


def plural(n, one, many=None):
    return f"{num(n)} {one if n == 1 else (many or one + 's')}"


def table(cols, rows):
    return {"cols": cols, "rows": rows}


def wtable(cols, rows):
    """A table whose first column is the workspace. With one workspace the column says nothing, so it is dropped."""
    return table(cols, rows) if MULTI else table(cols[1:], [r[1:] for r in rows])


def prose(name):
    """A system's name inside a sentence."""
    return name.lower() if name in ("Small hosts", "Other gateways") else name


def name_list(items, word="and", most=3, other="other systems"):
    """['A', 'B', 'C', 'D', 'E'] -> 'A, B, C and 2 other systems'."""
    items = list(items)
    if not items:
        return ""
    if len(items) > most + 1:
        items = items[:most] + [f"{len(items) - most} {other}"]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {word} {items[-1]}"


def compact(rows, cols):
    return {"cols": cols, "rows": [[r.get(c) for c in cols] for r in rows]}


class Sum:
    """Running totals for a set of contacts."""
    __slots__ = ("n", "emails", "r", "r1", "pos", "auto", "bounce", "block", "inseq", "fresh", "fr")

    def __init__(self):
        self.n = self.emails = self.r = self.r1 = self.pos = self.auto = self.bounce = self.block = self.inseq = self.fresh = self.fr = 0

    def add(self, x):
        for k in self.__slots__:
            setattr(self, k, getattr(self, k) + (x.get(k) or 0))
        return self

    @property
    def rate(self):
        return self.r / self.n if self.n else 0.0


def total(rows, keep=lambda x: True):
    s = Sum()
    for x in rows:
        if keep(x):
            s.add(x)
    return s


def group(rows, key, keep=lambda x: True):
    out = collections.defaultdict(Sum)
    for x in rows:
        if keep(x):
            out[key(x)].add(x)
    return out


def p_two(r1, n1, r2, n2):
    """Two-sided p-value that two reply rates differ by chance."""
    if not n1 or not n2:
        return 1.0
    p = (r1 + r2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    return 1.0 if se == 0 else math.erfc(abs(r1 / n1 - r2 / n2) / se / math.sqrt(2))


def standardized(pairs, min_n=50):
    """Compare group A with group B inside matching strata (for example the same campaign).

    pairs: (a_replies, a_contacts, b_replies, b_contacts) per stratum. Returns observed A replies, the replies A
    would have had at B's rate in each stratum, their ratio, and a p-value. Comparing inside strata stops a
    campaign with unusual rates from skewing the answer.
    """
    O = E = V = 0.0
    an = bn = br = 0
    for ar, a_n, b_r, b_n in pairs:
        if a_n >= min_n and b_n >= min_n:
            e = a_n * b_r / b_n
            O += ar
            E += e
            V += e + a_n * a_n * b_r / (b_n * b_n)
            an += a_n
            bn += b_n
            br += b_r
    if E <= 0 or V <= 0:
        return {"O": O, "E": E, "ratio": None, "p": 1.0, "a_n": an, "b_n": bn, "b_r": br}
    return {"O": O, "E": E, "ratio": O / E, "p": math.erfc(abs(O - E) / math.sqrt(V) / math.sqrt(2)), "a_n": an, "b_n": bn, "b_r": br}


def poisson_tail(k, lam):
    """P(X >= k) for a Poisson count with mean lam."""
    if k <= 0:
        return 1.0
    term = s = math.exp(-lam)
    for i in range(1, int(k)):
        term *= lam / i
        s += term
    return max(0.0, 1 - s)


def lower_tail(k, mean, var):
    """P(X <= k) for a count with this mean and variance: the chance of seeing this few by luck alone.

    When the variance is about the mean the count is Poisson. When it is larger (the rate it is judged against is
    itself uncertain) a negative binomial with the same mean and variance is used, which is wider and so more cautious.
    """
    k = int(k)
    if mean <= 0:
        return 1.0
    logs, step = [], 0.0
    if var <= mean * 1.01:
        step = -mean
        for i in range(k + 1):
            if i:
                step += math.log(mean / i)
            logs.append(step)
    else:
        p = mean / var
        r = mean * p / (1 - p)
        step = r * math.log(p)
        for i in range(k + 1):
            if i:
                step += math.log((i - 1 + r) / i * (1 - p))
            logs.append(step)
    top = max(logs)
    return min(1.0, math.exp(top) * sum(math.exp(x - top) for x in logs))


def nice(d):
    """2026-12-03 -> Dec 3"""
    try:
        x = datetime.date.fromisoformat(str(d)[:10])
    except ValueError:
        return "an unknown date"
    return f"{x.strftime('%b')} {x.day}"


def week_label(w):
    d = datetime.date.fromisoformat(w)
    return f"week of {d.strftime('%b')} {d.day}"


def holiday(w):
    """The US holiday that falls in the week starting on this Monday, if any. Replies normally dip in those weeks.
    The page marks the same days on its charts: the list is repeated in holiday() in site/app.js, so change both."""
    for i in range(7):
        x = datetime.date.fromisoformat(w) + datetime.timedelta(i)
        if x.month == 11 and x.weekday() == 3 and 22 <= x.day <= 28:
            return "Thanksgiving"
        if (x.month == 12 and x.day in (24, 25, 31)) or (x.month == 1 and x.day == 1):
            return "the Christmas and New Year break"
        if (x.month == 7 and x.day == 4) or (x.month == 9 and x.weekday() == 0 and x.day <= 7) or (x.month == 5 and x.weekday() == 0 and x.day >= 25):
            return "a public holiday"
    return None


def local_day(iso, cache={}):
    """The calendar day of a PlusVibe time (always UTC) on this computer's clock, as YYYY-MM-DD. '' when there is none."""
    key = str(iso or "")[:16]
    d = cache.get(key)
    if d is None:
        try:
            if len(key) == 10:                                   # a date with no time is that day
                d = datetime.date.fromisoformat(key).isoformat()
            else:
                d = datetime.datetime(int(key[0:4]), int(key[5:7]), int(key[8:10]), int(key[11:13]), int(key[14:16]),
                                      tzinfo=datetime.timezone.utc).astimezone().date().isoformat()
        except (ValueError, OverflowError, OSError):             # not a time, or one this computer's clock cannot place
            d = ""
        cache[key] = d
    return d


def monday(day, cache={}):
    """The Monday of the week a day falls in."""
    w = cache.get(day)
    if w is None:
        try:
            d = datetime.date.fromisoformat(day)
            w = (d - datetime.timedelta(days=d.weekday())).isoformat()
        except ValueError:
            w = ""
        cache[day] = w
    return w


def stamp(d):
    """Days since 1970 -> 2026-12-08T19:47:49 (UTC), the form PlusVibe's times start with, so two can be compared as text."""
    return from_days(d, "%Y-%m-%dT%H:%M:%S")


# ---- read -------------------------------------------------------------------------------------------------------
def front_of(looked_up, gateway, label):
    """The mail system that receives for a lead: what "received by" means everywhere on the page.

    check_domains.py reads it from the recipient domain's public mail-server record. Until a domain has been looked
    up, PlusVibe's own two fields stand in: the security gateway it detected, then its Google / Microsoft / Other label.
    """
    if looked_up:
        return "Unknown" if looked_up == "No mail server" else looked_up
    if gateway:
        return PV_GATEWAY.get(gateway.upper(), "Other gateways")
    return {"Google": "Google", "Microsoft": "Microsoft 365", "Other": "Small hosts"}.get(label, "Unknown")


def domain_status(db):
    """For each sending domain: the latest known value of every check, and the first day of its current listing.

    A check that could not be made on a day is stored as NULL and does not replace an earlier answer.
    """
    st = {}
    fields = ("host", "first_mailbox_created", "spf", "dkim", "dmarc", "spamhaus", "surbl", "web_forward", "web_ip", "health_google", "health_microsoft")
    for row in db.execute("SELECT checked_on, domain, workspace_id, " + ", ".join(fields) + " FROM domain_checks ORDER BY checked_on"):
        day, d, W = row[:3]
        s = st.setdefault((W, d), dict({f: None for f in fields}, first_checked=day, sh_since=None, su_since=None))
        s["last_checked"] = day
        for f, v in zip(fields, row[3:]):
            if v is not None:
                s[f] = v
        for key, since in (("spamhaus", "sh_since"), ("surbl", "su_since")):
            v = row[3 + fields.index(key)]
            if v == 1 and s[since] is None:
                s[since] = day
            elif v == 0:
                s[since] = None
    return st


def listing_name(s):
    if not s or (s["spamhaus"] is None and s["surbl"] is None):
        return "Not checked"
    if s["spamhaus"] == 1:
        return "On Spamhaus"
    if s["surbl"] == 1:
        return "On SURBL only"
    return "Not listed" if s["spamhaus"] == 0 and s["surbl"] == 0 else "Not checked"


def age_bucket(created, first):
    """How long the sending mailbox had been connected (and warming) when the contact got its first email."""
    if created is None or first is None:
        return "Unknown"
    d = first - created
    return AGES[0] if d < 7 else AGES[1] if d < 14 else AGES[2] if d < 21 else AGES[3] if d < 28 else AGES[4]


def load(db):
    """Read the database once and count everything the rules and the page need."""
    D = {}
    wss = [{"id": i, "name": n or i, "pulled_at": p or ""} for i, n, p in db.execute("SELECT id, name, pulled_at FROM workspaces ORDER BY name, id")]
    seen = collections.Counter()
    for w in wss:                                            # two workspaces with one name are told apart
        seen[w["name"]] += 1
        if seen[w["name"]] > 1:
            w["name"] = f"{w['name']} ({seen[w['name']]})"
    D["workspaces"] = wss
    name = {w["id"]: w["name"] for w in wss}
    now = NOW.timestamp() / 86400
    pulled = {w["id"]: days(w["pulled_at"]) or now for w in wss}
    fresh_after = {W: stamp(t - FRESH_DAYS) for W, t in pulled.items()}

    D["campaigns"] = [
        {"id": r[0], "workspace": name.get(r[1], r[1]), "name": r[2] or r[0], "status": r[3] or "", "created": (r[4] or "")[:10], "matching": r[5],
         "steps": r[6], "last_sent": (r[7] or "")[:10], "leads": r[8] or 0, "open_tracking": r[9], "unsub_link": r[10], "plain_text": r[11],
         "copy_links": r[12], "copy_sites": r[13]}
        for r in db.execute("SELECT id, workspace_id, name, status, created_at, provider_matching, steps, last_lead_sent, lead_count, open_tracking, "
                            "unsub_link, plain_text, copy_links, copy_sites FROM campaigns ORDER BY created_at, id")]

    # mailboxes
    boxes, summary, problems = {}, collections.defaultdict(lambda: [0, 0, "", ""]), []
    health = collections.defaultdict(lambda: {"n": 0, "m": [], "g": [], "o": []})
    for W, email, domain, host, status, warm, limit, created, updated, tags, hg, hm, ho in db.execute(
            "SELECT workspace_id, email, domain, host, status, warmup_status, daily_limit, created_at, updated_at, tags, health_google, "
            "health_microsoft, health_other FROM mailboxes ORDER BY workspace_id, email"):
        ws, status, warm = name.get(W, W), status or "UNKNOWN", warm or "UNKNOWN"
        try:
            tg = [t for t in json.loads(tags or "[]") if isinstance(t, str) and t]
        except ValueError:
            tg = []
        boxes[(ws, email)] = {"domain": domain or "", "host": host or "unknown", "tags": tg, "status": status, "warmup": warm,
                              "created": days(created), "added": (created or "")[:10], "hm": hm}
        s = summary[(ws, host, status, warm)]
        s[0] += 1
        s[1] += limit or 0
        s[2] = min(s[2] or "9", (created or "9")[:10])
        s[3] = max(s[3], (created or "")[:10])
        h = health[(ws, host)]
        h["n"] += 1
        for k, v in (("m", hm), ("g", hg), ("o", ho)):
            if v is not None:
                h[k].append(v)
        if status != "ACTIVE" or warm != "ACTIVE":
            problems.append({"workspace": ws, "email": email, "host": host, "status": status, "warmup": warm, "added": (created or "")[:10], "changed": (updated or "")[:10]})
    D["boxes"] = boxes
    D["mailboxes"] = [{"workspace": k[0], "host": k[1], "status": k[2], "warmup": k[3], "n": v[0], "daily_limit": v[1],
                       "first_added": "" if v[2] == "9" else v[2], "last_added": v[3]} for k, v in sorted(summary.items())]
    D["mailbox_problems"] = sorted(problems, key=lambda m: (m["status"] == "ACTIVE", m["workspace"], m["email"]))[:600]
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None
    D["health"] = [{"workspace": k[0], "host": k[1], "mailboxes": h["n"], "scored": len(h["m"]), "scored_google": len(h["g"]),
                    "microsoft": avg(h["m"]), "google": avg(h["g"]), "other": avg(h["o"]),
                    "low_microsoft": sum(1 for v in h["m"] if v < 90), "low_google": sum(1 for v in h["g"] if v < 90)} for k, h in sorted(health.items())]

    # sending domains
    status = domain_status(db)
    listing = {k: listing_name(s) for k, s in status.items()}
    registered = {d: days(r) for d, r in db.execute("SELECT domain, registered FROM domain_facts WHERE registered IS NOT NULL")}
    reg_text = dict(db.execute("SELECT domain, registered FROM domain_facts"))
    last_check = max((s["last_checked"] for s in status.values()), default="")
    # every domain that has a mailbox now, with what check_domains.py has found out about it so far (nothing, before its first run)
    per_domain = collections.defaultdict(lambda: [0, 0, "", "9"])       # mailboxes, not active, host, first one added
    for (ws, email), b in boxes.items():
        p = per_domain[(ws, b["domain"])]
        p[0] += 1
        p[1] += b["status"] != "ACTIVE"
        p[2] = p[2] or b["host"]
        p[3] = min(p[3], b["added"] or "9")
    wid = {w["name"]: w["id"] for w in wss}
    unchecked = collections.defaultdict(lambda: None)
    D["domains"] = []
    for (ws, d), p in sorted(per_domain.items()):
        s = status.get((wid.get(ws, ws), d)) or unchecked
        if d:
            D["domains"].append({
                "workspace": ws, "domain": d, "host": s["host"] or p[2], "added": s["first_mailbox_created"] or ("" if p[3] == "9" else p[3]),
                "mailboxes": p[0], "down": p[1], "spf": s["spf"], "dkim": s["dkim"], "dmarc": s["dmarc"], "spamhaus": s["spamhaus"], "surbl": s["surbl"],
                "sh_since": s["sh_since"], "su_since": s["su_since"], "first_checked": s["first_checked"], "forward": s["web_forward"], "web_ip": s["web_ip"],
                "hg": s["health_google"], "hm": s["health_microsoft"], "registered": reg_text.get(d)})
    D["history"] = [{"date": r[0], "workspace": name.get(r[1], r[1]), "host": r[2], "domains": r[3], "sh_checked": r[4], "spamhaus": r[5] or 0, "su_checked": r[6], "surbl": r[7] or 0}
                    for r in db.execute("SELECT checked_on, workspace_id, host, count(*), count(spamhaus), sum(spamhaus), count(surbl), sum(surbl) "
                                        "FROM domain_checks GROUP BY 1, 2, 3 ORDER BY 1, 2, 3")]
    D["checked_on"] = last_check
    D["exact"] = dict(zip(("exact", "total"), db.execute("SELECT coalesce(sum(exact), 0), count(*) FROM lead_first_contact").fetchone()))

    # when each sending domain first sent campaign mail, as far as this data shows
    first_send = {(W, d): days(t) for W, d, t in db.execute(
        "SELECT l.workspace_id, l.sender_domain, min(coalesce(fc.first_contact_at, l.first_sent_at)) FROM leads l "
        "LEFT JOIN lead_first_contact fc ON fc.workspace_id = l.workspace_id AND fc.campaign_id = l.campaign_id AND fc.email = l.email "
        "WHERE l.contacted = 1 AND l.sender_domain <> '' AND coalesce(fc.first_contact_at, l.first_sent_at, '') <> '' GROUP BY 1, 2")}

    # one pass over the leads. The counts the rules use are kept twice: for everything on record, and for contacts first
    # emailed in the last six weeks. Which of the two the rules read is settled after the pass (see WINDOW_WEEKS).
    Z = lambda n: (lambda: [0] * n)
    book = lambda: {"labels": collections.Counter(), "dom_camp": collections.defaultdict(Z(3)), "health": collections.defaultdict(Z(3)),
                    "reg_age": collections.defaultdict(Z(2)), "sending_age": collections.defaultdict(Z(3)), "cells": collections.defaultdict(Z(CELL)),
                    "bounce_msgs": []}
    everything, window = book(), book()
    window_from = monday(local_day(stamp(max(pulled.values(), default=now) - 7 * WINDOW_WEEKS)))
    cube, unsent, day_rows = collections.defaultdict(Z(11)), collections.Counter(), collections.defaultdict(Z(2))
    steps, restricted, bounces, lead_host = collections.defaultdict(Z(4)), collections.defaultdict(lambda: [0, ""]), collections.Counter(), {}
    began = {}                                                   # campaign -> when it first emailed anyone, in days since 1970
    n_leads = 0
    for (W, cid, status_, paused, label, gateway, sm, sdom, sender, emails, last_sent, contacted, human, positive, auto, bounced, blocked,
         bmsg, bcat, replied_at, inseq, first, looked_up) in db.execute(
            "SELECT l.workspace_id, l.campaign_id, l.status, l.paused, l.recipient_host, l.gateway, l.sender_mailbox, l.sender_domain, l.sender_host, "
            "l.emails_sent, l.last_sent_at, l.contacted, l.human_reply, l.positive, l.auto_reply, l.bounced, l.blocked, l.bounce_msg, l.bounce_category, "
            "l.replied_at, l.in_sequence, coalesce(fc.first_contact_at, l.first_sent_at), rf.front FROM leads l "
            "LEFT JOIN lead_first_contact fc ON fc.workspace_id = l.workspace_id AND fc.campaign_id = l.campaign_id AND fc.email = l.email "
            "LEFT JOIN recipient_fronts rf ON rf.domain = l.domain"):
        n_leads += 1
        ws = name.get(W, W)
        front = front_of(looked_up, gateway, label)
        if not contacted:
            if status_ == "NOT_CONTACTED":
                unsent[(ws, cid, label, front, 1 if paused else 0)] += 1
            continue
        emails, human, positive, auto, bounced, blocked = emails or 0, human or 0, positive or 0, auto or 0, bounced or 0, blocked or 0
        week = monday(local_day(first))
        fresh = 1 if (last_sent or "")[:19] > fresh_after.get(W, "") else 0
        fr = 1 if human and fresh else 0
        lst = listing.get((W, sdom), "Not checked")
        box = boxes.get((ws, sm))
        t0 = days(first) if first else None
        if t0 is not None and t0 < began.get(cid, 1e9):
            began[cid] = t0
        age = age_bucket(box["created"] if box else None, t0)
        c = cube[(ws, cid, sender, front, week, lst, age)]
        for i, v in enumerate((1, emails, human, 1 if human and emails <= 1 else 0, positive, auto, bounced, blocked, inseq or 0, fresh, fr)):
            c[i] += v
        books = (everything, window) if week >= window_from else (everything,)
        if human and replied_at:
            d = day_rows[(ws, cid, sender, front, local_day(replied_at))]
            d[0] += 1
            d[1] += positive
        s = steps[(ws, cid, front, week, min(emails, 8))]
        s[0] += 1
        s[1] += human
        s[2] += fresh
        s[3] += fr
        if bounced:
            bounces[(ws, cid, sender, front, week, lst, bcat or "Other")] += 1
            if bcat == RESTRICTED:
                r = restricted[(ws, sm, sender)]
                r[0] += 1
                r[1] = max(r[1], (last_sent or "")[:10])
        hm = box["hm"] if box else None
        score = "No score" if hm is None else "99 to 100" if hm >= 99 else "95 to 99" if hm >= 95 else "Under 95"
        reg = registered.get(sdom)
        if reg is None or t0 is None:
            bucket = "Unknown"
        else:
            bucket = REG_AGES[0] if t0 - reg < 90 else REG_AGES[1] if t0 - reg < 180 else REG_AGES[2] if t0 - reg < 365 else REG_AGES[3]
        d0, stage = first_send.get((W, sdom)), None
        if sdom and t0 is not None and d0 is not None and t0 < pulled.get(W, now) - 14:       # two weeks to answer
            stage = STAGES[0] if t0 < d0 + 2 else STAGES[1] if t0 < d0 + 7 else STAGES[2] if t0 < d0 + 14 else STAGES[3]
        for B in books:
            B["labels"][(label, front)] += 1
            for key, row, vals in (("dom_camp", (ws, cid, sdom, sender, front), (1, human, blocked)), ("health", (score, front), (1, human, auto)),
                                   ("reg_age", (bucket, front), (1, human)),
                                   # for the sender comparison: emails old enough to have been answered, and the replies to them
                                   ("cells", (ws, cid, week, front, sm), (1, emails - fresh, human - fr, auto))):
                t = B[key][row]
                for i, v in enumerate(vals):
                    t[i] += v
            # the same cell, email by email: who got email k four days or more ago, who answered it, and automatic
            # replies by how many emails the contact has had (a lead that stopped on email k was sent emails 1 to k)
            k = min(emails, STEPS)
            if k:
                t = B["cells"][(ws, cid, week, front, sm)]
                for i in range(k - fresh):
                    t[GOT + i] += 1
                if human and not fresh:
                    t[ANSWERED + k - 1] += 1
                t[DEPTH + k - 1] += 1
                t[DEPTH_AUTO + k - 1] += auto
            if stage:
                t = B["sending_age"][(cid, sender, front, stage)]
                t[0] += 1
                t[1] += human
                t[2] += auto
            if bounced and bmsg:
                B["bounce_msgs"].append((bcat or "Other", bmsg))
        if sm:
            lead_host[(ws, sm)] = sender

    dim = ("workspace", "campaign_id", "sender", "front", "week", "listing", "age")
    meas = ("n", "emails", "r", "r1", "pos", "auto", "bounce", "block", "inseq", "fresh", "fr")
    D["cube"] = [dict(zip(dim + meas, k + tuple(v))) for k, v in cube.items()]
    D["unsent"] = [{"workspace": k[0], "campaign_id": k[1], "label": k[2], "front": k[3], "paused": k[4], "n": n} for k, n in unsent.items()]
    # the rules read the last six weeks when there is older sending as well and those weeks hold enough to judge
    recent = sum(v[0] for k, v in cube.items() if k[4] >= window_from)
    windowed = recent >= MIN_WINDOW and any(k[4] and k[4] < window_from for k in cube)
    B = window if windowed else everything
    D["window_from"] = window_from if windowed else ""
    D["rule_cube"] = [x for x in D["cube"] if x["week"] >= window_from] if windowed else D["cube"]
    D["labels"] = [{"label": k[0], "front": k[1], "n": n} for k, n in B["labels"].items()]
    D["days"] = [dict(zip(("workspace", "campaign_id", "sender", "front", "day", "r", "pos"), k + tuple(v))) for k, v in day_rows.items() if k[4]]
    D["steps"] = [dict(zip(("workspace", "campaign_id", "front", "week", "step", "n", "r", "fresh", "fr"), k + tuple(v))) for k, v in steps.items()]
    D["domain_campaign"] = [dict(zip(("workspace", "campaign_id", "domain", "sender", "front", "n", "r", "block"), k + tuple(v))) for k, v in B["dom_camp"].items()]
    D["restricted"] = sorted(({"workspace": k[0], "mailbox": k[1], "host": k[2], "n": v[0], "last_seen": v[1]} for k, v in restricted.items()), key=lambda r: -r["n"])
    D["bounces"] = [dict(zip(("workspace", "campaign_id", "sender", "front", "week", "listing", "category", "n"), k + (n,))) for k, n in bounces.items()]
    D["rule_bounces"] = [b for b in D["bounces"] if b["week"] >= window_from] if windowed else D["bounces"]
    D["bounce_msgs"], D["all_bounce_msgs"] = B["bounce_msgs"], everything["bounce_msgs"]
    D["health_buckets"], D["reg_age"], D["sending_age"] = B["health"], B["reg_age"], B["sending_age"]
    D["cells"], D["lead_host"], D["n_leads"] = B["cells"], lead_host, n_leads
    # a campaign that began under a week before the data was read
    D["young"] = {cid for cid, t in began.items() if t > max(pulled.values(), default=now) - 7}
    return D


def load_filtered(D, filtered):
    """The counts that need to know which receiving systems are not letting mail through."""
    f = set(filtered)
    hb = collections.defaultdict(lambda: [0, 0, 0])
    for (bucket, front), v in D["health_buckets"].items():
        if front in f:
            for i in range(3):
                hb[bucket][i] += v[i]
    D["health_buckets"] = {b: {"n": v[0], "r": v[1], "auto": v[2]} for b, v in hb.items()}
    reg = collections.defaultdict(lambda: {"ms_n": 0, "ms_r": 0, "gg_n": 0, "gg_r": 0})
    for (bucket, front), v in D["reg_age"].items():
        side = "ms" if front in f else "gg" if front == "Google" else None
        if side:
            reg[bucket][side + "_n"] += v[0]
            reg[bucket][side + "_r"] += v[1]
    D["reg_age"] = dict(reg)
    D["sending_age"] = [{"campaign_id": k[0], "sender": k[1], "front": k[2], "bucket": k[3], "n": v[0], "r": v[1], "a": v[2]}
                        for k, v in D["sending_age"].items() if k[2] in f]
    # each sending domain's results into Google and into those systems
    perf = collections.defaultdict(collections.Counter)
    for x in D["domain_campaign"]:
        p = perf[(x["workspace"], x["domain"])]
        p["n"] += x["n"]
        p["block"] += x["block"]
        if x["front"] == "Google":
            p["g_n"] += x["n"]
            p["g_r"] += x["r"]
        elif x["front"] in f:
            p["f_n"] += x["n"]
            p["f_r"] += x["r"]
    for d in D["domains"]:
        p = perf.get((d["workspace"], d["domain"]), {})
        for k in ("n", "g_n", "g_r", "f_n", "f_r", "block"):
            d[k] = p.get(k, 0)


def judge_systems(cube):
    """Every receiving system with its totals and a verdict against Google.

    Two signals are read together. People's replies say whether mail is seen and wanted. Automatic replies (out of office and
    the like) only come back from mail that was delivered to a mailbox, whoever the offer is for.
    Rule, with 500 or more contacts on both sides:
      replies at 60% or more of Google's rate                        "through"     getting through
      replies under 60%, automatic replies at 60% or more            "unanswered"  arriving, few replies: look at the audience, not the mailboxes
      replies under 60%, automatic replies under 60% as well         "weak", or "filtered" (not getting through) when replies are under a third
    Under 500 contacts: "few" (too few to judge). When Google recipients have sent fewer than five automatic replies the second
    signal is not available and replies decide alone.
    """
    by = group(cube, lambda x: x["front"])
    G = by["Google"]
    out = []
    for name in SYSTEMS:
        v = by[name]
        if name == "Unknown" or v.n < 500 or G.n < 500 or not G.r:
            verdict = "few"
        elif name == "Google" or v.rate >= THROUGH * G.rate:
            verdict = "through"
        elif G.auto >= 5 and v.auto / v.n >= THROUGH * G.auto / G.n:
            verdict = "unanswered"
        else:
            verdict = "filtered" if v.rate < FILTERED * G.rate else "weak"
        out.append({"name": name, "verdict": verdict, "n": v.n, "emails": v.emails, "r": v.r, "auto": v.auto, "block": v.block})
    return out


def filtered_phrase(filtered):
    """How to name the systems that are not letting mail through, inside a sentence."""
    if "Microsoft 365" in filtered and sum(1 for s in filtered if s in GATEWAYS) >= 3:
        return "Microsoft 365 and the security gateways"
    return name_list([prose(s) for s in filtered])


# ---- every sender against the others ----------------------------------------------------------------------------
def judge_senders(D):
    """Compare each mailbox, sending domain and PlusVibe tag with the other senders that emailed the same kind of contact.

    A cell is one campaign, one week of first emails and one receiving system. Inside a cell every sender had the same
    copy, the same kind of recipient and the same days, so what is left is the sender. Senders in a cell can still be at
    different points of the sequence (one sent only the first email, another all three), and a first email draws more
    replies than a follow-up, so the comparison is made email by email:

    - People's replies: for each email of the sequence, the sender's contacts who got that email (four days ago or more)
      times the share of the other senders' contacts who answered that same email. An email counts when the others sent
      it to MIN_OTHERS contacts or more in the cell.
    - Automatic replies: PlusVibe does not say which email an automatic reply answered, so contacts are compared with the
      other senders' contacts who have had the same number of emails, again when there are MIN_OTHERS or more of them.

    Added up over cells that gives replies seen against replies expected: people's, automatic, and the two together.

    Rule: a sender is "behind" when the others predict MIN_EXPECTED replies or more for it (people's and automatic
    together), it got under half of them, and so few would be rare by luck. "Rare" is settled across all senders of the
    same kind at once (Benjamini-Hochberg, FDR), so that looking at a thousand mailboxes does not turn up fifty by chance.
    It is "falling" when it is behind in the last three weeks of first emails and got 70% or more of its expected replies
    in the weeks before. "ok" is 70% or more of expected, "few" is too little sending to judge, "alone" means no other
    sender emailed the same campaigns in the same weeks (so there is nothing to compare with), anything else is "unclear".
    Each kind of reply is then read on its own ("low" or "ok"): both low points at spam, only people's low does not.
    """
    cells, boxes = D["cells"], D["boxes"]
    tot = collections.defaultdict(lambda: [0] * CELL)
    for (ws, cid, week, front, sm), v in cells.items():
        t = tot[(ws, cid, week, front)]
        for i in range(CELL):
            t[i] += v[i]
    recent_from = (TODAY - datetime.timedelta(days=TODAY.weekday() + 14)).isoformat()
    domain_of = lambda ws, sm: (boxes.get((ws, sm)) or {}).get("domain") or sm.split("@")[-1]
    read = lambda o, x, v: "low" if x >= MIN_EXPECTED and o < BEHIND * x and lower_tail(o, x, v) < 0.05 else "ok" if x >= MIN_EXPECTED and o >= IN_LINE * x else ""

    def against_others(own, T, seen_at, asked_at):
        """Seen, expected, variance and how many were compared, summed over the emails (or depths) the others cover."""
        seen = asked = 0
        x = var = 0.0
        for i in range(STEPS):
            a, b = own[asked_at + i], T[asked_at + i] - own[asked_at + i]
            if a and b >= MIN_OTHERS:
                rate = (T[seen_at + i] - own[seen_at + i]) / b
                seen += own[seen_at + i]
                asked += a
                x += a * rate
                var += a * rate + a * a * rate / b           # luck in the sender's own count, and in the others' rate
        return seen, x, var, asked

    out = []
    for level in ("tag", "domain", "mailbox"):
        units = collections.defaultdict(lambda: collections.defaultdict(lambda: [0] * CELL))
        hosts = collections.defaultdict(set)
        for (ws, cid, week, front, sm), v in cells.items():
            if not sm or not week:
                continue
            names = [sm] if level == "mailbox" else [domain_of(ws, sm)] if level == "domain" else (boxes.get((ws, sm)) or {}).get("tags") or []
            for u in names:
                c = units[(ws, u)][(cid, week, front)]
                for i in range(CELL):
                    c[i] += v[i]
                hosts[(ws, u)].add(D["lead_host"].get((ws, sm), "unknown"))
        rows = []
        for (ws, u), mine in units.items():
            # per part: people's replies seen, expected, variance; then the same three for automatic replies
            w = {part: [0, 0.0, 0.0, 0, 0.0, 0.0] for part in ("all", "recent", "earlier")}
            n = e = 0
            for (cid, week, front), own in mine.items():
                T = tot[(ws, cid, week, front)]
                ur, xh, vh, emails = against_others(own, T, ANSWERED, GOT)
                ua, xa, va, contacts = against_others(own, T, DEPTH_AUTO, DEPTH)
                if not emails and not contacts:
                    continue
                for k in ("all", "recent" if week >= recent_from else "earlier"):
                    for i, v in enumerate((ur, xh, vh, ua, xa, va)):
                        w[k][i] += v
                n += own[0]
                e += emails
            h = hosts[(ws, u)]
            rows.append({"level": level, "workspace": ws, "unit": u, "host": next(iter(h)) if len(h) == 1 else "Mixed", "n": n, "e": e, "w": w})
        both = lambda q: (q[0] + q[3], q[1] + q[4], q[2] + q[5])       # people's and automatic replies together
        for part in ("all", "recent"):
            tested = [r for r in rows if both(r["w"][part])[1] >= MIN_EXPECTED]
            for r in tested:
                r["p_" + part] = lower_tail(*both(r["w"][part]))
            ranked = sorted(tested, key=lambda r: r["p_" + part])
            cut = max((i for i, r in enumerate(ranked, 1) if r["p_" + part] <= FDR * i / len(ranked)), default=0)
            for i, r in enumerate(ranked, 1):
                o, x, _ = both(r["w"][part])
                r["low_" + part] = i <= cut and o < BEHIND * x
        for r in rows:
            a, rc, ea = r["w"]["all"], r["w"]["recent"], r["w"]["earlier"]
            (ao, ax, _), (ro, rx, _), (eo, ex, _) = both(a), both(rc), both(ea)
            if r.get("low_recent") and ex >= MIN_EXPECTED and eo >= IN_LINE * ex:
                status = "falling"
            elif r.get("low_all") or r.get("low_recent"):
                status = "behind"
            elif not r["n"]:
                status = "alone"
            elif ax < MIN_EXPECTED:
                status = "few"
            else:
                status = "ok" if ao >= IN_LINE * ax else "unclear"
            j = rc if status == "falling" else a                 # each kind of reply over the same weeks the verdict rests on
            out.append({"level": level, "workspace": r["workspace"], "unit": r["unit"], "host": r["host"], "n": r["n"], "e": r["e"],
                        "o": ao, "x": round(ax, 1), "ho": a[0], "hx": round(a[1], 1), "ao": a[3], "ax": round(a[4], 1),
                        "ro": ro, "rx": round(rx, 1), "eo": eo, "ex": round(ex, 1), "status": status,
                        "human": read(j[0], j[1], j[2]), "auto": read(j[3], j[4], j[5])})
    return out


def sender_counts(db, D):
    """PlusVibe's own count for every mailbox: emails sent, replies a person wrote, automatic replies and bounces,
    added up by week (weeks start on Monday; PlusVibe's days are UTC days) and for the last 7, 14, 30 and 90 days.
    This is the lesson's graph: each sender's reply rate over time, total, human and automatic."""
    name = {w["id"]: w["name"] for w in D["workspaces"]}
    last = db.execute("SELECT max(day) FROM mailbox_days WHERE day GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'").fetchone()[0]
    try:
        end = datetime.date.fromisoformat(last or "")
    except ValueError:
        return None
    start = (end - datetime.timedelta(days=90)).isoformat()
    spans = (7, 14, 30, 90)
    index, rows, weekly, weeks = {}, [], collections.defaultdict(lambda: [0, 0, 0, 0]), set()

    def slot(ws, email):
        i = index.get((ws, email))
        if i is None:
            b = D["boxes"].get((ws, email))
            i = index[(ws, email)] = len(rows)
            rows.append([ws, email, (b["domain"] if b else "") or email.split("@")[-1], b["host"] if b else D["lead_host"].get((ws, email), "unknown"),
                         b["tags"] if b else [], b["status"] if b else "REMOVED", b["warmup"] if b else "", b["added"] if b else ""] + [0] * 16)
        return i

    for (ws, email) in D["boxes"]:
        slot(ws, email)
    for W, email, day, sent, replies, auto, bnc in db.execute("SELECT workspace_id, email, day, sent, replies, auto_replies, bounces FROM mailbox_days WHERE day > ? ORDER BY day", (start,)):
        i = slot(name.get(W, W), email)
        v = (sent or 0, replies or 0, auto or 0, bnc or 0)
        wk = monday(day)
        if not wk:                                               # not a date: left out
            continue
        weeks.add(wk)
        w = weekly[(i, wk)]
        ago = (end - datetime.date.fromisoformat(day)).days
        for j in range(4):
            w[j] += v[j]
            for s, span in enumerate(spans):
                if ago < span:
                    rows[i][8 + 4 * s + j] += v[j]
    weeks = sorted(weeks)
    at = {w: i for i, w in enumerate(weeks)}
    cols = ["workspace", "email", "domain", "host", "tags", "status", "warmup", "added"] + [f"{k}{s}" for s in spans for k in ("s", "r", "a", "b")]
    return {"as_of": last, "weeks": weeks, "mailboxes": table(cols, rows),
            "weekly": table(["m", "w", "s", "r", "a", "b"], [[i, at[wk]] + v for (i, wk), v in sorted(weekly.items())])}


# ---- what blocklisted domains have in common --------------------------------------------------------------------
def month_name(ym):
    return datetime.date(int(ym[:4]), int(ym[5:7]), 1).strftime("%B %Y")


def website_trait(d):
    f = d["forward"]
    if f is None:
        return None
    return {"itself": "show their own web page", "human check": "put a human check in front of their website", "no website": "have no website"}.get(f, f"forward their website to {f}")


# Each trait reads one sending domain and returns a phrase that completes "domains that ...", or None when unknown.
TRAITS = [
    ("activity", lambda d: f"are {d['host']}-hosted and {'have sent campaign email' if d['n'] else 'have only warmed up'}"),
    ("website", website_trait),
    ("server", lambda d: f"sit on the web server {d['web_ip']}" if d.get("web_ip") else None),
    ("registered", lambda d: f"were registered in {month_name(d['registered'])}" if d.get("registered") else None),
]


def shared_traits(doms, key, scope):
    """Traits that separate domains listed on a blocklist (key = 'spamhaus' or 'surbl') from the rest, strongest first.

    Rule: the trait covers at least 15 domains and leaves at least 15 others, its domains are listed at a rate
    at least 30 points above the rest, and the gap is at least 5 standard errors (far beyond chance).
    """
    known = [d for d in doms if d[key] is not None]
    found = []
    if len(known) < 30:
        return found
    for kind, trait in TRAITS:
        groups = collections.defaultdict(lambda: [0, 0])
        for d in known:
            v = trait(d)
            if v is not None:
                groups[v][0] += d[key]
                groups[v][1] += 1
        tot_l, tot_n = sum(g[0] for g in groups.values()), sum(g[1] for g in groups.values())
        for v, (a, b) in groups.items():
            c, e = tot_l - a, tot_n - b
            if b < 15 or e < 15 or a / b - c / e < 0.3:
                continue
            pool = tot_l / tot_n
            se = math.sqrt(pool * (1 - pool) * (1 / b + 1 / e))
            z = (a / b - c / e) / se if se else 0
            if z >= 5:
                found.append({"z": z, "kind": kind, "trait": v, "in": (a, b), "out": (c, e), "scope": scope})
    return sorted(found, key=lambda f: -f["z"])


def listing_pattern(doms, key):
    """The strongest shared trait across everything and inside each workspace, as (headline finding, twin, table)."""
    everything = "All workspaces" if MULTI else "All sending domains"
    scopes = [(everything, doms)] + ([(c, [d for d in doms if d["workspace"] == c]) for c in sorted({d["workspace"] for d in doms})] if MULTI else [])
    per_scope = [(name, shared_traits(ds, key, name)) for name, ds in scopes]
    best = max((f[0] for _, f in per_scope if f), key=lambda f: f["z"], default=None)
    if not best:
        return None, None, None
    same = next(f for name, f in per_scope if name == best["scope"])
    # a second trait of another kind covering the same domains cannot be told apart from the first
    twin = next((f for f in same[1:] if f["kind"] != best["kind"] and f["in"] == best["in"]), None)
    rows = [[name, "Domains that " + f[0]["trait"], f"{f[0]['in'][0]} of {f[0]['in'][1]}", f"{f[0]['out'][0]} of {f[0]['out'][1]}"]
            for name, f in sorted(per_scope, key=lambda nf: -(nf[1][0]["z"] if nf[1] else 0)) if f][:8]
    return best, twin, table(["Where", "What the listed domains share", "Listed among those", "Listed among the rest"], rows)


TEST_IT = "change that on 10 of these domains, ask {name} to remove them, and see whether they stay off the list while 10 untouched ones stay on."
PATTERN_ACTION = {
    "website": "This is a pattern, not proof. To test it, " + TEST_IT,
    "server": "This is a pattern, not proof. To test it, move 10 of these domains to another web server, ask {name} to remove them, and see whether "
              "they stay off the list while 10 untouched ones stay on.",
    "registered": "Find what was different about that batch (registrar, setup, when warm-up started) before buying more like it.",
    "activity": "Plan for it: have replacement domains warming before this kind of domain is due to be listed.",
}
NO_ACTION = "No action yet. This needs action if listed domains fall under 70% of the replies unlisted ones get."


# ---- flags ------------------------------------------------------------------------------------------------------
def step_table(rows):
    """{email number k: (replies to email k, contacts who got email k and have had time to answer it)}.

    A lead that stopped on email e was sent emails 1 to e and answered none before e. So the contacts who got email k are those
    who stopped on a later email, plus those who stopped on k, less the ones whose email k is under four days old. Replies to
    an email that new are left out as well, so quick answers are not counted against a group that excludes the slow ones.
    """
    by = collections.defaultdict(lambda: [0, 0, 0, 0])
    for x in rows:
        b = by[x["step"]]
        b[0] += x["n"]
        b[1] += x["r"]
        b[2] += x["fresh"]
        b[3] += x["fr"]
    return {k: (by[k][1] - by[k][3], sum(v[0] for e, v in by.items() if e > k) + by[k][0] - by[k][2]) for k in range(1, max(by, default=0) + 1)}


def build_flags(D, systems, senders):
    """Every flag has: title (what to do when it needs action, what is happening when it is one to watch), why (one sentence with
    the number that matters), detail and action (the full account), and rank (the order within its severity, lowest first).
    The flag with role "headline" is the state of delivery itself; the page leads with it instead of listing it."""
    cube, camps = D["rule_cube"], {c["id"]: c for c in D["campaigns"]}
    flags = []
    cap = lambda t: t[:1].upper() + t[1:]
    since = f" Counted on contacts first emailed since {nice(D['window_from'])}." if D["window_from"] else ""

    def flag(key, severity, rank, title, why, detail, action, breakdown=None, workspaces=None, impact=0, role=None):
        flags.append({"key": key, "rule": key.split(":")[0], "severity": severity, "rank": rank, "role": role, "title": title, "why": why,
                      "detail": detail, "action": action, "breakdown": breakdown, "workspaces": sorted(set(workspaces or [])), "impact": impact})

    filtered = [s["name"] for s in sorted(systems, key=lambda s: -s["n"]) if s["verdict"] == "filtered"]
    is_gg = lambda x: x["front"] == "Google"
    is_f = lambda x: x["front"] in filtered
    is_open = lambda x: x["front"] not in filtered and x["front"] != "Unknown"     # where mail can arrive, as far as the data shows
    behind_open = "recipients behind the systems that let mail through" if filtered else "recipients"
    gg, fl = group(cube, lambda x: x["workspace"], is_gg), group(cube, lambda x: x["workspace"], is_f)
    G, F = total(cube, is_gg), total(cube, is_f)
    names = [c["name"] for c in D["workspaces"]]
    top = lambda rows, n=3: ", ".join(rows[:n]) + (f" and {len(rows) - n} more" if len(rows) > n else "")
    at = lambda ws: f" at {ws}" if MULTI else ""
    lead_in = lambda ws: f"{ws}: " if MULTI else ""

    # 1. Systems that are not letting mail through. Rule: see judge_systems.
    if filtered:
        judged = [c for c in names if gg[c].n >= 500 and fl[c].n >= 500]
        failing = [c for c in judged if fl[c].rate < FILTERED * gg[c].rate]
        verdict = {"through": "Getting through", "weak": "Weak", "filtered": "Not getting through", "unanswered": "Arriving, few replies", "few": "Too few to judge"}
        flag("not_getting_through", "act", 0,
             f"Mail is not getting through to {name_list([prose(s) for s in filtered], 'or')}",
             f"{pct(F.r, F.n)} of contacts behind these systems reply, against {pct(G.r, G.n)} behind Google.",
             f"{num(F.r)} replies from {num(F.n)} contacts, against {num(G.r)} from {num(G.n)} behind Google. Automatic replies, which only come "
             f"back from mail that was delivered to a mailbox, run {per1000(F.auto, F.n)} per 1,000 contacts against {per1000(G.auto, G.n)}."
             + (f" {len(failing)} of {plural(len(judged), 'workspace')} with enough sending show the same gap." if MULTI else "") + since,
             "Hold the leads behind these systems until a test inbox shows a way in. "
             "The Diagnosis page lists what your data rules out and what is still open.",
             table(["Received by", "Contacts", "Reply rate", "Automatic replies per 1,000", "Blocked", "Verdict"],
                   [[s["name"], s["n"], pct(s["r"], s["n"]), per1000(s["auto"], s["n"]), pct(s["block"], s["n"], 1), verdict[s["verdict"]]]
                    for s in sorted(systems, key=lambda s: -s["n"]) if s["n"]]),
             failing, impact=F.n, role="headline")

    # 1b. Systems where the mail arrives and few people answer. Rule: see judge_systems ("unanswered").
    quiet = [s["name"] for s in sorted(systems, key=lambda s: -s["n"]) if s["verdict"] == "unanswered"]
    if quiet:
        U = total(cube, lambda x: x["front"] in quiet)
        flag("few_replies", "watch", 52,
             f"Mail reaches {name_list([prose(s) for s in quiet])}, but few people there reply",
             f"{pct(U.r, U.n)} reply, against {pct(G.r, G.n)} behind Google, while automatic replies come back at {per1000(U.auto, U.n)} per 1,000 "
             f"contacts against {per1000(G.auto, G.n)}.",
             "An automatic reply only comes back from mail that was delivered to a mailbox, so this mail is arriving. What is low is people answering it."
             + (f" Part of it never arrives: {pct(U.block, U.n, 1)} of these contacts refused the mail outright." if U.n and U.block / U.n >= 0.05 else "") + since,
             "Look at who these contacts are (company size, role) and what the email offers them before changing mailboxes. "
             "Results, Over time, split by Received by, shows each system.",
             table(["Received by", "Contacts", "Reply rate", "Automatic replies per 1,000", "Blocked"],
                   [[s["name"], s["n"], pct(s["r"], s["n"]), per1000(s["auto"], s["n"]), pct(s["block"], s["n"], 1)] for s in systems if s["name"] in quiet]),
             impact=U.n)

    # 2. Leads queued for those systems in running campaigns. Rule: any. A lead paused one by one is not queued.
    #    Two kinds of campaign are left out, and the text says so. One whose own contacts behind those systems reply at 60% or
    #    more of the Google rate (200 or more contacts) is getting through. One that began under a week ago and has fewer than
    #    200 contacts behind those systems whose emails are four days old or more is too new to judge.
    cf_ = group(cube, lambda x: x["campaign_id"], is_f)
    works = {cid for cid, v in cf_.items() if v.n >= 200 and G.n and v.rate >= THROUGH * G.rate}
    young = {cid for cid in D["young"] if cf_[cid].n - cf_[cid].fresh < 200} - works
    q_active, q_label, q_system, held, fine, q_new = collections.Counter(), collections.Counter(), collections.Counter(), 0, 0, collections.Counter()
    for u in D["unsent"]:
        if u["front"] in filtered:
            if camps.get(u["campaign_id"], {}).get("status") != "ACTIVE" or u["paused"]:
                held += u["n"]
            elif u["campaign_id"] in works:
                fine += u["n"]
            elif u["campaign_id"] in young:
                q_new[(u["workspace"], u["campaign_id"])] += u["n"]
            else:
                q_active[u["workspace"]] += u["n"]
                q_label[u["label"]] += u["n"]
                q_system[u["front"]] += u["n"]
    Q, unripe = sum(q_active.values()), sum(q_new.values())
    if Q:
        rate_f = lambda c: fl[c].rate if fl[c].n >= 500 else F.rate
        rate_g = lambda c: gg[c].rate if gg[c].n >= 500 else G.rate
        now, could = sum(q_active[c] * rate_f(c) for c in q_active), sum(q_active[c] * rate_g(c) for c in q_active)
        labels = name_list([f"{num(n)} {l}" for l, n in q_label.most_common() if n and l in ("Microsoft", "Other", "Google")])
        flag("queue", "act", 10,
             f"Hold the {num(Q)} leads queued for {filtered_phrase(filtered)}",
             f"Sent now they would bring about {num(now)} replies. At the rate Google recipients reply, about {num(could)}.",
             f"They sit unsent in running campaigns, headed for {name_list([f'{prose(s)} ({num(n)})' for s, n in q_system.most_common()], most=6)}."
             + (f" PlusVibe labels {labels}; its label shows the mailbox behind, not the gateway in front." if labels else "")
             + (f" Another {num(fine)} are queued in campaigns that are getting through to these systems, and are left out." if fine else "")
             + (f" Another {num(unripe)} are queued in campaigns that began under a week ago, too new to judge. If they send from the same "
                "mailboxes as the campaigns above, expect the same result and hold them too. If one is a test of a new setup, let it run." if unripe else "")
             + (f" Another {num(held)} are paused or sit in campaigns that are not running." if held else ""),
             "Pause these leads or move them to a holding campaign until a test shows a way into these systems. "
             "Nothing is lost by waiting; each one sent now is used up.",
             wtable(["Workspace", "Queued in running campaigns", "Replies expected now", "Replies at the Google rate"],
                    [[c, q_active[c], round(q_active[c] * rate_f(c)), round(q_active[c] * rate_g(c))] for c, _ in q_active.most_common()]),
             list(q_active), impact=Q)
    elif unripe:
        # 2b. Nothing to hold, but a campaign under a week old is sending to those systems. Worth watching, not yet a verdict.
        k = len(q_new)
        flag("queue_new", "watch", 54,
             f"{plural(unripe, 'lead is', 'leads are')} queued for {filtered_phrase(filtered)} in {'a campaign' if k == 1 else 'campaigns'} too new to judge",
             f"{'It' if k == 1 else 'They'} began under a week ago, and your other mail to these systems is not getting through.",
             f"{'This campaign has' if k == 1 else 'These campaigns have'} fewer than 200 contacts behind these systems whose emails are four days old or more, "
             f"so {'its' if k == 1 else 'their'} own result cannot be read yet."
             + (f" Another {num(fine)} leads are queued in campaigns that are getting through to these systems." if fine else ""),
             "If it sends from the same mailboxes as the mail that is failing, expect the same result and hold these leads. If it is a test of a "
             "new setup, let it run: once its emails are four days old its own reply rate decides, here and under Results, By campaign.",
             wtable(["Workspace", "Campaign", "Queued for these systems", "Emailed there so far"],
                    [[ws, camps.get(cid, {}).get("name", cid), n, cf_[cid].n] for (ws, cid), n in q_new.most_common()]),
             [ws for ws, _ in q_new], impact=unripe)

    # 3. Mailboxes Microsoft has restricted. Rule: any bounce whose text says "bad outbound sender" or a tenant sending limit.
    #    Needs action while the latest such bounce is 10 days old or less.
    if D["restricted"]:
        by = collections.defaultdict(lambda: [0, 0, ""])
        for x in D["restricted"]:
            b = by[(x["workspace"], x["host"])]
            b[0] += 1
            b[1] += x["n"]
            b[2] = max(b[2], x["last_seen"] or "")
        recent = max(b[2] for b in by.values())
        fresh = bool(recent) and (TODAY - datetime.date.fromisoformat(recent)).days <= 10
        k, n_bounces = len(D["restricted"]), sum(x["n"] for x in D["restricted"])
        flag("mailboxes_restricted", "act" if fresh else "watch", 30 if fresh else 66,
             f"Check the {plural(k, 'mailbox', 'mailboxes')} Microsoft has restricted" if fresh
             else f"Microsoft restricted {plural(k, 'sending mailbox', 'sending mailboxes')} earlier",
             f"{plural(n_bounces, 'bounce says', 'bounces say')} \"bad outbound sender\" or that the tenant passed its sending limit"
             + (f"; the latest was on {nice(recent)}." if recent else "."),
             "These bounces come from Microsoft refusing the sending mailbox or its tenant, whoever the recipient is. "
             "Mail from a mailbox in that state is not delivered.",
             "Open Restricted entities in the Microsoft Defender portal for the tenant these mailboxes are on, or ask whoever supplied the "
             "mailboxes to, then release or replace them. Setup, Mailboxes names each one.",
             wtable(["Workspace", "Mailbox host", "Mailboxes", "Bounces", "Most recent"],
                    [[c, h, b[0], b[1], nice(b[2]) if b[2] else ""] for (c, h), b in sorted(by.items(), key=lambda kv: -kv[1][1])]),
             [c for c, _ in by], impact=n_bounces)

    # 4. Mailboxes not active. Rule: any mailbox whose PlusVibe status is not ACTIVE.
    down = sorted((m for m in D["mailboxes"] if m["status"] != "ACTIVE"), key=lambda m: -m["n"])
    if down:
        n = sum(m["n"] for m in down)
        groups = collections.Counter()
        for m in down:
            groups[f"{m['workspace']} {m['host']}" if MULTI else f"{m['host']}-hosted"] += m["n"]
        flag("mailboxes_down", "act", 20, f"Reconnect or replace {plural(n, 'broken mailbox', 'broken mailboxes')}",
             f"PlusVibe cannot send from {'it' if n == 1 else 'them'}: {top([f'{g} {num(v)}' for g, v in groups.most_common()])}.",
             ("It is disconnected or in error, so its" if n == 1 else "They are disconnected or in error, so their")
             + " share of each campaign's sending is lost and the rest carry more.",
             "Reconnect it in PlusVibe, or replace it. Setup, Mailboxes names it." if n == 1
             else "Reconnect them in PlusVibe, or replace them. Setup, Mailboxes lists each one.",
             wtable(["Workspace", "Mailbox host", "Status", "Mailboxes"], [[m["workspace"], m["host"], m["status"], m["n"]] for m in down]),
             [m["workspace"] for m in down], impact=n)

    # 5. Warm-up switched off. Rule: active mailbox whose warm-up status is not ACTIVE.
    cold = sorted((m for m in D["mailboxes"] if m["status"] == "ACTIVE" and m["warmup"] != "ACTIVE"), key=lambda m: -m["n"])
    if cold:
        n = sum(m["n"] for m in cold)
        flag("warmup_off", "watch", 70, f"Warm-up is off on {plural(n, 'connected mailbox', 'connected mailboxes')}",
             top([(f"{m['workspace']} " if MULTI else "") + f"{m['host']}-hosted {num(m['n'])}" for m in cold]) + ".",
             "These mailboxes are connected but not warming.",
             "Turn warm-up back on in PlusVibe unless it was switched off on purpose.",
             wtable(["Workspace", "Mailbox host", "Mailboxes"], [[m["workspace"], m["host"], m["n"]] for m in cold]),
             [m["workspace"] for m in cold], impact=n)

    # 5b. Weak warm-up scores. Rule: for a workspace and mailbox host, at least 20 scored mailboxes and a fifth or more of them
    #     under 90 on PlusVibe's 7-day score for warm-up mail reaching Google or Microsoft inboxes.
    weak = []
    for h in D["health"]:
        for dest, k, scored in (("Google", "low_google", h["scored_google"]), ("Microsoft", "low_microsoft", h["scored"])):
            if scored >= 20 and h[k] / scored >= 0.2:
                weak.append([h["workspace"], f"{h['host']} mailboxes", f"into {dest} inboxes", h[k], scored, h[dest.lower()]])
    if weak:
        weak.sort(key=lambda r: -r[3])
        n = sum(r[3] for r in weak)
        w0 = weak[0]
        flag("warmup_scores", "watch", 72, f"{plural(n, 'mailbox scores', 'mailboxes score')} under 90 on PlusVibe's warm-up check",
             f"Their warm-up mail is landing in spam. Most are {w0[0] + ' ' if MULTI else ''}{w0[1]} {w0[2]}: {num(w0[3])} of {num(w0[4])}.",
             "The score is PlusVibe's: the share of a mailbox's warm-up mail that reached the inbox over the last 7 days. A low score means "
             "warm-up mail from these mailboxes is landing in spam at that host. A high score does not prove campaign mail arrives; the Diagnosis "
             "page tests that on your data.",
             "Keep these mailboxes warming and off campaigns to that host until the score recovers. The score is saved on every run, so "
             "Setup, Sending domains shows whether it does.",
             wtable(["Workspace", "Mailboxes", "Warm-up mail", "Scoring under 90", "Mailboxes scored", "Average score"], weak),
             [r[0] for r in weak], impact=n)

    # 6 and 7. Blocklists. Rule: any current sending domain listed. Needs action when listed domains get under 70% of the replies
    #    that unlisted domains get in the same campaigns from the same receiving systems (p < 0.01), counting only systems that
    #    let mail through. The text also names what the listed domains have in common, when one trait stands out (see shared_traits).
    doms = D["domains"]
    for key, name, label in (("spamhaus", "Spamhaus", "On Spamhaus"), ("surbl", "SURBL", "On SURBL only")):
        listed = [d for d in doms if d[key] == 1]
        if not listed:
            continue
        strata = collections.defaultdict(lambda: [0, 0, 0, 0])
        for x in cube:
            if is_open(x) and x["listing"] in (label, "Not listed"):
                st_ = strata[(x["workspace"], x["campaign_id"], x["front"])]
                i = 0 if x["listing"] == label else 2
                st_[i] += x["r"]
                st_[i + 1] += x["n"]
        st = standardized(strata.values())
        hurts = st["ratio"] is not None and st["ratio"] < 0.7 and st["p"] < 0.01
        who = "these" if key == "spamhaus" else "domains on SURBL only"
        if st["ratio"] is None:
            effect = "There is not yet enough sending from both listed and unlisted domains in the same campaigns to tell whether it costs replies."
            why = "Too little sending from listed and unlisted domains in the same campaigns to tell whether it costs replies."
        else:
            counts = f"{num(st['O'])} replies from {behind_open} where unlisted domains in the same campaigns predict {num(st['E'])}"
            gap = ("That gap is too large to be chance." if hurts else
                   f"That is about {100 * (1 - st['ratio']):.0f}% fewer replies: a small gap, but more than chance would give." if st["ratio"] < 1 and st["p"] < 0.01 else
                   f"That is about {100 * (1 - st['ratio']):.0f}% fewer replies, which could still be chance. Worth watching." if st["ratio"] < 1 and st["p"] < 0.1 else
                   "That is within what chance would give, so no cost in replies shows there.")
            effect = f"{cap(who)} got {counts} ({num(st['a_n'])} contacts). {gap}"
            why = f"They get {counts}." if hurts else f"No clear cost yet: {counts}."
        li, no = total(cube, lambda x: not is_gg(x) and x["listing"] == label), total(cube, lambda x: not is_gg(x) and x["listing"] == "Not listed")
        if li.n >= 500 and no.n >= 500 and no.block and li.block / li.n > 1.3 * no.block / no.n:
            effect += f" Outside Google it does cost something: {pct(li.block, li.n, 1)} of contacts refuse the mail outright, against {pct(no.block, no.n, 1)} from unlisted domains."
        best, twin, tbl = listing_pattern(doms, key)
        shared = ""
        if best:
            where = f" at {best['scope']}" if MULTI and best["scope"] != "All workspaces" else ""
            shared = (f" What they share{where}: {best['in'][0]} of {best['in'][1]} domains that {best['trait']} are listed, against "
                      f"{best['out'][0]} of {best['out'][1]} of the rest.")
            if twin:
                shared += f" The same domains also {twin['trait'].replace('sit on', 'all sit on')}, so the data cannot tell those two apart."
            why += f" {best['in'][0]} of the {best['in'][1]} that {best['trait']} are listed{where}, {best['out'][0]} of the other {best['out'][1]}."
        action = ("Stop sending from the listed domains and replace them. " if hurts else "") + (PATTERN_ACTION[best["kind"]].format(name=name) if best else NO_ACTION)
        if best and best["kind"] == "website" and not best["trait"].startswith("forward"):
            action = ("Stop sending from the listed domains and replace them. " if hurts else "") + NO_ACTION
        by = collections.defaultdict(lambda: [0, 0])
        for d in doms:
            if d[key] is not None:
                by[d["workspace"]][1] += 1
                by[d["workspace"]][0] += d[key]
        flag(key, "act" if hurts else "watch", 40 if hurts else (85 if key == "spamhaus" else 80),
             f"Replace the {plural(len(listed), 'sending domain', 'sending domains')} on {name}" if hurts
             else f"{plural(len(listed), 'sending domain is', 'sending domains are')} on {name}",
             why, effect + shared, action,
             tbl or wtable(["Workspace", f"Domains on {name}", "Domains checked"], [[c, v[0], v[1]] for c, v in sorted(by.items(), key=lambda kv: -kv[1][0]) if v[0]]),
             [d["workspace"] for d in listed], impact=len(listed))

    # 8. Paths where a lot is refused. Rule: a workspace, mailbox host and receiving system with at least 300 contacts and 5% or more blocked.
    paths = group(cube, lambda x: (x["workspace"], x["sender"], x["front"]))
    reasons = collections.defaultdict(collections.Counter)
    for b in D["rule_bounces"]:
        if b["category"] in BLOCKED_CATS:
            reasons[(b["workspace"], b["sender"], b["front"])][b["category"]] += b["n"]
    sender = lambda s: "deleted mailboxes" if s == "unknown" else f"{s} mailboxes"
    hot = sorted(((k, v) for k, v in paths.items() if v.n >= 300 and v.block / v.n >= 0.05), key=lambda kv: -kv[1].block)
    if hot:
        (c0, s0, r0), v0 = hot[0]
        flag("high_block", "watch", 55, f"{plural(len(hot), 'sending path has', 'sending paths have')} 5% or more of mail refused outright",
             f"Most refusals: {lead_in(c0)}{sender(s0)} to {prose(r0)}, {pct(v0.block, v0.n, 1)} of {num(v0.n)} contacts.",
             "These are bounces that cite spam, policy, reputation or a blocklist, not bad addresses.",
             "Open Results, Bounces for the wording. Where the reason is a blocklist, the sending domain needs replacing; where it is a security "
             "gateway or company policy, those recipients will not be reached from these mailboxes.",
             wtable(["Workspace", "Path", "Contacts", "Blocked", "Most common reason"],
                    [[c, f"{sender(s).capitalize()} to {prose(r)}", v.n, pct(v.block, v.n, 1), (reasons[(c, s, r)].most_common(1) or [("", 0)])[0][0]] for (c, s, r), v in hot]),
             [k[0] for k, _ in hot], impact=sum(v.block for _, v in hot))

    # 9. Campaigns far behind the workspace's other campaigns. Rule: compared inside each receiving system that lets mail through,
    #    at least 400 contacts who have had an average of two or more emails, under 40% of the replies the other campaigns predict, p < 0.01.
    cgf = group(cube, lambda x: (x["workspace"], x["campaign_id"], x["front"]), is_open)
    wsf = group(cube, lambda x: (x["workspace"], x["front"]), is_open)
    by_camp = collections.defaultdict(list)
    for (c, cid, front), v in cgf.items():
        by_camp[(c, cid)].append((front, v))
    lag = []
    for (c, cid), parts in by_camp.items():
        st = standardized([(v.r, v.n, wsf[(c, front)].r - v.r, wsf[(c, front)].n - v.n) for front, v in parts], min_n=100)
        n, emails = sum(v.n for _, v in parts), sum(v.emails for _, v in parts)
        if st["ratio"] is not None and st["a_n"] >= 400 and emails / n >= 2 and st["ratio"] < 0.4 and st["p"] < 0.01:
            lag.append([c, camps.get(cid, {}).get("name", cid), round(st["O"]), round(st["E"], 1), st["a_n"]])
    if lag:
        lag.sort(key=lambda r: -r[4])
        flag("campaign_laggards", "watch", 60,
             f"{plural(len(lag), 'campaign trails', 'campaigns trail')} {'the other campaigns in the same workspace' if MULTI else 'your other campaigns'}",
             f"{lead_in(lag[0][0])}{lag[0][1]}: {plural(lag[0][2], 'reply', 'replies')} where the other campaigns' rate predicts {num(lag[0][3])}.",
             "Each campaign is compared with the others inside each receiving system, so one with more recipients behind a hard system is not "
             "marked down for that. When a campaign falls and the others do not, the place to look is that campaign.",
             "Look at the list and the copy for these campaigns. If they send from different mailboxes than the others, check those in Results, By sender.",
             wtable(["Workspace", "Campaign", "Replies", "Expected at the other campaigns' rate", "Contacts"], lag),
             [r[0] for r in lag], impact=sum(r[4] for r in lag))

    # 10. Replies dropping. Rule: take the newest week of first emails that has ended. Compare it with earlier weeks of the same
    #     campaigns and receiving systems email for email (replies to email 1 against email 1, email 2 against email 2), leaving out
    #     emails under four days old and the systems that do not let mail through. Raised when it got under half the replies those
    #     earlier weeks predict, on 400 or more contacts (p < 0.01). Comparing email for email matters: around a holiday people answer
    #     the follow-ups instead of the first email, and a rule that only counts first-email replies reads that as a collapse.
    #     A holiday week is "watch", not "act".
    cutoff = (TODAY - datetime.timedelta(days=7)).isoformat()
    sw = collections.defaultdict(lambda: collections.defaultdict(list))
    for x in D["steps"]:
        if x["week"] and x["week"] <= cutoff and is_open(x):
            sw[(x["workspace"], x["campaign_id"], x["front"])][x["week"]].append(x)
    by_cell = group(D["cube"], lambda x: (x["workspace"], x["campaign_id"], x["front"], x["week"]), is_open)       # every week on record
    drop, seasonal, readings = [], [], []
    for c in names:
        weeks = sorted({w for k, by_week in sw.items() if k[0] == c for w in by_week})
        if len(weeks) < 2:
            continue
        new_w, pairs, apairs, contacts = weeks[-1], [], [], 0
        for k, by_week in sw.items():
            if k[0] != c or new_w not in by_week:
                continue
            new = step_table(by_week[new_w])
            old = step_table([x for w, xs in by_week.items() if w < new_w for x in xs])
            contacts += sum(x["n"] for x in by_week[new_w])
            pairs += [(new[i][0], new[i][1], old[i][0], old[i][1]) for i in new if i in old]
            a, b = by_cell[k + (new_w,)], Sum()
            for w in by_week:
                if w < new_w:
                    v = by_cell[k + (w,)]
                    b.auto += v.auto
                    b.emails += v.emails
                    b.fresh += v.fresh
            apairs.append((a.auto, a.emails - a.fresh, b.auto, b.emails - b.fresh))
        st = standardized(pairs, min_n=100)
        if st["ratio"] is not None and contacts >= 400 and st["ratio"] < 0.5 and st["p"] < 0.01:
            drop.append([c, week_label(new_w), num(st["O"]), num(st["E"]), contacts])
            if holiday(new_w):
                seasonal.append(f"The {week_label(new_w)} included {holiday(new_w)}, when replies normally dip, so see whether the follow-ups recover it before acting.")
            sa = standardized(apairs, min_n=100)          # automatic replies per email, same week against the same earlier weeks
            if sa["ratio"] is not None and sa["E"] >= MIN_EXPECTED:
                seen = f"{lead_in(c)}{'automatic' if MULTI else 'Automatic'} replies came to {num(sa['O'])} where the earlier weeks predict {num(sa['E'])}"
                readings.append(seen + (", so they fell too. Both falling together points at delivery, not at the list or the copy." if sa["ratio"] < 0.5 and sa["p"] < 0.05 else
                                        ", so they held up. The mail was still arriving: look at the list and the copy first." if sa["ratio"] >= 0.8 else "."))
    if drop:
        urgent = len(seasonal) < len(drop)
        d0 = drop[0]
        where = f" at {name_list([r[0] for r in drop], other='other workspaces')}" if MULTI else ""
        flag("replies_dropped", "act" if urgent else "watch", 5 if urgent else 50,
             f"Find out why replies dropped{where}" if urgent else f"Replies dipped{where}",
             cap(f"{lead_in(d0[0])}contacts first emailed in the {d0[1]} sent {d0[2]} replies where earlier weeks of the same campaigns predict {d0[3]}."),
             "Each email in the sequence is compared with the same email in earlier weeks of the same campaign and receiving system, and emails "
             "under four days old are left out, so a week still getting its follow-ups is not marked down for that. "
             + " ".join(sorted(set(seasonal)) + readings),
             "Ask what changed that week: a holiday, a new campaign, a new audience, new copy, new mailboxes. Leads go out in the order they were "
             "loaded, so check whether the later part of the list is weaker. Then narrow it down in Results: by sending pair, by campaign, and "
             "By sender for the mailboxes that are sliding.",
             wtable(["Workspace", "Newest finished week", "Replies", "Expected from earlier weeks", "Contacts"], drop),
             [r[0] for r in drop], impact=sum(r[4] for r in drop))

    # 11. Authentication. Rule: a current sending domain with no SPF record or no DMARC record needs action. A domain where no DKIM
    #     key was found is one to watch, because the key is looked for under the names providers usually use and yours may use another.
    bad = [d for d in doms if d["spf"] == 0 or d["dmarc"] == "missing"]
    if bad:
        flag("auth_gaps", "act", 15, f"Fix SPF or DMARC on {plural(len(bad), 'sending domain', 'sending domains')}",
             top([d["domain"] for d in bad]) + ".",
             "Google and Microsoft both ask senders for SPF, DKIM and DMARC, and mail from a domain without them is more likely to be junked or refused.",
             "Add the missing DNS records for these domains before they send again. Your mailbox supplier's setup page gives the exact records.",
             wtable(["Workspace", "Domain", "SPF", "DKIM", "DMARC"],
                    [[d["workspace"], d["domain"], "missing" if d["spf"] == 0 else "ok" if d["spf"] else "not checked",
                      "not found" if d["dkim"] == 0 else "ok" if d["dkim"] else "not checked", d["dmarc"] or "not checked"] for d in bad[:40]]),
             [d["workspace"] for d in bad], impact=len(bad))
    nodkim = [d for d in doms if d["dkim"] == 0 and d not in bad]
    if nodkim:
        flag("dkim_not_found", "watch", 58, f"No DKIM key found on {plural(len(nodkim), 'sending domain', 'sending domains')}",
             top([d["domain"] for d in nodkim]) + ".",
             "The key is looked for under the names Google and Microsoft use unless told otherwise (google, selector1, selector2) and a few other "
             "common ones. A domain set up with another name has a key this check cannot see.",
             "Send one email from a mailbox on each of these domains to yourself and open its headers: dkim=pass means the key is there and this "
             "line can be ignored. If it says fail or none, turn DKIM on for the domain in your mailbox supplier's settings.",
             wtable(["Workspace", "Domain", "Host"], [[d["workspace"], d["domain"], d["host"]] for d in nodkim[:40]]),
             [d["workspace"] for d in nodkim], impact=len(nodkim))

    # 12. Senders behind the others. Rule: see judge_senders. Needs action when any sender is "falling" (behind in the last three
    #     weeks after keeping up before); senders that have been behind all along are ones to watch.
    flagged = [s for s in senders if s["status"] in ("falling", "behind")]
    if flagged:
        bad_doms = {(s["workspace"], s["unit"]) for s in flagged if s["level"] == "domain"}
        dom_of = lambda s: (D["boxes"].get((s["workspace"], s["unit"])) or {}).get("domain") or s["unit"].split("@")[-1]
        shown = [s for s in flagged if s["level"] != "mailbox" or (s["workspace"], dom_of(s)) not in bad_doms]   # a mailbox on a flagged domain is not listed twice
        kinds = [("domain", "sending domain", None), ("mailbox", "mailbox", "mailboxes"), ("tag", "mailbox tag", None)]
        what = name_list([plural(sum(1 for s in shown if s["level"] == lv), one, many) for lv, one, many in kinds if any(s["level"] == lv for s in shown)])
        urgent = any(s["status"] == "falling" for s in shown)
        shown.sort(key=lambda s: (s["status"] != "falling", s["o"] - s["x"]))
        s0 = shown[0]
        o0, x0 = (s0["ro"], s0["rx"]) if s0["status"] == "falling" else (s0["o"], s0["x"])
        both = sum(1 for s in shown if s["auto"] == "low" and s["human"] == "low")
        landing = sum(1 for s in shown if s["auto"] == "ok" and s["human"] == "low")
        hosts = {s["host"] for s in shown if s["level"] != "tag"}
        all_hosts = {s["host"] for s in senders if s["level"] == "domain" and s["status"] != "few"}
        on_list = {(d["workspace"], d["domain"]) for d in doms if d["spamhaus"] == 1 or d["surbl"] == 1}
        listed_n = sum(1 for s in shown if s["level"] == "domain" and (s["workspace"], s["unit"]) in on_list)
        state = {"falling": "Fell behind in the last three weeks", "behind": "Behind"}
        kind = {"domain": "Sending domain", "mailbox": "Mailbox", "tag": "Tag"}
        flag("senders_behind", "act" if urgent else "watch", 25 if urgent else 57,
             f"Test the {what} that fell behind the other senders" if urgent else f"{what[0].upper() + what[1:]} {'trails' if len(shown) == 1 else 'trail'} the other senders in the same campaigns",
             f"{lead_in(s0['workspace'])}{s0['unit']}: {plural(o0, 'reply', 'replies')}, people's and automatic together, where the other senders in the same campaigns predict {num(x0)}"
             + (" in the last three weeks." if s0["status"] == "falling" else "."),
             "Each sender is compared with the other senders in the same campaign, the same week of first emails and the same receiving system, "
             "email for email (first emails with first emails, follow-ups with follow-ups), so the copy, the list and the calendar are the same "
             "on both sides. Behind means under half the replies the others predict, by more than luck explains."
             + (f" For {both} of them people's replies and automatic replies are both low, which points at spam." if both else "")
             + (f" For {landing} of them automatic replies come back as expected, so the mail is landing and the gap is in who answered." if landing else "")
             + (f" All of them are {next(iter(hosts))}-hosted." if len(hosts) == 1 and len(all_hosts) > 1 and "Mixed" not in hosts and len(shown) > 1 else "")
             + (f" {listed_n} of the sending domains {'is' if listed_n == 1 else 'are'} on a blocklist." if listed_n else ""),
             "Run a placement test from one of them with your own copy, then with one or two short sentences. If the short text lands and yours "
             "does not, it is the copy. If both land in spam, take that sender out of your campaigns and swap in a reserve. "
             "Results, By sender shows each one over time.",
             wtable(["Workspace", "Sender", "Kind", "Host", "People's replies", "Expected from the others", "Automatic replies", "Expected", "Status"],
                    [[s["workspace"], s["unit"], kind[s["level"]], s["host"], s["ho"], s["hx"], s["ao"], s["ax"], state[s["status"]]] for s in shown[:40]]),
             [s["workspace"] for s in shown], impact=len(shown))

    # 13. New listings since the check before. Rule: first seen listed on the latest check, and checked before that day.
    last = max((h["date"] for h in D["history"]), default=None)
    fresh = [d for d in doms if last and d["first_checked"] and d["first_checked"] < last and (d["sh_since"] == last or d["su_since"] == last)]
    if fresh:
        flag("new_listings", "watch", 65, f"{plural(len(fresh), 'sending domain was', 'sending domains were')} newly blocklisted on {nice(last)}",
             top([d["domain"] for d in fresh]) + ".",
             "These were clean on the check before.",
             "Note what these domains were doing in the days before (campaign sends or warm-up only): it shows what triggers a listing.",
             wtable(["Workspace", "Domain", "Host", "List", "Campaign contacts so far"],
                    [[d["workspace"], d["domain"], d["host"], "Spamhaus" if d["sh_since"] == last else "SURBL", d["n"]] for d in fresh[:40]]),
             [d["workspace"] for d in fresh], impact=len(fresh))

    # 14. Checks that could not run, and workspaces whose data is older than the rest.
    latest = [h for h in D["history"] if h["date"] == last]
    if latest and (sum(h["sh_checked"] for h in latest) == 0 or sum(h["su_checked"] for h in latest) == 0):
        which = " and ".join(n for n, k in (("Spamhaus", "sh_checked"), ("SURBL", "su_checked")) if sum(h[k] for h in latest) == 0)
        flag("blocklist_unavailable", "watch", 90, f"{which} could not be checked on {nice(last)}",
             "Blocklist figures shown are from the last check that worked, if there was one.",
             "These lists refuse lookups that reach them through the big public DNS services, and answer with an error instead of data.",
             "Set DNS_SERVER in .env to your internet provider's own DNS server and run python3 run.py again. For Spamhaus there is a "
             "second way: its Data Query Service gives you a key of your own (see spamhaus.com for the terms), which goes in .env as "
             "SPAMHAUS_DQS_KEY.", impact=1)
    newest = max((days(c["pulled_at"]) or 0 for c in D["workspaces"]), default=0)
    old = [c for c in D["workspaces"] if (days(c["pulled_at"]) or 0) < newest - 1.5]
    if old:
        flag("stale_workspaces", "watch", 45, f"{plural(len(old), 'workspace was', 'workspaces were')} left out of the latest refresh",
             name_list([c["name"] for c in old], other="other workspaces") + ".",
             "Their numbers are older than the rest.", "Run python3 run.py with no workspace names to refresh every workspace.",
             table(["Workspace", "Last pulled"], [[c["name"], nice(c["pulled_at"]) if c["pulled_at"] else "never"] for c in old]), [c["name"] for c in old], impact=len(old))

    order = {"act": 0, "watch": 1, "info": 2}
    flags.sort(key=lambda f: (order[f["severity"]], f["rank"], -f["impact"]))
    return flags


# ---- diagnosis: each possible cause, tested ---------------------------------------------------------------------
VERDICTS = {"ruled_out": "Ruled out", "no_effect": "No effect seen", "supported": "Supported by the data",
            "contributes": "Contributes, not the main cause", "untested": "Not tested yet", "lead": "A lead"}


def build_diagnosis(D, systems, senders):
    """Tests every cause the data can test against the systems that are not letting mail through ("these systems")."""
    cube = D["rule_cube"]
    out = []

    def add(cause, verdict, evidence, tbl=None):
        out.append({"cause": cause, "verdict": verdict, "label": VERDICTS[verdict], "evidence": evidence, "table": tbl})

    by_sys = {s["name"]: s for s in systems}
    filtered = [s["name"] for s in sorted(systems, key=lambda s: -s["n"]) if s["verdict"] == "filtered"]
    is_gg = lambda x: x["front"] == "Google"
    is_f = lambda x: x["front"] in filtered
    G, F = total(cube, is_gg), total(cube, is_f)
    if not filtered or F.n < 1000 or G.n < 1000:
        return out
    bench = f"{pct(G.r, G.n)} from Google recipients"
    sys_rate = lambda s: f"{s['name']} {pct(s['r'], s['n'])} of {num(s['n'])} contacts"

    # It is junk placement rather than lack of interest. Rule: automatic replies per contact under 60% of Google's.
    add("The mail arrives and people just don't reply", "ruled_out" if F.auto / F.n < THROUGH * G.auto / G.n else "no_effect",
        f"Automatic replies do not depend on interest, only on arriving in an inbox. Contacts behind these systems sent {per1000(F.auto, F.n)} per "
        f"1,000 against {per1000(G.auto, G.n)} behind Google, and people replied {pct(F.r, F.n)} against {bench}. "
        + ("Both gaps point the same way: most of this mail is not reaching the inbox." if F.auto / F.n < THROUGH * G.auto / G.n
           else "Automatic replies are coming back at a similar rate, so this mail may be arriving and going unanswered: look at the list and the offer for these recipients."),
        table(["Received by", "Contacts", "Reply rate", "Automatic replies per 1,000", "Blocked"],
              [[s["name"], s["n"], pct(s["r"], s["n"]), per1000(s["auto"], s["n"]), pct(s["block"], s["n"], 1)] for s in systems if s["n"] >= 500]))

    # Only Microsoft's filter.
    gate = [by_sys[s] for s in filtered if s in GATEWAYS]
    if gate and "Microsoft 365" in filtered:
        add("Something only Microsoft's filter does", "ruled_out",
            f"The same mail fails at filters Microsoft does not run: {name_list([sys_rate(s) for s in gate])}. Microsoft 365 itself: "
            f"{pct(by_sys['Microsoft 365']['r'], by_sys['Microsoft 365']['n'])} of {num(by_sys['Microsoft 365']['n'])}. "
            "Each of these companies runs its own filter and makes its own decision.")

    # Sender host. Rule: both kinds of mailbox under a third of the Google rate, on 500 or more contacts each.
    gs, mss = total(cube, lambda x: is_f(x) and x["sender"] == "Google"), total(cube, lambda x: is_f(x) and x["sender"] == "Microsoft")
    if gs.n >= 500 and mss.n >= 500:
        both = gs.rate < FILTERED * G.rate and mss.rate < FILTERED * G.rate
        add("The kind of mailbox that sends (Google or Microsoft)", "ruled_out" if both else "supported",
            f"Into these systems, Google mailboxes got {pct(gs.r, gs.n)} ({num(gs.r)} of {num(gs.n)}) and Microsoft mailboxes got {pct(mss.r, mss.n)} "
            f"({num(mss.r)} of {num(mss.n)}), against {bench}. " + ("Both fail, so switching the sender's host does not fix it." if both else "They differ, so the sender's host matters."),
            table(["Path", "Contacts", "Replies", "Reply rate"], [["Google mailboxes to these systems", gs.n, gs.r, pct(gs.r, gs.n)],
                                                                 ["Microsoft mailboxes to these systems", mss.n, mss.r, pct(mss.r, mss.n)],
                                                                 ["Any mailbox to Google recipients", G.n, G.r, pct(G.r, G.n)]]))

    # Microsoft mailboxes broken in general: compare them with Google mailboxes sending to small hosts, inside the same campaigns.
    strata = collections.defaultdict(lambda: [0, 0, 0, 0])
    for x in cube:
        if x["front"] == "Small hosts" and x["sender"] in ("Microsoft", "Google"):
            s = strata[(x["workspace"], x["campaign_id"])]
            i = 0 if x["sender"] == "Microsoft" else 2
            s[i] += x["r"]
            s[i + 1] += x["n"]
    st = standardized(strata.values())
    mo, go = total(cube, lambda x: x["front"] == "Small hosts" and x["sender"] == "Microsoft"), total(cube, lambda x: x["front"] == "Small hosts" and x["sender"] == "Google")
    if st["ratio"] is not None and st["a_n"] >= 500:
        fine = st["ratio"] >= 0.7
        add("The Microsoft mailboxes do badly everywhere, not only into these systems", "ruled_out" if fine else "supported",
            f"Sending to recipients on small mail hosts, Microsoft mailboxes got {pct(mo.r, mo.n)} and Google mailboxes {pct(go.r, go.n)}. Inside the "
            f"same campaigns, Microsoft mailboxes got {num(st['O'])} replies where the Google mailboxes' rate predicts {num(st['E'])}. "
            + ("They work when the recipient is not behind one of these systems." if fine
               else "They trail there too, so part of the gap is the mailboxes themselves and not only these systems."))

    # Authentication.
    doms = D["domains"]
    known = [d for d in doms if d["spf"] is not None and d["dkim"] is not None and d["dmarc"] is not None]
    ok = [d for d in known if d["spf"] == 1 and d["dkim"] == 1 and d["dmarc"] != "missing"]
    if known:
        add("Missing SPF, DKIM or DMARC", "ruled_out" if len(ok) == len(known) else "supported",
            f"{num(len(ok))} of {num(len(known))} sending domains have all three records in place."
            + ("" if len(ok) == len(known) else " The rest are named in the SPF, DMARC and DKIM lines on Today."))

    # Blocklists: listed against unlisted domains into these systems.
    li, no = total(cube, lambda x: is_f(x) and x["listing"] in ("On Spamhaus", "On SURBL only")), total(cube, lambda x: is_f(x) and x["listing"] == "Not listed")
    if li.n >= 500 and no.n >= 500:
        clean_fails = no.rate < FILTERED * G.rate
        more_blocked = li.block / li.n > 1.5 * no.block / no.n if no.block else li.block > 0
        add("Blocklists (Spamhaus, SURBL)", "contributes" if clean_fails and more_blocked else ("ruled_out" if clean_fails else "supported"),
            f"Domains on no blocklist {'still fail' if clean_fails else 'do better'} into these systems: {pct(no.r, no.n)} ({num(no.r)} of {num(no.n)}), against {pct(li.r, li.n)} for listed "
            f"domains and {bench}. " + (f"Listed domains are refused outright more often, though: {pct(li.block, li.n, 1)} of contacts against {pct(no.block, no.n, 1)}." if more_blocked else ""),
            table(["Sending domain", "Contacts into these systems", "Replies", "Reply rate", "Blocked"],
                  [[k, v.n, v.r, pct(v.r, v.n), pct(v.block, v.n, 1)] for k, v in sorted(group(cube, lambda x: x["listing"], is_f).items(), key=lambda kv: -kv[1].n)]))

    # One copy, offer or list. Rule: with three or more workspaces judged, all of them failing rules it out. With fewer, the
    # same question is asked of campaigns: three or more campaigns with 500 contacts on both sides, all failing.
    camp_name = {c["id"]: c["name"] for c in D["campaigns"]}
    for what, key, label in (("workspace", lambda x: x["workspace"], lambda k: k), ("campaign", lambda x: x["campaign_id"], lambda k: camp_name.get(k, k))):
        gg, fl = group(cube, key, is_gg), group(cube, key, is_f)
        judged = [c for c in gg if gg[c].n >= 500 and fl[c].n >= 500]
        failing = [c for c in judged if fl[c].rate < FILTERED * gg[c].rate]
        if len(judged) >= 3 or (what == "campaign" and judged):
            add(f"One {what}'s copy, offer or list", "ruled_out" if len(failing) == len(judged) and len(judged) >= 3 else "no_effect" if len(failing) == len(judged) else "supported",
                f"{len(failing)} of {plural(len(judged), what)} with enough sending show the same gap"
                + (", each with its own copy and list." if len(failing) == len(judged) and len(judged) >= 3 else
                   ". That is too few to rule the copy out." if len(failing) == len(judged) else
                   f". The {what}s that do get through are worth a close look: whatever they do differently is a lead."),
                table([what.capitalize(), "From Google recipients", "From these systems", "Contacts behind these systems"],
                      [[label(c), pct(gg[c].r, gg[c].n), pct(fl[c].r, fl[c].n), fl[c].n] for c in sorted(judged, key=lambda c: -fl[c].n)[:25]]))
            break

    # Did it ever work? Rule: a block of sends (one workspace, campaign, kind of mailbox and week of first email) with 500 or more
    # contacts behind the largest system that is not letting mail through and five or more replies, replying at 60% or more of
    # the Google rate. The Google rate is taken from the same block when it has 500 Google contacts and five replies, otherwise
    # from the workspace's Google recipients that week.
    hard = filtered[0]
    is_m = lambda x: x["front"] == hard
    block = lambda x: (x["workspace"], x["campaign_id"], x["sender"], x["week"])
    bm, bg = group(cube, block, lambda x: is_m(x) and x["week"]), group(cube, block, lambda x: is_gg(x) and x["week"])
    wg = group(cube, lambda x: (x["workspace"], x["week"]), lambda x: is_gg(x) and x["week"])
    enough = lambda v: v.n >= 500 and v.r >= 5
    worked = []
    for k, m in bm.items():
        g, same = (bg[k], True) if enough(bg[k]) else (wg[(k[0], k[3])], False)
        if enough(m) and enough(g) and m.rate >= THROUGH * g.rate and poisson_tail(m.r, m.n * F.rate) < 0.001:
            worked.append((m.n, k, m, g, same))
    judged = sum(1 for m in bm.values() if m.n >= 500)
    if judged:
        mailbox = lambda s: "mailboxes since deleted" if s == "unknown" else f"{s} mailboxes"
        if worked:
            _, (c, cid, s, w), m, g, same = max(worked, key=lambda t: t[0])
            rest = total(cube, lambda x: is_m(x) and x["workspace"] == c and x["week"] == w and (x["campaign_id"], x["sender"]) != (cid, s))
            later = total(cube, lambda x: is_m(x) and x["workspace"] == c and x["sender"] == s and x["week"] and x["week"] > w)
            wk = sorted({x["week"] for x in cube if x["workspace"] == c and x["week"]})
            cm = group(cube, lambda x: (x["week"], x["sender"]), lambda x: is_m(x) and x["workspace"] == c and x["week"])
            cg = group(cube, lambda x: (x["week"], x["sender"]), lambda x: is_gg(x) and x["workspace"] == c and x["week"])
            add(f"One block of sends did reach {prose(hard)}", "lead",
                (f"At {c}, the " if MULTI else "The ") + f"campaign \"{camp_name.get(cid, cid)}\" sent from {mailbox(s)} to contacts first emailed in the "
                f"{week_label(w)}: {pct(m.r, m.n)} of {num(m.n)} behind {prose(hard)} replied, against {pct(g.r, g.n)} of "
                f"{'its' if same else 'that week' + chr(39) + 's'} Google recipients, and automatic replies ran {per1000(m.auto, m.n)} against {per1000(g.auto, g.n)} per 1,000. "
                + (f"Other sends to {prose(hard)} that week got {pct(rest.r, rest.n)} ({num(rest.r)} of {num(rest.n)}). " if rest.n >= 500 else "")
                + (f"In later weeks, sends from {mailbox(s)} got {pct(later.r, later.n)} ({num(later.r)} of {num(later.n)}). " if later.n >= 500 else "")
                + f"{plural(len(worked), 'block', 'blocks')} of the {num(judged)} with enough sending did this. Whatever was different about those sends is the best lead in this data.",
                table(["First emailed", "Sent from", f"Contacts behind {prose(hard)}", "Reply rate", "Google recipients", "Reply rate from Google"],
                      [[week_label(x), mailbox(y).capitalize(), cm[(x, y)].n, pct(cm[(x, y)].r, cm[(x, y)].n), cg[(x, y)].n, pct(cg[(x, y)].r, cg[(x, y)].n)]
                       for x in wk for y in ("unknown", "Google", "Microsoft") if cm[(x, y)].n >= 100]))
        else:
            add(f"No block of sends has reached {prose(hard)}", "no_effect",
                f"None of the {plural(judged, 'block')} of sends with 500 or more contacts behind {prose(hard)} (one campaign, kind of mailbox and week) "
                "replied at even 60% of the Google rate. There is no working example in this data to copy.")

    # Do a few sending domains get through? Compare each domain with the rate of its campaigns.
    # Rule: 20 or more domains with 100 or more contacts behind these systems; a winner has three or more replies and beats its
    # campaigns' rate beyond chance after allowing for the number of domains tested.
    camp_f = group(D["domain_campaign"], lambda x: (x["campaign_id"], x["sender"]), is_f)
    dom = collections.defaultdict(lambda: [0, 0, 0.0])
    for x in D["domain_campaign"]:
        if is_f(x) and x["domain"]:
            cr = camp_f[(x["campaign_id"], x["sender"])]
            d = dom[(x["workspace"], x["domain"])]
            d[0] += x["n"]
            d[1] += x["r"]
            d[2] += x["n"] * cr.rate
    big = {k: v for k, v in dom.items() if v[0] >= 100 and v[2] > 0}
    if len(big) >= 20:
        tests = len(big)
        winners = sorted(((k, v) for k, v in big.items() if v[1] >= 3 and poisson_tail(v[1], v[2]) < 0.05 / tests), key=lambda kv: -kv[1][1])
        add("Some sending domains do get through", "supported" if winners else "no_effect",
            (f"{plural(len(winners), 'domain stands', 'domains stand')} out from {num(tests)} with 100 or more contacts behind these systems, getting several times the replies "
             "their campaigns predict. Whatever is different about them is a lead." if winners else
             f"None of the {num(tests)} sending domains with 100 or more contacts behind these systems gets more replies than chance allows. The failure is uniform, "
             "which points away from individual domains and toward something they all share."),
            wtable(["Workspace", "Domain", "Contacts behind these systems", "Replies", "Replies expected"], [[c, d, v[0], v[1], round(v[2], 1)] for (c, d), v in winners[:15]]) if winners else None)

    # One group of mailboxes. Rule: tags judged by judge_senders; any tag behind supports it, two or more tags all keeping up is no effect.
    tags = [s for s in senders if s["level"] == "tag" and s["status"] not in ("few", "alone")]
    if len(tags) >= 2:
        behind = [s for s in tags if s["status"] in ("falling", "behind")]
        add("One group of mailboxes (a PlusVibe tag: a supplier, a batch, a setup)", "supported" if behind else "no_effect",
            (f"{name_list([s['unit'] for s in behind], other='other tags')} {'gets' if len(behind) == 1 else 'get'} under half the replies, people's and automatic together, that the other senders in the same campaigns predict."
             if behind else f"None of the {num(len(tags))} tags with enough sending is behind the other senders in the same campaigns.")
            + " Tags compare whatever you tagged: tag mailboxes by supplier or by batch in PlusVibe and this line tests it.",
            wtable(["Workspace", "Tag", "People's replies", "Expected from the others", "Automatic replies", "Expected"], [[s["workspace"], s["unit"], s["ho"], s["hx"], s["ao"], s["ax"]] for s in sorted(tags, key=lambda s: s["o"] - s["x"])[:20]]))
    else:
        add("One group of mailboxes (a supplier, a batch, a setup)", "untested",
            "PlusVibe does not record who supplied a mailbox. Tag your mailboxes by supplier or by batch in PlusVibe, and this line compares the tags "
            "inside the same campaigns from the next run on.")

    # Does a sender get through at first and then wear out? Contacts behind these systems are placed by how long their sending domain
    # had been sending campaign mail when they got their first email, each kind of mailbox apart. Only contacts first emailed two weeks
    # or more ago are counted. Rule: 1,000 or more contacts in a sending domain's first week and after it; "supported" when the first
    # week gets one and a half times the replies the same campaigns' overall rate predicts (p < 0.01) and automatic replies run at
    # one and a half times the later rate as well.
    for host in ("Google", "Microsoft"):
        sa = [x for x in D["sending_age"] if x["sender"] == host]
        camp_all = collections.defaultdict(lambda: [0, 0])
        for x in sa:
            camp_all[x["campaign_id"]][0] += x["n"]
            camp_all[x["campaign_id"]][1] += x["r"]
        ag = {b: [0, 0, 0.0, 0] for b in STAGES}                # contacts, replies, replies predicted from the same campaign, automatic replies
        for x in sa:
            c, a = camp_all[x["campaign_id"]], ag[x["bucket"]]
            a[0] += x["n"]
            a[1] += x["r"]
            a[2] += x["n"] * c[1] / c[0]
            a[3] += x["a"]
        week1, later = ([sum(ag[b][i] for b in part) for i in range(4)] for part in (STAGES[:2], STAGES[2:]))
        if week1[0] + later[0] < 1000:
            continue
        cause = f"New {host} mailboxes get through at first and then wear out"
        counted = "Only contacts first emailed two weeks or more ago are counted, so each has had time to answer."
        tbl = table(["How long the sending domain had been sending", "Contacts behind these systems", "Replies", "Predicted from the same campaigns", "Reply rate", "Automatic replies"],
                    [[b, ag[b][0], ag[b][1], round(ag[b][2], 1), pct(ag[b][1], ag[b][0]), ag[b][3]] for b in STAGES if ag[b][0]])
        if week1[0] < 1000 or later[0] < 1000:
            add(cause, "untested",
                f"{num(week1[0])} contacts behind these systems were emailed in a {host}-hosted sending domain's first week of campaign mail and "
                f"{num(later[0])} after it. Both need 1,000 before the two can be compared. " + counted, tbl)
            continue
        wears = (week1[1] >= 1.5 * week1[2] and poisson_tail(week1[1], week1[2]) < 0.01
                 and week1[3] / week1[0] >= 1.5 * max(later[3], 1) / later[0])
        add(cause, "supported" if wears else "no_effect",
            f"In a {host}-hosted sending domain's first week of campaign mail, {pct(week1[1], week1[0])} of {num(week1[0])} contacts behind these "
            f"systems replied: {plural(week1[1], 'reply', 'replies')}, where the overall rate of the same campaigns predicts {num(round(week1[2]))}. "
            f"After the first week it was {pct(later[1], later[0])} ({num(later[1])} against {num(round(later[2]))} predicted). "
            + ("These mailboxes start well and fade. " if wears else "Nothing starts well and then fades. ") + counted, tbl)

    # Warm-up time: how long the sending mailbox had been connected when the contact got its first email.
    # Newer contacts have had fewer follow-ups, so each age group is judged against Google recipients at the same age.
    a_f, a_gg = group(cube, lambda x: x["age"], is_f), group(cube, lambda x: x["age"], is_gg)
    ages = [a for a in AGES if a_f[a].n >= 500 and a_gg[a].n >= 500 and a_gg[a].r >= 5]
    if len(ages) >= 2:
        fails = all(a_f[a].rate < FILTERED * a_gg[a].rate for a in ages)
        old = ages[-1]
        add("Mailboxes started sending too soon (warm-up time)", "no_effect" if fails else "supported",
            f"Mailboxes that had been connected and warming for {old.lower()} when they first emailed a contact got {pct(a_f[old].r, a_f[old].n)} from "
            f"these systems, against {pct(a_f[ages[0]].r, a_f[ages[0]].n)} for mailboxes {ages[0].lower()} old. "
            + ("Every age group gets under a third of what the same mailboxes get from Google recipients, so more weeks of warm-up did not help. "
               if fails else "Not every age group fails, so warm-up time may matter: compare the rows. ")
            + f"Nothing in the data warmed for much longer than {old.lower().replace(' or more', '')}, so a longer warm-up is untested.",
            table(["Mailbox age at first email", "Contacts behind these systems", "Reply rate", "From Google recipients", "As a share of Google"],
                  [[a, a_f[a].n, pct(a_f[a].r, a_f[a].n), pct(a_gg[a].r, a_gg[a].n), f"{100 * a_f[a].rate / a_gg[a].rate:.0f}%"] for a in ages]))

    # Domain age: how long the sending domain had been registered when the contact got its first email.
    reg = D["reg_age"]
    have = [b for b in REG_AGES if b in reg and reg[b]["ms_n"] >= 500 and reg[b]["gg_n"] >= 500 and reg[b]["gg_r"] >= 5]
    known = sum(1 for d in doms if d.get("registered"))
    if len(have) >= 2:
        rate = lambda b, k: reg[b][k + "_r"] / reg[b][k + "_n"]
        fails = all(rate(b, "ms") < FILTERED * rate(b, "gg") for b in have)
        add("The sending domains are too new", "no_effect" if fails else "supported",
            f"Registration dates are on record for {num(known)} of {num(len(doms))} sending domains. "
            + (f"Domains registered {have[-1].lower()} before sending fail into these systems just like the newest ones."
               if fails else "Not every age group fails into these systems, so domain age may matter: compare the rows."),
            table(["Domain age at first email", "Contacts behind these systems", "Reply rate", "From Google recipients"],
                  [[b, reg[b]["ms_n"], pct(reg[b]["ms_r"], reg[b]["ms_n"]), pct(reg[b]["gg_r"], reg[b]["gg_n"])] for b in have]))
    else:
        add("The sending domains are too new", "untested",
            f"Registration dates are on record for {num(known)} of {num(len(doms))} sending domains, and the ones that have sent are too close in age to compare.")

    # Warm-up health: PlusVibe's own score for how much warm-up mail reached Microsoft inboxes.
    # Rule: mailboxes scoring 99 to 100 with 1,000 or more contacts behind these systems, replying under a third of the Google rate.
    hb = D["health_buckets"]
    best = hb.get("99 to 100")
    if best and best["n"] >= 1000:
        healthy_fails = best["r"] / best["n"] < FILTERED * G.rate
        add("Warm-up is not doing its job (PlusVibe's warm-up scores)", "no_effect" if healthy_fails else "supported",
            "PlusVibe scores every mailbox on how much of its warm-up mail reached the inbox at Microsoft over the last 7 days. Mailboxes that score "
            f"99 to 100 today sent campaigns to {num(best['n'])} contacts behind these systems and got {pct(best['r'], best['n'])}. "
            + ("So a top warm-up score does not show that campaign mail gets through. The score is the one each mailbox has today, not the one it had on the days it sent."
               if healthy_fails else "Mailboxes with a good score do get replies, so the score is worth watching."),
            table(["Mailbox's Microsoft warm-up score today", "Contacts behind these systems", "Replies", "Reply rate"],
                  [[b, hb[b]["n"], hb[b]["r"], pct(hb[b]["r"], hb[b]["n"])] for b in ("99 to 100", "95 to 99", "Under 95", "No score") if b in hb]))

    # Links, images and tracking. Rule: campaigns with 200 or more contacts behind these systems.
    cf = group(cube, lambda x: x["campaign_id"], is_f)
    sent = [c for c in D["campaigns"] if cf[c["id"]].n >= 200 and c["open_tracking"] is not None]
    if sent:
        marked = [c for c in sent if c["open_tracking"] or c["unsub_link"] or c["copy_links"]]
        sites = [c for c in sent if c["copy_sites"]]
        plain = sum(1 for c in sent if c["plain_text"])
        cited = sum(1 for _, m in D["bounce_msgs"] if re.search(r"URL in this email|blocked using uri\.|url.{0,40}listed", m or "", re.I))
        if not marked:
            add("Links, images or tracking in the email", "ruled_out",
                f"None of the {plural(len(sent), 'campaign')} that sent to these systems uses open tracking, an unsubscribe link, a link or an image, and "
                f"{num(plain)} of them send plain text. " + (f"{plural(len(sites), 'campaign names', 'campaigns name')} a website in plain words. " if sites else "")
                + (f"{plural(cited, 'bounce does', 'bounces do')} say a domain in the message is on a blocklist; with no links in the copy, that is the sending "
                   "domain itself." if cited else ""))
        else:
            ids, all_ids = {c["id"] for c in marked}, {c["id"] for c in sent}
            a, b = total(cube, lambda x: is_f(x) and x["campaign_id"] in ids), total(cube, lambda x: is_f(x) and x["campaign_id"] in all_ids - ids)
            same = b.n >= 500 and b.rate < FILTERED * G.rate
            add("Links, images or tracking in the email", "no_effect" if same else "untested",
                f"{plural(len(marked), 'campaign uses', 'campaigns use')} open tracking, an unsubscribe link, a link or an image, of {num(len(sent))} that sent to these systems. "
                + (f"The ones without any got {pct(b.r, b.n)} ({num(b.r)} of {num(b.n)}) against {pct(a.r, a.n)} with, so taking them out does not fix it."
                   if same else "There is not enough sending without them to compare. To test it, run one campaign to these systems as plain text with no link and no tracking."),
                table(["Campaigns", "Contacts behind these systems", "Replies", "Reply rate"], [["With a link, image or tracking", a.n, a.r, pct(a.r, a.n)], ["Without", b.n, b.r, pct(b.r, b.n)]]))

    add("The text of the email itself", "untested",
        "Every lead in a campaign gets one of a few written versions, whichever mailbox sends it, so this data cannot separate the text from the "
        "sender. A placement test can: send your campaign text and then one or two short plain sentences from the same mailbox to a test inbox "
        "behind one of these systems. If the short text lands and yours does not, it is the text.")
    return out


# ---- write ------------------------------------------------------------------------------------------------------
def bounce_examples(msgs):
    """The most common wording behind each bounce reason. Email addresses, links, IP addresses, message ids, text in
    square brackets and server names under the common endings (.com, .net, .org and a few more) are replaced by "…";
    a server name under another ending stays."""
    norm = lambda m: re.sub(r"\s+", " ", re.sub(r"<?[\w.+-]+@[\w.-]+>?|\b[0-9a-f]{8}-[0-9a-f-]{20,}\b|\[[^\]]{6,}\]|\b\d{1,3}(\.\d{1,3}){3}\b|https?://\S+|\b[\w-]+\.(com|net|org|ca|io|co|de|uk|au)\b", "…", m)).strip()[:150]
    by = collections.defaultdict(collections.Counter)
    for category, msg in msgs:
        by[category][norm(msg)] += 1
    return [{"category": c, "text": t, "n": n} for c, cnt in by.items() for t, n in cnt.most_common(4)]


def keep_history(db, flags):
    """Remember when each flag was first raised and when it cleared. Returns (flags new since the last run, lines cleared in the last 7 days)."""
    today = TODAY.isoformat()
    before = {k: (sev, status, first) for k, sev, status, first in db.execute("SELECT key, severity, status, first_seen FROM flags")}
    for f in flags:
        old = before.get(f["key"])
        first = old[2] if old and old[1] == "open" else today
        db.execute("INSERT OR REPLACE INTO flags(key, rule, severity, title, first_seen, last_seen, status, resolved_on) VALUES(?,?,?,?,?,?,'open',NULL)",
                   (f["key"], f["rule"], f["severity"], f["title"], first, today))
        f["first_seen"] = first
    keys = {f["key"] for f in flags}
    for k, (sev, status, first) in before.items():
        if status == "open" and k not in keys:
            db.execute("UPDATE flags SET status='resolved', resolved_on=? WHERE key=?", (today, k))
    db.commit()
    began = min([v[2] for v in before.values()] + [today])
    for f in flags:
        f["is_new"] = f["first_seen"] > began and (TODAY - datetime.date.fromisoformat(f["first_seen"])).days <= 1
    # new since the last run: not seen before, back after clearing, or raised from watch to act. Nothing counts as new on the very first run.
    fresh = [f for f in flags if before and (f["key"] not in before or before[f["key"]][1] == "resolved" or (before[f["key"]][0] == "watch" and f["severity"] == "act"))]
    week_ago = (TODAY - datetime.timedelta(days=7)).isoformat()
    cleared = [{"title": t, "resolved_on": r} for t, r in db.execute("SELECT title, resolved_on FROM flags WHERE status='resolved' AND resolved_on >= ? ORDER BY resolved_on DESC", (week_ago,))]
    return fresh, cleared, began


def main():
    global MULTI
    plain_output()
    db = connect()
    D = load(db)
    if not D["workspaces"]:
        sys.exit("The database is empty. Run refresh.py first, or run.py for every step.")
    MULTI = len(D["workspaces"]) > 1
    systems = judge_systems(D["rule_cube"])
    load_filtered(D, [s["name"] for s in systems if s["verdict"] == "filtered"])
    senders = judge_senders(D)
    flags = build_flags(D, systems, senders)
    diagnosis = build_diagnosis(D, systems, senders)
    fresh, cleared, began = keep_history(db, flags)
    payload = {
        "meta": {"generated_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "pulled_at": max((c["pulled_at"] for c in D["workspaces"]), default=""),
                 "checked_on": D["checked_on"], "tracking_since": began, "first_email_dates": D["exact"], "window_from": D["window_from"],
                 "time_zone": datetime.datetime.now().astimezone().tzname() or "local time", "looked_up": bool(db.execute("SELECT 1 FROM recipient_fronts LIMIT 1").fetchone()),
                 # the numbers the page needs to repeat a rule by itself (its by-workspace verdict, which weeks are complete)
                 "rules": {"through": THROUGH, "filtered": FILTERED, "fresh_days": FRESH_DAYS}},
        "workspaces": [c["name"] for c in D["workspaces"]],
        "campaigns": compact(D["campaigns"], ["id", "workspace", "name", "status", "created", "matching", "steps", "last_sent", "leads"]),
        # every receiving system with its verdict (see judge_systems), and what PlusVibe's own labels turn out to be
        "systems": systems, "labels": compact(D["labels"], ["label", "front", "n"]),
        "cube": compact(D["cube"], ["workspace", "campaign_id", "sender", "front", "week", "listing", "age", "n", "emails", "r", "r1", "pos", "auto", "bounce", "block", "inseq", "fresh", "fr"]),
        "days": compact(D["days"], ["workspace", "campaign_id", "sender", "front", "day", "r", "pos"]),
        "unsent": compact(D["unsent"], ["workspace", "campaign_id", "front", "paused", "n"]),
        "domains": compact(D["domains"], ["workspace", "domain", "host", "added", "mailboxes", "down", "spf", "dkim", "dmarc", "spamhaus", "surbl",
                                          "sh_since", "su_since", "first_checked", "n", "g_n", "g_r", "f_n", "f_r", "block",
                                          "forward", "web_ip", "hg", "hm", "registered"]),
        "mailboxes": compact(D["mailboxes"], ["workspace", "host", "status", "warmup", "n", "daily_limit", "first_added", "last_added"]),
        "mailbox_problems": compact(D["mailbox_problems"], ["workspace", "email", "host", "status", "warmup", "added", "changed"]),
        "health": compact(D["health"], ["workspace", "host", "mailboxes", "scored", "microsoft", "google", "other", "low_microsoft", "low_google"]),
        "restricted": compact(D["restricted"], ["workspace", "mailbox", "host", "n", "last_seen"]),
        "bounces": compact(D["bounces"], ["workspace", "campaign_id", "sender", "front", "week", "listing", "category", "n"]),
        "bounce_examples": bounce_examples(D["all_bounce_msgs"]),
        "history": compact(D["history"], ["date", "workspace", "host", "domains", "sh_checked", "spamhaus", "su_checked", "surbl"]),
        # each sender: PlusVibe's own counts over time, and how it compares with the other senders in the same campaigns
        "senders": sender_counts(db, D),
        "judged": compact(senders, ["level", "workspace", "unit", "host", "n", "e", "o", "x", "ho", "hx", "ao", "ax", "ro", "rx", "eo", "ex", "status", "human", "auto"]),
        "flags": flags, "cleared": cleared, "diagnosis": diagnosis,
    }
    text = json.dumps(payload, separators=(",", ":"))
    os.makedirs(os.path.dirname(DOC), exist_ok=True)
    with open(DOC + ".tmp", "w", encoding="utf-8") as f:         # written whole, then swapped in, so the page never reads half a file
        f.write(text)
    os.replace(DOC + ".tmp", DOC)

    emailed = sum(x["n"] for x in D["cube"])
    print(f"Dashboard document written: {DOC} ({len(text) // 1024:,} KB; {D['n_leads']:,} leads, {emailed:,} of them emailed)")
    if D["window_from"]:
        print(f"The rules judge contacts first emailed since {nice(D['window_from'])} ({num(sum(x['n'] for x in D['rule_cube']))} contacts); the page still shows every week.")
    print("\nReceiving systems: " + ", ".join(f"{x['name']} {x['verdict']}" for x in systems if x["n"]))
    name = {"act": "Act now", "watch": "Watch"}
    print(f"\n{plural(len(flags), 'flag')}" + (f" ({len(fresh)} new since the last run)" if fresh else "") + ":")
    for f in flags:
        print(f"  [{name[f['severity']]:7}] {f['title']}\n            {f['why']}")
    counts = collections.Counter((s["level"], s["status"]) for s in senders)
    print("\nSenders compared with the others in the same campaigns: " + "; ".join(
        f"{plural(sum(n for (lv, _), n in counts.items() if lv == level), word, many)} ({counts[(level, 'falling')]} falling, {counts[(level, 'behind')]} behind, "
        f"{counts[(level, 'few')] + counts[(level, 'alone')]} with too little to compare)"
        for level, word, many in (("tag", "tag", None), ("domain", "sending domain", None), ("mailbox", "mailbox", "mailboxes"))))
    print(f"\n{plural(len(diagnosis), 'cause')} tested:")
    for d in diagnosis:
        print(f"  [{d['label']:32}] {d['cause']}")


if __name__ == "__main__":
    main()

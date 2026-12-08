"""Shared by the scripts in this folder: where files live, the settings file, and the database on this computer."""
import datetime
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")                  # everything this folder writes. Never shared: see .gitignore
DB = os.path.join(OUT, "deliverability.db")      # the database (SQLite, one file)
DOC = os.path.join(OUT, "dashboard.json")        # the one document the page reads
ENV = os.path.join(HERE, ".env")                 # your settings, your key among them


def load_env():
    """Read .env in this folder into the environment and return the names it set.

    A value in the file wins over one already in the environment, so the key you put in this folder is the key
    that gets used. Empty values are skipped.
    """
    names = []
    if os.path.exists(ENV):
        with open(ENV, encoding="utf-8-sig") as f:          # utf-8-sig: Notepad on Windows adds a mark at the start
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key, value = key.replace("export ", "").strip(), value.strip().strip("'\"")
                if key and value:
                    os.environ[key] = value
                    names.append(key)
    return names


# Characters that change what a terminal or a reader shows without being seen: control characters (a new line, the
# escape that starts a terminal command), the marks that make text run backwards, and halves of characters that
# cannot be stored.
UNSEEN = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff\ud800-\udfff]")


def clean(value, most=200):
    """Text that came from outside this computer (PlusVibe, a bounce message, a website, a registry), made safe to
    store and to print: characters that cannot be seen become spaces and it is cut at `most` characters. A number is
    written out. Anything else that is not text becomes ''."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return ""
    return UNSEEN.sub(" ", value).strip()[:most]


def plain_output():
    """Let print() show any name on any terminal. A character the terminal cannot draw (an emoji in a campaign name,
    on an older Windows terminal) is shown as '?' and no longer stops the run."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def days(iso):
    """A PlusVibe time (2026-12-08T19:47:49.660Z, always UTC) as days since 1970, or None."""
    if not iso:
        return None
    try:
        t = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        m = re.match(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)", str(iso))
        if not m:
            return None
        try:
            t = datetime.datetime(*map(int, m.groups()))
        except ValueError:                                  # a thirteenth month, a 61st minute
            return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return (t - EPOCH).total_seconds() / 86400


EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)


def from_days(d, form="%Y-%m-%dT%H:%M:%SZ"):
    """Days since 1970 as a UTC time written the way PlusVibe writes its own, or '' for a number no calendar holds."""
    try:
        return (EPOCH + datetime.timedelta(days=d)).strftime(form)
    except (OverflowError, ValueError):
        return ""


# One list of columns per table. A column added here later is added to an existing database the next time it is
# opened, so updating this folder never breaks the history you have collected.
TABLES = {
    # ---- what PlusVibe says now: replaced on every refresh --------------------------------------------------
    "workspaces": ["id TEXT PRIMARY KEY", "name TEXT", "pulled_at TEXT"],
    "campaigns": ["id TEXT PRIMARY KEY", "workspace_id TEXT", "name TEXT", "status TEXT", "created_at TEXT", "lead_count INT",
                  "contacted INT", "emails_sent INT", "replied INT", "bounced INT", "positive INT", "provider_matching INT",
                  "last_lead_sent TEXT", "steps INT",
                  # what the campaign's emails carry that a spam filter can key on (copy_facts in refresh.py)
                  "open_tracking INT", "unsub_link INT", "plain_text INT", "copy_links INT", "copy_sites INT"],
    "mailboxes": ["email TEXT", "workspace_id TEXT", "id TEXT", "domain TEXT", "host TEXT", "status TEXT", "warmup_status TEXT",
                  "daily_limit INT", "created_at TEXT", "warmup_started TEXT", "updated_at TEXT", "warmup_limit INT",
                  "tags TEXT",                       # the names of the mailbox's PlusVibe tags, as a JSON list
                  # PlusVibe's own warm-up scores: the share of warm-up mail that reached the inbox over 7 days
                  "health_overall REAL", "health_google REAL", "health_microsoft REAL", "health_other REAL", "tenant_bounces_7d INT"],
    # one row per lead per campaign. Names, phone numbers and custom fields are never stored.
    # recipient_host is PlusVibe's label (Google, Microsoft, Other, unknown); gateway is the security gateway PlusVibe detected, if any
    "leads": ["workspace_id TEXT", "campaign_id TEXT", "email TEXT", "domain TEXT", "status TEXT", "paused INT", "label TEXT", "labels TEXT",
              "recipient_host TEXT", "gateway TEXT", "sender_mailbox TEXT", "sender_domain TEXT", "sender_host TEXT", "emails_sent INT",
              "last_sent_at TEXT", "created_at TEXT", "contacted INT", "human_reply INT", "positive INT", "auto_reply INT", "bounced INT",
              "blocked INT", "bounce_type TEXT", "bounce_msg TEXT", "bounce_category TEXT", "first_sent_at TEXT", "first_sent_exact INT",
              "replied_at TEXT", "in_sequence INT"],
    "labels": ["workspace_id TEXT", "key TEXT", "name TEXT", "sentiment TEXT"],
    # ---- history: only ever added to ------------------------------------------------------------------------
    # every message that came in: who wrote, the label PlusVibe gave it, and when. The text is never stored.
    "inbox": ["id TEXT PRIMARY KEY", "workspace_id TEXT", "campaign_id TEXT", "lead TEXT", "label TEXT", "at TEXT"],
    # PlusVibe's own count for each mailbox on each day (UTC days)
    "mailbox_days": ["workspace_id TEXT", "email TEXT", "day TEXT", "sent INT", "replies INT", "auto_replies INT", "bounces INT",
                     "positive INT", "new_leads INT"],
    # the date each lead got its first email, fixed the first time the lead is seen as emailed
    "lead_first_contact": ["workspace_id TEXT", "campaign_id TEXT", "email TEXT", "first_contact_at TEXT", "exact INT", "recorded_on TEXT"],
    # one row per sending domain per day checked. NULL means that check could not be made that day.
    # web_forward: 'itself', 'human check', 'no website' or the other site the domain's website forwards to
    "domain_checks": ["checked_on TEXT", "domain TEXT", "workspace_id TEXT", "host TEXT", "first_mailbox_created TEXT", "spf INT",
                      "dkim INT", "dmarc TEXT", "spamhaus INT", "surbl INT", "web_forward TEXT", "web_ip TEXT", "health_google REAL",
                      "health_microsoft REAL"],
    "domain_facts": ["domain TEXT PRIMARY KEY", "registered TEXT", "registrar TEXT", "looked_up TEXT"],
    # the mail system that receives for each recipient domain, from its public mail-server (MX) record.
    # front is NULL when the lookup failed; it is tried again on the next two runs.
    "recipient_fronts": ["domain TEXT PRIMARY KEY", "front TEXT", "mx TEXT", "looked_up TEXT", "tries INT"],
    # every flag the dashboard has raised, kept after it clears
    "flags": ["key TEXT PRIMARY KEY", "rule TEXT", "severity TEXT", "title TEXT", "first_seen TEXT", "last_seen TEXT", "status TEXT",
              "resolved_on TEXT"],
}
KEYS = {"mailboxes": "PRIMARY KEY(email, workspace_id)", "labels": "PRIMARY KEY(workspace_id, key)",
        "mailbox_days": "PRIMARY KEY(workspace_id, email, day)", "lead_first_contact": "PRIMARY KEY(workspace_id, campaign_id, email)",
        "domain_checks": "PRIMARY KEY(checked_on, domain, workspace_id)"}
INDEXES = ["CREATE INDEX IF NOT EXISTS leads_key ON leads(workspace_id, campaign_id, email)",
           "CREATE INDEX IF NOT EXISTS leads_domain ON leads(domain)",
           "CREATE INDEX IF NOT EXISTS inbox_ws ON inbox(workspace_id, lead)"]


def connect():
    """Open the database, creating the file, the tables and any missing column."""
    os.makedirs(OUT, exist_ok=True)
    db = sqlite3.connect(DB)
    for table, cols in TABLES.items():
        db.execute(f"CREATE TABLE IF NOT EXISTS {table}({', '.join(cols + ([KEYS[table]] if table in KEYS else []))})")
        have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for col in cols:
            if col.split()[0] not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
    for index in INDEXES:
        db.execute(index)
    db.commit()
    return db

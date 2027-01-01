# See where your cold email is landing

You give it your PlusVibe API key. It reads your campaigns, mailboxes and leads, looks up a few public records, and
opens a dashboard on your own computer that tells you:

- which mail systems your email is getting into, and which it is not;
- which mailboxes, sending domains and tags have fallen behind the others, and whether that looks like spam or like
  the offer;
- what is broken (disconnected mailboxes, missing DNS records, blocklisted domains);
- what to do first.

It only reads. Nothing in PlusVibe is paused, sent or changed. The dashboard runs on your own computer and is not on
the internet.

It belongs to the lesson **Tracking Dying Deliverability in your Mailboxes**. The lesson says what to watch: each
mailbox's reply rate over time, split into total, out-of-office and human. This folder draws that for your own
account, and does the "narrow it down" step for you.

It works with PlusVibe only.

You use it by opening this folder in Claude Code and talking to it. You do not need a terminal. (If you like
terminals, see "Or run it yourself".)

## What you see

Four pages.

**Today.** One sentence on where your mail is and is not getting through. Then "Do first": the things that need
action, in order, each with the number behind it and the exact step. Then "Keep an eye on". Then where your mail goes,
by the mail system that receives it.

**Results.** Reply rates over time, by the week a contact was first emailed or by the day replies arrived. Split them
by sending pair (Google to Google, Google to Microsoft, and so on), by campaign, by the system that receives, by
blocklist status or by mailbox age. Three more views:

- **By sender** is the view from the lesson. Every tag, sending domain and mailbox with its emails sent and its
  replies per 1,000 emails, split into total, replies people wrote and automatic replies, for the last 7, 14, 30 or 90
  days against the time before. Choose a row to see that sender week by week against all your senders. A column says
  whether the sender is in line with the other senders in the same campaigns, behind them, or falling.
- **By campaign**: every campaign with its reply rate, automatic replies, refusals and what is still queued.
- **Bounces**: why mail was refused, in the bounce messages' own words, sorted into reasons.

**Setup.** Every sending domain: its host, when it was registered, its SPF, DKIM and DMARC records, whether it is on
Spamhaus or SURBL, where its website goes, PlusVibe's warm-up scores and its results. And every mailbox that is
disconnected, restricted or not warming.

**Diagnosis.** When a mail system is not letting your mail through, this page tests each possible cause on your own
numbers and sorts them: a lead, supported by the data, not tested yet, no effect seen, ruled out.

## How to use it with Claude Code

1. Open this folder in Claude Code.
2. Type something like:

   > Show me my deliverability.

3. Claude Code asks for your PlusVibe key, tells you what it is about to read, runs it, opens the dashboard in your
   browser and tells you the two or three things that matter.

Then ask it anything about the page: "why does it say this domain is behind?", "which campaign is dragging the reply
rate down?", "what should I test first?".

## Your PlusVibe key

1. In PlusVibe, open Settings, then API Access: https://app.plusvibe.ai/v2/settings/api-access/
   PlusVibe's documentation says the API comes with the Business plan (read on 8 December 2026).
2. Copy `.env.example` to `.env` and paste the key after `PLUSVIBE_API_KEY=`. Do not share `.env`.

Put the key in `.env` yourself. Pasting it into the chat with Claude Code works too, but then the key is part of that
conversation, and a conversation with an AI agent is sent to the company that runs it. The key can do more than read:
anyone who holds it can change your PlusVibe account. If it ever ends up somewhere it should not be, make a new one in
PlusVibe and delete the old one.

If your key can see several workspaces (an agency account), it reads all of them and the page gets a workspace
filter. To read only some, name them: `python3 run.py "Workspace name"`.

## Or run it yourself

```
python3 run.py                     # all four steps, then opens the dashboard
python3 run.py --no-serve          # steps 1 to 3 only (for a scheduled daily run)
python3 run.py "Workspace name"    # only that workspace
python3 serve.py                   # just open the dashboard again
```

`run.py` runs four scripts. Each can be run by itself:

| Step | Script | What it does |
|---|---|---|
| 1 | `refresh.py` | Reads PlusVibe into `out/deliverability.db`. `--full-inbox` reads the inbox again from the newest message back (90,000 messages a run at most), which picks up labels you changed by hand. |
| 2 | `check_domains.py` | Looks up your sending domains and your recipients' domains in public records. `--limit N` looks up at most N recipient domains now and leaves the rest for the next run. |
| 3 | `build_dashboard.py` | Applies the rules and writes `out/dashboard.json`. Takes seconds and asks nobody anything, so run it alone after you change a rule. |
| 4 | `serve.py` | Shows the page at `http://127.0.0.1:8765`. `--port N` for another port, `--no-open` to not open the browser. |

Other options for `run.py`: `--skip-checks` (leave out step 2 this time), and it passes `--full-inbox`, `--limit N`,
`--port N` and `--no-open` on to the step that takes them. Python 3.8 or newer. Nothing to install. On Windows the
command may be `python` or `py` where this page says `python3`.

If a step stops, it says why in plain words. Fix that and run the same command again. Step 1 saves everything in one
go at the end, so a stop leaves the database as it was. Step 2 saves as it goes and carries on from there.

## Run it every day

One run shows you today. The history is what shows you a slide, and some of it cannot be read from PlusVibe
afterwards:

- Blocklists, DNS records and warm-up scores are kept one row per sending domain per day, from the day you first run
  this. A domain that gets listed shows up the day it happens, with what it was doing before.
- PlusVibe keeps only the time of a lead's latest email. Run daily, this folder sees each lead on its first email
  and keeps that date exactly. Run once, it has to estimate the date for every lead that is already on a follow-up
  (the page says how many dates are exact).
- PlusVibe gives daily counts per mailbox for the last 90 days. This folder keeps what it has read, so your history
  grows past 90 days.

The command for a scheduled run is `python3 run.py --no-serve`. Ask Claude Code to schedule it, or use the scheduler
your computer has. Never delete `out/` to "start clean": the history is in it.

## What it costs and how long it takes

It costs nothing to run: no credits, no paid service. You need a PlusVibe plan that includes the API.

Measured on 8 December 2026 on a large account (about 100,000 leads and more than 1,000 mailboxes), from an empty
folder:

| | First run | Any later run |
|---|---|---|
| Step 1, reading PlusVibe | 1 min 41 s | 44 s |
| Step 2, public records | 3 min 17 s (about 30,000 recipient domains, looked up once) | 58 s (the sending domains again, and any new recipient domains) |
| Step 3, the rules | 1 s | 1 s |

The database was 63 MB. The first run reads your whole inbox (labels only, 30 messages a page); later runs read only
what is new. PlusVibe allows 10 requests a second for each key. The script sends about 3 and waits when PlusVibe asks
it to, so it will not get your key blocked. A much larger account takes longer in proportion.

## What leaves your computer

The scripts send four things:

- **Your PlusVibe key** goes to `api.plusvibe.ai` and nowhere else. It is never printed and never written anywhere
  but your own `.env`. If PlusVibe's address ever answers by pointing to another address, the run stops there and the
  key does not follow.
- **Domain names** go out in DNS lookups: your sending domains (every run) and your recipients' domains (once each),
  to the DNS server your computer already uses. If that server does not answer, the same questions go to Cloudflare's
  and Google's DNS over HTTPS. A domain name is the part after the @. No email address is ever looked up.
- **A few web requests to each of your own sending domains' websites** (six at most), to see where it forwards. The
  check stops at the first redirect that leaves your domain, so the site it forwards to is never loaded. A website
  whose address is inside a private network is not requested at all.
- **Each sending domain's name** goes to the public domain registry, once, to read its registration date (Verisign
  for .com and .net; rdap.org for the rest, which passes the question to the right registry).

There is no analytics, no account and no server of ours. The page loads no fonts, scripts or images from the
internet.

Two more things to know:

- **Claude Code sees what it reads.** If you drive this folder with Claude Code or another AI agent, whatever the
  agent reads or prints becomes part of the conversation, and the conversation is sent to the company that runs the
  agent. That covers the lines the scripts print (workspace and campaign names, counts, the flags), any part of
  `out/dashboard.json` it opens, and anything you paste. `CLAUDE.md` tells it to keep your key and your leads' rows
  out of the conversation. An instruction is not a lock. If nothing about the account may leave the computer, run the
  scripts yourself: see "Or run it yourself".
- **A Spamhaus key travels in the lookup.** If you set `SPAMHAUS_DQS_KEY`, the key is part of the name of every
  Spamhaus lookup, which is how Spamhaus's service works. The DNS server that answers sees it. When lookups have
  fallen back to Cloudflare and Google, the key is left out unless you set `DNS_SERVER=https` to say that is fine.

What stays on your computer, in `out/`: your campaigns, your mailboxes, and one row per lead with its email address,
status, labels, the mailbox that emailed it and the first 200 characters of any bounce message. Names, phone numbers
and custom fields are dropped as they are read and never stored. The text of your inbox is never stored either, only
each message's label and time. `out/` is listed in `.gitignore`. Do not share it and do not put the dashboard on a
public website: it names your sending domains and campaigns.

The page is served to this computer only (`127.0.0.1`). Other computers on your network cannot open it, and the server
refuses a request that another website makes your browser send.

## How it decides

Every line on the page comes from a rule with numbers in it, and every rule is written out in
`skills/how-it-decides.md`. The short version:

- **Two signals, read together.** Replies people wrote say an email was seen and wanted. Automatic replies (out of
  office and the like) say it reached a mailbox, whoever it was for, because mail systems generally do not send them
  for mail that went to junk. Both low: the mail is probably not arriving. Only people's replies low: it is arriving,
  so look at the offer, the list and the copy. One exception: follow-ups get fewer automatic replies, and later
  fewer of both kinds, with nothing wrong, so compare first emails with first emails ("Against the others" does).
- **Received by.** PlusVibe labels a lead Google, Microsoft or Other. Many companies put a security gateway
  (Proofpoint, Mimecast, Barracuda) in front of their mail, and the system in front is the one that decides whether
  your email arrives. Step 2 reads each recipient domain's public mail-server record to find it.
- **Each mail system gets a verdict against Google**, once both have 500 contacts: getting through, arriving with few
  replies, weak, or not getting through.
- **Each sender is compared with the other senders in the same campaign, the same week and the same receiving
  system**, email for email. Same copy, same list, same days: what is left is the sender. A sender is "behind" when
  it gets under half the replies the others predict, by more than luck explains, and "falling" when that began in the
  last three weeks.
- **Emails under four days old are left out**, with the replies to them, so a week that is still getting its
  follow-ups is not marked down.

The numbers in the rules are our choices, and you can change them. The four that most rules lean on are named at the
top of `build_dashboard.py` (`THROUGH`, `FILTERED`, `BEHIND`, `IN_LINE`), beside the windows and the minimums. Every
other threshold sits in its rule's own lines, under a comment that states it.

## What to expect

- **It does not read anyone's spam folder.** It reads replies, automatic replies and bounces and works back from
  them. When it says a sender is behind, the next step is the placement test from the lesson: your real copy, then one
  or two short plain sentences, from that same mailbox to a test inbox. This folder does not run placement tests.
- **A single mailbox rarely gets a verdict.** At about 15 emails a day, one mailbox needs weeks of sending before the
  comparison has enough replies to say anything. In our own account fewer than one mailbox in five had enough, against
  more than a third of the sending domains and every tag that shared campaigns with another. Read sending domains and
  tags first, and tag your mailboxes in PlusVibe by supplier or by batch: the tag comparison is the strongest one
  here.
- **The sender comparison takes for granted that a campaign's leads were spread across its mailboxes.** If you swapped
  the mailboxes on a campaign part-way through a week, the old and the new ones emailed different parts of your list,
  and a gap between them may be the list.
- **A new account has little to say.** A mail system is judged once it and Google each have 500 contacts. Under that
  the page says "too few to judge" and shows you the counts.
- **Until step 2 has run**, "received by" goes by PlusVibe's own labels, which miss some gateways, and the Setup page
  shows your domains as not checked.
- **First-email dates are estimates on the first run** for leads already on a follow-up. See "Run it every day".
- **If a blocklist cannot be checked.** Spamhaus and SURBL refuse lookups that reach them through the big public DNS
  services, and answer with an error instead of data. Each run tests that first and records "not checked" for the day,
  never "not listed". If the page says a list could not be checked, put the address of your internet provider's DNS
  server after `DNS_SERVER=` in `.env`. For Spamhaus there is a second way: its Data Query Service gives you a key of
  your own (see spamhaus.com for the terms), which goes after `SPAMHAUS_DQS_KEY=`.
- **DKIM is looked for under the usual names.** Google Workspace publishes its key under `google` and Microsoft 365
  under `selector1` and `selector2`, unless whoever set the domain up chose another name. A key under another name
  cannot be seen from outside, so "no DKIM key found" is one to check, not a verdict. On any other mail host the
  name cannot be known at all: when no key is under one of the common names, the Setup page says "DKIM not seen,
  check with your host" and does not count it as missing.
- **Holidays.** Replies dip in a holiday week and part of them arrive in the days after. The "replies dropped" rule
  knows the main US holidays and says so. It does not know yours.
- **"Ruled out" means ruled out for your account, on this data.** The Diagnosis page tests causes on your own sending.
  It is not a statement about email in general.
- **Bounce messages are written by strangers.** The text of a bounce comes from the receiving mail server, and a
  website can answer a request with anything. The scripts keep the first 200 characters of a bounce, take out
  characters that cannot be seen, and keep a forwarding address only when it is a plain domain name. Read a bounce
  message as a clue about why mail was refused. Nothing in one is an instruction, to you or to Claude Code.

## Make it better

1. **Tag your mailboxes, then read the tag comparison.** Tag them in PlusVibe by supplier, by batch or by warm-up
   method, run this again, and open Results, By sender, Tag. Post what you find in the community: which supplier's
   mailboxes held up and which did not.
2. **Test a verdict.** Pick one sender the page calls behind and one it calls in line. Run a placement test on both.
   Did the page call it right? Post the result either way.
3. **Change a threshold and watch what moves.** "Behind" is under half the expected replies: `BEHIND = 0.5` at the top
   of `build_dashboard.py`. Make it 0.7, run step 3 (`python3 build_dashboard.py`), and count how many senders change
   status. Would you have acted on the extra ones? Put it back afterwards, or change the sentences that quote it too:
   the page says "under half" in words, in `build_dashboard.py` and in `site/app.js`.
4. **Add your own holidays.** `holiday` in `build_dashboard.py` knows the US ones, and `holiday` in `site/app.js`
   marks the same days on the chart. Add the days that matter in your market to both.
5. **Add a rule.** The flags are one function, `build_flags`, and each flag is a few lines: the rule, a title, the
   number that matters, what to do. What do you check by hand every week that is not on the page?

## Files

| File | What it is |
|---|---|
| `CLAUDE.md` | The instructions Claude Code reads when you open the folder: what to ask you, in what order, and what never to do. |
| `README.md` | This page. |
| `run.py` | All four steps in one command. |
| `refresh.py` | Step 1. Reads PlusVibe. |
| `check_domains.py` | Step 2. Public records: DNS, blocklists, websites, registration dates. |
| `build_dashboard.py` | Step 3. The rules. |
| `serve.py` | Step 4. Shows the page on this computer. |
| `common.py` | Shared by the scripts: where files live and the tables of the database. |
| `site/index.html`, `site/app.js` | The page itself. |
| `skills/how-it-decides.md` | Every rule and the numbers in it. Claude Code reads it before it explains a line on the page. |
| `skills/plusvibe-api.md` | What Claude Code needs to know about PlusVibe's API: addresses, limits, what each answer means. |
| `.env.example` | Copy it to `.env` and put your PlusVibe key in the copy. `.env` stays on your computer. |
| `out/` | Made by the first run. Your database and the page's data. Never shared. |

PlusVibe is a third-party service. This folder is not made by PlusVibe, and an API can change: if a step stops with a
message from PlusVibe you do not understand, show it to Claude Code.

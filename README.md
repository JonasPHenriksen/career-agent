# Career Agent

A personal job-search agent that runs on your own computer or home server. It learns what you've actually done and how you
write from your own documents, finds and ranks jobs, drafts applications and tailored CVs in your
voice, fact-checks every claim against your real experience, and tracks how each employer treats you.

You stay in charge of one thing: nothing is ever sent without you pressing Send.

## Start it

```bash
./start.sh
```

It starts the app and opens <http://127.0.0.1:8765>. The first run installs what it needs. Ctrl+C stops it;
stopping in the middle of work is safe: unfinished tasks go back in the queue and run on the next start. To have it
run all day, run it as a service on a server ([On a server](#on-a-server)).

To end a long job for good, **Cancel everything waiting** on the Tasks page drops everything that is waiting in the
queue. To open the app without it starting any work, switch on **Hold all automatic work**
under Settings → Automation: no job sources are checked and no model is used until you press Resume in the banner
at the top. What you start yourself still runs.

**Work only while the app is open** (Settings → Automation, on by default) is for an app that runs all day, as on a
server: it uses a model and visits job sites only while one of its pages is open and in view on some device (every
page checks in every few seconds; a hidden tab doesn't). Five minutes after the last page is closed, nothing new
starts. What came due meanwhile (job sources, unfinished work, the weekly checks) waits in the queue and starts
the moment you open the app. The morning summary still goes out, since it uses no model.

The **Today** page walks you through setup:

1. **AI model.** Claude through your Claude subscription (see below): Opus for writing, Sonnet for the rest. That
   is how the app is run and what it is tested on. A local model through Ollama still works where one is installed
   ([Running fully local](#running-fully-local-no-cloud)).
2. **About you.** Name and contact details (printed on your documents; see [what a model sees](#what-a-model-sees)),
   target roles, locations, deal-breakers, things to always or never mention.
3. **Import your documents.** Drop files (PDF, Word, PowerPoint…), or import a whole folder (`~/Documents/Job applications`).
   CVs, every application you've written, reference letters, reports, and emails you sent (Apple
   Mail → Mailbox → Export Mailbox gives an `.mbox` folder; only emails *you* wrote are used).
4. **Check your career database.** Every fact is extracted with a quote from the source document.
   Tick the correct ones, fix or hide the rest. Mark how old applications went (interview, rejected…):
   the ones that got interviews become the main examples of your voice.
5. **Add jobs.** Paste a job link, or add a job-search feed so jobs arrive automatically.

## Your to-do list

The top of **Today** lists what only you can do, numbered in order ("Do this first"). Tick an item off with
**✓ Done**, move it up or down, or add your own. An item with a date waits under **Coming up** and moves into the
list on that day, with a notification. Some items show live progress, e.g. how many facts you've ticked.
The count next to *Today* in the menu is how many are waiting on you.

## What happens automatically

```
job sources ──► quick screening ──► read the ad ──► fit score (0-100, with matches, gaps, best angle)
                                                        │
        you press Write (or, with automatic drafting on, ▼
        the best-ranked until 5 drafts wait)
                        letter + tailored CV in your voice ──► fact check + voice check
                                                        │
                                   you review, edit, ask for changes ("make it shorter")
                                                        │
                PDF / Word, the application page, the email's fields to copy ──► you send it
                                                        │
             tracking: follow-up reminders, paste replies to log them, "no response" after 30 days
                                                        │
                company grades: answer rate, reply speed, real feedback, ghosting, re-posted jobs
```

* **Job sources.** For Jobindex, run a search on jobindex.dk and paste the results page address in
  Settings → Job sources (it becomes an RSS feed automatically). Any RSS/Atom feed works, and so do
  most job sites' search pages (the agent picks out the job links; a page that spreads its jobs over several
  pages is followed through its own page links while they show new jobs). Large employers that skip the job
  boards can be watched on their own career sites: a search page like Vestas', or a Workday site such as
  LEGO's (`…myworkdayjobs.com/<site>`, with its filters in the address). The app checks each site's robots.txt
  and won't add an address the site doesn't allow robots to read. On Jobindex that allows up to two search
  words and a region (`area=storkbh`), but not distance (`radius=`), municipality (`geoareaid=`) or paging
  (`page=`), so a Jobindex feed shows the newest 20 jobs. LinkedIn needs a login, so paste
  LinkedIn job links (or the ad text) by hand.
* **Collect jobs from a page you have open.** A job board's filtered search (category, distance, page 2 and
  on) is closed to robots, and Jobnet has no feed, so the app can't watch them. Drag the *Collect jobs* button
  from Settings → Job sources to your browser's Favourites bar, run the search yourself, and click the bookmark.
  One click takes the whole search: on Jobindex and IT-Jobbank it reads every page of results from your own tab
  (up to 50 pages, a little apart), on Jobnet it presses "Indlæs flere job" until all the jobs show, and you press
  *Send to Career Agent* when it's done. The app fetches nothing from the site: it reads the jobs (Jobindex,
  IT-Jobbank and Jobnet by their layout; any other site after asking, with the same link-picking as a watched
  page), drops the ones it already has and screens the rest. It carries a private key, so a website can't feed
  the app listings on its own. Save the searches you run each week under Settings → Job sources (or from the
  page that opens after collecting): a to-do on Today lists them with links and comes back when one hasn't been
  collected for a week. After each *Send*, the page that opens links straight to the next search still to collect,
  so the weekly run is one search after another.
* **Kinds of job you don't want.** Under Profile → About you, switch off student jobs, internships, part-time,
  temporary, freelance, research posts or volunteer work. Those are set aside by their title before any model
  sees them, so they cost no time or tokens. A job you added by hand, chose to keep or have an application for
  is never set aside.
* **Ads that turn down AI-written applications.** Some ads say that applications written with AI or ChatGPT
  are rejected, or ask you to write it yourself. The application page and the job page then show a warning
  with the ad's own sentence, so you write that letter yourself.
* **Honesty guardrails.** The writer may only use facts from your career database; it never invents
  employers, titles, dates, numbers or skills. A separate fact check then marks every claim in the
  letter and CV as backed, stretched or unsupported, so you fix problems before an interviewer finds them.
* **Your voice.** A style guide is written from your own texts, your best past applications are used
  as examples, and every draft is compared with your own sentence length, paragraphing and phrasing.
  Stock phrases you never use ("passionate about", "brænder for"…) are flagged. The writers also have a list of
  characters you never type (é and other accents, long dashes, curly quotes, …, symbols, emojis); names keep
  their spelling, and the Voice tab names any that slip through in the letter, its subject or the CV. With the fact
  check, a model reads the letter next to your style guide and marks the sentences that don't sound like
  you, each with a plainer version; tick the ones you want and the letter is revised with them. A letter
  that hasn't changed isn't read again. It's its own step under Settings → AI models, so it can use another
  model than the fact check (left on the usual, it uses the Writing model).
* **What a revision changed.** When a revision is done, a pop-up shows what it changed: in the letter, words
  taken out are struck through in red and words put in are underlined in green; in the CV, each line that was
  reworded, added, taken out or moved is listed under its section and job. What you asked for stands above it.
  *Keep it*, *Revert* (back to the draft before, with its fact check; the revised one stays under Versions), or
  *Change it a little* to edit the revised letter and CV lines right there. *See the last revision*, beside the
  status, opens it again. Plain text comparison, no model.
* **Employers are graded too.** Paste a reply and it's classified (template rejection, real feedback,
  interview invite…). Silence is counted. Companies that ghost you or re-post the same job get a low
  grade, and you can block them from automatic drafting.
* **Interview prep.** When you get an interview: likely questions with answers built from your real
  experience, the gaps they may probe, every claim you made, and questions to ask them.

## Your CV, tailored and typeset

The CV for a job is your own CV with small changes, not a new one. Under Profile → **Your CV**:

* **Pick the base.** Choose one of your imported CVs. It is read once into data, word for word, and you can correct
  the result. Switch to another CV at any time; new applications start from the one in use.
* **One base per language.** With a base in Danish and one in English, an application starts from the base in its
  own language, so nothing is translated and the wording is the one you approved. For any other language the one
  in use is translated. Click a base in the list to show, check and correct it.
* **Small changes per job.** The most relevant points and skills first, a point left out, the headline and profile
  turned towards the job, translated if the ad is in another language. Employers, titles, dates and numbers never
  change, and every change is listed in the draft's notes.
* **Typeset in the app.** The CV is laid out by the app itself in two columns with a coloured sidebar. Colour, font, text
  size, sidebar width and the order of the sections are settings on the same page. The application page shows the
  pages, and gives you the PDF and a JSON Resume file that tools like rxresu.me can import.
* **The page is filled.** The lines and the gaps between sections open up as far as they can without adding a page,
  so a CV doesn't end in a blank band, and a CV with more points gets tighter lines instead of a second page. Your
  name is kept on one line, whatever the font.
* **Your photo.** Add a picture under Profile → Your CV and it is printed at the top of every CV, cropped to a
  square. When a job ad asks for applications without a photo, or says they are read anonymously, that job's CV is
  made without it and the list of changes says so. The picture never goes to a model.
* **Your contact details stay here.** Name, email, phone and links come from About you when the CV is typeset; they
  are taken out of a CV's text before a model reads it.

The font is IBM Plex Serif if it's installed where the app runs (free from fonts.google.com), otherwise Charter
(on a Linux server Charis, drawn to the same measurements).

## Retrieval: the right facts for each job

Every document is split into passages and indexed where the app runs: by keywords, and where Ollama is installed
also by meaning (a local multilingual embedding model, `bge-m3`, so Danish and English match). That's used to:

* **Pick the facts that matter for each job.** When your whole career database doesn't fit the model's
  budget (mostly with local models), every role, degree, certification and language is always kept, and
  the projects, skills and things you say about yourself most relevant to the ad fill the rest.
* **Choose example letters** that worked and are closest to the job.
* **Double-check the fact check.** Before a claim is called unsupported, your original documents are
  searched: references, reports, certificates and other papers, never your own earlier applications and CVs
  (what you once wrote about yourself isn't evidence for writing it again). If a passage backs it, you see
  where, and can add it to your career database in one click.
* **Read long documents in parts**, so nothing past page 10 is skipped.
* **Search your documents yourself:** Profile → Documents → *Search your documents*.

Without the embedding model (a server without Ollama, as the app is run now) it uses keyword search alone. Where
Ollama runs, Settings → Search & fact check has a download button (about 1 GB), or run `ollama pull bge-m3`.

## The agent folder: summaries for local models

A small local model can't read your whole career at once. An **agent folder** gives it the big picture in a
few pages. The app looks for `Agents` in its data folder (or set another path under Profile → Documents →
Agent folder):

```
Agents/                       for any AI agent: about you, a map of your files, notes
└── Career Agent/
    ├── profile.md            one page: who you are, now and before, strengths, what you're after
    ├── experience/*.md       one summary per education, job, internship, project, free time
    ├── writing-style-da.md   how you write in Danish, with real sentences of yours
    ├── writing-style-en.md
    ├── facts.jsonl           facts with their source file and a verbatim quote (importable)
    └── sources.jsonl         every source file: what it is, whether you wrote it alone
```

* **When writing**, the letter writer gets the profile and the summaries most relevant to the job (three with a
  local model, six with Claude), and the folder's style guide for the letter's language instead of the app's own.
* **They're never evidence.** The writer may only claim what your career database backs, and the fact check
  compares every sentence with the database and your own documents, not with the summaries.
* **Import facts from the folder** (Profile → Documents) brings in `facts.jsonl`: each fact with its quote, plus
  its source documents, already sorted (your own texts, group work, other people's), so the local model doesn't
  spend hours reading them again. Facts stay unticked until you check them, and importing twice is safe.
  Past applications are stored up to the sign-off and your name: a Google Docs export with several tabs (notes,
  the job ad, private notes) keeps only the letter. A source marked `"use_for_style": false` (e.g. old template
  letters) still gives facts but isn't used as an example of your voice.
* **Edit freely.** It's plain Markdown: fix anything in any editor, on any device, and the next letter uses it.
* The folder is never imported as documents, even when you import a folder that holds it: summaries of your
  documents aren't your documents.

When the app reads documents itself, it now recognises course material (lecture slides, reading material,
assignment texts), which adds no facts, and only texts you wrote alone count as examples of your style.

To write or refresh an agent folder from your own files with AI subagents, and check it before publishing, see
[scripts/agent-folder/README.md](scripts/agent-folder/README.md).

## Running fully local (no cloud)

*Kept for reference: since November 2026 the app is run with Claude only, on a server without Ollama, and local
models are no longer what it is tuned or tested on. The numbers below are from a MacBook Pro.*

It can. With Ollama running, Settings → AI models → pick your local model for both
**Writing** and **Analysis**, then tick **Local only**: cloud models are blocked and nothing leaves
the Mac (except fetching public job ads).

Measured on this MacBook Pro (M1 Pro, 32 GB) with `gemma4:26b-mlx`: about 300 tokens/s reading and
25 tokens/s writing, so roughly 30 seconds per imported document, under a minute to read and score a
job, and a few minutes per full application (letter, CV, fact check). Local work runs one task at a time
in the background.

**Best local setup on this Mac (tested blind, see the report):** `gemma4:31b-mlx` for Writing and
`gemma4:26b-mlx` for Analysis. The dense 31B writes noticeably better letters (about 4 minutes per letter or CV);
the 26B is a mixture-of-experts model that is much faster for reading documents, scoring jobs and fact-checking,
and checks as well as the 31B. With both installed the app picks this automatically. To add the 31B:

```bash
ollama pull gemma4:31b-mlx
```

Tips:
* Any model you pull with Ollama shows up in Settings. On 32 GB, models up to roughly 30B parameters
  (quantised) run; the 31B uses 21–27 GB while running, so close heavy apps while it writes.
* **Context size** (Settings → local model options) defaults to 32k tokens and grows automatically up to
  64k for big requests. With hundreds of facts, raising it helps.
* A good middle ground: **Claude for Writing, the local model for Analysis.** Your documents are read
  locally; only the letter-writing context goes to Claude. The fact check runs on the Writing model by
  default (Settings → Search & fact check), since it's your safety net.

## Switching models, and redoing work

* **Interrupted? Nothing is lost.** Tasks that were running when the app stopped go back in the queue and run
  again on the next start, and results are only saved when a task finishes.
* **It waits for what it needs.** If the computer is offline, or your Claude plan's usage limit is reached (or, with
  a local model, Ollama isn't running: the app starts it), the tasks that need it wait and carry on when it's back, without failing.
  Tasks → *waiting* shows what for. A passing hiccup (a server restarting, a site not answering) is tried again
  after 2, 10 and 30 minutes before it's reported as failed.
* **Each start catches up.** Work an earlier session couldn't finish for one of those reasons is queued again,
  and job sources that failed are checked right away.
* **Switch any time** in Settings → AI models: the next task uses the new model.
* **A model and an effort for every step.** Settings → *Model and effort for each step* lists what the app does
  (screening, reading ads, scoring, reading documents, the letter, the CV, the fact check, the style guide,
  interview preparation, reading replies). Each uses the Writing or Analysis model unless you pick another, and
  each can have its own effort (low to max: how carefully a Claude model works; on a local model, high or above
  switches thinking on).
* **For one run:** every button that starts work has a model and an effort picker next to it, and *Start over* can
  write the letter or the CV again alone.
* **See who made what.** Drafts, fact checks, job readings and scores, documents and the style guide say which
  model made them ("Read by gemma4:26b-mlx (local)").
* **Redo one thing** with the picker next to its button (New draft, Run fact check, Score again, Read the ad
  again, Analyse again, Rebuild): any installed model or Claude, without changing your settings. Earlier drafts
  stay under Versions. A document read again with another model replaces its unticked facts and keeps the ones
  you've ticked or hidden.
* **Redo in bulk:** Settings → *Redo work with another model*, e.g. everything `gemma4:26b-mlx` made, with Claude.

### Claude through Claude Code (your subscription)

With Claude Code installed (the Claude desktop app brings its own copy), pick *Claude through Claude Code* under
Settings → AI models. It uses the Claude plan you're logged in with, so there's no bill per call: calls count against your plan's limits, and tasks wait and retry when you hit one. Log in once in Terminal
(Settings shows the exact command; then type `/login`). The app runs it with every tool switched off, without
plugins, connectors or saved sessions, in an empty folder, so it can only answer. *Local only* blocks it like any
cloud model, and ID and bank numbers are removed first.

Each person uses their own Claude account in the official, unmodified Claude Code, for their own job search. Signing
in happens in Claude Code itself (`/login`, or `claude setup-token`); a token you give the app is kept only in the
Keychain on a Mac (in `secrets.json` in the data folder elsewhere) and handed to Claude Code on the same computer.
The app is not meant to be run as a service for other people.
Anthropic's [legal and compliance notes](https://code.claude.com/docs/en/legal-and-compliance) say what is allowed.

The choices name exact versions, so you always know which model did the work: the newest of each kind (Claude
Opus, Sonnet, Haiku, Fable) first, and the older versions your plan still runs under *earlier versions*. The list
follows your subscription: the app reads the model IDs from the installed Claude Code (which updates itself and
learns about new models), asks each one for a single word through your plan, and keeps the ones that answer as
themselves. That check runs by itself when Claude Code has been updated and once a week (not while automatic work
is on hold), and Settings → *Check again* runs it now. You get a notification when a new model appears, or when one
you use is no longer on your plan; nothing switches on its own.

**Which model for which step?** [reports/model-findings-2026-11.md](reports/model-findings-2026-11.md) has the short
version from real job ads: Claude Opus at high effort for writing, Claude Sonnet for the rest, and why.

**How much better is it?** [reports/claude-vs-local.md](reports/claude-vs-local.md) has a side-by-side
on two real Jobindex ads with identical prompts. A blind reviewer would have sent Claude's version in all
three cases. The local drafts read well at first glance but contained invented motivation, a stale "last
year", overstated experience and a grammar slip; Claude's stayed inside the facts and named the gaps
honestly. The local *fact check* also missed most of those problems, so if you write locally, read the drafts
closely, or let Claude do at least the fact check (Settings → Search & fact check → "Writing model" with
Claude as the Writing model).

### What a model sees

Before anything goes to a cloud model, ID numbers (CPR, etc.), bank and card numbers are removed. Your contact
details are added to the letter and CV where the app runs, not by a model: the app puts no email address, phone
number or home address into a prompt, and takes them out of your base CV before a model reads it. Your name is in
the prompts (a letter is signed). A document you import, or a reply from an employer you paste in, is read as it
is, less those numbers: contact details written in it are seen by the model that reads it. Your photo never goes
to a model.

## Running it

Nothing runs while the app is stopped. While it runs it checks job sources, drafts applications and sends
notifications (drafting an application, draft ready, a daily summary): macOS notifications on a Mac, and on a server
whatever `CAREER_AGENT_NOTIFY_CMD` sends.

### On a server

It also runs on an always-on Linux server, reached from your other devices through a reverse proxy that adds
HTTPS and a login. The app itself still listens on `127.0.0.1` only; the proxy and its login are the server's job.
Run it as a service with `uv run --frozen python -m career_agent --no-browser` (or the virtualenv's own
`python -m career_agent --no-browser`, which needs to write nothing outside the data folder) and these environment
variables:

* `CAREER_AGENT_DATA`: the data folder.
* `CAREER_AGENT_HOSTS`: the names and addresses the proxy serves it under, comma-separated (ports are ignored),
  e.g. `server.local,192.168.0.147,server.tailnet.ts.net`. Requests and form posts addressed to anything else are
  refused, as on the Mac. The proxy keeps the Host header and sends `X-Forwarded-Proto` (uvicorn trusts it from
  `127.0.0.1`). Let `/collect/take` past the login: the Collect bookmark posts there from a job site's tab, and the
  app checks the bookmark's own key.
* `CAREER_AGENT_NOTIFY_CMD`: a command that sends a notification, since there's no Notification Center. It gets
  the title and the message as two more arguments, e.g. `/usr/local/bin/ntfy-notify -t briefcase`.
* `CAREER_AGENT_PROXY_SECRET`: a long random string that the proxy adds to every request it passes on, as the
  header `X-Career-Agent-Proxy` (in Caddy: `header_up X-Career-Agent-Proxy {env.CAREER_AGENT_PROXY_SECRET}`). With
  it set, the app answers only requests that carry it, so nothing else on the server can go round the login by
  asking `127.0.0.1:8765` itself. `/api/queue` and `/health` stay open for health checks. Keep it out of git, in
  a file only you can read that both the proxy and the app's service take their environment from.
* `CAREER_AGENT_CHROMIUM`: the system's own Chromium, e.g. `/usr/bin/chromium` on Debian. The app opens job pages
  in a browser, and the Chromium that Playwright downloads never changes until Playwright does, so on a server it
  falls behind on security fixes. The system's package gets them with the system's updates. Named here, it is the
  only browser the app uses, with Chromium's own sandbox on: if it won't start (a new Chromium that the app's
  Playwright can't drive, say), no page is opened in a browser and Today says so, until Playwright is moved up.

An app that opens strangers' web pages on a server at home should also be fenced in by the server: no way to the
home network, and nothing of the server user's files beyond its own code and data. That is the service's job, not
the app's (with systemd: `IPAddressDeny`, a `TemporaryFileSystem` home with the checkout and the data folder bound
in, `PrivatePIDs`, `NoNewPrivileges`). The app is written to run that way: it writes only to its data folder and
to the temporary folder (Claude Code, which it starts, also needs the folder its login is kept in).

It runs all day there, but with **Work only while the app is open** (the default) it uses a model and visits job
sites only while you have it open. The data folder belongs in the server's own backups; the app keeps consistent
copies of the database there (`data/snapshots/`, once a day unless you set it otherwise), since a copy of the live
file taken mid-write may not open.

What's different there: letters use Liberation Sans in
place of Arial (Gelasio in place of Georgia) and CVs Charis in place of Charter, fonts drawn to the same
measurements; `.doc`, `.rtf` and `.pages` files have to be saved as PDF or Word first; API keys are kept in
`secrets.json` in the data folder (readable only by you) instead of the Keychain; and Claude Code has to be
installed for the server's user, and either logged in there or, better on a server, given a token of the app's own
(`claude setup-token`; the app looks for it as `CLAUDE_CODE_OAUTH_TOKEN` in its environment, then in `secrets.json`),
so the service needs nothing of that user's own Claude Code folder.

**Switching it off and on.** On the home server it runs on (its units, the Caddy login and the firewall rule are
described in that server's host-maintenance README), one script does both, and keeps every file:

```bash
./load-offload.sh offload
```

stops the app, its login page and its login container, keeps them off after a reboot, and closes port 8484: the
app then only sits on disk, with its data folder still in the server's backup. It waits while a task is running
(`offload --now` stops it anyway; the task goes back in the queue).

```bash
./load-offload.sh load
```

brings it back as it was and waits until the app answers; `./load-offload.sh status` says which it is. It is
offloaded since 21 December 2026.

## Your data

Everything lives in `./data` (or `--data /some/folder`): the SQLite database, uploaded files and
exported PDFs. Settings → Your data → *Download a backup* gives you a zip. The app only listens on
`127.0.0.1`, refuses requests addressed to other hosts (on a server: other than the names in
`CAREER_AGENT_HOSTS`), and blocks cross-site form posts, so websites you visit can't talk to it. Its pages run no
script but the app's own. It reads only the public internet: an address on the computer it runs on, the home
network or a tailnet is refused, in the plain fetch and in its browser, wherever a feed, an ad or a redirect points
(a name is judged by the address it stands for when the app asks). No download is read without end: the plain
fetch gives an answer up at 25 MB (counted as unpacked) or two minutes.

### Backup

Settings → Your data → **Download a backup** gives you one zip with all your personal data, on whatever device you
have the app open: the database (your profile, jobs, applications and settings), your files, exported PDFs, your
notes and the agent folder. Passwords and API keys are never in it.

On a server, the data folder is also in the server's own backups, and the app keeps a consistent copy of the
database in it every day (see Undo anything below).

**Restoring.** Each zip has a `README.txt`: stop the app, move `career.db`, `career.db-wal` and `career.db-shm` aside
in the data folder, put the backup's `career.db` there, copy `files/`, `exports/`, `notes/` and `Agents/` back, and
start again.

### Undo anything

Every change to your data is recorded before it happens, so nothing is lost by a click:

* **Undo** appears in the message after anything you change: a deleted fact, an edited letter, a removed job.
* **History** (in the menu) lists every change, newest first: yours and the agent's (reading documents, tidy-ups,
  scoring). Open an entry to see each field before and after, and undo it. Undo puts every row back exactly as it
  was, with the same id; a deleted application comes back with its saved drafts and timeline, a deleted document
  with its facts and search passages. If something was changed again since, it says what and asks before undoing.
  An undo can itself be undone.
* **Recently deleted** on the career database tab brings back a single fact, including facts a tidy-up merged away.

Your own changes and every deletion are kept for good; the agent's own edits (mostly jobs scored again) are kept
for 90 days. Not recorded: search passages and embeddings (rebuilt when needed), the model-call log and the task
queue. Changes made outside the app, such as with the `sqlite3` command, can't be seen by the history, so the app
also makes full copies of the database in `data/snapshots/`, when it starts and while it keeps running. **Settings →
Your data → Snapshots** says how often (every 24 hours, unless you change it) and how many are kept (the newest 7;
0 = endless).

The career database has eight kinds of fact: experience, education, projects, smaller programs and utilities,
skills, certifications, languages and about me. A result is never a fact of its own: it is written into the
project, job or education it came from, so each project reads as what it was, your part and the result. The tab
groups each kind by where it happened, newest first: your job or education there names the place and gives its
years, and spellings such as "Nordvik" and "Nordvik P/S" count as one place. Skills are grouped by area instead,
and each says how well you know it (used at work, used in a larger project, coursework, insight only), which the
writer sees, so insight is never written up as experience.

A fact remembers the titles of the facts that were merged into it. Reading a document again, or importing the
agent folder again, doesn't bring those back as facts of their own.

## Troubleshooting

| Problem | Fix |
|---|---|
| A job site blocks fetching | Paste the ad text on the job's page (“Paste the ad text and I'll work from that”). |
| Claude work waits or fails | Tasks → *waiting* says why: your plan's limit (it tries again by itself) or Claude Code not logged in (run `claude` as the app's user and `/login`). |
| “The app wasn't allowed to read that folder” | Use the upload box, or let the app's user read the folder (on a Mac: give your Terminal app Full Disk Access). |
| Scanned PDFs | They have no text layer. Export or OCR them first (Preview can't; most scanner apps can). |
| `.pages`, `.doc`, `.rtf` files | Save as PDF or Word first, then import that (only a Mac reads them directly). |
| “Ollama isn't running” (local models only) | Open the Ollama app, or run `ollama serve`. |
| “model isn't installed” (local models only) | `ollama pull <model>` in Terminal, then pick it in Settings. |

## For developers

```bash
uv run pytest            # tests (a fake model, no network)
uv run python -m career_agent --port 8765 --data ./data --no-browser
```

| Path | What |
|---|---|
| `career_agent/llm/` | Providers (Claude Code, Ollama), the models your Claude plan offers, JSON schemas, usage tracking, who made what |
| `career_agent/ingest.py` | File, folder and mailbox import; text extraction |
| `career_agent/profile.py` | Document analysis into facts, de-duplication, prompt digests |
| `career_agent/retrieval.py` | Passages, local embeddings, hybrid keyword + meaning search |
| `career_agent/knowledge.py` | The agent folder: summaries and style guides in prompts, importing its facts |
| `career_agent/voice.py` | Style guide, writing statistics, the voice check |
| `career_agent/jobs.py`, `sources.py`, `fetch.py` | Adding, reading, screening and scoring jobs |
| `career_agent/browser.py`, `robots.py`, `access.py` | Pages opened in a headless browser, robots rules, and the sites the app can't read |
| `career_agent/collect.py`, `collect_bookmark.js` | Jobs collected from a search you have open (the bookmark) |
| `career_agent/adcheck.py` | Whether an ad is still up, and the second look at jobs that dropped out of sight |
| `career_agent/places.py`, `rank.py`, `jobkinds.py` | Distance from home, the rank (see `docs/reliability-and-ranking.md`), kinds of job you've switched off |
| `docs/left-as-it-is.md` | What the final review knew about and chose not to change, and why |
| `career_agent/health.py` | Data checks: the rule checks, the weekly ad-reading check and proof |
| `career_agent/openapps.py`, `brand.py` | Open applications to employers near you; an employer's colour for its CV |
| `career_agent/suggestions.py`, `review.py`, `compare.py` | Pending changes to the career database, the review screen, what a revision changed |
| `career_agent/emails.py`, `attachments.py` | The emails' fields to copy; diplomas and references to send along |
| `career_agent/privacy.py`, `keychain.py` | Numbers removed before a cloud model reads a text; where a token is kept |
| `career_agent/db.py`, `settings.py`, `config.py`, `notify.py` | Storage and migrations, settings, paths, notifications |
| `career_agent/writer.py` | Letters, CVs, revisions, fact check, interview prep, follow-ups |
| `career_agent/cvdata.py`, `cvrender.py`, `cv_templates/` | The CV as data: base CVs, tailoring, JSON Resume; typesetting with Typst |
| `career_agent/exporter.py` | PDF/Word rendering |
| `career_agent/tracker.py`, `companies.py`, `insights.py` | Timeline, ghosting, employer grades, stats |
| `career_agent/tasks.py` | Background queue, worker and scheduler, retries after passing errors |
| `career_agent/redo.py` | Redoing work with another model, one item or in bulk |
| `career_agent/todos.py` | Your to-do list and dated reminders |
| `career_agent/history.py` | Recording every change, undo and restore, the daily database copy |
| `career_agent/backup.py` | The backup zip you download |
| `career_agent/web/` | FastAPI app, templates, CSS, a little JS |
| `scripts/eval/letters.py` | A small benchmark: the same letters from several models, fact-checked by one checker, laid out blind for you to rank (results in `data/eval/`) |

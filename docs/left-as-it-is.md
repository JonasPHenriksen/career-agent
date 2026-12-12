# What the final review left as it is, and why

In December 2026 the whole app was reviewed: seven reviewers over every part of the code and a copy of the data,
each finding checked, the fixes reviewed again. After it the app counts as finished. This is the list of what that
review knew about and chose not to change, with the reason for each, so that nobody finds the same things again and
wonders whether they were missed.

None of these is a fault in daily use. Each is here because fixing it costs more (new parts, changes to the most
central code, or model use) than the thing it guards against. If one of them ever does show up in practice, that
changes the sum, and the entry says where to start.

## Security

**A site that answers with one address when checked and another when read.** The app only reads the public
internet: a name is looked up and judged before every request (`fetch.public`, `browser._route`). But the program
that then connects, the HTTP library or Chromium, looks the name up again by itself. A site with its own name
server, built for this, could answer "public" the first time and an address on the home network the second, and so
have the reading browser send requests it cannot see the answers to at devices at home.
*Why left in the app:* closing it inside the app needs a filtering proxy between the app and the internet that
connects to the very address it checked, for Chromium too: a new part to run and keep working.
*Closed from outside, on the server (12 December 2026):* the service the app runs in is refused every private
address by the kernel (systemd's `IPAddressDeny`), whatever name the address was reached under. So the trick has
nowhere to go there. It still stands where the app runs without such a fence, on a computer of your own: there it
guards what any page opened in an ordinary browser on that computer can already try.

**The bookmark's key can be read by the job site you click it on.** The "Collect jobs" bookmark runs on the job
site's own page and carries the key that lets it hand listings to the app.
*Why left:* that is how a bookmark of this kind works; there is no place to hide a key from the page it runs on.
All the key allows is handing in listings, which are screened like any other and can only be http(s) links. A new
key is one click under Settings.

**The reading browser has no size limit of its own.** A download by the plain fetch is given up at 25 MB or two
minutes (`fetch._send`). A page opened in Chromium has time limits on every step, but nothing counts what it
loads or how much memory its scripts take.
*Why left:* Chromium runs as its own process inside the server's 3 GB memory limit, so the laptop is safe. See "A
task that stops the app every time it runs" below for what is still possible.

**A page that takes over the browser.** The app opens pages chosen by strangers in Chromium. Three things stand
between such a page and the server: Chromium's own sandbox, which the app always asks for; a browser that keeps
getting its security fixes (on a server, the system's own Chromium, `CAREER_AGENT_CHROMIUM`); and the server
fencing the whole service in (no way to the home network, none of the user's other files, its own process space).
*What is left:* whoever got through all three would hold what the service itself must have: the career data and
the app's own Claude token (on the server the app has one of its own, so the user's Claude login and Claude Code
folder are not in its reach). And the service runs as the server's ordinary user.
*Where to start:* a user of its own for the app, so that not even the kernel's idea of who it is is shared.

**A robots.txt bigger than the download limit counts as no rules.** A rules file the app cannot read because the
site is down or failing means the site is not read. One that is given up as too big (over 25 MB) is treated like a
site without the file.
*Why left:* no real site has one; the standard for these files only asks a robot to read the first 500 kB.
*Where to start:* `robots.rules_for`, where a failed read is sorted into "no rules" or "not read just now".

## Writing

**A tailored CV's job titles and numbers are held only by the prompt.** In code, a tailored CV cannot change the
name of an employer or a school, or a date: whatever the writer returns, those are put back as your base CV has
them (`cvdata.keep_base_facts`). Job titles, numbers and the wording of each line rely on the writing prompt and
on the fact check afterwards.
*Why left:* every tailored CV made up to the review was checked and was clean, and the fact check reads the CV
against the career database before you send it. Enforcing titles and numbers in code would mean matching free
text, which gives false alarms on every honest rewording.

**An ad in a third language uses your earlier applications as style examples.** A language with a style guide
(Danish and English) gets the guide and no examples. For any other language there is no guide, and the writer is
shown earlier applications as examples instead, those in the same language first (`writer.examples_block`).
Earlier applications were themselves drafted with a model, so they are a weaker picture of your own voice than a
guide.
*Why left:* the search is for jobs near home, where ads are in Danish or English.
*Where to start:* a style guide for that language in the agent folder; nothing in the code needs to change.

**Reverting a revision forgets what you answered about the revised draft.** Reverting puts back the draft from
before the revision together with the fact check and voice read it had then (`compare.revert`). What you answered
or confirmed in the fact check of the revised draft is not carried back.
*Why left:* it only happens when you answer and then revert, the answers are a line or two, and carrying them back
would mean deciding which of them still fit the older text. The revised draft, with its answers, stays under
Versions.

## Jobs

**Two listings may stay in the inbox as two jobs though they are one.** The rules (same employer and title, same
place, nearly the same text) only suggest that two listings are one opening; a job is hidden as a copy only when a
model that read both ads is certain. At the review one pair was left because the model was not certain: the same
title, but the two ads list different places.
*Why left:* this is the rule working as meant. Hiding a job that is different costs far more than seeing one
twice, and "Keep it as its own job" is there for the times the rule errs the other way.

**Ads that turn out to be too far away, or a copy, are read by the model first.** At the review 42% of all ads read
in full ended as "too far" or "a repeat", so those reads were spent on jobs that were then set aside.
*Why left:* where the job is and whether it is remote is only known from the ad itself, and the check for a repeat
compares the two texts. Catching them earlier means guessing from the listing's one line, in `jobs.parse`, the
function that has been reworked most. The cheaper ways to save model use come first; they are in
`reliability-and-ranking.md` under "If the model use gets too high".

## Keeping it running

**A task that stops the app every time it runs.** Tasks that were running when the app stopped go back in the
queue at the next start (`tasks.recover`), with no count of how often that has happened. If one task could bring
the app down by itself, the app would start, run it and go down again until that task is cancelled or automatic
work is put on hold (Settings → Automation).
*What is left that could do it:* a page in the reading browser built to take memory without end. When the app and
its helpers pass 3 GB the server stops the whole unit and starts it again (`MemoryMax`, `OOMPolicy=stop`). The
plain fetch can no longer do it, since a download is given up at 25 MB.
*Why left:* it takes a page made for the purpose, the laptop itself stays safe, and you would see it at once (the
app restarting every few minutes while that one task is in the queue). Counting stops per task needs a new column
and a rule for when a task has "stopped the app too often", for a case nobody has seen.
*Where to start:* a counter raised in `tasks.recover` for tasks found still running, and a task set to failed, with
Retry, once it has been found that way three times.

**The code for a model server on the same computer goes around the download limit.** The calls to a local model
server (Ollama, in `retrieval.py`, `tasks.py` and `llm/`) use the HTTP library directly.
*Why left:* that is a program on the same computer, not a site, and local models are switched off. The test
`test_every_request_to_a_site_goes_through_the_limit` names these files, so a new direct call anywhere else fails
it.

## Not now, but written down

Ways to lower the model use (switching off sources that never gave a job worth a letter, setting aside ads two
levels above yours before they are scored, lower effort for the mechanical steps, stricter screening) are not
"left" but waiting: see "If the model use gets too high" in `reliability-and-ranking.md`.

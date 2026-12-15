# Job Application Agent

By **[Amr Alkhatib](https://amralkhatib.de)**, Information Engineering student at TUM Heilbronn. More projects at [amralkhatib.de](https://amralkhatib.de).

A personal assistant that finds working-student and tutoring jobs around Heilbronn, in Mannheim, Stuttgart and Karlsruhe, or remote,
scores them against your CV with fixed rules, drafts tailored applications with Claude, and helps
you apply. **You choose what it may send** with `applying.mode` in `config.yaml`:

- `assist` (the default): it saves email drafts and fills forms; you review, edit and click send.
- `apply_for_me`: on the one job you press it on, **Apply for me** submits the company's form and
  **Send email** sends the email application. It stops and asks you whenever it can't do a step
  safely, and keeps a record of everything it sent.
- `autopilot`: not built yet; it works like `apply_for_me` for now.

## How it works

```
every morning ─▶ collect ─▶ dedupe ─▶ rule filters ─▶ rule score ─▶ closed-posting check ─▶ digest
                                                                                              │
  you: review digest ─▶ generate letter / edit / skip ─▶ draft or fill (you send), or Apply for me (it sends)
                                                                                              │
                                                    applied ─▶ follow-up reminder after 7 days
```

| Source | How it is used |
|---|---|
| Arbeitsagentur | Public jobsuche endpoint documented by [bundesAPI](https://github.com/bundesAPI/jobsuche-api). Few searches, 1 s between calls (`delay_seconds`), full ads only for relevant titles (at most 60 per run, `max_detail_requests`). |
| Arbeitnow | Free API, no key. |
| Adzuna, Jooble | Free API keys, kept in the credential store (`jobagent login adzuna` / `jooble`). |
| Greenhouse, Lever, Personio | Public career-page feeds of companies you list in `config.yaml`. |
| SmartRecruiters | Public postings API. SAP (its job site jobs.sap.com runs on SmartRecruiters) and Bosch (many working-student jobs around Stuttgart and in Abstatt) are set up; add more companies in `config.yaml`. |
| Pinpoint career sites | The public `postings.json` of sites like careers.osapiens.com. Add more under `sources: pinpoint: sites`. |
| LinkedIn, Indeed, StepStone | **Never scraped.** You subscribe to their job-alert emails; the agent reads those from your inbox (read-only) and only opens links in your own browser. |

**Filters (fixed rules):** working-student/tutoring role (internships too, scored lower, if `include_internships` is on), any town within 30 km of Heilbronn, within 25 km of Mannheim, Stuttgart or Karlsruhe, or remote, at most 20 h/week,
excluded title words, and a flag (or rejection, your choice) when fluent German is required.
At a **referral company** (see below), remote or hybrid jobs pass from anywhere in Germany.

**Score (0–100, fixed rules):** skills from `profile.yaml` (45), role type (15), location (15),
hours stated (5), language fit (10, or −15 if the ad wants fluent German above your level), field of
study (5), freshness (5), +10 at a referral company, and −10 per topic you want to avoid. Every
point has a reason in the digest. Claude only *explains* the score; it never changes or re-ranks it.

**Referral companies (`referral_companies` in `config.yaml`):** companies where you can ask someone
to refer you, such as SAP and osapiens. Jobs there:
- get extra points (`boost`, 10 by default);
- show a green "Referral possible: ask your contact for a referral before you apply" reminder in the
  digest, and `jobagent apply` repeats it;
- pass the location filter anywhere in Germany when they are remote or hybrid (hybrid ones get a
  flag to ask about office days). Onsite-only jobs far away are still filtered out;
- get a cover letter that never mentions a partnership with your university. Once someone has
  referred you, put their name in `referrer` and the letter mentions it; until then it never claims
  a referral.

**Drafts (Claude Opus 5.5):** cover letter in the ad's language (German or English), the 2–3 most
relevant projects, and answers to usual screening questions. It may only use facts from your CV,
profile and `screening_facts`; anything missing becomes `[TODO: ...]` for you to fill in (in the
`apply_for_me` mode the agent clears these gaps itself before sending, see
[Letter gaps](#letter-gaps)).

**Apply** (every card on the page says which button fits; pressing it also approves the job):
- Ad with an application email → **Save email draft**: an email **draft** with your CV and the letter PDF attached is saved in your mailbox's Drafts folder. You send it.
- Company portal (Personio, Greenhouse, Lever, SmartRecruiters, SuccessFactors, Workday, …) → **Open and fill form**
  (`jobagent apply <id> --assist`) opens the agent's own browser window on your computer and:
  - logs in with the account it has saved for that site, or asks whether to use an existing account
    (you type it once) or **create a new one** (you confirm with `y`; a strong password is generated
    and saved before anything is sent);
  - reads the verification code or link from your mailbox (IMAP, portal's own sender only) and enters it;
  - fills every field it can match from `profile.yaml` (German and English labels), uploads your CV
    and letter, and never overwrites what is already there;
  - tells you what is left on the page: a CAPTCHA that is showing, and required fields that are still
    empty (by their labels);
  - stops. You tick consent boxes, solve CAPTCHAs, click Next (then press Enter to fill the next page) and **click submit yourself**.
- Job only known from LinkedIn / Indeed / StepStone / XING → **Find on company site and fill**: the
  agent's browser opens a web search for the same job; you click the company's own ad and its Apply
  button, press Enter in the terminal window, and it fills the form there. **Open ad** opens the
  board's page in your normal browser instead. No automation on those sites, ever.
- With `applying.mode: apply_for_me`, two more buttons come first (each asks "are you sure?"):
  **Apply for me** fills the company's form *and submits it*, and **Send email** sends the email
  application from your mailbox. See "Apply modes" below.

**Site know-how:** the form filler knows where Personio, Greenhouse, Lever, SmartRecruiters, Workday,
Recruitee, Teamtailor, Workable and Ashby keep their form, CV upload, Next and Send buttons, and how
their "thank you" page looks (`jobagent/sites.py`). Other sites use the generic rules.

**Closed postings:** before the digest opens, one quick request per job on Lever, Greenhouse,
Workday, Ashby, Workable and SmartRecruiters checks that the posting is still open (each job at most
once a day, `closed_check` in config.yaml). Closed ones get the status `closed` and leave the list.
Applying checks once more right before the form opens. Personio and other sites have no clear
signal, so their jobs are never dropped by this check.

**Screenshots:** every filled page is saved as a PNG in `data/applications/<job>/screens/`, plus one
right before submitting and one after, so you can see exactly what was sent.

**Documents:**
- `jobagent letter <id>`: the motivation letter as a PDF in your template (sender block, company
  address, date, bold subject, four justified paragraphs, A4, Times New Roman 11 pt). Your earlier
  letter in `cv/example_cover_letter.txt` is the style reference for Claude.
- `jobagent cv polish` / `jobagent cv tailor <id>`: see "Canva and your CV" below.
- `jobagent canva <id>`: writes a ready prompt to paste into Claude with the Canva connector on, if
  you want a designed version. Your Canva sign-in stays in Claude, not in this tool.

## Security model

- **Nothing secret is in the code or the folder.** Passwords, API keys and portal accounts are
  in your OS credential store (Windows Credential Manager, macOS Keychain, Linux Secret Service)
  under your user (`jobagent secrets list` shows what is stored, never the values). A key or password
  written into `.env` is ignored, and `jobagent doctor` tells you to move it. Someone who clones the
  repo gets the code and nothing else.
- **No remote access.** The tool acts on the computer it runs on and nowhere else. The only network
  port it opens is the clickable digest page, and only while you run `jobagent run`, `digest` or
  `serve` in a terminal: it listens on 127.0.0.1 (this computer only), needs a random key that is
  new each time, refuses requests from any other website or host name, and accepts only a fixed
  list of actions with a job id, never a command line. The page runs no inline script: its
  JavaScript is one file from the same server, and its Content-Security-Policy allows nothing else.
  Ctrl+C or closing the terminal turns it off.
- **Files:** uploads are allowed only from this folder's `cv/` and `data/`. Your profile, CV,
  config, database, browser profile and drafts are git-ignored.
- **Claude runs locked down:** every Claude Code call, the `doctor` check included, runs with no file
  or command tools and denies anything not explicitly allowed. Only the two CV-in-Canva runs get any
  tools, each its own short list of Canva tools.
- **Your original CV design stays out of reach.** Canva's tools can't be limited to one design, so
  the CV work is split in two Claude runs. The first finds your design and copies it; it never sees
  a job ad. The second edits and exports the copy; it reads the ad, but it is only told the copy's
  ID, has no tool to search for or copy designs, and a hook (`jobagent/canva_guard.py`) blocks any
  Canva call that names another design. Afterwards jobagent checks both runs' real tool calls, and
  that the PDF link came from exporting the copy; otherwise nothing is used. No run can delete,
  share, publish, upload or move a design.
- **The agent's browser is separate** from your everyday browser profile (`data/browser-profile`,
  or `data/browser-profile-brave` when it runs on Brave), so it never sees your other logins or the
  passwords your browser saved. It never reads what is in a password field either.
- **It sends only in the mode you chose, and records everything it sent.**
  - `assist` (the default): **Open and fill form** refuses to click any button that applies, submits,
    sends or pays, and never ticks a box; email applications become drafts. The page has no Apply
    for me or Send email button, and the local server and `jobagent apply --submit / --send` refuse
    them in this mode, even when a request asks for them directly.
  - `apply_for_me`: **Apply for me** and **Send email** act only on the one job you pressed them on,
    after an "are you sure?". They never apply twice to the same job (or the same company and title
    within 6 months) unless you pass `--again`, and keep a record of every field typed, file
    uploaded, letter, consent text ticked, screenshot before and after the submit, and for email the
    message as sent (`jobagent show <id>`, and the job's card).
  - In every mode: it never pays, never ticks or solves a CAPTCHA (it waits for you), never ticks an
    optional box (newsletter, talent pool, other positions, longer data retention), never fills or
    sends on LinkedIn, Indeed, StepStone or XING, never sends a letter that still has a `[TODO]` or
    `[...]` or says something about you that your CV, profile and screening facts do not support,
    and only opens verification links on the portal's own domain.
- **Verification mail:** a code or link is only read from mail sent from the portal's own
  registered domain (`.co.uk` and the like are handled with the Public Suffix List), or from the
  domain its platform mails from (Workday: `myworkday.com`). When your mail server's DKIM/SPF/DMARC
  check on the mail failed, the mail is ignored and you type the code yourself. Codes are read over
  IMAP only: there is no webmail fallback, because a webmail page shows names, not checked senders.
- Remove everything: `jobagent secrets forget NAME` / `portal:<domain>`, and delete `data/`. If you
  used the old mail.tum.de fallback, `jobagent secrets forget TUM_PASSWORD` removes its password.

## Install (Windows, once)

**1. Prerequisites** (PowerShell):
```powershell
winget install -e --id Python.Python.3.12        # Python 3.11+ (skip if `py --version` works)
winget install -e --id Git.Git                   # to push the code to GitHub
irm https://claude.ai/install.ps1 | iex          # Claude Code (native installer; use this, not npm)
```
Close and reopen PowerShell afterwards so `py`, `git` and `claude` are found. Microsoft Edge is
already on Windows; the agent uses it, so no extra browser download is needed.

**2. Project setup:**
```powershell
cd $HOME\Desktop\job-application-agent
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
.\.venv\Scripts\Activate.ps1
```
(If activation is blocked: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.)

**3. Settings:**
- `.env`: set `IMAP_USER` to your TUM ID (e.g. `ab12cde`). If you have never used your TUM mailbox
  in a mail program, switch on "TUM-Mailbox (Exchange)" in TUMonline first. Only settings go into
  `.env`; passwords and keys go into the credential store with `jobagent login`.
- `profile.yaml`: fill every `TODO` (semester, graduation, start date, address, work permit, salary).
- `config.yaml`: `use_canva: true` is the default; put your Canva CV link in `canva_cv_design`
  (or leave it empty and Claude searches your designs for "CV").

**4. Sign in once** (all remembered on this computer):
```powershell
jobagent login claude    # Claude sign-in in the browser, then Canva sign-in in the browser
jobagent login mail      # your TUM password, for job alerts and verification codes
jobagent doctor          # checks everything; all lines should say [ok]
```
`login claude` signs you in to Claude Code with your Claude plan, adds Canva's official MCP
server (`https://mcp.canva.com/mcp`) to Claude Code, and runs the Canva sign-in. Claude Code keeps
both sign-ins and refreshes them; this tool stores neither.

**5. Optional:** free Adzuna/Jooble keys (`jobagent login adzuna`, `jobagent login jooble`;
`jobagent doctor` tests them); company boards under `greenhouse`/`lever`/`personio` in
`config.yaml`; job alerts on LinkedIn, Indeed and StepStone sent to your TUM address.

**6. Check it works:** `python -m pytest` (all tests should pass), then `jobagent run`.

**7. Every morning automatically:**
```powershell
jobagent login claude --token    # one-year Claude token, so the morning run never needs a browser sign-in
powershell -ExecutionPolicy Bypass -File scripts\schedule-daily.ps1    # 7:30 daily
```
The normal Claude Code sign-in has to be renewed every few weeks (Claude Code warns you before it
ends). `--token` runs `claude setup-token`, which prints a token valid for one year after you approve
it in the browser. Paste it once; it is kept in Windows Credential Manager and passed only to Claude
Code. Canva keeps working, because it is set up as a local MCP server.

## Canva and your CV

`use_canva` in `config.yaml`:
- **true (default):** `jobagent cv polish` and `jobagent cv tailor <id>` open your CV design in
  Canva through Claude, make a **copy** (the original is never touched), edit the copy, export it
  as PDF into `data/`, and list every change. A tailored CV is then used by `jobagent apply` for that job.
- **false:** Claude works from your CV PDF instead and Canva is not used, unless your request
  mentions it, e.g. `jobagent cv polish --prompt "use canva, shorter"`. Then that run uses Canva
  and the agent asks whether to set `use_canva` back to true.

Extra wishes go in `--prompt`, e.g. `jobagent cv tailor 3f2a9c1b --prompt "put Emi first"`.

## Your browser (Brave, Edge, ...)

```yaml
browser:
  yours: brave      # brave | edge | chrome | firefox | path to the program; empty = system default
  channel: brave    # the agent's own window: msedge | chrome | chromium | brave
```

- **`yours`** opens the pages you act on yourself: the app's page, a job you apply to by hand (for
  example SAP, see [Apply modes](#apply-modes)) and **Open job**. It is your everyday browser, so
  your sign-ins are there and its password manager fills in the passwords it saved. The agent only
  hands it the address: it never reads, sees or stores those passwords. If the browser is not found,
  your default browser opens instead and the terminal says so.
- **`channel`** is the window the agent fills forms in. With `brave` it runs on your installed Brave,
  but always with its own profile in `data/browser-profile-brave`, never your everyday Brave profile,
  so your saved passwords stay out of its reach. The passwords it uses for application portals come
  only from your OS credential store. (Browsers also refuse to let a program drive your everyday
  profile.) Not found: Edge on Windows, Chromium elsewhere.

## Daily use

The easiest way: `jobagent run` (or `jobagent serve` to just open the page). Your digest opens in the
browser as soon as the search is done and lists **every job that passed your filters**, best first,
with a search box and filters (minimum score, with letter, referral companies). No letters are written
until you ask: press **Generate motivation letter** on any job and Claude writes it in the background
(about a minute each; you can queue several). A blue bar shows the progress, and the card updates by
itself with a green **Letter ready** badge, no refresh needed. Tick "with letter" to see only the ready
ones. Want the best few written automatically? Set `scoring.auto_letters` in config.yaml to a number
(e.g. 5). Every job has buttons: Approve, Edit letter, Letter PDF,
Save email draft or Open and fill form, Tailor CV, Mark applied, Skip, Mark as
interview/offer/rejected, and with `applying.mode: apply_for_me` also **Apply for me** or **Send
email**. Keep the terminal open while you use them. Buttons that ask you questions (filling a form,
applying, sending an email, tailoring the CV, a new search) open their own terminal window.

The same actions as commands:

```powershell
.\.venv\Scripts\activate
jobagent run                  # collect, filter, score, open the digest; letters are written meanwhile
jobagent draft --id 1a2b3c4d  # write the letter for one job (any score)
jobagent serve                # open the digest with buttons again (Ctrl+C to close)
jobagent list                 # best jobs with their short ids
jobagent show 3f2a9c1b        # details, score breakdown, history, what the agent sent
jobagent edit 3f2a9c1b        # edit the cover letter (your version is used)
jobagent approve 3f2a9c1b     # nothing can be applied without this
jobagent apply 3f2a9c1b       # email draft, or open the page
jobagent apply 3f2a9c1b --assist    # browser: log in / sign up, fill the form, you submit
jobagent apply 3f2a9c1b --submit    # Apply for me: fill the form and submit it (apply_for_me mode)
jobagent apply 3f2a9c1b --send      # Send email: send the email application (apply_for_me mode)
jobagent letter 3f2a9c1b      # letter PDF in your template
jobagent cv tailor 3f2a9c1b   # CV tailored to this job (Canva copy + PDF)
jobagent cv polish            # polish your CV (Canva copy + PDF, or a review when use_canva is false)
jobagent doctor               # check sign-ins and settings
jobagent profile gaps         # facts your letters needed that profile.yaml lacks; asks for them in one go
jobagent sites                # sites where Apply for me hands the job to your own browser; sites retry <site>
jobagent mark 3f2a9c1b applied      # starts the 7-day follow-up timer
jobagent followups            # what is due
jobagent followup 3f2a9c1b    # follow-up email draft (or text to paste)
jobagent mark 3f2a9c1b interview    # or offer / rejected / withdrawn
jobagent status               # pipeline counts
```

Run it every morning automatically: `powershell -ExecutionPolicy Bypass -File scripts\schedule-daily.ps1`.

## Apply modes

Choose in `config.yaml` (a config with the older `auto_submit: true` still works and means
`apply_for_me`; `false` means `assist`):

```yaml
applying:
  mode: assist                   # assist | apply_for_me | autopilot (not built yet: works as apply_for_me)
  accept_required_consent: true  # apply_for_me: tick required privacy/terms boxes
```

**Assist** fills forms and saves email drafts. You tick the boxes and click submit or send.

**Apply for me** (`jobagent apply <id> --submit`) opens the agent's browser window and goes page by
page:

1. Refuses a job you already applied to (or the same company and title within 6 months) unless you
   pass `--again`, and checks the posting is still open (where the site says so clearly).
2. Writes the letter first if the job has none, and clears its gaps (see [Letter gaps](#letter-gaps)).
3. Opens the form with the ad's own Apply button, logs in with your saved account, or creates the
   portal account without asking (the generated password goes into your credential store first)
   and reads the verification code from the portal's own sender. If you already have an account on
   a portal, sign in once with **Open and fill form** so it is saved.
4. Fills every field it knows, uploads your CV and letter, and ticks required privacy/terms boxes.
   This also works on forms built from web components and forms inside a frame, such as
   SmartRecruiters (where SAP's own job site, jobs.sap.com, sends "Apply now"). A field that
   suggests as you type, such as a city, gets the matching suggestion clicked.
   Optional boxes stay empty. A "my answers are true and complete" box is ticked only when every
   required answer on that page came from your profile, CV, letter or you; if it guessed anything
   there, it stops and asks.
5. **A required question your profile has no answer for is asked in the terminal**, e.g. "The form
   asks (required): Wie haben Sie von uns erfahren?" with the choices numbered for a dropdown or
   radio buttons. Type the answer or the number and it goes into the form. Then "Use this answer when
   another form asks the same? [Y/n]": yes keeps it on your computer (`data/form_answers.json`), and
   the next form with that question gets it without asking. Enter instead of an answer leaves the
   field to you in the browser window.
6. **It stops and asks** (the window comes to the front and the terminal beeps; fix it in the window
   and press Enter, or `s` to skip the job) at: a CAPTCHA (you solve it, it goes on; the small
   reCAPTCHA badge in the corner needs nothing), a required field you left for the window, a file the form
   wants that you don't have, anything about payment, a page it doesn't understand, an error after
   submitting, and a page in a language it has no button and consent words for (today anything but
   German and English).
7. Clicks Next until the last page, takes a screenshot, clicks Submit, and reads the result: a
   confirmation page marks the job **applied** and starts the follow-up timer. Without a clear
   confirmation the job is marked **not confirmed** (the follow-up timer starts too); check the
   screenshots and run `jobagent mark <id> applied` if it went through.

**Sites that turn the agent away.** Some career sites block any browser a program drives: you
solve their CAPTCHA and the page still says "access temporarily restricted" (SAP's form on
SmartRecruiters and ENERCON's career site do this). The agent never tries to get around such a
block. It stops at once (no Enter to press), closes its window, sends nothing, and hands that job to
you: the job opens in your own browser (`browser.yours`, e.g. Brave), where you can sign in
with your account on that site (your SAP careers account already has your details), and the job's
folder opens next to it with the letter PDF, the letter as text, a copy of your CV and
`for-the-form.txt` (your details, screening facts and earlier form answers, to copy from). The job is
marked **opened**; after you submit, press **Mark applied** on its card. The site is remembered
(`data/manual_sites.json`), so the next Apply for me on it goes straight to your browser, also when
you reach it by clicking through from a job ad: the agent hands it over before filling anything.
`jobagent sites` lists these sites and `jobagent sites retry <site>` lets the agent try one again.

Everything it did is kept in `data/applications/<job>/records/`: the time, mode and pages, every
field label with the value typed, the files uploaded, the letter, every consent text it ticked, and
the screenshots before and after the submit. `jobagent show <id>` prints it, and the job's card shows
it under "Sent by the agent".

**Send email** (`jobagent apply <id> --send`) sends the same email that **Save email draft** would
save, with your CV and letter attached, through TUM's mail server (`postout.lrz.de`, port 587, your
TUM ID and password from the credential store, nothing new to enter), puts a copy in your Sent
folder, keeps the message as sent (`.eml`) in the job's record, and marks the job applied. Other mailboxes: set `SMTP_HOST`, `SMTP_PORT` and
`IMAP_SENT_FOLDER` in `.env`. It clears the letter's gaps first, the same way.

### Letter gaps

A letter can come back with a `[TODO: ...]` or `[...]` where a fact was missing. **Assist** stops
and shows you the sentence: fill it with **Edit letter**, nothing is sent or filled until then.
**Apply for me** (both `--submit` and `--send`) clears every gap before anything leaves your
computer, and never makes a fact up:

1. **Fill from your data.** When the fact is in `profile.yaml` (including `screening_facts`), your
   CV or `config.yaml` (start date, hours per week, address, semester, graduation, languages, work
   permit, salary, grade, university, degree, phone, email), it is written in, in the letter's
   language (`2027-01-01` becomes "1. Januar 2027").
2. **Ask once, then remember.** When the ad asks for the fact and you have not given it, the
   terminal asks one short question, e.g. "The ad asks for your salary expectation. What should the
   letter say?". Your answer is saved under `screening_facts` in `profile.yaml` (comments kept) and
   used for every later letter. Press Enter to leave it out: the sentence is rewritten without it,
   and that question is never asked again either.
3. **Rewrite instead of inventing.** Anything else (the ad didn't ask for it, or there is no fact to
   look up) goes to Claude, which rewrites only that sentence so it no longer needs the fact.
4. **Check again, and ask you.** No `[TODO]` or `[...]` may be left, every number in the letter must
   appear in your profile, CV, config or the ad, and Claude checks each changed letter for statements
   about you that your profile, screening facts and CV do not support. A sentence that fails becomes
   a question in the terminal, before the company's page is opened:
   - a statement Claude can't find in your data: "Is it true? [y/N]". **y** keeps it (for this job;
     you're not asked about it again), then "Use it for every later letter too?": **y** saves the
     sentence under `screening_facts`, or type a general version to save instead. **n** (or Enter)
     has Claude rewrite the sentence without it, and the new sentence is checked again.
   - a number that isn't in your data or the ad: "Is it right? [y/N]", the same way.
   - a gap that is still there: "What goes in [TODO: ...]?" Type it, or press Enter to have the
     sentence rewritten without it.

   Ctrl+C stops at any question and nothing is sent. Without a terminal (a scheduled run) nothing is
   sent: it shows the sentence, and **Apply for me** on the job's card asks you.
5. **Record.** The before and after of every changed sentence goes into the job's history and the
   record of what was sent (`jobagent show <id>`, and the card).

To avoid gaps in the first place, the drafting prompt already gets your screening facts, and
`jobagent profile gaps` lists the facts earlier letters needed that you have not given yet (with how
many letters needed each) and asks for them in one go.

On-site days and commuting are only promised as `screening_facts: on_site` says. Write where you can
be in person there once, for example:

```yaml
screening_facts:
  on_site: "I can always be on site for SAP and osapiens, and for any company located in Baden-Württemberg,
    on as many days a week as the job asks (I commute from Heilbronn); on the other days I can work remotely."
```

Letters for those jobs then use it without asking. For a job elsewhere that requires office days,
the letter leaves the promise out, and if the ad asks and you have no `on_site` yet, Apply for me
asks you once.

An older config with `auto_submit: true` still works; Apply for me offers to update the line to
`mode: apply_for_me` for you (y/n), keeping the rest of the file.

The site rules and the closed-posting signs follow the notes of
[AIHawk](https://github.com/feder-cr/Jobs_Applier_AI_Agent) (MIT licence); the code is our own.

## Cost

With `llm.backend: claude_code` (default) Claude runs on your Claude plan: each letter you generate
and each CV request counts toward your plan's usage limits. `llm.backend: api` uses a Console
API key instead (billed per token). `jobagent run --no-drafts` skips Claude entirely.

## Tests

GitHub Actions runs the suite on Windows, macOS and Linux for every push and pull request
(`.github/workflows/tests.yml`).

```powershell
.\.venv\Scripts\python -m pytest
```

The tests use recorded-shape sample data and a mocked Claude, so they need no network or keys.

## More sources: free Adzuna and Jooble keys

Both are free and take a few minutes. The keys go into the Windows credential store, never into a file.

**Adzuna**
1. Open https://developer.adzuna.com/ and click Register. Use your own email; the "website" can be your GitHub or amralkhatib.de.
2. After confirming the email, open the Dashboard. "API Access Details" shows an Application ID and an Application Key.
3. In the project folder run `jobagent login adzuna`: paste the ID, then the key. It tests them right away. (An `ADZUNA_APP_ID=` line in `.env` works too.)

**Jooble**
1. Open https://jooble.org/api/about and fill in the short form (name, email, and what you use it for: "personal job search").
2. Jooble emails you the key, usually within a day.
3. Run `jobagent login jooble` and paste it. `jobagent doctor` shows whether both keys work.

The next `jobagent run` uses them automatically and prints how many jobs each one found.

Both limit how often one key may search. When one answers "too many requests" (HTTP 429), the agent
waits as asked (at most 30 seconds) and tries once more; if it is still refused, it prints one line
and skips that source's other searches for this run. The next run tries again.

## Better job alerts (LinkedIn, Indeed, StepStone)

The agent only sees what your alerts send. Alerts for "Frontend Developer" in all of Germany mostly bring full-time jobs that the filters drop.
Set up alerts like these instead, each with location Heilbronn (or Stuttgart, Mannheim, Karlsruhe) and a 25-50 km radius, plus one for Germany with the Remote filter:
"Werkstudent Software", "Werkstudent Data", "Werkstudent KI", "Working Student", "Tutor".

## Troubleshooting

- **After changing filters** run `jobagent score --again` to re-check jobs that were already filtered or scored.
- **Arbeitsagentur answers 403 "No match found for request"**: the API moved its search path. The agent now tries `/pc/v6/jobs`, `/pc/v4/app/jobs` and `/pc/v4/jobs` and keeps the one that works. If all are refused it skips the source for that run after one try each, instead of waiting through every search.
- **Ctrl+C during a run** skips the source that is running and continues with the next one. Press it twice quickly to stop everything.
- **0 jobs passed the filters**: `jobagent run` prints why jobs were dropped. `jobagent list --status filtered_out` shows each job with its location and reason. Arbeitnow is a Germany-wide feed of mostly full-time jobs in Berlin and Munich, so most of it is expected to be dropped.
- **Drafting fails with "Connection refused" (ECONNREFUSED)**: Claude Code on this computer cannot
  reach Claude. The run now stops drafting at the first such error and says why. Run
  `claude -p "Reply with OK"` in a normal PowerShell window: if that fails too, the cause is outside
  jobagent. `jobagent doctor` sends one test message and lists every proxy or `ANTHROPIC_BASE_URL`
  setting it finds (Windows environment variables and `~/.claude/settings.json`), marking one that
  points at your own computer with nothing listening, the usual cause after a VPN, proxy tool or
  local router was closed. Remove that setting (System settings > Environment variables, or the
  `env` block in the settings file), open a new terminal and try again. Also try without a VPN, and
  allow `claude.exe` in your antivirus or firewall. jobagent's own `.env` is never passed to Claude Code.
- **"Access temporarily restricted" after the CAPTCHA** (for example on SAP's application form): the
  site blocks browsers that a program drives. Apply for me stops there and hands the job to your own
  browser with everything ready (see [Apply modes](#apply-modes)); it does not try to get around the block.
- **Mail sign-in fails (TUM)**: server `xmail.mwn.de`, port 993, SSL. The username is your TUM ID (like `ab12cde`), not your email address, and the password is your TUM password. Run `jobagent login mail --reset`; it tests the sign-in right away and also tries the `ads\ab12cde` form.

## License

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 Amr Alkhatib. You may use, change and share the
code, also commercially, as long as the copyright and license notice stay with it. It comes without
any warranty.

Parts that come from others keep their own terms:
- Place coordinates in `jobagent/data/places_de.txt` come from GeoNames (geonames.org), licensed CC BY 4.0.
- The career-site rules and closed-posting signs follow the notes of
  [AIHawk](https://github.com/feder-cr/Jobs_Applier_AI_Agent) (MIT); no code was copied.
- Installed libraries (anthropic, httpx, Playwright, publicsuffixlist and others) keep their own licenses.

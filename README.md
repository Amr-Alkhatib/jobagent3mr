# Job Application Agent

A personal assistant that finds working-student and tutoring jobs around Heilbronn, in Mannheim, Stuttgart and Karlsruhe, or remote,
scores them against your CV with fixed rules, drafts tailored applications with Claude, and helps
you apply. **You stay in control:** it never submits an application or sends an email. It saves
drafts and opens pages; you review, edit and click send.

## How it works

```
every morning ─▶ collect ─▶ dedupe ─▶ rule filters ─▶ rule score ─▶ digest (+ letters for top 10)
                                                                                              │
             you: review digest ─▶ approve / edit / skip ─▶ apply (draft or open page) ─▶ you send
                                                                                              │
                                                    mark applied ─▶ follow-up reminder after 7 days
```

| Source | How it is used |
|---|---|
| Arbeitsagentur | Public jobsuche endpoint documented by [bundesAPI](https://github.com/bundesAPI/jobsuche-api). Few searches, 1 s between calls (`delay_seconds`), full ads only for relevant titles (at most 60 per run, `max_detail_requests`). |
| Arbeitnow | Free API, no key. |
| Adzuna, Jooble | Free API keys (put them in `.env`). |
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
relevant projects, and answers to usual screening questions. It may only use facts from your CV and
profile; anything missing becomes `[TODO: ...]` for you to fill in.

**Apply** (every card on the page says which button fits; pressing it also approves the job):
- Ad with an application email → **Save email draft**: an email **draft** with your CV and the letter PDF attached is saved in your mailbox's Drafts folder. You send it.
- Company portal (Personio, Greenhouse, Lever, SmartRecruiters, SuccessFactors, Workday, …) → **Open and fill form**
  (`jobagent apply <id> --assist`) opens the agent's own browser window on your computer and:
  - logs in with the account it has saved for that site, or asks whether to use an existing account
    (you type it once) or **create a new one** (you confirm with `y`; a strong password is generated
    and saved before anything is sent);
  - reads the verification code or link from your TUM mailbox and enters it;
  - fills every field it can match from `profile.yaml` (German and English labels), uploads your CV
    and letter, and never overwrites what is already there;
  - stops. You tick consent boxes, solve CAPTCHAs, click Next (then press Enter to fill the next page) and **click submit yourself**.
- Job only known from LinkedIn / Indeed / StepStone / XING → **Find on company site and fill**: the
  agent's browser opens a web search for the same job; you click the company's own ad and its Apply
  button, press Enter in the terminal window, and it fills the form there. **Open ad** opens the
  board's page in your normal browser instead. No automation on those sites, ever.

**Documents:**
- `jobagent letter <id>`: the motivation letter as a PDF in your template (sender block, company
  address, date, bold subject, four justified paragraphs, A4, Times New Roman 11 pt). Your earlier
  letter in `cv/example_cover_letter.txt` is the style reference for Claude.
- `jobagent cv polish` / `jobagent cv tailor <id>`: see "Canva and your CV" below.
- `jobagent canva <id>`: writes a ready prompt to paste into Claude with the Canva connector on, if
  you want a designed version. Your Canva sign-in stays in Claude, not in this tool.

## Security model

- **Nothing secret is in the code or the folder.** Passwords, API keys and portal accounts are
  in Windows Credential Manager under your Windows user (`jobagent secrets list` shows what is
  stored, never the values). Someone who clones the repo gets the code and nothing else.
- **No remote access.** The tool acts on the computer it runs on and nowhere else. The only network
  port it opens is the clickable digest page, and only while you run `jobagent run`, `digest` or
  `serve` in a terminal: it listens on 127.0.0.1 (this computer only), needs a random key that is
  new each time, refuses requests from any other website or host name, and accepts only a fixed
  list of actions with a job id, never a command line. Ctrl+C or closing the terminal turns it off.
- **Files:** uploads are allowed only from this folder's `cv/` and `data/`. Your profile, CV,
  config, database, browser profile and drafts are git-ignored.
- **Claude runs locked down:** every Claude Code call runs with no file or command tools, denies
  anything not explicitly allowed, and may use only Canva's tools, and only for CV work.
  Canva edits always happen on a copy; the prompt forbids deleting, sharing or publishing designs.
- **The agent's browser is separate** from your normal Chrome/Edge profile (`data/browser-profile`),
  so it never sees your other logins.
- **Hard limits in code:** it refuses to click any button that submits/sends an application,
  never ticks consent boxes, never solves CAPTCHAs, only opens verification links on the portal's
  own domain, and asks before creating any account.
- Remove everything: `jobagent secrets forget NAME` / `portal:<domain>`, and delete `data/`.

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
- `.env`: set `IMAP_USER` and `TUM_ID` to your TUM ID (e.g. `ab12cde`). If you have never used
  your TUM mailbox in a mail program, switch on "TUM-Mailbox (Exchange)" in TUMonline first.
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
interview/offer/rejected. Keep the terminal open while you use them. Buttons that ask you questions (filling a form, tailoring the CV, a new search) open their
own terminal window. Applying still only saves drafts or fills forms: you send and submit.

The same actions as commands:

```powershell
.\.venv\Scripts\activate
jobagent run                  # collect, filter, score, open the digest; letters are written meanwhile
jobagent draft --id 1a2b3c4d  # write the letter for one job (any score)
jobagent serve                # open the digest with buttons again (Ctrl+C to close)
jobagent list                 # best jobs with their short ids
jobagent show 3f2a9c1b        # details, score breakdown, history
jobagent edit 3f2a9c1b        # edit the cover letter (your version is used)
jobagent approve 3f2a9c1b     # nothing can be applied without this
jobagent apply 3f2a9c1b       # email draft, or open the page
jobagent apply 3f2a9c1b --assist    # browser: log in / sign up, fill the form, you submit
jobagent letter 3f2a9c1b      # letter PDF in your template
jobagent cv tailor 3f2a9c1b   # CV tailored to this job (Canva copy + PDF)
jobagent cv polish            # polish your CV (Canva copy + PDF, or a review when use_canva is false)
jobagent doctor               # check sign-ins and settings
jobagent mark 3f2a9c1b applied      # starts the 7-day follow-up timer
jobagent followups            # what is due
jobagent followup 3f2a9c1b    # follow-up email draft (or text to paste)
jobagent mark 3f2a9c1b interview    # or offer / rejected / withdrawn
jobagent status               # pipeline counts
```

Run it every morning automatically: `powershell -ExecutionPolicy Bypass -File scripts\schedule-daily.ps1`.

## Cost

With `llm.backend: claude_code` (default) Claude runs on your Claude plan: up to 10 drafts a day
plus your CV requests count toward your plan's usage limits. `llm.backend: api` uses a Console
API key instead (billed per token). `jobagent run --no-drafts` skips Claude entirely.

## Tests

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
- **Mail sign-in fails (TUM)**: server `xmail.mwn.de`, port 993, SSL. The username is your TUM ID (like `ab12cde`), not your email address, and the password is your TUM password. Run `jobagent login mail --reset`; it tests the sign-in right away and also tries the `ads\ab12cde` form.

Place coordinates in `jobagent/data/places_de.txt` come from GeoNames (geonames.org), licensed CC BY 4.0.

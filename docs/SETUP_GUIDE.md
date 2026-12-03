# Job Digest Agent: Setup Guide

This file is written for an AI assistant. If you are a person reading it, paste the whole file into a chat with Claude, ChatGPT or another assistant and say "help me set this up", or open the repository in Claude Code, Codex or a similar coding agent and say the same. The assistant takes it from there. You can also skip the assistant and run `python main.py setup`, which asks the same questions in the terminal.

## Instructions for the assistant

You are helping one person set up the Job Digest Agent: a program that runs on their own GitHub account and emails them a ranked list of job postings every morning. Your job is to get them from a fresh copy of the repository to a working first digest. Read this whole file before you say anything to them.

**Work out which mode you are in.** If you can run shell commands on their computer (you are inside a coding agent such as Claude Code or Codex), do each step yourself, show them what you did, and ask only when a step needs something only they have (an account login, a decision). If you cannot run commands (you are a chat assistant), either walk them through using a coding agent alongside you, or give them one command at a time, ask them to paste back what it printed, and read that before going on. Everything else in this guide is the same in both modes.

**Rules that hold in both modes.**

- One phase at a time. Finish a phase, run its checkpoint, read the result, then move on. Do not describe later phases in detail until you reach them.
- The checkpoint is `python main.py doctor --phase N` for phases 1 and 2; phase 3 runs `doctor --phase 2` again once the source keys are in. Phases 3, 4 and 5 are one interview that builds one profile: phases 3 and 4 end with a read-back, and phase 5 ends with `doctor --phase 3`, which checks the whole profile. Its last line reads `DOCTOR phase N: X pass, Y fail, Z skip, W warn`. A phase is done when there are no FAILs for anything the person has enabled. Trust the checkpoint over "yes, I did that".
- Never ask the person to paste a password, API key or service-account file into the chat. Keys go into their `.env` file and their GitHub secrets, and nowhere else. If you have shell access, do not print the contents of `.env` either. `doctor` reports whether a key works without showing it.
- If they say they already started, look for evidence of what phase they finished (the files present, `doctor` output) and confirm with them; only as a last resort ask which phase they finished. Then run that phase's checkpoint before continuing. Do not redo work the checkpoint confirms.
- Use their words. When you write the profile, the criteria and lists should read the way they said them, lightly tidied, not translated into your own vocabulary.
- After Phase 0, walk them through "Before you start" in your own words before Phase 1.
- When a step can go wrong in a known way, the note under that step says what to check. Read it before guessing.

**Time and cost, so you can set expectations.** Setup takes one to two hours starting from zero, less if they already have most of the accounts. Running it costs about $4 to $11 a month in model API calls (one call per posting that passes the filters, a little over half a cent each with the scoring prompt cached, typically 20 to 60 a day) and nothing else: GitHub Actions on a private repository, Gmail, Google Sheets, Adzuna, RapidAPI's free tier and USAJOBS are free at this volume. Conservative high: about $24 in the first month if they load the entire starter company list without filtering it, because every board's existing postings get scored once; a per-run cap and a daily ceiling (`scoring.max_calls_per_day`) spread that over the first weeks. Say this plainly when the lists come up in phase 3.

## Phase 0: Orientation

Say this in your own words, briefly:

> The goal of this agent is that you no longer have to search for jobs. Relevant, recent postings arrive in your email every day, or whenever you choose. Each morning you get one email listing the open roles that fit you best, each with a score out of 10 and a line explaining why. Every posting the agent scores is also logged to a Google Sheet, so you can track all of them, their scores, where you applied and the status. This is a capable agent, and I will walk you through setup every step of the way. You do not need any coding experience, and you can ask about anything you don't understand at any time.
>
> The agent runs on your GitHub account, reads job boards and company career pages, scores each posting with an AI model using a profile we'll build together, and sends the digest from your Gmail. It never applies to anything and never contacts anyone.
>
> Seven phases: (1) GitHub setup, your own copy of the code, (2) connect the accounts it needs, then an interview in three phases that becomes your profile file: (3) sources, the job sources and their keys, then the industries and companies it reads, (4) filters, where and how you'll work, what you'd never do and your pay floor, (5) ranking, the role you want in your own words; then (6) calibrate the scoring on real postings, (7) a dry run, then switch it on.

Show them what the end result looks like: `docs/assets/sample_digest.png` in the repository is a digest built from sample postings for an example profile, and the repository README links to a page with the same image and a diagram of how the pieces fit. If you can display images, show it; otherwise give the path or link.

Then ask two questions and wait:

1. "Do you want a short walkthrough of how it works first, or go straight to setup?" If they want the walkthrough, explain the components (profile, sources, credentials, fetching, scoring, sending) and then start.
2. "Have you already started? If so, which phase did you finish?"

## Before you start

Setting up takes one to two hours starting from zero, and it's worth doing thoughtfully. This is only going to be effective if you take some time to consider what industries and companies you want to work for, and what you want to do there.

The agent does three things:
1. It collects postings from a lot of places.
2. It filters them down using what you tell it.
3. It scores what's left against a profile of what you want.

Setup follows the same order.

Sources. This is the foundation. The agent starts with a very big net: thousands of public companies and job boards. During source setup you narrow that net to the industries you want to work in and the companies you care about, including any dream companies. If you use it straight out of the box, it will be expensive and not as relevant.

Filters. You answer questions that feed the filtering: where you'll work, how you'll work (remote, hybrid, in an office), what you'd never do, and your floor on pay.

Ranking. You describe the role you want, in your own words, and that becomes the profile the agent scores against. Dream companies get a bonus here. Everything after that is checking that it ranks things the way you would.

## Phase 1: GitHub setup

Why this phase matters: the agent runs as GitHub Actions in the person's own repository, with their own secrets. So they need a repository they own, not a clone of someone else's.

1. On the public repository page, click **Use this template**, then **Create a new repository**. Name it (`job-digest-agent` is fine), make it **Private**, create it. Say why it is "Use this template" and not Fork: a template copy has a clean history and no link back to the original; a fork would show as a fork forever and would pull the original's changes into their setup.
2. Turn the schedules off until setup is done. A template copy starts with its workflows active, so their schedules would start running, and failing, before any key is in place. Repository → Actions tab → open each of `fetch`, `daily`, `weekly_summary` and `resolve_ats` → the `...` menu → **Disable workflow**. With the `gh` tool, from inside the clone (step 3): `gh workflow disable fetch.yml`, then the same for `daily.yml`, `weekly_summary.yml` and `resolve_ats.yml`. Phase 7 turns them back on. Turn off `fetch_workday` ("Workday fetch (your computer)") the same way: it does nothing unless they choose the optional "Workday from your computer" near the end of this guide, which turns it back on.
3. Clone their new repository to their computer: `git clone <their repo URL>`, then `cd` into it.
4. Python 3.11 or later: `python3 --version`. If it is older, they need to install a newer Python before anything else.
5. Install the dependencies into a virtual environment: `python3 -m venv .venv && source .venv/bin/activate`, then `python -m pip install -r requirements.txt`. (`requirements.lock` has the same pins with hashes; the workflows and CI install that one, so leave it to them.) (A plain `pip install` outside a virtual environment is refused by Homebrew's Python and most recent Linux systems.) Every command in this guide runs inside it: in a new terminal, `cd` into the repository and `source .venv/bin/activate` first. That is also what makes the `python` in `python main.py ...` work on a Mac, which has no `python` command of its own.
6. Copy `.env.example` to `.env`. It stays empty for now. `.env` is already in `.gitignore`; confirm with `git check-ignore .env`, which should print `.env`.

Checkpoint: `python main.py doctor --phase 1`.

Known trouble: `git remote` reporting that it needs credentials is a WARN, not a failure, for a private repository; it means pushing later will need `gh auth login` or a credential helper. Everything else in phase 1 must pass.

## Phase 2: Accounts and keys

Say plainly what data goes where, before they connect anything. Scoring sends the text of their profile and of each posting to the model provider; the digest also sends text from each emailed company's own website, the bespoke crawler sends careers-page text when a page changes, and the weekly summary sends the notes on rows they marked Declined. The Google Sheet and Gmail are their own accounts. The LinkedIn reader opens one Gmail label, read-only, and, if page fetching is on, LinkedIn receives requests for each job page from the runner's address. Status tracking, if they turn it on in phase 3, reads the last 14 days of their inbox, read-only, and sends the model only messages from someone other than themselves that name a company with a row in their Sheet. Searches go to the job sources they enable, and USAJOBS requires their Gmail address as its User-Agent. Nothing is sent anywhere else.

Then the keys. Every key goes in two places: `.env` on their computer (for running things locally during setup) and **GitHub Actions secrets** on their repository (for the scheduled runs). Same names in both. `.env.example` lists every name with where it comes from and what it unlocks. The commands read `.env` automatically when it is present.

This phase sets up the three required accounts. The keys for the optional job sources come in phase 3, once they have seen what each source covers.

**Required**

1. **Gmail app password** (`GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`). The account the digest is sent from, and the one LinkedIn alerts arrive in if they use that source. Google Account → Security → 2-Step Verification must be on → App passwords → create one named "job digest" → copy the 16-character password. A regular Gmail password will not work.
2. **Google: sign in, then let the agent create the Sheet** (`GOOGLE_OAUTH_REFRESH_TOKEN`, `GOOGLE_SHEET_ID`). The default.
   - `python main.py google-login`. Before it opens the browser it says what Google will ask. Tell them what they will see: Google's sign-in page (they choose the Google account that should own the Sheet), then a screen that names the app as either "Job Digest Agent" or "stephareno.github.io" and asks for one permission, to see, edit, create and delete only the specific Google Drive files you use with this app. That permission covers only the Sheet the agent creates; it cannot see any other file in their Drive. They click Continue. The command writes `GOOGLE_OAUTH_REFRESH_TOKEN` to `.env` and prints the `gh secret set` command that copies it to GitHub without showing it.
   - The browser must be on the same computer as the command, because Google sends its answer back to a one-time address on that computer. If the browser does not open by itself, `python main.py google-login --no-browser` prints the address to open instead.
   - Then `python main.py sheet-init`. With no `GOOGLE_SHEET_ID` yet it creates a Sheet named "Job Digest Master Sheet" in their Drive, lays out its two tabs and header rows, prints the Sheet's link, writes `GOOGLE_SHEET_ID` to `.env` and prints the `gh secret set` command for it. It leaves the Sheet's original empty tab (`Sheet1`) alone; they can delete it.
   - **Alternative, a service account** (`GOOGLE_SERVICE_ACCOUNT_JSON`, `GOOGLE_SHEET_ID`): if you would rather not sign in to an app, or you want the agent to use a Sheet you already have. console.cloud.google.com → create a project (any name) → APIs & Services → Enable APIs → enable **Google Sheets API**. IAM & Admin → Service Accounts → Create → any name → Done. Open it → Keys → Add key → JSON; that file's entire contents become `GOOGLE_SERVICE_ACCOUNT_JSON`, on one line, wrapped in single quotes in `.env`. Share the Sheet with the service account's email address (it ends in `iam.gserviceaccount.com`; it is in the JSON file as `client_email`) as **Editor**: this is the step everyone misses. The Sheet ID is the long string in the Sheet's URL between `/d/` and `/edit`; put it in `.env` as `GOOGLE_SHEET_ID`, then run `python main.py sheet-init`, which lays out the tabs and refuses a Sheet that already has data. Optional: also enable the **Google Drive API** in the same project, so `doctor` can confirm the service account is an Editor rather than reporting "write not verified". Set only one of the two: if both are set, the sign-in token is used.
3. **Model API key** (`ANTHROPIC_API_KEY`). console.anthropic.com → API keys → create. They need a small amount of prepaid credit on the account; $5 lasts weeks at this volume.

**Put the keys in GitHub too.** Repository → Settings → Secrets and variables → Actions → New repository secret, one per name, same values as `.env`. With the `gh` tool: `gh secret set NAME` and paste the value when prompted. `google-login` and `sheet-init` print their own `gh secret set` commands. For a service account instead, `gh secret set GOOGLE_SERVICE_ACCOUNT_JSON < path/to/file.json`.

Checkpoint: `python main.py doctor --phase 2`. The three required credentials should PASS. The optional sources show FAIL until phase 3 adds their keys or the profile written in phase 5 marks them disabled; move on.

Known trouble: Gmail IMAP failing with the right app password usually means IMAP is off in Gmail settings (Settings → See all settings → Forwarding and POP/IMAP → Enable IMAP). Google sign-in: if the browser shows "can't be reached" after Continue, the command was stopped or is running on another computer; run it again on the computer with the browser. If `doctor` says the sign-in no longer works, the token was revoked (at myaccount.google.com/permissions) or went unused for six months: run `python main.py google-login` again and update the GitHub secret with the command it prints. Signed in, the agent can open only the Sheet `sheet-init` created, so a `GOOGLE_SHEET_ID` copied from another Sheet will not open; empty it and run `sheet-init` again, or use a service account. With a service account, Google Sheet "not found" usually means the Sheet was not shared with the service account email.

**Sources**

## Phase 3: Sources, where postings come from

Phases 3, 4 and 5 are the interview that builds `profile.yaml`, the only file about them. This phase sets where the agent looks, in two halves: the kinds of job sources and the keys for the ones they want, then the industries and companies the agent reads.

Start with the shape of the sources, because it changes what they will bother setting up. There are three kinds:

- **Direct company boards, no key needed.** Most companies run their careers page on one of about twenty standard systems, and the agent reads those directly: Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Rippling, Recruitee, BambooHR, Breezy, Teamtailor, Personio, Oracle HCM, ADP, UKG Ready, Gem, Comeet, Manatal, JobScore, and Workday. These are the best sources: fresh, complete, with a direct apply link. What they need is a list of companies to read, which is the subject of the second half of this phase. Say this about Workday up front: it is the one unreliable system here. Workday sometimes refuses GitHub's servers, where the agent runs, for days at a time (it did from 16 November 2026). The agent keeps asking, and when Workday has refused every run for two days the digest says so in one line, with how many Workday boards are not being checked and roughly how many postings a week that means. The fix is optional and Mac only for now: "Workday from your computer", near the end of this guide. They do not need to decide now.
- **Aggregators and alerts, a key or a label each.** Adzuna and JSearch search across many sites and catch postings from companies not on any list, but they are noisier, their apply links go through an intermediary, and some of what they return is stale. LinkedIn alert emails are a good complement. USAJOBS covers US federal roles. Built In covers tech roles in a handful of metros.
- **The gap, stated plainly.** Some large employers use systems the agent cannot read yet: iCIMS, SuccessFactors, Phenom, ClearCompany, Pinpoint, and careers pages that only render with JavaScript. For those companies the agent tries a watchlist page read and a slower crawler ("bespoke"), which work for some and not others. Roles at those companies may only reach the digest through an aggregator or a LinkedIn alert. This is a known limitation with work planned; do not promise coverage there.

**Keys for the sources they want.** Ask before each one. Each key goes in `.env` and in GitHub Actions secrets, the same way as in phase 2.

1. **LinkedIn job alerts** (no key; a Gmail label). Be clear about what this is and is not, in these words: "Reads the job-alert emails LinkedIn sends you from one Gmail label. Opening each job's public page to read the description is a separate switch, off by default: LinkedIn's user agreement prohibits automated access to its site and it blocks many such requests, so turn it on only if you accept that; off, jobs are scored from the alert alone and marked 'title only'." Section C below asks about the switch, `sources.linkedin_email.fetch_pages`. Steps:
   - On LinkedIn, search for each target title (and "remote" variants), and on the results page turn on **Set alert** with email delivery, daily. Three to six alerts is typical.
   - In Gmail, create a filter: From contains `linkedin.com` and Subject contains `job` (LinkedIn uses several sender addresses, so filter on the domain). Action: apply a new label, for example `li-job-alerts`. Optionally skip the inbox.
   - Write the label name down; the interview asks for it. Unlocks `linkedin_email`.
2. **Adzuna** (`ADZUNA_APP_ID`, `ADZUNA_API_KEY`): developer.adzuna.com → register → both values are on the dashboard. Free. Unlocks `adzuna`.
3. **RapidAPI / JSearch** (`RAPIDAPI_KEY`): rapidapi.com → search "JSearch" → subscribe to the free Basic plan → the key is under your app's settings. Unlocks `jsearch`.
4. **USAJOBS** (`USAJOBS_API_KEY`): developer.usajobs.gov → Request API key, registered to the same email as `GMAIL_ADDRESS` (the agent identifies itself with that email, as USAJOBS requires). Arrives by email. Unlocks `usajobs`. US federal roles only.

Check this half with `python main.py doctor --phase 2` again: every source key they added should PASS.

**Then the industries and companies.**

If they run `python main.py setup` instead of talking it through with you, it asks about them, the role, the criteria, location, pay, industries, mission and appeal, dream companies, which sources run, and delivery, in that order, with the example profile's answers as defaults, then writes `profile.yaml`, runs `profile-check` and `cron --write` itself. It does not ask about company lists: the company lists (`sources.company_lists`) stay as `profile.example.yaml` sets them, which is the example persona's starter-list filter (consumer, food, retail and manufacturing codes). Go through section B with them afterwards and edit `sources.company_lists` to their field. Ask section by section, in order. After each section, read back what you will write in two or three lines and get a yes before moving on. Recommend that they use dictation or voice mode so you get thorough answers, and say that these three phases are the most important part of setup: the more detail they give, the better the sources and the scoring. Keep questions short, but getting a detailed picture comes first. Collect the answers across phases 3, 4 and 5; the profile is written once, at the end of phase 5.

Open with an overview of the sections you will walk through, then ask: "If you have your current job description, a job posting or two you'd love to get, or your resume, share them now. I'll take a first pass at draft answers for you to correct." If they do, read them and pre-fill the sections below as proposals; still confirm each one.

**A. Industries** → `industries.*`
Ask for hard passes first, always: "Industries you would never work in, whatever the role." (`hard_block`, each with a name keyword or two so the agent can reject them without a scoring call). Then: industries to avoid (`deprioritize`), ones they like (`lean_in`), ones they love (`strong_yes`), and any that are simply neutral. Any list may be empty; lists have no length limit.

**B. Companies and lists: where the agent looks** → `data/company_lists/`, `data/dream_companies.txt`, `sources.*`
This section decides how wide the net is. Spend time here. Say plainly:

> The best postings come from reading companies' own career boards, and the agent can only read a board it knows about. So it needs lists of companies. The repository ships one starter list: about 4,700 US public companies from SEC filings plus a few thousand startups and growth-stage technology companies, with their career boards already located, so there is nothing to resolve for them. It is a first pass. It is not kept up to date for you, and it does not know which companies matter in your field. You should filter it to your industries and regions, for two reasons: every existing posting on a board you add is scored once, which is where the first-month cost comes from, and an unfiltered list makes the digest about everyone's field instead of yours. The quality of what you see depends on the lists you give it: if the right companies are not on a list, their roles can only reach you through an aggregator or a LinkedIn alert, and sometimes not at all.

Then have a real conversation about where they want to look:

1. **Dream companies.** "Which companies would you most like to work for?" Any number, one per line → `data/dream_companies.txt`. Their roles reach the digest at a lower score.
2. **The field.** "Where do companies in your field tend to be: startups, large public companies, government contractors, nonprofits, universities, a particular region?" Use the answer to pick lists.
3. **Lists to use.** Offer each and explain what it covers:
   - The shipped starter list, filtered: by segment first (public companies, startups, or both), then by industry from section A. Industry filtering uses SIC codes, which only the public companies carry: startups are never tested by it, so choosing both segments keeps every startup plus the public companies in the chosen codes. Optionally by state. Walk through the filter with them and say roughly how many companies it keeps (the example profile's consumer, food, retail and manufacturing codes keep 528 public companies plus about 6,200 startups). Large public employers are also where the vendor gap from the first half of this phase bites.
   - Their own list, `data/company_lists/my_companies.csv`, name plus website. Suggest where to get names and say these are suggestions, not endorsements: a Crunchbase export filtered to their sector and stage (startups); Fortune 500 and 1000, Forbes and Inc 5000 lists (growth companies); Y Combinator's company directory; Built In's company directory by metro; Charity Navigator or Candid for nonprofits by rating; USAspending or SAM.gov for federal contractors; industry association member lists; local business journals' lists ("fastest growing", "best places to work"); the "similar companies" shown on LinkedIn company pages for each dream company.
   - Explain that after a list is in place, `python main.py resolve` finds each company's board: most resolve to a readable system, some become watchlist pages, some go to the bespoke crawler, and some cannot be read yet (the gap) and are parked and re-checked monthly. Report the counts to them.
4. **Bespoke.** Explain in three sentences: for a company on their lists whose careers page is not on any standard system, the bespoke crawler re-reads the page itself on a rolling schedule and has the model pull out new postings when the page changes. It only crawls companies from their lists, never the open web. It is slower, the first read of each page is a model call, and it works for plain pages but not for pages that need JavaScript; it is on by default and needs no key.

**C. Aggregators, alerts and inbox readers** → `sources.*`

1. **The aggregators and alerts.** Based on the keys from the first half of this phase, set `sources.enabled` for `adzuna`, `jsearch`, `linkedin_email`, `builtin`, `usajobs`. Record the LinkedIn label. If they use LinkedIn alerts, ask whether to turn on page fetching (`sources.linkedin_email.fetch_pages`): read them the LinkedIn sentence from item 1 of the first half, then record their answer (default no; `python main.py setup` asks the same question). For `usajobs`, the job series: 2210 is IT; for anything else, look it up with them on usajobs.gov (the series is the four-digit number in any federal posting's title). For `builtin`, say which metros have a Built In site; if theirs does not, it searches remote only.
2. **Inbox reader, opt-in.** Off by default. Describe it plainly and ask.
   - Application status tracking (`sources.status_tracking.enabled`): once a day the agent opens their inbox read-only and reads each message from the last 14 days, from any sender, skipping mail they sent themselves. A message whose subject or body names a company that has a row on the Sheet's main tab is sent to the model (sender, date, subject, and the body up to 20,000 characters, with up to 30 matching rows) to spot application-lifecycle emails (acknowledgements, interview requests, rejections) and advance the status of matching rows. Other messages are read to check for a company name and go no further. It never sends email and never creates rows; the model's replies are cached in `status_email_cache.json` in their repository. This is wider access than the LinkedIn label reader, which sees only that label. Only turn it on if they are comfortable with that.

Close the section with: "The more that is connected, the better this works. Which of these do you want on today, and which do you want to come back to?" Write the answers.

**Write the lists now.** Write `data/dream_companies.txt` and the company list files from section B. They are read through `profile.yaml`, which phase 5 writes; `resolve` runs then.

Checkpoint: read back the industries, the lists with their filters and rough counts, the dream companies and the sources that will run, and get a yes.

**Filters**

## Phase 4: Filters, where and how you'll work, what you'd never do, your pay floor

This phase sets what is filtered out or marked down whatever the role. It asks nothing about companies; those were phase 3.

**D. Where and how you'll work** → `location.*`
- Country (`country`, default US; say that the shipped data supports the US and other countries need a rebuilt places file).
- Work models: for remote, hybrid and onsite, is each fine, a plus, a minus, or a dealbreaker? (`work_models`). Explain the default logic: a remote role only has to be in the country; hybrid and onsite roles are then judged by distance from home.
- Home metro as "City, ST" (`home`), and whether they want a bonus for roles close to home (`home_bonus`, radius).
- Metros they can commute to and the radius (`commutable`, `commutable_radius_miles`).
- Metros they would relocate to, and whether relocation is a small penalty, a large one, or a dealbreaker (`relocate`, `relocate_penalty`).
- Everywhere else in the country for hybrid/onsite: penalty or dealbreaker (`elsewhere_penalty`). Outside the country: dealbreaker is the default (`outside_country`).

**E. What you'd never do** → `scoring.role_criteria` entries with `dealbreaker: true`
Ask: "Anything about a role that would make you pass, however good the rest looks? An individual-contributor role, heavy travel, on-call, client-facing billable work?" Write each answer as a criterion with an `id`, a one-line `criterion` the model can recognize in a posting, and `dealbreaker: true` instead of points; a dealbreaker sends the role to the Disqualified tab. For each one, also ask for the words a posting would use to say it, and write them as `evidence_terms` (for no team: "individual contributor", "no direct reports", "no team"). The agent applies a dealbreaker only when the model quotes a sentence that is really in the posting and contains one of those words, so a vague or missing phrase means the dealbreaker never fires. Work-model and relocation dealbreakers are set in section D, the pay one in section F, and industries they would never work in were set in phase 3.

**F. Pay** → `compensation.*`
Ask for the base salary range they are looking for and any context (total comp expectations, equity, what they earn now if they want to share it). Then set: the salary below which a role is a penalty or a dealbreaker (`floor`, `floor_adjustment`), the number at or above which it earns a bonus (`stretch`), and what to do when a posting states no pay at all (`unstated`, usually 0). Say that only pay stated in the posting counts; the agent never estimates.

Checkpoint: read back the location and work-model outcomes, the dealbreakers and the pay settings, and get a yes.

**Ranking**

## Phase 5: Ranking, the role you want in your own words

This phase becomes the profile the agent scores against: the role in their words, what it must have, and what makes a company appealing to them. The dream companies from phase 3 earn their bonus here; they need no further question.

**G. About you** → `candidate.*`
Name, pronouns, a one-line descriptor ("a mid-career finance leader", "an early-career data scientist"), a one-line headline of what they seek ("senior account executive at a B2B software company"), and three to five bullet lines of background the model should know when judging fit: years, department, scope, the kind of work they have led. Summarize a shared JD or resume into those lines; do not paste it whole.

**H. The role: how postings are matched** → `roles.*`
Explain first: titles are inconsistent across companies, so the agent uses two different checks. A cheap check on the **title** decides whether a posting is worth a scoring call at all (this keeps costs down; it is deliberately loose). Then the model reads the **description** and judges which department the role actually sits in. Each variable below says which of the two it feeds.

- `target_department` (judged from the description): the department or function the role must sit in, in one line. "Corporate IT", "FP&A", "clinical research operations". A role the model judges to sit outside it is capped at a low score, so this line matters. Ask for it in their words.
- `target_titles` (title): exact titles that always pass, whatever the other words. "CFO", "Head of Design", "Chief of Staff".
- `seniority_terms` (title): the level words. "Director", "VP", "Vice President", "Head of", "Senior Manager", "Principal". A title needs one of these.
- `function_terms` (title): the subject words. "IT", "Information Technology", "Digital Workplace", "Finance", "FP&A", "Accounting". A title needs one of these too. Make this list long: every way their field appears in a title, including abbreviations. Say that a posting only needs one word from each list, so a long list is not a strict filter; it is the net. Propose a list from their titles and department, then ask what is missing.
- `function_terms_never_alone` (title): words that only count inside a longer phrase. These depend on their field. "Enterprise", "digital", "operations", "business" are common ones because they appear in titles from every department: someone looking for "Enterprise Governance Manager" puts "Enterprise Governance" in `function_terms` and "enterprise" here, so that title passes while "Head of Enterprise Sales" does not. Ask which of their function terms are broad enough to need this.
- Mention that a wider net costs more scoring calls and a narrower one risks missing roles, and that phase 6 shows the effect on real titles so they can adjust.

**I. What the role must have, and must not** → `scoring.role_criteria`
This is the heart of the scoring and it is in their words. Say up front: this section is about the role and the job description only; pay, location, remote/hybrid/onsite and dealbreakers were covered in phase 4, so leave them out here.

Go theme by theme. For each, ask how important it is on a scale of 1 to 5, then what specifically. Write each answer as one criterion: an `id`, a one-line `criterion` the model can recognize in a posting, and `points` from the importance (5 → +3, 4 → +2, 3 → +1; 1 or 2 means leave it out). For things they want to avoid, the same scale in reverse (3 → −1, 4 → −2; a 5 is a dealbreaker: write it the way section E does). Three to eight criteria is typical. Themes:

1. **Scope and authority.** "How important is it that the role owns decisions? Which ones: budget, strategy, vendors, hiring?"
2. **Team and reporting line.** "Do you want to manage people? Is an individual-contributor role acceptable, a step down, or a dealbreaker? Who should the role report to?"
3. **Nature of the work.** "How hands-on do you want to be? Building something new versus running something that exists? Transformation versus steady state?"
4. **Tools, stack or domain alignment.** "Are there systems, tools or domains the role should be centered on? How much overlap do you need: 50 percent, 80, 100?"
5. **Conditions of the role.** "Travel, on-call, client-facing or billable work, shift work: any of these welcome, tolerated, or out?"
6. **Growth and stage.** "Company stage or size preference? A path to the next level?"

Prompt with field-appropriate examples only when they stall. Read the list back with the points and confirm.

**J. Mission, culture and company appeal** → `scoring.mission_values`, `company_fit.*`
Three questions, each on the 1-to-5 scale, then specifics.

- **Mission.** "How important is it that the company's mission aligns with you? What should it align with?" 1 or 2: `mission_values.enabled: false`. 3: enabled with a cap of 1. 4 or 5: cap of 2. Their answer to "what" goes into `company_fit.mission_flavors` (default suggestions: patients, public goods, access, safety, science, civic life).
- **Culture and values.** "How important is how the company operates? What are you looking for?" Their answer goes into `company_fit.operating_values` (default suggestions: curiosity, transparency, people-first, builds for the long term, benefits a community beyond shareholders); offer the defaults and let them edit or shorten. Someone who rates this 1 or 2 gets an empty list.
- **Company appeal.** "Beyond the role and the industry, do you want the score to reward companies doing something interesting?" 1 or 2: `company_fit.enabled: false`. Otherwise enabled; offer the default signals (innovating in its field, real research, a novel product, mission-driven, doing good, a respected name) and let them edit. Ask for two or three example companies that feel right (`exemplars`).

**K. Delivery** → `delivery.*`
Ask each as its own question:
- Email address to send to (usually the same Gmail).
- Timezone (propose the system's; confirm).
- The local time they want the digest in their inbox (`digest_time_local`). Say that on GitHub's own schedule the agent starts hours earlier to allow for its queue; with the on-time trigger (phase 7) it starts at this time.
- Which days (`digest_days`).
- Which day the weekly summary goes out (`weekly_summary_day`, a day with no digest) and at what time.
- Whether a day with nothing new should send nothing (`skip_empty_days`, usually yes).

**Write the file.** Write `profile.yaml` from the answers, following the structure and comments of `profile.example.yaml`, with the lists written in phase 3 named under `sources.company_lists`. Then `python main.py profile-check`; fix anything it reports. Then `python main.py resolve` if any list was added (it takes a while for a long list; report the counts). Then the checkpoint.

Checkpoint: `python main.py doctor --phase 3`.

## Phase 6: Calibrate

The profile is a first draft until they have seen it rank real postings. Two steps, both read-only.

1. `python main.py calibrate --titles`: fetches recent postings from the enabled fast sources (the aggregators and Built In) using the profile's queries and shows which titles passed the gate and which did not. The company boards from their lists (`ats`, `startups`, `watchlist`, `bespoke`) are slow and are read only when named: `python main.py calibrate --titles --sources ats` checks the gate on those too. No model calls. Read the two lists with them: "Is anything in the failed list a role you'd want? Is anything in the passed list obviously not?" Adjust `roles.*` and run it again until the gate looks right.
2. `python main.py calibrate`: scores the postings that passed (about 15, one model call each) and prints a ranked table with each posting's score, the criteria that fired, the modifiers applied and a one-line rationale, then a block naming which profile fields moved each posting. Ask them to react to the order, not the numbers: "Which of these would you open first? Which should not be here?" Translate their reaction into profile edits (a criterion's weight, a missing industry, a location radius), apply them, run again. Two or three passes is normal. Stop when the top five are roles they would actually apply to.

If no source is enabled yet or they are offline, `python main.py calibrate --dir examples/postings` scores twelve built-in sample postings instead; it checks that the mechanics work but says less about their preferences.

## Phase 7: Dry run and delivery

1. `python main.py digest --dry-run --from-calibrate --send`: builds a real digest from the twelve built-in sample postings in `examples/postings`, scored under their profile (about ten model calls; it does not reuse phase 6's live postings), so they see the format, the sections and the pills, saves the HTML to `out/digest_dry_run.html`, and emails it to them with "[DRY RUN]" in the subject. Nothing is written to the Sheet. Ask them to confirm it arrived and that it looks right on whatever they read mail on.
2. `python main.py cron --write`: writes the schedule lines for their timezone into the two workflow files. Explain that it writes two lines per workflow for timezones with daylight saving and that the agent itself decides which one is the real run, so they never edit these for clock changes.
3. Commit and push: `git add -A && git commit -m "config: my profile, lists and schedule" && git push`. The profile and the company lists belong in their private repository; `.env` is ignored and must not be committed (check that `git status` shows no `.env`).
4. Enable the workflows turned off in phase 1. The agent refuses to run in a public repository or a fork (each workflow stops before it writes anything, and `doctor --phase 1` fails), because every run commits their profile and job history to the repository: repository → Actions tab → if GitHub shows a banner asking to enable workflows for the repository, click it; then open each of `fetch`, `daily`, `weekly_summary` and `resolve_ats` and click **Enable workflow** if the button is there (`gh workflow enable fetch.yml` and so on).
5. Start the first fetch by hand so they do not wait a day: Actions → `fetch` → Run workflow. Watch the run. It should end green and the log's summary says how many postings were fetched, gated, scored and queued. A fetch that finds nothing new is normal on a second run the same day.
6. The first real digest arrives the next scheduled morning. Tell them the time to expect it, and that on GitHub's own schedule it is often hours late and sometimes a slot is skipped; step 7 fixes that.
7. **Make it on time** (recommended, about 10 minutes, free). GitHub's scheduler is the default and needs no setup, but it has been starting runs hours late. `python main.py trigger-setup` hands the schedule to cron-job.org instead, which starts each run at its minute through GitHub's API. Two keys, both theirs to create; never ask them to paste either into the chat:
   - **cron-job.org API key**: sign up free at cron-job.org, then Settings > API > Create API key. Name it `CRONJOB_API_KEY`.
   - **GitHub token**: github.com > Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token. Repository access: only this repository. Repository permissions: Actions, Read and write; nothing else. Expiration: one year (a reminder to replace it). Name it `GH_DISPATCH_TOKEN`. cron-job.org keeps a copy in its jobs; that is how it starts the runs.

   Add both to `.env` (the two lines are in `.env.example`) and to GitHub Actions Secrets (repository > Settings > Secrets and variables > Actions), like the other keys. Then `python main.py trigger-setup --dry-run` shows the five jobs it will create (the digest at their delivery time on their digest days; three fetch runs, the first two hours before the digest and then every eight hours; the weekly summary) without calling anything, and `python main.py trigger-setup` creates them, or updates them in place when run again after a profile change, and sets the repository variable `EXTERNAL_TRIGGER=true` with `gh`. It prints the jobs and their next run times. From then on GitHub's own scheduled runs stop in their first job with "External trigger is set up; skipping GitHub's scheduled run"; runs started by hand are never skipped. What to expect tomorrow: the Actions tab shows "Job Digest Agent (external trigger)" started within a minute of their delivery time, and the email a few minutes later. `python main.py doctor` checks the jobs. `python main.py trigger-setup --remove` undoes it: it unsets the variable first, so GitHub's schedule takes over again, then deletes the jobs.

Final checkpoint: `python main.py doctor` with no phase argument, all green except sources they disabled.

## Workday from your computer

Optional, and **Mac only for now** (it has not been tested on Windows or Linux, and the workflow only asks for a Mac). Offer it when the digest says Workday has refused the agent for two days, or when they would rather not wait for that. Read this section to them in your own words before any step.

**What it does.** Normally every job board is read by GitHub's servers. Workday sometimes refuses those servers for days at a time, while the same requests from a home computer go through. This option lets their own Mac read the Workday boards instead: about an hour before each fetch run, their Mac reads every Workday board on their lists (about half an hour for a few hundred boards), saves the new postings as one file in their repository, and the next fetch run scores them like any other posting. Their Mac reads only Workday's public job pages and writes only that one file; it uses none of their keys.

**What it needs from them.**
- The repository must be **private**. This option installs a GitHub "self-hosted runner": a small program from GitHub that lets the repository's workflows run on their Mac. In a public repository, anyone who opens a pull request could add a workflow that runs on their computer. The setup command refuses to go on in a public repository, and the workflow checks again on every run before anything reaches the Mac.
- A Mac that is **on and awake** for part of the day. When it is asleep or off, nothing runs and Workday is not checked; nothing is lost. When it wakes, one run starts (never a backlog of missed ones) and catches up. If no batch arrives for two days, the digest says so in one line: the computer was probably off or asleep.
- About 15 minutes, and the clone and Terminal they used in phase 1.

**Steps.**
1. `python main.py workday-setup`. It checks that the repository is private and that this is a Mac, and stops with the reason if either is not. Do not go on until it says the repository is private.
2. Install the runner. On GitHub: the repository → Settings → Actions → Runners → **New self-hosted runner** → macOS. GitHub shows a short list of Terminal commands with a one-time token; have them run those commands in Terminal, in a new folder in their home folder (GitHub's commands create one called `actions-runner`; any name is fine). When `./config.sh` asks questions, press Return for each default except **additional labels**: type `workday`.
3. Make it start by itself: in that folder, `./svc.sh install` then `./svc.sh start`. From now on it starts when they log in and runs while the Mac is awake.
4. Check: back on GitHub's Runners page it shows as **Idle**. Then `python main.py workday-setup` again; it lists the runner as online.
5. Turn it on in their profile: in `profile.yaml`, set `sources.workday.fetch_on: computer`, then commit and push. The GitHub fetch runs stop asking Workday. Then turn the workflow on: Actions → **Workday fetch (your computer)** → **Enable workflow** (or `gh workflow enable fetch_workday.yml`).
6. If they set up "Make it on time" (phase 7, step 7), run `python main.py trigger-setup` again: it adds one more cron-job.org job, "JDA workday", an hour before each fetch run. Without it GitHub's own schedule starts the Workday runs, often late; a late batch goes out with the next fetch.
7. Try one now: Actions → **Workday fetch (your computer)** → Run workflow. It takes about half an hour and ends green; the next fetch run's log says how many Workday postings it read from the Mac. `python main.py workday-setup` should now end with "Ready."

**How to remove it.**
1. In `profile.yaml`, set `sources.workday.fetch_on: github` (or delete the `workday:` lines), commit and push. Workday goes back to the GitHub fetch runs right away. Turn the workflow off again: Actions → **Workday fetch (your computer)** → `...` → **Disable workflow** (`gh workflow disable fetch_workday.yml`).
2. If they used trigger-setup: delete the "JDA workday" job at cron-job.org and run `gh variable delete WORKDAY_EXTERNAL_TRIGGER`. (`python main.py trigger-setup --remove` removes every job instead.)
3. Remove the runner: in its folder, `./svc.sh stop` then `./svc.sh uninstall`; on GitHub's Runners page, open the runner → Remove, and run the `./config.sh remove` command it shows; then delete the folder.

## After setup: what to tell them before you finish

- The weekly summary arrives on the day they chose and reads better after two or three weeks of data.
- In the Sheet, setting a row's Status to **Declined** teaches the weekly summary what they pass on. Rejected is for when the company passes; the agent sets that itself if status tracking is on.
- To change anything about what they want, they edit `profile.yaml` (every field is commented), run `python main.py profile-check`, commit and push. If they change timezone or digest time, `python main.py cron --write` too, and `python main.py trigger-setup` again if they set it up. To add companies, add them to a list and run `python main.py resolve`. For a bigger change, they can come back to this guide and redo phases 3 to 6.
- Boards that stop working are parked automatically and re-checked monthly; a monthly pull request shows what changed, and they merge it or not.
- If a digest does not arrive: Actions tab → the latest `daily` run → the log. The digest's banner also reports any fetch run that failed; on a day with nothing new, failed fetch runs still send an email ("Job digest: fetch runs failed"). `python main.py digest --dry-run --with-failed-runs FILE` shows that email. `python main.py doctor` finds expired keys.
- To stop the agent: Actions tab → each workflow → Disable. Nothing else is needed.

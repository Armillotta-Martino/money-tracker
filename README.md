# Money: self-hosted personal finance app

A web app for a household of two that keeps bank movements, budgets,
investments and net worth in one place. It runs on a Raspberry Pi and installs
on the phone like an app (PWA).

![Overview: accounts, planned payments and budgets](docs/screenshots/overview.png)

<details>
<summary><b>More screenshots</b>: net worth, reports, phone</summary>

**Net worth**, with the goal and the projection

![Net worth with the goal and the projection](docs/screenshots/net-worth.png)

**Reports**: spending by category, month by month

![Spending by category, month by month](docs/screenshots/reports.png)

**On the phone**

<img src="docs/screenshots/phone.png" width="300" alt="Overview on the phone"> <img src="docs/screenshots/phone-add.png" width="300" alt="New transaction on the phone">

</details>

The screenshots show an invented household.

**What it does**

- **Imports bank statements** (PDF, Excel, CSV) from Fineco, Hype, Trade
  Republic, Bangkok Bank, KBank, SCB and Krungsri. Every import is shown first,
  checked against the bank's balances and compared with what is already there.
- **Several currencies**: each movement is converted at the rate of its day (ECB).
- **Private by design**: each account is shared, personal or hidden, and the
  server never sends hidden data to the other user.
- **Budgets, reports, a monthly checklist and tags**, with transfers between own
  accounts recognised and left out of the spending.
- **Investments and net worth**: stocks, CFDs, futures and crypto, splits,
  Italian capital gain tax, a savings goal and a FIRE simulator.
- **Optional AI** (Groq or Claude): suggests categories, translates bank texts
  and understands spoken expenses.
- **English, Italian and Thai** interface.

**Built with** Python, Django, SQLite, server-rendered HTML and SVG charts, a
little plain JavaScript, Docker Compose and Cloudflare Tunnel. 635 automated
tests. Developed with the help of Claude Code.

All names, accounts and amounts in the code, tests and docs are examples.
See [DESIGN.md](DESIGN.md) for the design decisions. Licence: [MIT](LICENSE).

## Run it on the PC (development)

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt   # Windows
.venv/Scripts/python manage.py migrate
.venv/Scripts/python manage.py seed_categories
.venv/Scripts/python manage.py fetch_fx --since 2026-01-01
.venv/Scripts/python manage.py createsuperuser
.venv/Scripts/python manage.py runserver
```

Open http://localhost:8000. Create accounts and the second user in
http://localhost:8000/admin/.

## Tests

```bash
.venv/Scripts/python manage.py test ledger
```

635 tests. They cover the rules the app must
always respect (signs, currencies, visibility of hidden accounts, imports,
transfers, net worth, tax, P&L, overnight costs, translations, voice entry)
and, in `tests_maintenance.py`, the whole app at once: every page opens for the
admin and for the partner without showing hidden data, the self-check, the
maintenance commands, every text translated, Unix line endings and no missing
migrations.

`tests_flows.py` covers the actions that change data and the error paths
(cancel an import, password / account asked, delete, transfers, self-check
warnings, unreadable documents).

**Coverage** (which lines the tests run; about 90 %):

```bash
.venv/Scripts/python -m coverage run --source=ledger --omit="ledger/migrations/*,ledger/tests*" manage.py test ledger
.venv/Scripts/python -m coverage report --sort=miss
```

## Update the app on the Pi

From Git Bash on the PC, in the project folder:

```bash
./scripts/deploy.sh
```

It stops at the first failure, so nothing reaches the Pi unless everything
passes:

1. Django checks, missing migrations, every text translated;
2. the whole test suite;
3. a backup of the database on the Pi;
4. upload and rebuild (`docker compose up -d --build app`; migrations apply at
   start);
5. the self-check on the Pi (`check_health`), which opens every page as every
   user.

It uses the SSH alias `mypi` and the folder `~/money` (change with
`DEPLOY_HOST` / `DEPLOY_DIR`).

## Crypto

A crypto account can be **in the crypto itself** (currency ETH): its movements
take up to 8 decimals (0.12345 ETH; other accounts keep 2) and it is valued at
the daily price of the crypto instrument (ETH-EUR, *Operations › Instruments*):
1 ETH = that day's close, used everywhere a rate is needed (Overview, Net
worth, Reports). The Overview shows the quantity and its worth, counted in the
total. Do not also record the same coins as a trade, or they count twice.
Trades remain for crypto bought at a broker; an open trade can be corrected or
deleted (tap it on *Operations*), a closed one cannot.

## App status (Profile, admin)

The admin's *Profile* shows the state of the app at a glance:

- **AI**: provider and model; tokens and requests of the **last 24 hours**
  against the free limits (`AI_DAILY_TOKENS`, default 200,000, and
  `AI_DAILY_REQUESTS`, default 1,000, in `.env`). Groq's "per day" limits are
  a moving 24-hour window, not the calendar day, so the app counts every call
  per hour (`AIUsage.by_hour`) and sums the same window (`ai.last_24h`). When
  Groq refuses a request it says how much it counts ("Used 199734"): that
  number is kept and, for the next hour, wins over the app's own count (it
  also includes what the app could not count). Also shown: the last limit hit
  and each of the last 7 days (UTC).
- **Translations**: movement texts still waiting (from the morning
  self-check) and, per language, the app's own texts still missing.
- **Health**: last self-check and its warnings, errors in the log in the last
  24 hours.
- **Storage**: database size, bank documents, last backup, free disk.

## Security

- **Login lock**: after 5 wrong passwords for one username, or 20 from one
  address (Cloudflare's `CF-Connecting-IP`), within 15 minutes, logins are
  refused for 15 minutes, also with the right password, on the login page and
  on /admin/ (`ledger/security.py`). Each lock is a warning in the error log.
  The counters are in a file cache (`data/cache/`), shared by both web workers.
- **HSTS**: browsers are told to use only https for 30 days
  (`SECURE_HSTS_SECONDS` in `.env` to change it).
- The database waits up to 20 s for a write lock (the 15-minute translation
  job, a background translation and a save can write at the same time).
- **Confirm from a bank document** confirms only the movements unchanged since
  the last check (date and amount); edited ones wait for *Check again*.

## Error log

Errors are written to `data/logs/app.log` on the Pi (kept across rebuilds; 1 MB,
5 old files kept) and to the container output. Each line has the time in UTC,
the level, where it comes from and who on which page:

    2026-12-01 09:14:03 ERROR django.request [alex GET /reports/] Internal Server Error: /reports/
    Traceback (most recent call last): ...

- **Server errors** (a page that crashes) with the full traceback, security
  warnings (CSRF, wrong host) and the app's own warnings (e.g. the AI failing).
- **Errors in the browser** (phone or PC): `static/js/app.js` sends JavaScript
  errors and the voice button's problems to `/log/client-error/` (at most 5 per
  page, 20 per user per hour), logged as `ledger.client`.
- The **self-check** warns when errors were logged in the last 24 hours.
- **Every page opened and form sent** is one line in `data/logs/requests.log`
  (2 MB, 5 old files kept): who, page with its address, the button pressed,
  the answer (200, 302, 404…) and how long it took, so a wrong number can
  be traced even when nothing crashed. Only the address and the button are
  written, never amounts, descriptions or passwords; static files, the
  service worker and the container's health check are left out. A page
  slower than 2 seconds is also a warning in `app.log`.

      2026-12-03 10:31:07 INFO ledger.requests [alex GET /reports/] 200 412ms ?year=2026&month=9

  Read it: `ssh mypi 'tail -n 100 ~/money/data/logs/requests.log'`
- Translations started in the background after a save send their texts in
  batches and stop at the first AI rate limit (the nightly job continues);
  a database closed by a restart (deploy) is a warning, not an error.

Read it:

```
ssh mypi 'tail -n 200 ~/money/data/logs/app.log'
ssh mypi 'cd ~/money && docker compose logs --tail 200 app'
```

## Supported statements

The bank, the format and the account are recognised automatically (the
account from its IBAN / account number, remembered after the first import).

| Bank | File | Checks |
|---|---|---|
| Fineco | Quarterly *Estratto conto* (PDF) | opening + movements = closing; IBAN |
| Fineco | *Movimenti* export (Excel, `movements_YYYYMMDD.xlsx`) | final balance; account number (end of the IBAN); "Autorizzato" card payments skipped until booked |
| Hype | *Lista movimenti* export (Excel or CSV) | IBAN; no balances in the file: compare with the Hype app |
| Hype | Yearly *Estratto conto* (PDF) | opening + movements = closing; IBAN |
| Trade Republic | *Transaction export* (CSV) | no balances; interest counted after tax |
| Bangkok Bank | Statement PDF (password protected) | balance on every line; bank totals; account number |
| KBank | Statement PDF (password protected), English or Thai | balance on every line; bank totals and ending balance; account number (old ones print it masked, XXX-X-XX789-0: matched by its last digits) |
| Krungsri | Yearly e-mail statement (PDF, password protected) | balance on every line; bank totals (the opening balance comes from them); account number |
| SCB | Monthly statement (PDF, password protected) | balance brought forward on every page; balance on every line; bank totals; account number; a month without movements is an empty statement |
| Bangkok Bank, KBank | PDF already converted to Excel | same checks |

**Time of day.** KBank (PDF and Excel), Krungsri and SCB print the time of
each movement: it is kept (Krungsri's 00:00:00 on interest and fees is no
time). It shows on *Review* under the date, to remember what a payment was;
the edit page has an optional time beside the date to type or remove it.
Movements imported before times were kept get theirs when the same
statement is uploaded again (the file is still refused as already imported,
the message says how many got a time), or for every stored file at once:

```
docker compose exec app python manage.py fill_times --dry-run   # count only
docker compose exec app python manage.py fill_times
```

Files kept locked (password) are skipped by the command: open that import
on the *Import* page, where **Add the times** (shown while some of its
movements have none) takes the PDF password, used only to open the file.

**Locked PDFs (Thai banks).** Import asks for the password; Review rows on a
locked bank document shows a password box. The password opens the file in
memory for that one check and is never saved or logged. To keep copies that
open without it, run on the PC (it asks the password itself, hidden, and writes
`<name>_unlocked.pdf` next to each locked file):

```
.venv/Scripts/python scripts/unlock_pdfs.py "C:/Users/.../Bank documents"
```

`load_documents` then stores the unlocked copy instead of the locked original.

PDF passwords are typed in the upload form, used only to open the file in
memory and never stored.

**Import a few rows at a time.** In the preview every row to import has a tick
(all ticked at first) and an *Only this* button. *Import selected* imports the
ticked rows; the others stay in the preview (*Partly imported: 3 of 40*) and
can be imported later. *Finish, leave the rest* closes it; the same file can be
uploaded again to import what was left out (rows already in the app show as
*Already imported*). A file is refused only when every row of it is in the app.
*Cancel* deletes the preview only while nothing of it has been imported.

**Same movements from two kinds of file** (e.g. the Fineco PDF and then the
Excel list): a row whose text differs a little from the one imported before
(an "N°", a space) still shows as *Already imported* when a movement already
imported from another file has the same day and amount (each counted once).

**What is in the app** (Import page, under the form; `importing.coverage`):
one line per account you can import to.
- *Movements*: the first and last day and how many there are in the
  database, from any source (statements, the Sheets history, typed).
- *Statements (N files, M movements)*: the periods covered by confirmed
  statement files, joined when they overlap or follow each other (Q1 + Q2 =
  one period), and how many movements came from them. The file count lists
  that account's files under *Previous imports* (which otherwise shows the
  newest 50, with *Show all*).
- *Missing* (orange): the days between two of those periods that no
  statement covers, i.e. a statement still to import. Days before the first
  statement or after the last one are not listed: compare them with the
  *Movements* line.
- *Complete since the account was opened (date) until (date)* (green): the
  first statement starts on or before the account's opening date (*Accounts*)
  and nothing is missing after it; with an opening balance that is not 0 it
  says *Complete from (date) (balance then …)*. Otherwise the days from the
  opening date to the first statement are listed as *Missing*, and the
  opening date is shown to check it.
- *No movements (balance unchanged)* (grey): a gap where the balance at its
  end equals the balance at its start and the app has no movement in it,
  e.g. months the bank sent no statement because nothing happened. An empty
  statement (a month without movements) is confirmed by itself on upload and
  covers its month.

### Bank emails (who was paid)

Bangkok Bank statements say only *PMT. PROMPTPAY mPhone* for most payments.
The bank (and K PLUS) sends an email for each one with the payee and the
time. To use them:

1. Export the mail with Google Takeout (Mail, a `.mbox` file).
2. On the PC: `.venv/Scripts/python scripts/read_bank_emails.py "C:/.../All mail.mbox"`.
   It keeps only the Bangkok Bank and KBank payment emails and writes
   `bank_emails.json` (about 1 MB); the rest of the mail stays on the PC.
3. *Import* → *Bank emails* → upload `bank_emails.json` → *Preview*. The
   page lists every movement that would change (what it has now, and the
   payee and time from the email); tick *Leave out* on any that look wrong,
   then *Fill in*. Nothing is saved before that (the file waits on the
   server for an hour, `pending.py`).

Each email is matched to its movement by account (the masked number in the
email, e.g. `006-1-xxx567`), day and amount, and by the time when the
statement has it. Only the **payee** and the **time** are filled in, and
only where missing; nothing is added (but see below) and the same file can be
uploaded again. Emails with no movement are listed by month (usually a
statement not yet imported). The payee is shown on Review and on the edit
page, is found by the search, is given to the AI, and makes suggestions work
for these payments: "PMT. PROMPTPAY mPhone" to the same payee counts as the
same shop (`suggest.match_key`, "p:" keys). Code: `ledger/bank_emails.py`.

**A period with no statement.** Thai banks give statements for the last 12
months only, so a hole between two imported statements (*Import*: "Missing")
may stay a hole. When emails fall in one, the preview shows it with a tick:
*Add the N movements of these emails*, the balance at the end of the day
before (the app), money in and out in the emails, the next statement's
opening balance, and **Not in the emails**: the rest, money that moved
without an email (incoming transfers often send none). Ticked, *Fill in*
adds the emails as movements (unconfirmed, no category, with payee and
time; bank text "EMAIL PAYMENT", "EMAIL TRANSFER"… which names nobody, so
suggestions go by the payee; `Transaction.source` "emails") and one movement
"Not in the emails" on the last day of the hole for the difference, with a
note of the figures, so the app's balance equals the next statement again.
When you know what part of it was, add that movement by hand (a transfer is
then offered for linking on Review) and lower this one by the same amount.
A statement of that period imported later matches these movements like
hand-typed ones.

## Project layout

| Path | What it is |
|---|---|
| `config/settings.py` | Settings; everything machine-specific comes from environment variables |
| `ledger/models.py` | Data model: Profile, Account (visibility), Category, Transaction, FxRate, AIUsage (AI use per day and hour) |
| `ledger/fx.py` | Currency conversion (last rate on or before the date); rates read once per page view |
| `ledger/middleware.py` | The user's language; the per-page rate cache (`FxCacheMiddleware`) |
| `ledger/services.py` | Quick-add logic: sign, two currencies, estimates, no duplicates |
| `ledger/views.py` | Pages |
| `ledger/importers/` | One parser per bank statement format: `fineco.py`, `hype.py`, `thai_pdf.py`, `thai_xlsx.py`; `__init__.py` detects the format |
| `ledger/reports.py` | Income / spending of a period in one currency (overview) |
| `ledger/pending.py` | Keeps an uploaded file while the user types the PDF password |
| `ledger/importing.py` | Import: preview, matching hand-added entries, duplicates, reconciliation, confirm; what each account has (`coverage`) |
| `ledger/transfers.py` | Finds transfers between own accounts; link / unlink / dismiss; kept 10 minutes between views (`data_stamp`) |
| `ledger/tags.py` | Tags: names, tagging a period, adding a tag to many movements |
| `ledger/movement_filters.py` | The filters of Transactions and Review (words, also in translations; accounts, categories in / out, amounts, origin…) |
| `ledger/checklist.py` | Monthly checklist: expected payments (paid / late / waiting), statements to import |
| `ledger/budgets.py` | Budgets: spending per month, carry over, green / amber / red |
| `ledger/cash.py` | Cash wallets: ATM withdrawals moved in, *Count the cash* |
| `ledger/suggest.py` | Category and description from earlier movements: import, typed / spoken entries, *Like before*, *apply to the others too* |
| `ledger/history.py`, `ledger/importers/sheets.py` | Google Sheets history import and the check against the Recaps |
| `ledger/networth.py` | Net worth at any date: cash, CFD margin + P/L, crypto, assets, capital gain tax |
| `ledger/goal.py` | The net worth goal: plan with return and inflation, the goal and the "relax a bit" line |
| `ledger/trading.py` | Pairs trades first in, first out (splits partly closed trades); pairs again after a correction |
| `ledger/prices.py` | Daily prices from Yahoo Finance, stored as traded that day (split-aware) |
| `ledger/investments_import.py` | Sheets import of trades, prices, zainetto, assets + net worth check |
| `ledger/charts.py` | Geometry and fixed colours of the report chart (drawn as SVG by the server) |
| `ledger/pnl.py`, `ledger/trade_import.py` | Profit and loss of the investments; Fineco *Lista titoli* import |
| `ledger/overnight.py` | CFD overnight costs: Fineco rules, Euribor / SOFR download, estimate per night |
| `ledger/fire.py` | FIRE simulator: trading phases, bear years, savings per year, four scenarios |
| `ledger/access.py` | Which pages each user may open; menu order and phone bar |
| `ledger/currencies.py` | Currencies the admin manages; their ECB rate download |
| `ledger/ai.py` | The AI (Groq or Claude): translations and voice entry; use per hour, last-24-hours count, the part kept for voice |
| `ledger/translate.py` | Translation of descriptions, notes and bank texts, stored once per text; search in the translations |
| `ledger/languages.py` | Languages added by the admin: build, corrections, reload |
| `ledger/voice.py` | Voice / quick text: AI first, built-in rules as fallback |
| `ledger/widgets.py` | Keys and summary for home-screen widgets |
| `ledger/health.py` | Self-check (`check_health`, off-site copy included) and the admin warning on the Overview |
| `ledger/status.py` | *App status* card on the admin's Profile (AI use, translations, backups, errors) |
| `ledger/tests*.py` | Tests (see *Tests*); `tests_maintenance.py` checks the whole app at once |
| `ledger/management/commands/` | Daily: `backup_db`, `fetch_fx` (rates + Euribor / SOFR), `fetch_prices`, `translate_texts`, `check_health`. Once: `seed_categories`, `create_household`, `import_sheets`, `import_investments`, `import_trades`, `build_language`, `load_documents` |
| `templates/` | HTML pages, PWA manifest and service worker; `partials/icons.html` is the icon set |
| `static/` | CSS, JavaScript (offline queue), icons |
| `locale/` | Italian and Thai translations |
| `scripts/translations.py` | Fills and compiles the translations (`--check`: fails when one is missing) |
| `scripts/deploy.sh` | Checks, tests, backup, upload, self-check (see *Update the app on the Pi*) |
| `scripts/offsite_backup.sh` | Nightly encrypted copy of the newest backup to Google Drive, last 5 kept (see *Off-site backup*) |
| `scripts/disk_check.sh` | Morning look for SD card errors in the kernel log (see *SD card check*) |
| `scripts/sync_languages.sh` | Cron on the Pi: builds languages added on the Languages page |

## Translations

After adding or changing text:

```bash
.venv/Scripts/python manage.py makemessages -l it -l th --ignore=.venv --no-obsolete --no-location
# add the new strings to scripts/translations.py
.venv/Scripts/python scripts/translations.py
```

## Raspberry Pi (step 0)

1. **Boot from the USB SSD** (Raspberry Pi Imager → Raspberry Pi OS Lite 64-bit),
   enable SSH, update: `sudo apt update && sudo apt full-upgrade`.
   (An SD card wears out sooner than an SSD: with one, keep an off-site copy of
   `data/backups/`, see *Off-site backup* below.)
2. **Install Docker**: `curl -fsSL https://get.docker.com | sh`, then
   `sudo usermod -aG docker $USER` and log in again.
3. **Cloudflare**: add your domain to Cloudflare (free plan) and change the
   nameservers at your registrar. Check that the website and e-mail still work.
   Then Zero Trust → Networks → Tunnels → Create tunnel (cloudflared), copy the
   token, and add a public hostname, e.g. `money.yourdomain.com` → service
   `http://app:8000`.
4. **Copy the project** to the Pi. From PowerShell on the PC (replace `pi` and
   `raspberrypi.local` with your user and the Pi's name or IP):
   ```powershell
   cd "$HOME\Desktop"
   tar --exclude=.venv --exclude=data --exclude=staticfiles --exclude=__pycache__ --exclude=.claude --exclude=.git -czf money.tgz -C "money-tracker" .
   scp money.tgz pi@raspberrypi.local:~/
   ```
   Then on the Pi:
   ```bash
   mkdir -p ~/money/data && tar -xzf ~/money.tgz -C ~/money && cd ~/money
   cp .env.example .env && nano .env   # SECRET_KEY, ALLOWED_HOSTS, CSRF_TRUSTED_ORIGINS, TUNNEL_TOKEN
   docker compose up -d --build        # first build ~5-10 minutes on the Pi
   docker compose ps                   # app must become "healthy", then cloudflared starts
   docker compose exec app python manage.py seed_categories
   docker compose exec app python manage.py fetch_fx --since 2018-01-01
   docker compose exec app python manage.py create_household
   ```
   Create `data/` yourself before the first start (as above): the app runs as
   user 1000 (the first user of Raspberry Pi OS) and must be able to write there.
   `create_household` creates the two logins: `alex` (admin) and `partner`
   (the second user); each one's language and currency can be set with
   options such as `--partner-language` and `--partner-currency`. Each of you
   types your own password when asked (it is hidden and asked twice). Change
   a password later with
   `docker compose exec app python manage.py changepassword <name>`.
5. **History from the Google Sheets**. Copy the whole *Financial tracking*
   folder (Inputs, Investments, Net worth, Depreciating assets) to the Pi:
   ```powershell
   scp -r "$HOME\Desktop\Financial tracking" pi@raspberrypi.local:~/money/data/sheets
   ```
   then on the Pi:
   ```bash
   docker compose exec app python manage.py import_sheets /data/sheets/Inputs --owner alex --dry-run
   docker compose exec app python manage.py import_sheets /data/sheets/Inputs --owner alex
   docker compose exec app python manage.py import_investments /data/sheets --owner alex
   docker compose exec app python manage.py fetch_prices
   ```
   `import_sheets` creates the accounts and categories, imports every row and
   compares the result with each Recap (every category per month and every
   balance at month end).

   `import_investments` adds trades, prices, splits, the capital gain report and
   the depreciating assets, and compares the net worth of every month with the
   *Net worth* sheet. Both commands can be run again safely.

   Then, in the app: *Net worth › Trades › Import from Fineco* with the latest
   "Lista titoli" export, and *Import* with the latest bank statements. When
   everything looks right, delete the copy: `rm -r ~/money/data/sheets`.
   **If cloudflared is already installed on the Pi**:
   leave the `cloudflared` container off (it only starts with
   `docker compose --profile tunnel up -d`). The app listens on
   `127.0.0.1:8010`; the host tunnel (`/etc/cloudflared/config.yml`) has
   ```yaml
   ingress:
     - hostname: money.example.com
       service: http://localhost:8010
     - service: http_status:404
   ```
   and the DNS record comes from
   `cloudflared tunnel route dns money money.example.com`.

6. **Daily jobs** (`crontab -e` on the Pi):
   ```
   15 2 * * *  cd ~/money && docker compose exec -T app python manage.py backup_db
   0 17 * * *  cd ~/money && docker compose exec -T app python manage.py fetch_fx
   45 6 * * *  cd ~/money && docker compose exec -T app python manage.py fetch_prices
   0 7 * * *   cd ~/money && docker compose exec -T app python manage.py check_health
   */15 * * * * cd ~/money && docker compose exec -T app python manage.py translate_texts --limit 300
   20 */2 * * * cd ~/money && docker compose exec -T app python manage.py guess_categories --limit 60
   */5 * * * *  cd ~/money && ./scripts/sync_languages.sh
   45 2 * * *  cd ~/money && ./scripts/offsite_backup.sh
   55 6 * * *  cd ~/money && ./scripts/disk_check.sh
   ```
   `fetch_fx` runs at 17:00 Rome time: the ECB publishes the day's rates at
   about 16:00 and SOFR comes at 14:00, so they arrive the same day (at 06:30
   they were always a day late).
   **Times** (example): the Pi's clock (and so cron) is Europe/Rome, the container's clock
   is UTC, and the app (`TIME_ZONE` in `.env`) is Asia/Bangkok. The backup that
   cron starts at 02:15 Rome time is named after Bangkok time, e.g.
   `db-2026-11-30_0815.sqlite3`.
   Backups are written to `data/backups/` and kept for 30 days.
   The **self-check** (`check_health`) looks at the database, the last backup,
   the exchange rates, prices and reference rates, the translations waiting,
   the copy on Google Drive, the free disk space, the SD card, and opens every page as
   every user. Anything wrong shows to the admin at the top of the *Overview*.

   **Off-site backup** (Google Drive). At 02:45, `scripts/offsite_backup.sh`
   (on the Pi itself, not in the container) compresses the newest backup
   (about 2 MB) and copies it to the Google Drive folder *Money DB backup*,
   keeping the last 5 there (5 nights). It writes the result to
   `data/offsite.json`; the self-check warns when there is no copy, when it
   failed, or when the last one is more than 36 hours old. Only the database
   goes there, not the bank documents in `data/media/` (those are on the PC).
   The file is **encrypted on the Pi** before it leaves (rclone *crypt*):
   Google only stores scrambled bytes, so the Google account alone cannot
   read it. It needs two rclone remotes, set up once:
   1. On the PC (it has a browser): install rclone (`winget install Rclone.Rclone`),
      then run `rclone authorize "drive" "eyJzY29wZSI6ImRyaXZlLmZpbGUifQ"`, sign
      in to Google and allow it. It prints a token (`{"access_token": ...}`);
      copy it all. (The scope `drive.file` lets rclone see only the files it
      made itself, not the rest of the Drive.)
   2. On the Pi: `rclone config` → `n` (new remote) → name `gdrive` →
      storage `drive` → client id and secret empty → scope `3` (drive.file) →
      service account empty → advanced config `n` → auto config `n` → paste
      the token → shared drive `n` → `y` to keep it.
   3. Still on the Pi, the encryption: `rclone config` → `n` → name
      `moneycrypt` → storage `crypt` → remote `gdrive:Money DB backup` →
      filename encryption `off` (names stay readable, e.g.
      `db-2026-12-03.sqlite3.gz.bin`; the content is encrypted) → directory
      name encryption `false` → password `y` (type your own) → second
      password (salt) `y` (type another one) → advanced `n` → `y` to keep it.
      **Save both passwords in your password manager**: without them the
      copies cannot be opened, not even by you. (rclone keeps them on the Pi
      in `~/.config/rclone/rclone.conf`.)
   4. Try it: `cd ~/money && ./scripts/offsite_backup.sh`; the folder
      *Money DB backup* appears on the Drive. The script refuses to upload
      through a remote that does not encrypt.
   To restore (on the PC or a new Pi): set up the same two remotes with the
   same two passwords, then `rclone copy "moneycrypt:db-2026-12-03.sqlite3.gz" .`
   (`rclone ls moneycrypt:` lists them), unzip it (`gunzip`) and put it in
   place of `data/db.sqlite3` with the app stopped. A file downloaded
   straight from the Drive website is still encrypted.

   **SD card check**. For a Pi that runs from its SD card: SD cards give no
   health numbers. At 06:55, just before the self-check, `scripts/disk_check.sh`
   (on the Pi, not in the container) looks in the kernel log of the last 24
   hours for read / write errors of the card and checks that the disk has not
   turned read-only (what Linux does to a failing card). It writes
   `data/disk.json`; any error shows on the Overview as a problem. When it
   does: copy `data/` off the Pi (or rely on the Google Drive copy), put the
   system on a new card or an SSD, and restore. It also notes the card (name,
   date made) and how much is written a day.
7. **Phones**: open `https://money.yourdomain.com`, log in, then
   - Android (Chrome): menu → *Add to home screen* / *Install app*.
     Long-press the icon for *New expense*.
   - iPhone (Safari): Share → *Add to Home Screen*.

## Overview and menu

- *Overview* is only for looking. At the top the warnings (the admin's
  self-check, movements without a category, transfers to check), then the
  user's own and the shared bank accounts (not the other person's personal
  ones), **money in and money out** of the month (every movement by
  direction, transfers between own accounts and trading left out; a refund
  is money in), this year's spending and income against the same months of
  last year, **income, spending and what is left** for every month of the
  year (green and red bars), this month's planned payments, budgets and
  the latest movements of those accounts. Investments, assets and tax are
  on *Net worth*.
- *Transactions* and *Review*: order (newest, oldest, biggest / smallest
  amount, description A–Z), rows per page (25, 50, 100, 200, remembered per
  user and per list) and *go to page*.
- Transfers between own accounts (a linked pair, or a category marked as
  such: *Banks › Giroconto*) are never income or spending: in the lists
  they are grey with ⇄, and *Transactions* / *Review* have a *Transfers* type.
- Tapping a movement opens a large panel with all its details (amounts,
  category, account, who spent it, note, bank text, where it came from) and
  *Edit* when the account is yours to use. *Edit* opens in the same panel
  (also from *Review*); *Save* or *Delete* closes it and refreshes only that
  row, so the list stays where it was.
- **Edit page, above Save** (also in the panel from *Review*):
  - *Confirmed (checked on Review)* (admin only): confirm or unconfirm the
    movement while editing it.
  - *Also give this category to the N other unconfirmed movements of this
    account with the same bank text* (shown only when there are some): the
    category (none too, when you removed it) goes to the other
    **unconfirmed** movements of the same account with the same bank text
    (or, for typed ones, the same description); the description you wrote
    goes only to those without one of their own. Confirmed ones are never
    changed, nor are the old account's when the save moves the movement to
    another account. In the panel the list reloads, since other rows changed
    too.
  - *Make all N other movements of this account with the same bank text the
    same as this one* (to unify them, e.g. one description written in
    several ways): all of them, **confirmed ones too**, get this one's
    description, category, who spent it and (admin) the Confirmed tick as
    set here. Without a description of its own, each keeps only its own bank
    text. Tags, notes, dates and amounts stay. One or the other of the two
    ticks; *Save* asks first.
- **Like before with many answers**: a bank text given more than 3 different
  answers (category + description) shows every one once, most used first,
  with a warning, instead of no suggestion; none is taken as sure, and the
  AI suggestion still shows on *Review*.
- **Moved between own accounts?** (edit page): link the movement to the
  other side already in the app, or, when it is not there (cash taken at an
  ATM, an account without statements), choose the account and *Create and
  link*: the other side is created with the same amount (or the amount paid
  in that currency, or that day's rate, estimated) and the two are linked.
- **Who spent it**: by default the owner of the account; on *New movement*
  (under *Spent by someone else, or shared?*, closed by default) and on
  *Edit* it can be set to the other person (paid with the other's card) or
  *Shared*.
  *Transactions* filters by it.
- **Recent and saved filters** (*Transactions*, *Review*): above the
  filters, 🕘 *Recent* has the last 5 filters used on that list and ⭐ *Saved*
  the ones saved with a name (*Save these filters*, shown while filters are
  on; × removes one). Kept per person in the database (SavedFilter), so
  they are the same on the phone and the computer.
- **Filters** (*Transactions* and *Review*, the same panel): words in the
  description / bank text / note, or in their translations (so *Makro*
  also finds a bank text written only in Thai, once it is translated);
  one or more **accounts**; **only these
  categories** and **leave out these categories** (several of each; a
  general category counts all its specific ones; *Uncategorised* can be
  picked too); **amount from / up to** (without sign, in the account's
  currency: from 500 finds −500 and +500; pick a **currency** to compare
  like with like); type (expense, income, transfers); who spent it;
  **added by** (statement import, typed in the app, Google Sheets history);
  only with a note; dates; on Review the confirmed status; **tags** and tags
  to leave out. Every filter is in the address, so a filtered list can be
  bookmarked. A filtered *Transactions* list shows what its movements add
  up to (spent / income in your currency, transfers and trading left out).
- **Tags** label movements across categories: a country (*Thailand*), a trip
  (*Australia 2027*), a project. A movement can have several. Ways to tag:
  the movement's *Edit* page (names separated by commas; the most used are
  suggested); a tag's page › *Tag the movements of a period* (every movement
  from the first to the last day, on the ticked accounts, transfers left
  out: a trip in one go); *Review* › tick movements or *Select all N
  matching the filters* › type a tag under *Change* › *Apply*. The *Tags* page (Everyday)
  lists every tag with its spending; a tag's page shows spent / income, the
  period, the spending by category and *See the movements*. Renaming a tag
  to another tag's name merges them; deleting a tag leaves the movements as
  they are. Totals count only the movements the viewer can see. The other
  user sees the tags of the movements they can see (and the ones they made),
  and only the admin or a tag's creator may rename, merge or delete it.
- The menu is in four coloured groups: *Everyday*, *Banks* (Import, Review),
  *Investing* (Net worth, Operations, Assets, P&L, FIRE, Fees), *Settings*
  (Accounts, Categories, Currencies, Languages, Users, Profile). The admin's
  order (Users page) applies inside each group.
- **Categories learnt from earlier movements** (`ledger/suggest.py`):
  - *Import*: a bank text seen before (dates, times and long numbers aside:
    "SMOOTHIE CORNER 02/07/26" = "SMOOTHIE CORNER 12/03/26") gets the category
    *and the description* given last time ("Smoothie at Corner"), first from
    the same account, then from any account the user can see. The user's
    rules still win for the category. The preview shows "→ Smoothie at Corner ·
    as last time".
  - *New transaction* and voice entry: a description used before
    ("McDonald") takes the category of that movement, or of a bank line that
    contains it ("MCDONALDS CENTRAL", at least 5 letters). On the form it is
    filled in when you leave the description, if no category is chosen.
  - **AI categories** (`guess.py`, needs the AI of `.env`): for movements
    without a category and without a *Like before* answer, the AI proposes a
    category and a readable shop name, from the bank text, amount, account,
    date and examples of how you filed earlier movements of those accounts.
    `guess_categories` (cron, every 2 hours) asks for 60 at a time, newest first (about 3,000 AI tokens per 20 movements, so the free daily allowance is not used up);
    on *Review* **Ask the AI for N…** does it now for the filtered list (in
    the background: reload after a minute). Each row shows 🤖 *AI suggestion*
    (*not sure* when the text says little) with **Use**; **Use the N AI
    suggestions of this page** takes them all. Nothing changes before Use. A
    movement the AI could not file (a transfer to a person) is not asked again.
  - *Like before* (movements already in the app, `like_before`): on *Review*
    an uncategorised movement whose bank text was seen before shows what
    the earlier ones had (description you wrote + category, how many times,
    the last date), at most 3 choices, the one with a category and used most
    first. Nothing changes until **Use** (this movement) or **Use for all N**
    (every uncategorised movement of that account with the same bank text).
    A description you already wrote is never replaced. The edit page lists
    the last 5 earlier ones with a **Use** button that fills in the form
    (saved only with Save). Rules: same account first, other accounts you
    can see only when it has none; a bank text that was more than 3
    different things (e.g. "PMT. PROMPTPAY mPhone") gets no suggestion; a
    typed entry without bank text matches on its description and gets only
    the category. Each choice and each earlier movement says whether it was
    **confirmed** (✓ all confirmed / N confirmed / none confirmed; on the
    edit page ✓ Confirmed or To check), and confirmed choices come first: an
    import's guess may be wrong, a confirmed one was looked at. The list of
    earlier texts is kept 10 minutes and made again after any change
    (`transfers.data_stamp`: the time of the last change, also set after
    bulk changes such as *Confirm* on Review).
  - **Same bank text** (`suggest.text_key`, `names_payee`): dates, times
    and numbers of 6+ digits are left out. Words that only say how the money
    moved (`_HOW`: transfer, payment, PromptPay, K PLUS, QR, Prelevamento,
    Bonifico…) do not name a shop: a text made only of them never passes a
    category on. On K PLUS texts the QR stand number (`Ref X9002`) and the
    stand code after "QR" are left out when the shop's name is there, since
    one shop can have several stands ("Ksher_BC CAR WASH QR" with five
    different Refs is one shop).

## Users and visibility

- The two users come from `create_household` (see above). Only the admin
  (staff) can open the admin pages.
- Account visibility: **Shared** (both use), **Personal** (the other user sees
  it read-only), **Hidden** (the other user never sees it).
- Each user sets language, display currency and default account in *Profile*.

## Transfers between own accounts

*Review* (admin) lists pairs that look like money moved between two own accounts
(same amount within a few days, or 90–102 % of the market rate for another
currency). The day counted is the day the money really moved: Fineco books
a card payment such as Remitly 2–4 days later, so the date in its text
(*Data Operazione*) is used. *It is a transfer* links them and files both under *Banks ›
Giroconto* (the one transfer category; until December 2026 the Sheets'
*Movement / Trasferimenti* and the app's *Between own accounts* were two,
now merged), so they are not counted as spending or income.
Suggestions involving an account you cannot see are never shown, and a
linked account the viewer cannot see is never named. Only the person who can
use one of the two accounts can confirm the pair.

A pair the app does not suggest (more than 5 days apart, a big fee, an
amount changed by hand) can be linked by hand: a movement's *Edit* page has
*Link to a movement*, with the movements of the other accounts going the
other way up to 21 days apart, closest amount first (at that day's rate for
another currency, with how far off it is in %). Any category is offered;
*Link* gives both the Giroconto category, as above, and *Unlink* undoes it.

A transfer made by hand is typed in once: *New transaction › Transfer*,
with the account it left, the account it went to, and the amount sent
(*Amount received* appears when the other account has another currency;
left empty, it is estimated at that day's rate). Both movements are saved
linked, under Giroconto. When the statements are imported, each side is
matched like any entry added by hand (same account and amount, a few days
apart) and gets the bank's date, amount and text; the link and the
category stay.

**Until a pair is linked, its money out counts as spending and its money in
as income** (an uncategorised movement is never hidden), so open suggestions
make Overview, Reports and FIRE show too much spending. *Link the N sure
ones* links in one tap those with the same amount on the same day and an
account number or transfer words in the text; the rest one by one.
Movements without a category, or in a transfer category, can be a leg; so
can a payment through Remitly, Western Union or Wise even if it has another
category. A linked pair is left out of every
report whatever its category.

## Cash

A **cash wallet** is an account of type *Cash* (Accounts › New account,
e.g. "Cash THB", shared). From its *opening date*:

- an **ATM withdrawal** on a bank account ("Cash Withdrawal ATM", "CASH W/D
  ATM", "Cardless ATM", "Prelevamento") is a transfer from the bank to the
  wallet, not spending. New ones go in by themselves when a statement is
  imported; the wallet's page lists older ones still counted as spending
  with *Move them into the wallet*. A Fineco card at a Thai ATM gives baht:
  the wallet gets the baht. Only withdrawals without a category or under
  *Banks › Withdraw* move; ones filed under something else stay as they are.
- **cash payments** are added on the wallet (New transaction, voice), each
  with its category;
- **Count the cash** (wallet's page) now and then: type what is really in the
  wallet; the difference from the app's balance is recorded as *Cash › Not
  tracked* (spending; money in if more was found). So the totals are right
  even when not every small payment is typed in.

Withdrawals before the opening date stay as spending, as they were. The
wallet shows on the Overview with the bank accounts.

## Checklist

*Checklist* (Everyday menu) is the monthly to-do list, ticked by itself.

**Expected payments** (*+ Expected payment*): rent, subscriptions, the
salary. Each has an account, money out or in, the amount (in the account's
currency, with a tolerance, 10% by default), the day it is due by, and
optionally words of the bank text (e.g. the landlord's name) and a category.
For each month it shows:

- ✓ **paid** when a movement on that account, in that calendar month, goes
  the same way with the amount within the tolerance (and the words /
  category, when set);
- ≈ **different amount** when the words or category match but the amount
  does not;
- ○ **due by** the day, before it;
- ○ **import the statement to check** after the day, when the account's
  statements are not imported that far yet;
- ! **not found** (red) after the day with the statements imported;
- ✓ **marked as done** with *Done*, when it was paid in a way the app
  cannot see (cash, another account). Only that month; *Undo* takes it
  back, and a matching movement found later wins.

When the movement found is not the payment (a deposit back of the same
amount, another bill), *Not this one* sets it aside for that payment: the
app looks for another movement, and the line shows the ones set aside with
*Undo* to match them again.

*From* / *Until* months let it change: moving house, set *Until* on the old
rent and add the new one, so past months stay right. The arrows show other
months.

**Statements to import**: every account with *Statement to import* set
(account page: every month, quarter or year; accounts already imported were
set to every month) should be imported up to the end of the last finished
period. The list shows what is missing (*Missing: Nov 2026*), how far the
account is imported, and the kind of file used last time (e.g. *Fineco –
Movimenti (Excel)*), so you know which files to download. An account not
used for a while (Hype) gets *Nothing to import*: it counts as done up to
the last finished period, and shows up again when the next one ends; *Undo*
takes back the last one.

The Overview shows this month's planned payments (with *Done* too); the
statements to import are only on the Checklist page.

## Budgets

*Budgets* (Everyday menu) sets a **monthly limit per category**: a general
category (all its specific ones, e.g. Food) or one specific category (Food ›
Restaurants), in one currency, from a chosen month.

- **For**: *Household* counts every movement of the category on the accounts
  you can see; a person counts their movements (spent by them, or on their
  account with nobody else set) plus half of the shared ones. Everybody sees
  the household budgets and their own; the admin sees all.
- **Carry over** (optional): what is left at the end of a month is added to
  the next one, what is overspent is taken off, counting from the budget's
  first month.
- Spending is counted as in Reports: refunds take off, transfers between own
  accounts and trading never count, amounts are converted at each day's rate.

The Overview shows a bar per budget for this month: **green**, **amber** when
the spending runs ahead of the month (more than the days gone allow, with 5%
of the limit as margin), **red** over the limit; the thin line on the bar is
today. The ones in trouble come first.

## Reports

*Reports* is the app version of the *Inputs Recap*: for the chosen year (large
arrows in the centre), the spending of every category month by month (chart
and table), and for the chosen month the categories with the share of the
month and the yearly average. Tapping a category shows its secondary
categories and filters the two panels below it: *Income* and *Expenses*, the
movements of the month from the biggest, each with *See the movements*
(Transactions with that month, type and category). Same rules as the Recap: transfers between own accounts
(*Banks › Giroconto*) and *Trading* are left out.
The month's categories are split by direction: *By category* is each
category's money out, *Income* its money in, so they add up to the month's
Income and Spending (a salary does not hide the taxes of *Work*, a refund
does not hide the rest of its category). The yearly table shows each
category's net (in minus out), like the Recap.
Amounts are converted to the chosen currency at the rate of each day.

## Net worth

*Net worth* (sidebar, or tap the total on the Overview) shows the total today,
the change since last month and in 12 months, a month-by-month chart since
2018 and, for any month, what it was made of:

- **Cash**: every active account at that day's exchange rate.
- **Investments**: CFDs and futures count as margin + profit/loss of the open
  trades; crypto and stocks as lots x price. Prices come from `fetch_prices`.
- **Assets**: things that lose value every year (*Assets* page: add, edit,
  mark as sold).
- **Tax**: 26% of the open profit minus the losses still in the Fineco
  *zainetto*, plus the tax of the last two months not yet charged.
- **Taxes**, the last of the four figures (it opens Work taxes): what is
  left of the work taxes to pay this year, plus next year's (from this
  year's income so far), plus the capital gain tax. An estimate, not part of
  the net worth total.

**Goal ("financial freedom").** *Set a goal* (then *Edit* on its card): what you
want to live on a month, or a net worth typed. Each user has one and only they
see it. Everything is in today's money:
- **Goal** = spending x 12 / withdrawal rate.
- **Relax a bit** = goal / (1 + real return) ^ years left to the date chosen:
  above it you can stop saving, what you have becomes the goal by itself.
  Needs a date and a return above inflation. The line rises every year.
- **Your plan**: today's net worth grows at the return above inflation
  ((1 + return) / (1 + inflation) - 1, compounded monthly) plus the savings of
  every month. It gives the month of each line and the savings needed for the
  date. *On track* / *Behind* compare the plan with the date.

The return and the inflation are the ones of the FIRE page (*Invested*):
changing them here changes them there. Withdrawal rate and savings start from
its scenario 1 and this year's savings. The past on the chart is not adjusted
for inflation, and all the net worth counts as invested, also things like a car.
Code: `ledger/goal.py`.

### Work taxes

*Work taxes* (menu, Investing) is per user and off by default; it is hidden
for whoever cannot see Net worth. Italian *regime forfettario* on the money
received under the chosen *work income* categories (a general category
counts all its specific ones; tick only specific ones to leave some out, e.g.
*Work › NASPI*): taxable = income x
coefficient (78% default), INPS = taxable x 26.07%, tax = (taxable − INPS
paid in the year) x 5% (or 15%); the INPS paid in a year is the balance of
the year before plus this year's advances, none in the first year. For any year (arrows in the centre): income, taxable, INPS and
tax, what is left after them, the work income month by month and the
movements counted. On top, **to pay in the year**, as the accountant
(e.g. Fiscozen) counts it: the balance of the year before (its tax and INPS
minus the advances already paid for it) plus the two advances for this year,
both from the year before's income — except that until 30 November the
advances of a year follow that year's own income so far (the *previsionale*
way: no work, no advances; they grow with each payment received) (tax: none up to 51.65 €, all in November
up to 257.52 €, else half in June and half in November; INPS: 80%, half and
half); then what was paid so far (money out under the *tax payment*
categories, e.g. *Work › Taxes*, with its movements) and what is left. The
*first year of the activity* has no advances, and work income before it (a
salary) is not counted. *Type the amounts from your accountant* (e.g. the
F24s Fiscozen shows) replaces the estimate of that year, box by box; the
next year's balance then takes off the advances really asked. The arrows go
up to next year. The settings (on / off, first year, coefficient,
rates, income and payment categories) are at the bottom; while off the
figures are a preview and Net worth does not show them (`ledger/taxes.py`).

*Profit and loss* (menu): year by year the realised P/L (closings matched
with the oldest openings, in the euros the broker credited for them, the
*Margine di variazione derivati* movement of the day of a CFD, otherwise at
the exchange rate of the closing day),
dividends, fees, *before taxes* (= Fineco's yearly P&L export), the Fineco
capital gain report as a check, tax, net, and the net as a *% of net worth*
(against the net worth on 1 January of the year). Dividends and fees that name an
instrument go with the closing that ends its position, in that year, as
Fineco counts them (while it is open, with the open P/L; a dividend
adjustment is booked the business day after, so it counts for the day
before); stamp duty on the dossier with the taxes, as Fineco's P&L leaves it
out; **by instrument** the realised P/L, its own
fees and dividends (the bank movements that name it, e.g. *Oneri su derivati
TESLA*), the open P/L and the total, which is what Fineco's P&L export shows
per instrument, for all years or one (chips above the table); the latest
closed trades (price only).

*Operations* (menu) has the trades: add one by hand (an empty exchange rate,
or 1 for a non-EUR instrument, takes the rate of that day), import the Fineco file,
the list with filters (instrument, open / closed), order, rows per page and
*go to page*. A trade in the opposite direction closes the oldest open trades
first. For the admin also: **instruments** (add / edit stocks, ETFs, CFDs,
**futures** with their multiplier, crypto; the Yahoo symbol for the daily
price, e.g. `ES=F`; the type that sets the overnight cost), **stock splits**
(found by `fetch_prices` by themselves, or added by hand: quantities and
prices before a split are multiplied by its ratio in P&L and net worth) and
the **reference rates**. *Assets* (menu) has the depreciating objects. Tax
rates and the capital gain report stay in `/admin/`. Hidden accounts and
hidden assets are never part of the other user's net worth.

### Capital losses (minusvalenze)

*Profit and loss* also shows the capital losses from the broker's capital gain
report (zainetto): the losses still to use with their expiry (31 December of
the fourth year after the loss), the tax they can still save, and year by
year the losses made, used against gains (no tax on those gains), expired and
the tax saved. The oldest losses are used first; the total is checked against
the broker's own figure.

### Fineco trades

*Operations › Import from Fineco*: in Fineco go to *Ordini e
contabili › Lista titoli*, export the movements as Excel and upload the file.
Trades already in the app are skipped, new ones are paired first in, first
out.

Any trade can be corrected or deleted (Operations, tap the trade), closed
ones too: the pairing of that instrument and account is undone from the
trade's day and done again, first in, first out. Earlier pairings, and the
lone buys the Sheets marked as closed, stay as they are. The realised P&L
is worked out from the trades themselves, so it follows the correction. The dividend rows of the file carry the lots held that day: the app
checks its positions against them and warns about any difference.

## FIRE

*FIRE* is the app version of the *FIRE Simulator* (`fire_interattivo.html`),
with the same calculation (checked year by year against the original):

- **Trading**: a yearly return in bull years, phase 1 (aggressive) below the
  threshold and phase 2 (conservative) above it; every N-th year is a bear year
  (a loss) and the next bull year gets an extra rebound.
- **Monthly savings per year**, added until FIRE.
- **Four scenarios** of monthly spending in FIRE, each with its withdrawal rate
  and an optional year to stop working: FIRE threshold = spending x 12 /
  withdrawal rate; FIRE starts when the capital reaches it (or, with a stop
  year, from that year on), then the spending is taken out every year.

**Today** (at the top, like the previous FIRE page): net worth today (own
accounts, EUR), spending of the last 12 full months, average monthly growth of
the net worth in the last 12 months, what the money pays today at the
withdrawal rate, and the progress (net worth / threshold) towards the current
spending and each scenario, with two estimates of the time left:

- **at this pace**: the net worth keeps growing as in the last 12 months, in a
  straight line (that growth already holds the trading results and the
  assets: everything in the net worth);
- **invested**: all the net worth earns the *yearly return* less *inflation*
  (7% and 2% by default: (1.07 / 1.02) − 1 = 4.9% a year, compounded every
  month) and every month the savings are added: income minus spending,
  average of the last 12 months (trading is neither, so it is not counted
  twice). The thresholds stay in today's euros.

The spending leaves out the work taxes (the payment categories of *Work
taxes*): they are paid while working, not in FIRE. They still come off the
monthly savings.

*Use as starting capital* puts today's net worth in the projection.

*Recalculate* saves the settings (each person has their own) and shows, per
scenario, the FIRE year, the chart and the year-by-year table; tap a scenario
card to switch. A `fire_settings.json` of the original can be loaded as it is
(the keys are the same):

```bash
docker compose exec -T app python manage.py shell -c "import json; from ledger.models import FireSettings; from django.contrib.auth import get_user_model; FireSettings.objects.update_or_create(user=get_user_model().objects.get(username='alex'), defaults={'simulator': json.load(open('/data/fire_settings.json'))})"
```

## Voice and quick text

On *New transaction*, say or type a sentence in Italian, English or Thai
("caffè 2 euro", "grab taxi 180 baht", "กาแฟ 50 บาท", "stipendio 1500") and tap
*Fill*: amount, currency, expense/income, description and category are filled
in; check and tap *Save*. With the AI set (see below) it also understands
several movements in one sentence (the others wait as buttons, also after
saving), dates such as "yesterday" and account names. The microphone button
appears where the browser can
recognise speech (Chrome on Android, Safari); everywhere else the microphone of
the phone keyboard types into the same box.

- Next to it, **IT / EN / TH** is the language the phone listens for (the
  profile's language until another is picked; remembered on that phone). The
  wrong one is the usual reason for words coming out wrong.
- Every *Fill* (and the end of speaking) starts from an empty form (today,
  the default account), so nothing of an earlier sentence is left behind;
  tapping a waiting movement does the same. **Clear** empties everything,
  the text box and the waiting movements too.
- When the AI cannot answer (e.g. the daily limit), the simple rules read the
  sentence and the page says so: one movement only, the category may be wrong.

## Home-screen widgets

**iPhone** (Scriptable, free): *Profile › Widgets › Create key* shows the
script already filled in with the site's address and the new key, with a
*Copy script* button and the steps: Scriptable › + › paste › name it Money ›
home screen › + › Scriptable › add the widget › Edit Widget › Script: Money.
The key is shown only once: for another phone create another key.
**Android**: KWGT or any app that reads a web address:
`https://<site>/api/summary/?key=<key>` (JSON).


Web apps cannot put real widgets on the home screen, so a widget app reads a
small summary instead (net worth, this month's spending and top categories):

1. *Profile › Widgets › Create key*. Copy the key (shown once; revoke it at
   any time).
2. **iPhone**: install *Scriptable*, create a script with
   *Download the iPhone widget script*, set `SITE` and `KEY`, then add a
   Scriptable widget to the home screen. Tapping it opens *New transaction*.
3. **Android**: in *KWGT* use a text with
   `$wg("https://money.yourdomain.com/api/summary/?key=YOUR_KEY", json, .net_worth)$`
   (and `.month_spending`). Keys in an address end up in the Cloudflare logs:
   use a separate key for this and revoke it if the phone is lost.

The *New expense* shortcut (long-press the app icon) still works as before.

## Admin pages

- **Review**: every movement with a *confirmed* mark (only a mark), filters,
  and the possible transfers between own accounts.
  Two columns show the account's balance right after each row (date order,
  then entry order, from the opening balance): *Balance* with every movement
  and *Confirmed balance* with only the confirmed ones, red below zero. Ticking
  a row updates the confirmed balance of the later rows of that account at
  once; compare it with the bank's statement while reviewing.
  **⚙ Columns** above the table (`columns.py`): choose which columns to see
  (who spent it, note, bank text, balances…); saved for each person, on
  every device. *Default columns* goes back. The tables of Reports, Net
  worth, Profit and loss and FIRE have the same setting, each its own.
  **Several at once**: tick the small box next to their category (or
  *Select all on this page*, e.g. after searching "PROMPTPAY"), choose the
  in the bar's **Change** section what should change (category, who spent
  it, a tag to add: any of them, the others stay *Leave as it is*) and tap
  **Apply**: one confirmation lists what will change, one message says what
  did. *✕ No category* in the category list takes the category away. With
  filters, *Select all N matching the filters* changes every matching
  movement, not only this page's (the confirmation says how many). Only the
  category changes: descriptions typed by hand and transfer links stay.
  The bar's *Check* section has **✓ Confirm** and **↺ Unconfirm** for the
  ticked (or all matching) movements (with nothing ticked: *Confirm all on
  this page*); Unconfirm puts them back to "to check", e.g. to go through a bank again from the start. *Who spent it* (in *Change*) is the
  account owner, a person, or shared. Its last section, *Bank
  documents*, keeps the statements and movements lists as the bank gave them
  (PDF, CSV, Excel…, up to 20 MB each), one list per account: add several at
  once, open, delete. Type and period are read from the file name ("2019
  Q1.pdf", "Estratto conto 2023.pdf", "Lista movimenti 01 Gen 2018 - 31 Dic
  2018.xlsx"); *Movements* opens Review filtered on that account and period.
  They are only stored (in `data/media/documents/`), not imported.
  *Review rows* opens Review on that file: the file is read with the Import
  parsers (Fineco statement PDF, Hype statement PDF and Excel / CSV list,
  Trade Republic CSV export, Thai banks) and each
  line is paired with a movement of the account (the one imported from it,
  else same amount within 3 days of the booking *or* operation date, else
  same day with another amount). The table then shows only that file's
  movements with an *In the file* column (✓, ≠ other amount, ✗ not in the
  file), and *Confirm the N movements found in the file* sets the confirmed
  mark on the ✓ ones only. On top: opening / closing balances against the
  app, a warning when the IBAN in the file is another account's, and the
  lines of the file that are not in the app (with *Add them with Import*,
  which opens the normal Import preview). The result is kept on the document
  (badge in the list); *Check again* reads the file again after a fix.
  The list also shows how many of the file's rows are confirmed (*12/40
  confirmed*) and **☑ reviewed** once all of them are.
  An account can have *previous IBANs* (Accounts › edit): when a bank changes
  the IBAN (Hype did), old files are still recognised as that account, in
  Review rows and in Import. To load a
  whole folder with one subfolder per account (named like the account):
  `docker compose exec -T app python manage.py load_documents /data/bank-documents`.
  Subfolders count too (`SCB/2026/…`); usual bank names find their account
  ("Kasikorn Bank" → KBank, "Krungsri Bank" → Krungsri), others with
  `--map "Folder=Account"`. File names give the period: "2019 Q1",
  "Estratto conto 2023", "01 Gen 2018 - 31 Dic 2018", "01DEC25_31MAY26",
  "Jan26".
- **Fees**: commissions, stamp duty and yearly fee per bank, and the CFD
  overnight rules: per instrument type, long / short and currency, a yearly %
  as *reference + x%*, *x% − reference* or flat; the most specific rule wins.
  *Load Fineco rules* fills in Fineco's conditions. The reference rates
  (Euribor 1M for EUR and SOFR for USD, downloaded with the exchange rates;
  Fineco uses the TOM Next rate, which is not public; others typed by hand)
  are on *Operations*. *Net worth* shows the rate used and the estimated cost
  per night of each open CFD.
- **Categories**: general categories and their specific ones. A movement
  always gets a specific category; the general one follows from it. Add,
  rename, move, set the emoji and how it counts (spending, transfer between
  own accounts, trading, asset purchase). Deleting asks where its movements
  go. Names left empty are translated by the AI.
- **Users**: which pages each user can open, the menu order and the phone bar.
- **Currencies**, **Languages**: see below.

## Translator, languages and currencies

- **AI** (translations and voice entry): set in `.env`
  ```
  AI_PROVIDER=groq            # free with rate limits; or: anthropic (Claude, paid)
  AI_API_KEY=...              # console.groq.com/keys or console.anthropic.com
  AI_MODEL=                   # optional (default openai/gpt-oss-120b / claude-haiku-5-5)
  ```
  then `docker compose up -d app`. Descriptions and notes are translated into
  the languages people use, keeping names of shops, banks and people, with the
  app's own category words; the original is kept (🌐, original on tap / hover).
  The bank's own text (*Bank text* on the details panel, the edit page and
  Review) is translated too, when it is not already the description: a page
  asks in the background for the ones it shows, and `translate_texts` does
  the rest after the descriptions and notes (there are many more of them).
  New movements are translated right after saving; `translate_texts` (cron)
  does the older ones and stops at the free-tier rate limit until the next run.
  Voice entry also understands several movements, dates and account names.
  Without a key: LibreTranslate if `TRANSLATE_URL` is set, else no translation,
  and voice entry uses the built-in rules.
- **Without an AI key** descriptions are shown as typed, voice entry uses the
  built-in rules and new languages cannot be built. (The old private
  translator, LibreTranslate, was removed from `docker-compose.yml`; the app
  still uses it if you run one yourself and set `TRANSLATE_URL`.)
- **Free-tier limits** (Groq: about 8,000 tokens a minute, 200,000 a day): the
  translations go 8 texts at a time; at the minute limit `translate_texts`
  waits and goes on (up to 10 minutes a run), at the daily limit it stops until
  the next run. Groq's "day" is the **last 24 hours**, not the calendar day: a
  token used at 15:00 is free again at 15:00 the next day. The app counts the
  same way (per hour, and Groq's own number when it refuses a request), so
  *App status* matches Groq. The background translations stop when only
  `AI_RESERVED_TOKENS` (default 40,000, about 20 voice entries) of the 24 hours
  are left, so voice entry keeps working. After a big import the backlog takes
  a few days. A translation where the
  AI changed a name (e.g. ENAC) is asked again, then left as typed; so is a
  batch whose answer Groq rejects as not matching the schema
  (`json_validate_failed`), one text at a time, instead of stopping the run.
  The model thinks only a little before translating (`effort="low"`): the
  thinking was most of the tokens. When Groq refuses an answer as not
  matching the schema it does not say how many tokens it counted; the app
  guesses, and trusts Groq's own number (given with each refusal) for 24
  hours.
- **Languages** (admin): add a language; within ~5 minutes
  `scripts/sync_languages.sh` runs `build_language`, which translates the app
  texts and category names with the AI.
  Any text of any language can be corrected on the same page. With the AI set,
  *AI* next to a text, or *translate the missing ones* / *check every text on
  this page*, shows the AI's proposals **before / after**, each with a tick
  box and editable; nothing changes until *Apply the ticked ones*.
- **Currencies** (admin): add any currency. About 30 get daily ECB rates with
  history; for the others type the rates by hand.
- **Menu order** (admin, on Users): one order for everyone and up to 4 entries
  for the phone's bottom bar.

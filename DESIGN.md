# Money – Design

A small self-hosted web app that replaces the Google Sheets system
(Inputs, Recap, Investments, Net worth) for two people.

## Goals

- **Simple to use**: adding an expense on the phone takes a few seconds.
- **Simple to understand**: every number can be traced back to a transaction,
  a price or an exchange rate. Calculations live in plain, tested functions.
- **Everything the Sheets did**: multi-currency, bank imports, categories,
  investments (stocks, CFD/futures, crypto), depreciating assets, net worth,
  capital gain tax, FIRE.

## Users and accounts

Two users: the admin and a partner. Each user has a language
(Italian, English, Thai), a display currency (EUR / THB) and a default
account for quick add.

Every financial account has an **owner** and a **visibility**:

| Visibility | Owner | Other user |
|---|---|---|
| Shared   | see + use | see + use |
| Personal | see + use | sees the account and its balance, read-only |
| Hidden   | see + use | does not know it exists |

Visibility is enforced **on the server** (`Account.objects.visible_to(user)` /
`usable_by(user)`), so hidden data is never sent to the other user's device.
Only the admin can change visibility. Transfers between a hidden account and
a visible one will show to the other user as "transfer to a private account".

## Money and currencies

- Amounts are stored as exact decimals (`DecimalField`), never floats.
- Amounts are **signed**: money out is negative, money in is positive.
- Each transaction stores:
  - `amount` – in the **account's** currency (what the bank booked),
  - `original_amount` + `original_currency` – what was paid at the shop,
  - `amount_is_estimated` – true when `amount` was calculated from the market
    rate because the bank's real amount is not known yet.
- Exchange rates (`FxRate`) are downloaded daily from Frankfurter (ECB rates)
  and stored. A conversion always uses the **last rate on or before** the
  transaction date (weekends and missing days fall back to the previous day).
- The difference between the bank's amount and the market rate shows the real
  cost of paying in a foreign currency with each card.
- Reports can be shown in EUR or THB using the daily market rate.

## Adding transactions

1. **Quick add** (phone): amount, currency, account, category, done.
   If the currency differs from the account currency the account amount is
   estimated and marked as such.
2. **Statement import**: one parser per bank (Fineco PDF, Hype Excel,
   Bangkok Bank and KBank PDF or Excel). Upload → preview → reconciliation →
   confirm.
   - Lines already entered by hand are **matched** (same account, date ±3 days,
     amount within a few %) and the estimated amount is replaced by the real one.
   - New lines are added and categorised with rules, or with the category and
     description given last time to the same bank text.
   - Opening balance + movements must equal the statement's closing balance,
     otherwise the import is rejected.
3. **Offline**: quick add stores the entry on the phone and sends it when the
   connection returns. Every entry carries a `client_uuid`, so a retry never
   creates a duplicate.
4. **Widgets / voice**: widgets read a small summary with a personal key per
   user (Scriptable on iPhone, KWGT on Android). Phone dictation (Italian,
   English, Thai) produces the text; the AI (or, without it, built-in rules)
   fills the form, which always waits for the user to save. Each *Fill* starts
   from an empty form.
5. **Like before**: a movement without a category shows what earlier
   movements with the same bank text were given (most used first). It is a
   suggestion only: one tap applies it, a description typed by hand is never
   replaced. Confirmed earlier movements weigh more than unconfirmed ones (an
   import's guess may be wrong). Saving an edit can also apply its category
   and description to the other unconfirmed movements with the same bank
   text; confirmed movements are left alone. "Same bank text" ignores what
   changes from one payment to the next (dates, long numbers, the K PLUS QR
   stand) and never matches on words that only say how the money moved.
6. **What is imported**: the Import page shows, per account, the movements'
   first and last day and the periods covered by confirmed statements, with
   the holes between them.

## Cash

Cash is an account (type *Cash*). An ATM withdrawal is a transfer from the
bank to the wallet; cash payments are movements of the wallet with their
category; counting the wallet records what was not written down as *Cash ›
Not tracked*. Spending stays right whatever is typed in, and nothing typed in
loses its category. Withdrawals before the wallet's opening date stay as
spending (the Sheets' way).

## Tags

Tags (`Tag`, many-to-many with `Transaction`) are free labels across
categories, shared by both users (only names; unique ignoring case). What a
tag adds up to is worked out when shown with the reports' rules
(`reports.summarize` on the tagged movements the viewer can see), never
stored.

## Checklist

Expected payments (`ExpectedPayment`) are matched to the movements when
shown, never stored as ticked: a correction or a late import changes the
tick by itself. A payment after its day is red only when the account's
statements are imported past that day (from the confirmed statements'
period end, or the last imported movement); before that it waits. Changes
over time are new rows with *From* / *Until*, not edits, so past months keep
their answer. Statements to import use `Account.statement_every` (month /
quarter / year / not in the checklist).

## Budgets

A budget is a monthly limit for a general or specific category, in one
currency, for the household or one person (their movements plus half of the
shared ones), optionally carrying over what is left or overspent. It is
computed when shown, from the movements, with the same rules as the reports
(no stored totals to keep in step). Amber means ahead of the month's pace.

## Who spent it

Every movement belongs to a person: by default the owner of the account; it
can be set to the other person (paid with the other's card) or marked as
shared (`Transaction.spent_by` / `shared_expense`). Transfers between own
accounts (a linked pair, or a category flagged `is_internal_transfer`, e.g.
Banks › Giroconto, the one transfer category) are never income or spending.

## Pages

- Menu in four coloured groups: Everyday (Overview, New transaction,
  Transactions, Reports), Banks (Accounts, Import, Review), Investing (Net
  worth, P&L, FIRE, Fees), Settings (Categories, Currencies, Languages, Users,
  Profile).
- Overview: only the bank accounts with their balances, income and spending of
  the month. Net worth has its own page.
- Tapping a movement opens a panel with all its details and Edit.
- P&L: capital losses (minusvalenze) from the broker's report, used oldest
  first, expiring on 31 December of the fourth year.

## Categories

General (primary) / specific (secondary), names in Italian, English and Thai
(and in languages added later), an emoji, plus flags. A movement always gets a
**specific** category; the general one follows from it. The admin edits them
on the *Categories* page.

- `counts_as_spending` – used for spending totals and FIRE,
- `is_internal_transfer` – money moving between own accounts,
- `is_trading` – margins, variation margins, dividends, charges,
- `is_asset_purchase` – purchases tracked as depreciating assets.

Rules: "description contains X → category Y", case-insensitive, used by
imports (admin pages).

## Investments (done)

- Instruments, splits, trades (spot / CFD / future, buy / sell, quantity,
  price, FX rate, margin %), daily prices.
- Every trade can be corrected, closed ones too: the pairing (`paired`,
  `closed_on`) is undone from the trade's day and done again first in, first
  out (`trading.unpair`, then `pair`). The realised P&L never relied on those fields.
- Spot (shares, crypto): value = quantity × price.
- CFD / futures: value = deposit held + profit/loss on open positions.
- Splits: historical prices are adjusted with the splits after the date.
- Capital gain tax: open profit minus zainetto × tax rate, plus tax on
  realised gains not yet withheld by the bank. Tax rates by date, country and
  asset type.
- CFD overnight costs: per-bank rules (instrument type, long / short,
  currency; reference rate ± a yearly %, or flat), Fineco's preset, Euribor 1M
  and SOFR downloaded daily; the estimate is value net of margin × % / 360.

## Net worth and FIRE

- Net worth for any date = cash balances + investment value + depreciating
  assets − tax owed, converted to the display currency.
- One net worth goal per user: spending x 12 / withdrawal rate, or an amount.
  Projected in today's money with the return and inflation of the FIRE page
  (one place for both), with a second line for when saving can stop.
- FIRE: a simulator:
  trading returns in two phases with a bear year every N years, savings per
  year, four spending scenarios with withdrawal rate and optional stop year.
  Settings per user (FireSettings.simulator, the keys of fire_settings.json).

## Architecture

- Python 3.12, Django 5.2, server-rendered templates, a little JavaScript.
- SQLite database on the Raspberry Pi (one file, easy to back up).
- PWA (manifest + service worker): installable on Android and iPhone, opens
  directly on quick add. Android long-press shortcuts for "New expense".
- Docker Compose on the Raspberry Pi 4: `app` (gunicorn + whitenoise) and
  `cloudflared` (Cloudflare Tunnel). No open ports on the home router. cloudflared can
  also run as a host service (see README).
- Languages: Django translations for the interface, per-language fields for
  categories. Dates and numbers are displayed per user but stored the same way.
- Free texts (descriptions, notes, the bank's own text) are translated by an AI model chosen in
  `.env` (Groq free tier or Claude); each text is translated once per language
  and the original is always kept. Names of shops, banks and people are kept
  as written. Without a key, texts are shown as typed. Groq's free limits
  count the last 24 hours; the app counts its use per hour the same way and
  keeps the last `AI_RESERVED_TOKENS` for voice entry (translations wait).
- Speed on the Pi: exchange rates are read once per page view; transfer
  suggestions and the "Like before" index are kept between views in a file
  cache whose key changes whenever a movement is saved, deleted or imported.
  That key holds the time of the last change, never a counter: the file
  cache's `incr()` gives the key a 5-minute life, so a counter went back to 0
  and brought back lists saved before the change. Bulk `update()`s send no
  signal and call `transfers.movements_changed()` themselves.
- Page access per user (set by the admin) is checked by a middleware; admin
  pages are for staff only.

## Backups

- Nightly `manage.py backup_db`: a consistent copy of the SQLite database
  (SQLite backup API, safe while the app runs), 30 days kept on the Pi, on the
  same disk as the database.
- Off-site copy: every night the newest backup goes, gzipped and encrypted
  on the Pi (rclone crypt, passwords only on the Pi and in the password
  manager), to the Google Drive folder "Money DB backup"
  (`scripts/offsite_backup.sh`), last 5 kept; the self-check warns when it is
  missing, failed or older than 36 hours.
- SD card: no health numbers exist, so every morning `scripts/disk_check.sh`
  looks for card errors in the kernel log and a read-only disk; the
  self-check shows them as a problem.

## Checks

- Tests (`manage.py test ledger`): the rules, the imports, and the whole app (every page as every user,
  without hidden data; translations complete; maintenance commands).
- `scripts/deploy.sh` runs the checks and tests before anything is uploaded,
  backs up the database, and runs the self-check after the update.
- `check_health` (every morning on the Pi): database, backup age, off-site
  copy, rates and prices downloaded, translations waiting, disk space, SD card
  errors, every page. Problems
  show to the admin on the Overview.

## Security

- HTTPS through Cloudflare; secure cookies; long-lived sessions (stay logged in).
- Visibility checks on every query.
- No open redirects: "back" links only go to pages of the app.
- Login is locked after repeated wrong passwords. Planned: two-factor login.

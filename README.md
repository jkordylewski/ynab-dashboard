# YNAB Dashboard

Generates a set of local, static HTML dashboards from your [YNAB](https://www.ynab.com/) budget — no YNAB MCP server or OAuth app needed, just a Personal Access Token and the public YNAB API.

Pages are written as plain `.html` files next to the script and never published anywhere; open them directly in a browser.

## What it generates

For each year in `YEARS` (edit the constant in `ynab_dashboard.py` to change):

- **A monthly page per month** — income, expenses, net, top spending categories, largest individual income/expense transactions, overspent categories, and a "biggest movers vs. last month" breakdown.
- **An annual page** — net worth, total income/expenses/net for the year, interest paid, a subscription-spend breakdown (see note below), and current account balances.
- **A comparison page** (`dashboard-compare.html`) — year-over-year income and expense charts plus side-by-side totals.
- **A live page** (`dashboard.html`) — trailing-30-day income/expenses, a 6-month trend chart, and upcoming scheduled transactions.

All pages share a nav bar for jumping between months, years, and the comparison/live views.

### Notes on the numbers

- "Income" excludes transfers, account-opening "Starting Balance" entries, and refunds that were categorized back into a spending category — those just reduce that category's net expense instead of counting as income twice.
- Apple's App Store bills everything through a single "Apple" payee; the script reads the transaction memo to resolve that back to the actual service (Paramount+, Reddit, etc.) in the subscription breakdown. Extend `_APPLE_MEMO_MAP` in the script if you hit new ones.
- `SUBSCRIPTION_CATEGORIES` and `INTEREST_PAYEES` are plain string matches against your own category/payee names — adjust them to match how your budget is set up.

## Setup

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set `YNAB_API_TOKEN` to a Personal Access Token from YNAB (Account Settings → Developer Settings).

If some years of history live in a different/older YNAB budget (e.g. you started fresh at some point), also set `YNAB_YEAR_BUDGET_IDS` in `.env` — see `.env.example` for the format.

## Usage

```
# Generate everything (all years + the live page)
.venv/bin/python ynab_dashboard.py

# Regenerate just one month
.venv/bin/python ynab_dashboard.py --month 2026-11

# Skip auto-opening a browser tab
.venv/bin/python ynab_dashboard.py --no-open
```

Generated `dashboard*.html` files are gitignored — they contain your real transaction data and are never meant to be committed or published.

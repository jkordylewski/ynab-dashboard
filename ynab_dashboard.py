#!/usr/bin/env python3
"""Generate local HTML dashboards summarizing a YNAB budget.

Usage:
    python ynab_dashboard.py              # generates all months/years in YEARS + the live page
    python ynab_dashboard.py --month 2026-11   # regenerate just one month's page
"""
import argparse
import json
import os
import sys
import webbrowser
from datetime import date, timedelta

import requests
from dotenv import load_dotenv

BASE = "https://api.ynab.com/v1"
EXCLUDED_GROUPS = {"Internal Master Category", "Credit Card Payments"}
EXCLUDED_INCOME_PAYEES = {"Starting Balance"}  # account-opening balances, not real income
INTEREST_PAYEES = {"Interest Charge"}
SUBSCRIPTION_CATEGORIES = {"Subscriptions", "Software Monthly", "Software Yearly"}
CURRENT_YEAR = 2026
YEARS = [2024, 2025, 2026]
EXCLUDED_FROM_COMPARE = set()  # years to leave out of the compare page (still get their own pages)


def _load_year_budget_overrides():
    """Years that live in a different YNAB budget than "last-used" (the current one),
    e.g. an old budget you later started fresh from. Configure via YNAB_YEAR_BUDGET_IDS
    in .env as comma-separated year:budget_id pairs, e.g. "2024:<budget-id>"."""
    overrides = {}
    for pair in os.environ.get("YNAB_YEAR_BUDGET_IDS", "").split(","):
        pair = pair.strip()
        if not pair or ":" not in pair:
            continue
        year_str, budget_id = pair.split(":", 1)
        try:
            overrides[int(year_str)] = budget_id.strip()
        except ValueError:
            continue
    return overrides


def budget_id_for_year(year):
    return _load_year_budget_overrides().get(year, "last-used")


def build_nav_links(year):
    links = [{"key": "year", "label": str(year), "href": f"dashboard-{year}.html"}]
    links += [
        {"key": f"{year}-{m:02d}", "label": date(year, m, 1).strftime("%b"), "href": f"dashboard-{year}-{m:02d}.html"}
        for m in range(1, 13)
    ]
    if year == CURRENT_YEAR:
        links.append({"key": "live", "label": "Last 30 Days", "href": "dashboard.html"})
    return links


def year_switcher_html(active):
    """active: a year (int) or the string 'compare'."""
    parts = [
        f"<a class=\"yearlink{' active' if active == y else ''}\" href=\"dashboard-{y}.html\">{y}</a>"
        for y in YEARS
    ]
    parts.append(
        f"<a class=\"yearlink{' active' if active == 'compare' else ''}\" href=\"dashboard-compare.html\">Compare</a>"
    )
    return "".join(parts)


BASE_STYLE = """
  :root {
    --bg: #0f1115; --panel: #171a21; --text: #e8eaed; --muted: #8a8f98;
    --accent: #5b8cff; --good: #3ddc97; --bad: #ff5c6c; --border: #262a33;
  }
  * { box-sizing: border-box; }
  body {
    background: var(--bg); color: var(--text); font-family: -apple-system, system-ui, sans-serif;
    margin: 0; padding: 32px 20px;
  }
  .wrap { max-width: 1100px; margin: 0 auto; }
  .eyebrow { font-size: 11px; text-transform: uppercase; letter-spacing: .08em; color: var(--muted); margin: 0 0 6px; }
  h1 { font-size: 22px; margin: 0 0 4px; }
  .sub { color: var(--muted); font-size: 13px; margin-bottom: 28px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; margin-bottom: 16px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 20px; }
  .card h2 { font-size: 14px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin: 0 0 14px; }
  .big { font-size: 32px; font-weight: 700; }
  .big.good { color: var(--good); }
  .big.bad { color: var(--bad); }
  .sub-metric { font-size: 13px; color: var(--muted); margin-top: 4px; }
  .sub-metric.good { color: var(--good); }
  .sub-metric.bad { color: var(--bad); }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  td { padding: 6px 0; border-bottom: 1px solid var(--border); }
  td:last-child { text-align: right; font-variant-numeric: tabular-nums; }
  .neg { color: var(--bad); }
  .pos { color: var(--good); }
  .muted { color: var(--muted); }
  .chart-wrap { position: relative; height: 260px; }
  .wide { grid-column: 1 / -1; }
  nav.monthnav {
    display: flex; gap: 6px; overflow-x: auto; padding-bottom: 12px; margin-bottom: 20px;
    border-bottom: 1px solid var(--border);
  }
  .navlink {
    color: var(--muted); text-decoration: none; font-size: 13px; padding: 6px 12px;
    border-radius: 8px; white-space: nowrap; flex-shrink: 0;
  }
  .navlink:hover { background: var(--panel); color: var(--text); }
  .navlink.active { background: var(--accent); color: #fff; }
  .navlink.faint { opacity: .55; margin-left: 10px; border-left: 1px solid var(--border); border-radius: 0; padding-left: 16px; }
  nav.yearnav { display: flex; gap: 8px; margin-bottom: 10px; }
  .yearlink {
    color: var(--muted); text-decoration: none; font-size: 14px; font-weight: 700;
    padding: 4px 10px; border-radius: 8px;
  }
  .yearlink:hover { background: var(--panel); color: var(--text); }
  .yearlink.active { background: var(--accent); color: #fff; }
"""


def milli(x):
    return (x or 0) / 1000.0


def is_true_income(t):
    """A real inflow (paycheck, gift, etc.) — not a transfer, not an account-opening
    balance, and not a refund/return that was categorized back into a spending
    category (those should just reduce that category's net expense, not count as income)."""
    return (
        not t["deleted"]
        and not t.get("transfer_account_id")
        and t.get("payee_name") not in EXCLUDED_INCOME_PAYEES
        and t.get("category_name") in (None, "Inflow: Ready to Assign")
        and milli(t["amount"]) > 0
    )


# "Apple" as a payee just means "billed through the App Store" — the real service
# is in the transaction memo. Normalize those into the actual subscription name.
_APPLE_MEMO_MAP = [
    ("paramount", "Paramount+"),
    ("reddit", "Reddit"),
    ("callsheet", "Callsheet"),
    ("co-pilot", "Copilot Money"),
    ("copilot", "Copilot Money"),
    ("citizen", "Citizen App"),
    ("daylio", "Daylio"),
    ("anytracker", "AnyTracker"),
    ("apple one", "Apple One"),
    ("substack", "Substack"),
    ("flighty", "Flighty / Duplicate File Finder"),
]


def resolve_subscription_name(payee_name, memo):
    """Collapse Apple's App-Store billing umbrella down to the actual service."""
    if (payee_name or "").strip() != "Apple":
        return payee_name or "(unknown)"
    memo_lower = (memo or "").lower()
    for needle, label in _APPLE_MEMO_MAP:
        if needle in memo_lower:
            return label
    return memo.strip() if memo else "Apple (other App Store charge)"


def api_get(session, path):
    resp = session.get(f"{BASE}{path}")
    resp.raise_for_status()
    return resp.json()["data"]


def fmt_currency(fmt):
    symbol = fmt.get("currency_symbol", "$")
    symbol_first = fmt.get("symbol_first", True)

    def _fmt(amount):
        s = f"{abs(amount):,.{fmt.get('decimal_digits', 2)}f}"
        sign = "-" if amount < 0 else ""
        return f"{sign}{symbol}{s}" if symbol_first else f"{sign}{s}{symbol}"

    return _fmt


def last_day_of_month(first_day):
    next_month = (first_day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return next_month - timedelta(days=1)


def savings_rate_html(rate):
    if rate is None:
        return ""
    cls = "good" if rate >= 0 else "bad"
    return f'<div class="sub-metric {cls}">{rate:.1f}% of income</div>'


def make_session():
    load_dotenv()
    token = os.environ.get("YNAB_API_TOKEN")
    if not token:
        sys.exit("YNAB_API_TOKEN not set (check your .env file)")
    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {token}"})
    return session


def fetch_shared(session, budget_id="last-used"):
    budget = api_get(session, f"/budgets/{budget_id}")["budget"]
    accounts = api_get(session, f"/budgets/{budget_id}/accounts")["accounts"]
    category_groups = api_get(session, f"/budgets/{budget_id}/categories")["category_groups"]
    months = api_get(session, f"/budgets/{budget_id}/months")["months"]
    return {
        "budget_id": budget_id,
        "budget": budget,
        "currency": fmt_currency(budget["currency_format"]),
        "accounts": accounts,
        "category_groups": category_groups,
        "months": months,
        "group_name_by_id": {g["id"]: g["name"] for g in category_groups},
    }


def build_dashboard(session, shared, view_month=None, nav_links=None):
    """view_month: a date (first of month) to build a historical snapshot for,
    or None to build the live/current dashboard."""
    budget = shared["budget"]
    currency = shared["currency"]
    accounts = shared["accounts"]
    category_groups = shared["category_groups"]
    months = shared["months"]
    group_name_by_id = shared["group_name_by_id"]
    budget_id = shared["budget_id"]

    today = date.today()
    is_historical = view_month is not None
    target_month = view_month or today.replace(day=1)
    page_year = target_month.year
    nav_links = nav_links or build_nav_links(page_year)

    # --- Accounts / net worth (always current balances) ---
    open_accounts = [a for a in accounts if not a["closed"]]
    net_worth = sum(milli(a["balance"]) for a in open_accounts)
    account_rows = sorted(
        ({"name": a["name"], "balance": milli(a["balance"]), "type": a["type"]} for a in open_accounts),
        key=lambda a: -a["balance"],
    )

    if is_historical:
        month_detail = api_get(session, f"/budgets/{budget_id}/months/{target_month.isoformat()}")["month"]
        cats = month_detail["categories"]

        overspent = []
        spend_by_category = {}
        for cat in cats:
            if cat["hidden"] or cat["deleted"]:
                continue
            if group_name_by_id.get(cat["category_group_id"]) in EXCLUDED_GROUPS:
                continue
            balance = milli(cat["balance"])
            if balance < 0:
                overspent.append({"name": cat["name"], "balance": balance})
            activity = milli(cat["activity"])
            if activity < 0:
                spend_by_category[cat["name"]] = -activity
        overspent.sort(key=lambda c: c["balance"])
        spending = sorted(
            ({"name": k, "spent": v} for k, v in spend_by_category.items()), key=lambda c: -c["spent"]
        )[:8]

        # --- Month-over-month movers: which categories changed the most vs last month ---
        prev_month = (target_month - timedelta(days=1)).replace(day=1)
        try:
            prev_detail = api_get(session, f"/budgets/{budget_id}/months/{prev_month.isoformat()}")["month"]
        except requests.HTTPError:
            prev_detail = None

        if prev_detail is not None:
            prev_spend_by_category = {}
            for cat in prev_detail["categories"]:
                if cat["hidden"] or cat["deleted"]:
                    continue
                if group_name_by_id.get(cat["category_group_id"]) in EXCLUDED_GROUPS:
                    continue
                activity = milli(cat["activity"])
                if activity < 0:
                    prev_spend_by_category[cat["name"]] = -activity
            all_cats = set(spend_by_category) | set(prev_spend_by_category)
            deltas = [
                {"name": name, "delta": spend_by_category.get(name, 0) - prev_spend_by_category.get(name, 0)}
                for name in all_cats
            ]
            movers_up = sorted((d for d in deltas if d["delta"] > 0), key=lambda d: -d["delta"])[:5]
            movers_down = sorted((d for d in deltas if d["delta"] < 0), key=lambda d: d["delta"])[:5]
        else:
            movers_up, movers_down = None, None

        # Largest transactions in that month, in place of "upcoming"
        month_end = last_day_of_month(target_month)
        transactions = api_get(session, f"/budgets/{budget_id}/transactions?since_date={target_month.isoformat()}")[
            "transactions"
        ]
        month_txns = [
            t
            for t in transactions
            if not t["deleted"] and not t.get("transfer_account_id") and t["date"] <= month_end.isoformat()
        ]
        def to_rows(txns):
            return [
                {"date": t["date"], "payee": t.get("payee_name") or "(unknown)", "amount": milli(t["amount"])}
                for t in txns
            ]

        income_txns = [t for t in transactions if t["date"] <= month_end.isoformat() and is_true_income(t)]
        largest_income_rows = to_rows(sorted(income_txns, key=lambda t: -milli(t["amount"]))[:10])
        largest_expense_rows = to_rows(
            sorted((t for t in month_txns if milli(t["amount"]) < 0), key=lambda t: milli(t["amount"]))[:10]
        )
        total_income = sum(milli(t["amount"]) for t in income_txns)
        income_label = target_month.strftime("%B %Y")
        total_expenses = sum(spend_by_category.values())
        net = total_income - total_expenses
        savings_rate = (net / total_income * 100) if total_income else None
        highlight_rows = None
        highlight_title = None
    else:
        overspent = []
        for group in category_groups:
            if group["hidden"] or group["deleted"] or group["name"] in EXCLUDED_GROUPS:
                continue
            for cat in group["categories"]:
                if cat["hidden"] or cat["deleted"]:
                    continue
                balance = milli(cat["balance"])
                if balance < 0:
                    overspent.append({"name": cat["name"], "balance": balance})
        overspent.sort(key=lambda c: c["balance"])

        since = (today - timedelta(days=30)).isoformat()
        transactions = api_get(session, f"/budgets/{budget_id}/transactions?since_date={since}")["transactions"]
        spend_by_category = {}
        for t in transactions:
            if t["deleted"] or t.get("transfer_account_id") or not t.get("category_name"):
                continue
            amount = milli(t["amount"])
            if amount < 0:
                spend_by_category[t["category_name"]] = spend_by_category.get(t["category_name"], 0) - amount
        spending = sorted(
            ({"name": k, "spent": v} for k, v in spend_by_category.items()), key=lambda c: -c["spent"]
        )[:8]

        scheduled = api_get(session, f"/budgets/{budget_id}/scheduled_transactions")["scheduled_transactions"]
        horizon = today + timedelta(days=30)
        upcoming = []
        for s in scheduled:
            if s["deleted"]:
                continue
            next_date = date.fromisoformat(s["date_next"])
            if today <= next_date <= horizon and milli(s["amount"]) < 0:
                upcoming.append(
                    {"date": s["date_next"], "payee": s.get("payee_name") or "(unknown)", "amount": milli(s["amount"])}
                )
        upcoming.sort(key=lambda u: u["date"])
        highlight_rows = upcoming
        highlight_title = "Upcoming (Next 30 Days)"
        largest_income_rows = None
        largest_expense_rows = None
        total_income = sum(milli(t["amount"]) for t in transactions if is_true_income(t))
        income_label = "Last 30 Days"
        total_expenses = None
        net = None
        savings_rate = None
        movers_up, movers_down = None, None

    # --- 6-month trend ending at target_month ---
    upper_bound = target_month.isoformat()
    past_months = [m for m in months if m["month"] <= upper_bound]
    recent_months = sorted(past_months, key=lambda m: m["month"])[-6:]
    trend_labels = [m["month"][:7] for m in recent_months]
    trend_income = [milli(m["income"]) for m in recent_months]
    trend_spending = [-(milli(m["activity"])) for m in recent_months]

    data = {
        "budget_name": budget["name"],
        "view_label": target_month.strftime("%B %Y") if is_historical else "Live",
        "is_historical": is_historical,
        "nav_links": nav_links,
        "page_year": page_year,
        "active_key": target_month.strftime("%Y-%m") if is_historical else "live",
        "generated": today.isoformat(),
        "net_worth": net_worth,
        "total_income": total_income,
        "income_label": income_label,
        "total_expenses": total_expenses,
        "net": net,
        "savings_rate": savings_rate,
        "accounts": account_rows,
        "spending": spending,
        "overspent": overspent,
        "trend_labels": trend_labels,
        "trend_income": trend_income,
        "trend_spending": trend_spending,
        "highlight_rows": highlight_rows,
        "highlight_title": highlight_title,
        "largest_income_rows": largest_income_rows,
        "largest_expense_rows": largest_expense_rows,
        "movers_up": movers_up,
        "movers_down": movers_down,
        "currency_symbol": budget["currency_format"].get("currency_symbol", "$"),
        "symbol_first": budget["currency_format"].get("symbol_first", True),
    }

    html = render_html(data, currency)
    out_dir = os.path.dirname(os.path.abspath(__file__))
    filename = f"dashboard-{target_month.isoformat()[:7]}.html" if is_historical else "dashboard.html"
    out_path = os.path.join(out_dir, filename)
    with open(out_path, "w") as f:
        f.write(html)
    return out_path


def render_html(data, currency):
    def c(x):
        return currency(x)

    accounts_rows = "".join(
        f"<tr><td>{a['name']}</td><td class='{'neg' if a['balance'] < 0 else ''}'>{c(a['balance'])}</td></tr>"
        for a in data["accounts"]
    )
    overspent_rows = "".join(
        f"<tr><td>{o['name']}</td><td class='neg'>{c(o['balance'])}</td></tr>" for o in data["overspent"]
    ) or "<tr><td colspan='2' class='muted'>None — nice.</td></tr>"

    def movers_rows_html(movers):
        return "".join(
            f"<tr><td>{m['name']}</td><td class='{'neg' if m['delta'] < 0 else ''}'>{'+' if m['delta'] >= 0 else ''}{c(m['delta'])}</td></tr>"
            for m in movers
        ) or "<tr><td colspan='2' class='muted'>No change.</td></tr>"

    movers_up_rows = movers_rows_html(data["movers_up"]) if data["movers_up"] is not None else ""
    movers_down_rows = movers_rows_html(data["movers_down"]) if data["movers_down"] is not None else ""
    has_prev_month = data["movers_up"] is not None

    def txn_rows_html(rows):
        return "".join(
            f"<tr><td>{r['date']}</td><td>{r['payee']}</td><td class='{'neg' if r['amount'] < 0 else ''}'>{c(r['amount'])}</td></tr>"
            for r in rows
        ) or "<tr><td colspan='3' class='muted'>Nothing to show.</td></tr>"

    highlight_rows = txn_rows_html(data["highlight_rows"]) if data["highlight_rows"] is not None else ""
    largest_income_rows = (
        txn_rows_html(data["largest_income_rows"]) if data["largest_income_rows"] is not None else ""
    )
    largest_expense_rows = (
        txn_rows_html(data["largest_expense_rows"]) if data["largest_expense_rows"] is not None else ""
    )

    payload = json.dumps(
        {
            "spending_labels": [s["name"] for s in data["spending"]],
            "spending_values": [round(s["spent"], 2) for s in data["spending"]],
            "trend_labels": data["trend_labels"],
            "trend_income": [round(v, 2) for v in data["trend_income"]],
            "trend_spending": [round(v, 2) for v in data["trend_spending"]],
            "currency_symbol": data["currency_symbol"],
            "symbol_first": data["symbol_first"],
        }
    )

    subtitle = f"Generated {data['generated']}" + (f" · Viewing {data['view_label']}" if data["is_historical"] else "")
    spending_card_title = f"Top Spending — {data['view_label']}" if data["is_historical"] else "Top Spending (Last 30 Days)"

    nav_html = "".join(
        f"<a class=\"navlink{' active' if l['key'] == data['active_key'] else ''}{' faint' if l['key'] == 'live' else ''}\" "
        f"href=\"{l['href']}\">{l['label']}</a>"
        for l in data["nav_links"]
    )
    year_html = year_switcher_html(data["page_year"])

    if data["is_historical"]:
        middle_html = f"""
  <div class="grid">
    <div class="card">
      <h2>Largest Income — {data['view_label']}</h2>
      <table>{largest_income_rows}</table>
    </div>
    <div class="card">
      <h2>Largest Expenses — {data['view_label']}</h2>
      <table>{largest_expense_rows}</table>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>{spending_card_title}</h2>
      <div class="chart-wrap"><canvas id="spendingChart"></canvas></div>
    </div>
  </div>

  <div class="grid">
    {f'''<div class="card">
      <h2>Up vs Last Month</h2>
      <table>{movers_up_rows}</table>
    </div>
    <div class="card">
      <h2>Down vs Last Month</h2>
      <table>{movers_down_rows}</table>
    </div>''' if has_prev_month else '''<div class="card">
      <h2>vs Last Month</h2>
      <div class="muted">No prior month data to compare.</div>
    </div>'''}
  </div>

  <div class="grid">
    <div class="card">
      <h2>Overspent Categories</h2>
      <table>{overspent_rows}</table>
    </div>
  </div>
"""
    else:
        middle_html = f"""
  <div class="grid">
    <div class="card wide">
      <h2>6-Month Trend: Income vs. Spending</h2>
      <div class="chart-wrap"><canvas id="trendChart"></canvas></div>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Accounts (Current Balance)</h2>
      <table>{accounts_rows}</table>
    </div>
    <div class="card">
      <h2>Overspent Categories</h2>
      <table>{overspent_rows}</table>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>{spending_card_title}</h2>
      <div class="chart-wrap"><canvas id="spendingChart"></canvas></div>
    </div>
  </div>

  <div class="grid">
    <div class="card wide">
      <h2>{data['highlight_title']}</h2>
      <table>{highlight_rows}</table>
    </div>
  </div>
"""

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{data['budget_name']} — Dashboard</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.6.2/chart.umd.min.js"></script>
<style>{BASE_STYLE}</style>
</head>
<body>
<div class="wrap">
  <nav class="yearnav">{year_html}</nav>
  <nav class="monthnav">{nav_html}</nav>
  <div class="eyebrow">{data['budget_name']}</div>
  <h1>{data['page_year']}</h1>
  <div class="sub">{subtitle}</div>

  <div class="grid">
    {f'''<div class="card">
      <h2>Total Income — {data["view_label"]}</h2>
      <div class="big good">{c(data["total_income"])}</div>
    </div>
    <div class="card">
      <h2>Total Expenses — {data["view_label"]}</h2>
      <div class="big bad">{c(data["total_expenses"])}</div>
    </div>
    <div class="card">
      <h2>Net — {data["view_label"]}</h2>
      <div class="big {"good" if data["net"] >= 0 else "bad"}">{c(data["net"])}</div>
      {savings_rate_html(data["savings_rate"])}
    </div>''' if data['is_historical'] else f'''<div class="card">
      <h2>Net Worth</h2>
      <div class="big {"good" if data["net_worth"] >= 0 else "bad"}">{c(data["net_worth"])}</div>
    </div>
    <div class="card">
      <h2>Total Income — {data["income_label"]}</h2>
      <div class="big good">{c(data["total_income"])}</div>
    </div>'''}
  </div>
{middle_html}
</div>

<script>
const data = {payload};
const fmt = (v) => data.symbol_first ? data.currency_symbol + v.toLocaleString() : v.toLocaleString() + data.currency_symbol;
const palette = ["#5b8cff","#3ddc97","#ffb84d","#ff5c6c","#b985ff","#4dd9e8","#e8e05b","#ff8fb0"];

new Chart(document.getElementById('spendingChart'), {{
  type: 'doughnut',
  data: {{
    labels: data.spending_labels,
    datasets: [{{ data: data.spending_values, backgroundColor: palette }}]
  }},
  options: {{
    maintainAspectRatio: false,
    plugins: {{ legend: {{ position: 'bottom', labels: {{ color: '#e8eaed', boxWidth: 12, font: {{ size: 11 }} }} }},
      tooltip: {{ callbacks: {{ label: (ctx) => ctx.label + ': ' + fmt(ctx.parsed) }} }} }}
  }}
}});

const trendCanvas = document.getElementById('trendChart');
if (trendCanvas) {{
  new Chart(trendCanvas, {{
    type: 'line',
    data: {{
      labels: data.trend_labels,
      datasets: [
        {{ label: 'Income', data: data.trend_income, borderColor: '#3ddc97', backgroundColor: '#3ddc9733', tension: .3, fill: true }},
        {{ label: 'Spending', data: data.trend_spending, borderColor: '#ff5c6c', backgroundColor: '#ff5c6c33', tension: .3, fill: true }}
      ]
    }},
    options: {{
      maintainAspectRatio: false,
      scales: {{
        x: {{ ticks: {{ color: '#8a8f98' }}, grid: {{ color: '#262a33' }} }},
        y: {{ ticks: {{ color: '#8a8f98', callback: (v) => fmt(v) }}, grid: {{ color: '#262a33' }} }}
      }},
      plugins: {{ legend: {{ labels: {{ color: '#e8eaed' }} }},
        tooltip: {{ callbacks: {{ label: (ctx) => ctx.dataset.label + ': ' + fmt(ctx.parsed.y) }} }} }}
    }}
  }});
}}
</script>
</body>
</html>
"""


def gather_year_data(session, shared, year):
    """Fetch and compute everything needed for a year's annual + comparison views,
    in one pass, so the annual page and the comparison page don't each refetch it."""
    group_name_by_id = shared["group_name_by_id"]
    budget_id = shared["budget_id"]

    month_labels = [date(year, m, 1).isoformat()[:7] for m in range(1, 13)]
    expense_series = [0.0] * 12
    subscription_series = [0.0] * 12

    for i, m in enumerate(range(1, 13)):
        month_str = date(year, m, 1).isoformat()
        try:
            month_detail = api_get(session, f"/budgets/{budget_id}/months/{month_str}")["month"]
        except requests.HTTPError:
            continue
        for cat in month_detail["categories"]:
            if cat["hidden"] or cat["deleted"]:
                continue
            if group_name_by_id.get(cat["category_group_id"]) in EXCLUDED_GROUPS:
                continue
            activity = milli(cat["activity"])
            if activity < 0:
                expense_series[i] += -activity
                if cat["name"] in SUBSCRIPTION_CATEGORIES:
                    subscription_series[i] += -activity

    year_txns = [
        t for t in api_get(session, f"/budgets/{budget_id}/transactions?since_date={year}-01-01")["transactions"]
        if t["date"] <= f"{year}-12-31" and not t["deleted"]
    ]

    income_by_month = {}
    for t in year_txns:
        if is_true_income(t):
            key = t["date"][:7]
            income_by_month[key] = income_by_month.get(key, 0.0) + milli(t["amount"])
    income_series = [income_by_month.get(ml, 0.0) for ml in month_labels]

    total_interest = sum(-milli(t["amount"]) for t in year_txns if t.get("payee_name") in INTEREST_PAYEES)

    subscription_by_service = {}
    for t in year_txns:
        if t.get("transfer_account_id") or t.get("category_name") not in SUBSCRIPTION_CATEGORIES:
            continue
        amt = milli(t["amount"])
        if amt < 0:
            service = resolve_subscription_name(t.get("payee_name"), t.get("memo"))
            subscription_by_service[service] = subscription_by_service.get(service, 0.0) - amt
    subscription_breakdown = sorted(
        ({"name": k, "amount": v} for k, v in subscription_by_service.items()), key=lambda x: -x["amount"]
    )

    total_income = sum(income_series)
    total_expenses = sum(expense_series)
    total_subscriptions = sum(subscription_series)
    net = total_income - total_expenses

    return {
        "year": year,
        "month_labels": month_labels,
        "income_series": income_series,
        "expense_series": expense_series,
        "subscription_series": subscription_series,
        "subscription_breakdown": subscription_breakdown,
        "total_income": total_income,
        "total_expenses": total_expenses,
        "total_interest": total_interest,
        "total_subscriptions": total_subscriptions,
        "net": net,
        "savings_rate": (net / total_income * 100) if total_income else None,
    }


def build_year_dashboard(session, shared, year, year_data, nav_links=None):
    budget = shared["budget"]
    currency = shared["currency"]
    accounts = shared["accounts"]
    nav_links = nav_links or build_nav_links(year)

    open_accounts = [a for a in accounts if not a["closed"]]
    net_worth = sum(milli(a["balance"]) for a in open_accounts)
    account_rows = sorted(
        ({"name": a["name"], "balance": milli(a["balance"])} for a in open_accounts), key=lambda a: -a["balance"]
    )

    html = render_year_html(budget["name"], year, net_worth, account_rows, year_data, nav_links, currency)
    out_dir = os.path.dirname(os.path.abspath(__file__))
    out_path = os.path.join(out_dir, f"dashboard-{year}.html")
    with open(out_path, "w") as f:
        f.write(html)
    return out_path


def render_year_html(budget_name, year, net_worth, account_rows, year_data, nav_links, currency):
    def c(x):
        return currency(x)

    accounts_html = "".join(
        f"<tr><td>{a['name']}</td><td class='{'neg' if a['balance'] < 0 else ''}'>{c(a['balance'])}</td></tr>"
        for a in account_rows
    )

    nav_html = "".join(
        f"<a class=\"navlink{' active' if l['key'] == 'year' else ''}{' faint' if l['key'] == 'live' else ''}\" "
        f"href=\"{l['href']}\">{l['label']}</a>"
        for l in nav_links
    )
    year_html = year_switcher_html(year)

    total_income = year_data["total_income"]
    total_expenses = year_data["total_expenses"]
    net = year_data["net"]
    subscription_rows = "".join(
        f"<tr><td>{s['name']}</td><td>{c(s['amount'])}</td></tr>" for s in year_data["subscription_breakdown"]
    ) or "<tr><td colspan='2' class='muted'>None found.</td></tr>"

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{budget_name} — {year} Dashboard</title>
<style>{BASE_STYLE}</style>
</head>
<body>
<div class="wrap">
  <nav class="yearnav">{year_html}</nav>
  <nav class="monthnav">{nav_html}</nav>
  <div class="eyebrow">{budget_name}</div>
  <h1>{year}</h1>
  <div class="sub">Generated {date.today().isoformat()} · Viewing {year}</div>

  <div class="grid">
    <div class="card">
      <h2>Net Worth</h2>
      <div class="big {'good' if net_worth >= 0 else 'bad'}">{c(net_worth)}</div>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Total Income — {year}</h2>
      <div class="big good">{c(total_income)}</div>
    </div>
    <div class="card">
      <h2>Total Expenses — {year}</h2>
      <div class="big bad">{c(total_expenses)}</div>
    </div>
    <div class="card">
      <h2>Net — {year}</h2>
      <div class="big {'good' if net >= 0 else 'bad'}">{c(net)}</div>
      {savings_rate_html(year_data['savings_rate'])}
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Interest Paid — {year}</h2>
      <div class="big bad">{c(year_data['total_interest'])}</div>
    </div>
    <div class="card">
      <h2>Subscriptions — {year}</h2>
      <div class="big bad">{c(year_data['total_subscriptions'])}</div>
    </div>
  </div>

  <div class="grid">
    <div class="card wide">
      <h2>Subscription Details — {year}</h2>
      <table>{subscription_rows}</table>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Accounts (Current Balance)</h2>
      <table>{accounts_html}</table>
    </div>
  </div>
</div>
</body>
</html>
"""


def build_comparison_dashboard(session, shared, year_data_by_year, nav_links=None):
    budget_name = shared["budget"]["name"]
    nav_links = nav_links or []
    html = render_compare_html(budget_name, year_data_by_year, nav_links)
    out_dir = os.path.dirname(os.path.abspath(__file__))
    out_path = os.path.join(out_dir, "dashboard-compare.html")
    with open(out_path, "w") as f:
        f.write(html)
    return out_path


def render_compare_html(budget_name, year_data_by_year, nav_links):
    currency = fmt_currency({"currency_symbol": "$", "symbol_first": True})

    def c(x):
        return currency(x)

    years = sorted(year_data_by_year)

    def metric_card(title, key, mode, fmt=c):
        def row_class(value):
            if mode == "sign":
                return "" if value is None else ("pos" if value >= 0 else "neg")
            return "pos" if mode == "good" else "neg"

        rows = "".join(
            f"<tr><td>{y}</td><td class='{row_class(year_data_by_year[y][key])}'>{fmt(year_data_by_year[y][key])}</td></tr>"
            for y in years
        )
        return f'<div class="card"><h2>{title}</h2><table>{rows}</table></div>'

    def pct(v):
        return "—" if v is None else f"{v:.1f}%"

    summary_html = (
        metric_card("Total Income", "total_income", "good")
        + metric_card("Total Expenses", "total_expenses", "bad")
        + metric_card("Net", "net", "sign")
        + metric_card("Savings Rate", "savings_rate", "sign", fmt=pct)
        + metric_card("Interest Paid", "total_interest", "bad")
        + metric_card("Subscriptions", "total_subscriptions", "bad")
    )

    month_labels = [date(2000, m, 1).strftime("%b") for m in range(1, 13)]
    payload = json.dumps(
        {
            "month_labels": month_labels,
            "income_by_year": {str(y): [round(v, 2) for v in year_data_by_year[y]["income_series"]] for y in years},
            "expense_by_year": {str(y): [round(v, 2) for v in year_data_by_year[y]["expense_series"]] for y in years},
        }
    )

    nav_html = "".join(
        f"<a class=\"navlink{' faint' if l['key'] == 'live' else ''}\" href=\"{l['href']}\">{l['label']}</a>"
        for l in nav_links
    )
    year_html = year_switcher_html("compare")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{budget_name} — Year Comparison</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.6.2/chart.umd.min.js"></script>
<style>{BASE_STYLE}</style>
</head>
<body>
<div class="wrap">
  <nav class="yearnav">{year_html}</nav>
  {f'<nav class="monthnav">{nav_html}</nav>' if nav_html else ''}
  <div class="eyebrow">{budget_name}</div>
  <h1>Compare</h1>
  <div class="sub">Generated {date.today().isoformat()} · {' vs '.join(str(y) for y in years)}</div>

  <div class="grid">
    {summary_html}
  </div>

  <div class="grid">
    <div class="card wide">
      <h2>Monthly Income</h2>
      <div class="chart-wrap"><canvas id="incomeChart"></canvas></div>
    </div>
  </div>

  <div class="grid">
    <div class="card wide">
      <h2>Monthly Expenses</h2>
      <div class="chart-wrap"><canvas id="expenseChart"></canvas></div>
    </div>
  </div>
</div>

<script>
const data = {payload};
const fmt = (v) => '$' + v.toLocaleString();
const colors = ["#5b8cff", "#ff5c6c", "#3ddc97", "#ffb84d"];

function buildDatasets(byYear) {{
  return Object.keys(byYear).map((y, i) => ({{
    label: y, data: byYear[y], borderColor: colors[i % colors.length],
    backgroundColor: colors[i % colors.length] + '33', tension: .3, fill: false
  }}));
}}

new Chart(document.getElementById('incomeChart'), {{
  type: 'line',
  data: {{ labels: data.month_labels, datasets: buildDatasets(data.income_by_year) }},
  options: {{
    maintainAspectRatio: false,
    scales: {{
      x: {{ ticks: {{ color: '#8a8f98' }}, grid: {{ color: '#262a33' }} }},
      y: {{ ticks: {{ color: '#8a8f98', callback: (v) => fmt(v) }}, grid: {{ color: '#262a33' }} }}
    }},
    plugins: {{ legend: {{ labels: {{ color: '#e8eaed' }} }},
      tooltip: {{ callbacks: {{ label: (ctx) => ctx.dataset.label + ': ' + fmt(ctx.parsed.y) }} }} }}
  }}
}});

new Chart(document.getElementById('expenseChart'), {{
  type: 'line',
  data: {{ labels: data.month_labels, datasets: buildDatasets(data.expense_by_year) }},
  options: {{
    maintainAspectRatio: false,
    scales: {{
      x: {{ ticks: {{ color: '#8a8f98' }}, grid: {{ color: '#262a33' }} }},
      y: {{ ticks: {{ color: '#8a8f98', callback: (v) => fmt(v) }}, grid: {{ color: '#262a33' }} }}
    }},
    plugins: {{ legend: {{ labels: {{ color: '#e8eaed' }} }},
      tooltip: {{ callbacks: {{ label: (ctx) => ctx.dataset.label + ': ' + fmt(ctx.parsed.y) }} }} }}
  }}
}});
</script>
</body>
</html>
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--month", help="Regenerate just one month's page, e.g. 2026-11")
    parser.add_argument("--no-open", action="store_true", help="Don't open a browser tab when done")
    args = parser.parse_args()

    session = make_session()
    shared_by_budget = {}

    def shared_for_year(year):
        bid = budget_id_for_year(year)
        if bid not in shared_by_budget:
            shared_by_budget[bid] = fetch_shared(session, bid)
        return shared_by_budget[bid]

    if args.month:
        view_month = date.fromisoformat(f"{args.month}-01")
        nav_links = build_nav_links(view_month.year)
        shared = shared_for_year(view_month.year)
        paths = [build_dashboard(session, shared, view_month, nav_links)]
    else:
        paths = []
        year_data_by_year = {}
        for year in YEARS:
            shared = shared_for_year(year)
            nav_links = build_nav_links(year)
            year_data = gather_year_data(session, shared, year)
            year_data_by_year[year] = year_data
            paths.append(build_year_dashboard(session, shared, year, year_data, nav_links))
            for m in range(1, 13):
                try:
                    paths.append(build_dashboard(session, shared, date(year, m, 1), nav_links))
                except requests.HTTPError as e:
                    print(f"Skipping {year}-{m:02d}: {e}")
        compare_data = {y: d for y, d in year_data_by_year.items() if y not in EXCLUDED_FROM_COMPARE}
        paths.append(build_comparison_dashboard(session, shared_for_year(CURRENT_YEAR), compare_data))
        paths.append(build_dashboard(session, shared_for_year(CURRENT_YEAR), None, build_nav_links(CURRENT_YEAR)))

    for p in paths:
        print(f"Dashboard written to {p}")
    if not args.no_open:
        webbrowser.open(f"file://{paths[-1]}")

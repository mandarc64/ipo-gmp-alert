#!/usr/bin/env python3
"""
IPO GMP Alert (Mainboard only)
==============================
Sends a daily email listing **Mainboard** IPOs whose Grey Market Premium (GMP)
is >= a threshold (default 30%), restricted to IPOs that are currently
**Open** or **Upcoming** (already-listed / closed IPOs are excluded).

Data source: InvestorGain "IPO GMP Live" report (report id 331), Mainboard tab:
    https://webnodejs.investorgain.com/cloud/v2/report/data-read/331/1/<m>/<y>/<fy>/0/ipo?search=

The `ipo` path parameter is InvestorGain's own code for the "Mainboard" filter
(their codes: all, nonzero=Only-Active, open, current=Upcoming, close, sme,
ipo=Mainboard, closing-today, listed). Using it means SME IPOs never appear.
Each row's status (Open / Upcoming / Close / Listed) is read from the site's own
status badge, so it matches exactly what you see on the website.

Everything sensitive is configured via environment variables (see README.md).
"""

import os
import re
import sys
import time
import ssl
import html as html_lib
import smtplib
from datetime import datetime, timezone, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formataddr

import requests

# Make console logging safe for the Rupee sign etc. on Windows (cp1252) too.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - older Pythons / non-reconfigurable streams
        pass

# --------------------------------------------------------------------------- #
# Configuration (all overridable via environment variables)
# --------------------------------------------------------------------------- #
def env(name, default=None):
    """Read an env var, treating unset AND empty-string the same.

    GitHub Actions turns `SOME_VAR: ${{ secrets.MISSING }}` into an *empty
    string* (not an unset var) when the secret doesn't exist, so a plain
    os.getenv(name, default) would return "" instead of the default and break
    things like int("").
    """
    value = os.getenv(name)
    return value if value not in (None, "") else default


REPORT_ID = env("REPORT_ID", "331")
PARAM_CODE = env("PARAM_CODE", "ipo")  # "ipo" = Mainboard, "sme" = SME, "all" = everything
API_BASE = "https://webnodejs.investorgain.com/cloud/v2/report/data-read"
GMP_PAGE = f"https://www.investorgain.com/report/ipo-gmp-live/{REPORT_ID}/ipo/"
SITE_ROOT = "https://www.investorgain.com"

# Only include IPOs with GMP% >= this value.
THRESHOLD = float(env("GMP_THRESHOLD", "30"))

# Which statuses to include. Comma-separated: open, upcoming, close, listed.
# Default = active or upcoming only (i.e. IPOs you can still apply to or that
# haven't opened yet). "close"/"listed" are excluded unless you add them here.
INCLUDE_STATUSES = {
    s.strip().lower()
    for s in env("INCLUDE_STATUSES", "open,upcoming").split(",")
    if s.strip()
}

# If "true", send an email even when nothing clears the filters (so you know
# the automation ran). Set to "false" to only email when there are hits.
ALWAYS_SEND = env("ALWAYS_SEND", "true").strip().lower() in ("1", "true", "yes")

# SMTP / recipient settings.
SMTP_HOST = env("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(env("SMTP_PORT", "587"))
SMTP_USER = env("SMTP_USER")
SMTP_PASS = env("SMTP_PASS")
TO_EMAIL = env("TO_EMAIL")
CC_EMAIL = env("CC_EMAIL", "")
FROM_NAME = env("FROM_NAME", "IPO GMP Alert")
FROM_EMAIL = env("FROM_EMAIL") or SMTP_USER or ""

IST = timezone(timedelta(hours=5, minutes=30))

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Referer": GMP_PAGE,
    "Accept": "application/json, text/plain, */*",
}

STATUS_STYLES = {
    "Open": ("#16a34a", "#dcfce7"),      # green
    "Upcoming": ("#d97706", "#fef3c7"),  # amber
    "Close": ("#2563eb", "#dbeafe"),     # blue
    "Listed": ("#0891b2", "#cffafe"),    # cyan
    "Unknown": ("#475569", "#e2e8f0"),
}


# --------------------------------------------------------------------------- #
# Data fetching + parsing
# --------------------------------------------------------------------------- #
def build_api_url(now_ist):
    """The 'daily' report ignores the date for filtering, but the URL still
    needs a valid month / year / financial-year, so derive them from today."""
    month, year = now_ist.month, now_ist.year
    if month >= 4:  # Indian financial year runs Apr -> Mar
        fy = f"{year}-{str(year + 1)[-2:]}"
    else:
        fy = f"{year - 1}-{str(year)[-2:]}"
    return f"{API_BASE}/{REPORT_ID}/1/{month}/{year}/{fy}/0/{PARAM_CODE}?search="


def fetch_report(now_ist):
    """Fetch the Mainboard report rows, with a few retries."""
    url = build_api_url(now_ist)
    last_err = None
    for attempt in range(1, 4):
        try:
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            if data.get("msg") != 1:
                raise ValueError(f"API error: {data.get('error') or data.get('msg')!r}")
            return data.get("reportTableData", []) or []
        except Exception as exc:  # noqa: BLE001 - retry on anything
            last_err = exc
            print(f"[warn] fetch attempt {attempt} failed: {exc}", file=sys.stderr)
            time.sleep(2 * attempt)
    raise RuntimeError(f"Could not fetch report after 3 attempts: {last_err}")


def strip_tags(s):
    return html_lib.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def to_float(value):
    if value is None:
        return None
    try:
        cleaned = str(value).replace(",", "").replace("%", "").replace("₹", "").strip()
        if cleaned in ("", "-", "--"):
            return None
        return float(cleaned)
    except (TypeError, ValueError):
        return None


def parse_gmp_amount(gmp_html):
    """GMP field looks like '&#8377;<b>5</b> (4.76%)...' -> extract 5 (can be negative)."""
    if not gmp_html:
        return None
    m = re.search(r"<b>\s*(-?[\d.,]+)\s*</b>", gmp_html)
    if not m:
        m = re.search(r"(-?[\d.,]+)", strip_tags(gmp_html))
    return to_float(m.group(1)) if m else None


def parse_status(name_html):
    """Read the site's own status pill from the Name HTML.
    bg-success=O(pen), bg-warning=U(pcoming), bg-primary=C(lose), bg-info=L(isted)."""
    mapping = {"warning": "Upcoming", "success": "Open", "primary": "Close", "info": "Listed"}
    for cls, letter in re.findall(
        r"badge[^>]*bg-(warning|success|primary|info)[^>]*>\s*([OUCL])\s*<", name_html or ""
    ):
        return mapping[cls]
    if "L@" in (name_html or ""):
        return "Listed"
    return "Unknown"


def fmt_date(iso):
    """'2026-07-14' -> '14-Jul'. Falls back to the raw value if unparseable."""
    try:
        return datetime.strptime((iso or "").strip(), "%Y-%m-%d").strftime("%d-%b").lstrip("0")
    except (ValueError, TypeError):
        return (iso or "").strip()


def parse_row(raw):
    name = (raw.get("~ipo_name") or strip_tags(raw.get("Name", ""))).strip()
    return {
        "name": name,
        "perc": to_float(raw.get("~gmp_percent_calc")),
        "gmp": parse_gmp_amount(raw.get("GMP", "")),
        "status": parse_status(raw.get("Name", "")),
        "sub": strip_tags(raw.get("Sub", "")),
        "price": strip_tags(raw.get("Price (₹)", "")),
        # Use the clean ISO sort-dates; the display "Open"/"Close" cells embed
        # extra "GMP: xxx" text for already-open IPOs.
        "open": fmt_date(raw.get("~Srt_Open", "")),
        "close": fmt_date(raw.get("~Srt_Close", "")),
        "listing": fmt_date(raw.get("~Str_Listing", "")),
        "size": strip_tags(raw.get("IPO Size", "")),
        "url": SITE_ROOT + raw.get("~urlrewrite_folder_name", "") if raw.get("~urlrewrite_folder_name") else GMP_PAGE,
    }


def filter_rows(raw_rows):
    rows = []
    for raw in raw_rows:
        r = parse_row(raw)
        if not r["name"] or r["perc"] is None:
            continue
        if r["status"].lower() not in INCLUDE_STATUSES:
            continue
        if r["perc"] >= THRESHOLD:
            rows.append(r)
    rows.sort(key=lambda x: x["perc"], reverse=True)
    return rows


# --------------------------------------------------------------------------- #
# Email rendering
# --------------------------------------------------------------------------- #
def fmt_rupee(v):
    if v is None:
        return "-"
    return f"₹{v:.0f}" if float(v).is_integer() else f"₹{v:g}"


def perc_color(perc):
    if perc >= 60:
        return "#16a34a"
    if perc >= 45:
        return "#22c55e"
    return "#4ade80"


def status_label():
    order = ["open", "upcoming", "close", "listed"]
    names = {"open": "Open", "upcoming": "Upcoming", "close": "Close", "listed": "Listed"}
    picked = [names[s] for s in order if s in INCLUDE_STATUSES]
    return " / ".join(picked) if picked else "any status"


def build_html(rows, total_count, now_ist):
    date_str = now_ist.strftime("%A, %d %B %Y")
    time_str = now_ist.strftime("%I:%M %p IST")

    if rows:
        cards = []
        for i, r in enumerate(rows):
            fire = " 🔥" if r["perc"] >= 50 else ""
            zebra = "#0f172a" if i % 2 == 0 else "#111c33"
            fg, bg = STATUS_STYLES.get(r["status"], STATUS_STYLES["Unknown"])
            sub_txt = f" · Sub {r['sub']}" if r["sub"] and r["sub"] != "-" else ""
            dates = f"Opens {r['open']} · Closes {r['close']}" if r["open"] else ""
            cards.append(f"""
              <tr style="background:{zebra};">
                <td style="padding:14px 16px;border-bottom:1px solid #1e293b;">
                  <a href="{r['url']}" style="color:#e2e8f0;font-weight:700;font-size:15px;text-decoration:none;">{r['name']}{fire}</a>
                  <span style="display:inline-block;margin-left:8px;background:{bg};color:{fg};font-weight:700;font-size:10px;letter-spacing:.05em;text-transform:uppercase;padding:2px 8px;border-radius:999px;vertical-align:middle;">{r['status']}</span>
                  <div style="color:#64748b;font-size:12px;margin-top:4px;">{dates}{sub_txt}</div>
                </td>
                <td style="padding:14px 16px;color:#cbd5e1;text-align:right;border-bottom:1px solid #1e293b;white-space:nowrap;">{fmt_rupee(r['gmp'])}</td>
                <td style="padding:14px 16px;text-align:right;border-bottom:1px solid #1e293b;white-space:nowrap;">
                  <span style="display:inline-block;background:{perc_color(r['perc'])};color:#04120a;font-weight:800;padding:5px 11px;border-radius:999px;font-size:14px;">{r['perc']:.2f}%</span>
                </td>
              </tr>""")
        body_section = f"""
          <p style="margin:0 0 16px;color:#94a3b8;font-size:15px;">
            <strong style="color:#e2e8f0;">{len(rows)}</strong> Mainboard IPO(s)
            (<strong style="color:#e2e8f0;">{status_label()}</strong>) with GMP
            <strong style="color:#e2e8f0;">&ge; {THRESHOLD:.0f}%</strong>
            <span style="color:#64748b;">· scanned {total_count} Mainboard IPOs</span>
          </p>
          <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse;border-radius:10px;overflow:hidden;">
            <thead>
              <tr style="background:#1e293b;">
                <th align="left"  style="padding:11px 16px;color:#94a3b8;font-size:12px;letter-spacing:.06em;text-transform:uppercase;">Company</th>
                <th align="right" style="padding:11px 16px;color:#94a3b8;font-size:12px;letter-spacing:.06em;text-transform:uppercase;">GMP</th>
                <th align="right" style="padding:11px 16px;color:#94a3b8;font-size:12px;letter-spacing:.06em;text-transform:uppercase;">GMP&nbsp;%</th>
              </tr>
            </thead>
            <tbody>{''.join(cards)}</tbody>
          </table>"""
    else:
        body_section = f"""
          <div style="padding:28px 20px;text-align:center;background:#0f172a;border-radius:10px;border:1px dashed #334155;">
            <div style="font-size:28px;">😴</div>
            <p style="margin:10px 0 0;color:#cbd5e1;font-size:15px;">
              No <strong>{status_label()}</strong> Mainboard IPO has a GMP of <strong>&ge; {THRESHOLD:.0f}%</strong> right now.
            </p>
            <p style="margin:6px 0 0;color:#64748b;font-size:13px;">Scanned {total_count} Mainboard IPO(s). This confirms today's scan ran successfully.</p>
          </div>"""

    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin:0;padding:0;background:#020617;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;">
  <div style="display:none;max-height:0;overflow:hidden;opacity:0;">{len(rows)} Mainboard IPO(s) with GMP ≥ {THRESHOLD:.0f}% today</div>
  <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="background:#020617;padding:24px 12px;">
    <tr><td align="center">
      <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:640px;background:#0b1220;border:1px solid #1e293b;border-radius:16px;overflow:hidden;">
        <tr><td style="padding:24px 24px 18px;background:linear-gradient(135deg,#065f46,#0f766e);">
          <div style="font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:#a7f3d0;font-weight:700;">📈 Mainboard IPO GMP Alert</div>
          <div style="font-size:22px;color:#ffffff;font-weight:800;margin-top:4px;">GMP &ge; {THRESHOLD:.0f}% · {status_label()}</div>
          <div style="font-size:13px;color:#d1fae5;margin-top:6px;">{date_str} &nbsp;·&nbsp; {time_str}</div>
        </td></tr>
        <tr><td style="padding:24px;">{body_section}</td></tr>
        <tr><td style="padding:18px 24px 24px;border-top:1px solid #1e293b;">
          <a href="{GMP_PAGE}" style="display:inline-block;background:#10b981;color:#04120a;font-weight:700;text-decoration:none;padding:10px 18px;border-radius:8px;font-size:14px;">Open Mainboard GMP table →</a>
          <p style="margin:16px 0 0;color:#64748b;font-size:11px;line-height:1.6;">
            Data from InvestorGain "IPO GMP Live" (Mainboard). GMP (Grey Market Premium) is unofficial,
            unregulated, and highly volatile — informational only, not investment advice.
            SME IPOs and already-listed IPOs are excluded.
          </p>
        </td></tr>
      </table>
      <p style="color:#334155;font-size:11px;margin:14px 0 0;">Automated by GitHub Actions · GMP_THRESHOLD={THRESHOLD:.0f} · statuses: {status_label()}</p>
    </td></tr>
  </table>
</body>
</html>"""


def build_text(rows, total_count, now_ist):
    lines = [
        f"Mainboard IPO GMP Alert — GMP >= {THRESHOLD:.0f}%  ({status_label()})",
        now_ist.strftime("%A, %d %B %Y  %I:%M %p IST"),
        "",
    ]
    if rows:
        lines.append(f"{len(rows)} Mainboard IPO(s) with GMP >= {THRESHOLD:.0f}% "
                     f"(scanned {total_count}):")
        lines.append("")
        for r in rows:
            dates = f"  [{r['open']}->{r['close']}]" if r["open"] else ""
            lines.append(f"  • {r['name']:<26} {fmt_rupee(r['gmp']):>6}  {r['perc']:.2f}%  "
                         f"({r['status']}){dates}")
    else:
        lines.append(f"No {status_label()} Mainboard IPO has GMP >= {THRESHOLD:.0f}% right now "
                     f"(scanned {total_count}).")
    lines += ["", f"Full table: {GMP_PAGE}",
              "", "GMP is unofficial and volatile — informational only, not advice."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Email sending
# --------------------------------------------------------------------------- #
def send_email(subject, html, text):
    missing = [k for k, v in {"SMTP_USER": SMTP_USER, "SMTP_PASS": SMTP_PASS,
                              "TO_EMAIL": TO_EMAIL}.items() if not v]
    if missing:
        raise RuntimeError(f"Missing required env vars: {', '.join(missing)}")

    to_list = [e.strip() for e in TO_EMAIL.split(",") if e.strip()]
    cc_list = [e.strip() for e in CC_EMAIL.split(",") if e.strip()]

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = formataddr((FROM_NAME, FROM_EMAIL or SMTP_USER))
    msg["To"] = ", ".join(to_list)
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    recipients = to_list + cc_list

    if SMTP_PORT == 465:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context, timeout=30) as s:
            s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(FROM_EMAIL or SMTP_USER, recipients, msg.as_string())
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as s:
            s.ehlo()
            s.starttls(context=ssl.create_default_context())
            s.ehlo()
            s.login(SMTP_USER, SMTP_PASS)
            s.sendmail(FROM_EMAIL or SMTP_USER, recipients, msg.as_string())

    print(f"[ok] Email sent to {', '.join(recipients)}")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    now_ist = datetime.now(timezone.utc).astimezone(IST)
    raw_rows = fetch_report(now_ist)
    total = len(raw_rows)
    rows = filter_rows(raw_rows)

    print(f"[info] {total} Mainboard IPOs; {len(rows)} match "
          f"(GMP>={THRESHOLD:.0f}%, status in {sorted(INCLUDE_STATUSES)})")
    for r in rows:
        print(f"       {r['name']}: {r['perc']:.2f}% ({fmt_rupee(r['gmp'])}) [{r['status']}]")

    if not rows and not ALWAYS_SEND:
        print("[info] No hits and ALWAYS_SEND is false — skipping email.")
        return

    if rows:
        top = rows[0]
        subject = (f"📈 {len(rows)} Mainboard IPO(s) GMP ≥ {THRESHOLD:.0f}% — "
                   f"top: {top['name']} {top['perc']:.1f}%")
    else:
        subject = f"📭 No Mainboard IPO with GMP ≥ {THRESHOLD:.0f}% today"

    html = build_html(rows, total, now_ist)
    text = build_text(rows, total, now_ist)
    send_email(subject, html, text)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"[error] {exc}", file=sys.stderr)
        sys.exit(1)

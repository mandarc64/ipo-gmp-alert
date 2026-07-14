# Mainboard IPO GMP Alert 📈

Scans the **InvestorGain "IPO GMP Live" report once a day** and emails you the
**Mainboard** IPOs whose **Grey Market Premium (GMP) is ≥ 30%** — restricted to
IPOs that are currently **Open or Upcoming** (SME, already-closed, and
already-listed IPOs are excluded).

Fully automated with **GitHub Actions** — no server needed. Same pattern as
[job-pulse](https://github.com/mandarc64/job-pulse).

---

## How it works

- **Data source:** `https://webnodejs.investorgain.com/cloud/v2/report/data-read/331/1/<m>/<y>/<fy>/0/ipo`
  — the JSON behind the **Mainboard** tab of the
  [IPO GMP Live page](https://www.investorgain.com/report/ipo-gmp-live/331/ipo/).
  The `ipo` path code is InvestorGain's own "Mainboard" filter, so **SME IPOs never appear**.
- Each row's **status** (Open / Upcoming / Close / Listed) is read from the
  site's own status badge, so it matches exactly what you see on the website.
- The script keeps rows where `status ∈ {Open, Upcoming}` **and**
  `GMP % ≥ GMP_THRESHOLD` (default **30**), sorts them high → low, and emails a
  clean HTML table via SMTP.

```
📈 Mainboard IPO GMP Alert — GMP ≥ 30% · Open / Upcoming
Tuesday, 14 July 2026 · 09:00 AM IST

2 Mainboard IPO(s) (Open / Upcoming) with GMP ≥ 30% · scanned 12 Mainboard IPOs

  Some Company 🔥   ₹300   62.50%   [Upcoming]  Opens 18-Jul · Closes 22-Jul
  Another Co        ₹120   31.20%   [Open]      Opens 14-Jul · Closes 16-Jul · Sub 3.4x
```

> On any given day there may be **zero** matches (e.g. all high-GMP IPOs are SME,
> or already Closed/Listed). By default you still get a short "scan ran, nothing
> today" email so you know the automation is alive — set `ALWAYS_SEND=false` to
> silence those.

---

## Setup (5 minutes)

### 1. Create the repo
Create a new GitHub repo (e.g. `ipo-gmp-alert`) and push these files:

```bash
cd ipo-gmp-alert
git init
git add .
git commit -m "IPO GMP daily alert"
git branch -M main
git remote add origin https://github.com/<your-username>/ipo-gmp-alert.git
git push -u origin main
```

### 2. Create a Gmail App Password
The script logs into SMTP to send mail. With Gmail you need an **App Password**
(a 16-character password), *not* your normal login password:

1. Enable **2-Step Verification** on your Google account.
2. Go to <https://myaccount.google.com/apppasswords> → create an app password.
3. Copy the 16-character value (spaces don't matter).

### 3. Add repository secrets
In your repo: **Settings → Secrets and variables → Actions → New repository secret**.

| Secret | Required | Example / default |
| --- | --- | --- |
| `SMTP_USER` | ✅ | `yourname@gmail.com` |
| `SMTP_PASS` | ✅ | the 16-char Gmail App Password |
| `TO_EMAIL`  | ✅ | `Chatgpt.RS1@gmail.com` (comma-separate for multiple) |
| `SMTP_HOST` | ⬜ | `smtp.gmail.com` (default) |
| `SMTP_PORT` | ⬜ | `587` (default; use `465` for SSL) |
| `CC_EMAIL`  | ⬜ | optional, comma-separated |
| `FROM_NAME` | ⬜ | `IPO GMP Alert` (default) |
| `FROM_EMAIL`| ⬜ | defaults to `SMTP_USER` |

### 4. Turn it on / test it
- Go to the **Actions** tab → enable workflows if prompted.
- Open **IPO GMP Alert** → **Run workflow** to test immediately.
- After that it runs automatically on the schedule.

---

## Configuration

All knobs are env vars, set on the `run:` line of `.github/workflows/gmp-alert.yml`:

| What | Env var | Default | Notes |
| --- | --- | --- | --- |
| **GMP threshold** | `GMP_THRESHOLD` | `30` | Minimum GMP %. |
| **Statuses to include** | `INCLUDE_STATUSES` | `open,upcoming` | Any of `open,upcoming,close,listed` (comma-separated). Add `close` to also get IPOs whose bidding finished but haven't listed yet. |
| **Board** | `PARAM_CODE` | `ipo` | `ipo` = Mainboard, `sme` = SME, `all` = both. |
| **Schedule** | `cron:` (not an env var) | `30 3 * * *` = 09:00 IST | GitHub cron is UTC. |
| **Email even when no hits** | `ALWAYS_SEND` | `true` | `false` = only email when there are matches. |

**Change the time:** GitHub cron is **UTC**. IST = UTC + 5:30.
Examples: `30 3 * * *` → 09:00 IST · `0 6 * * *` → 11:30 IST · `30 12 * * *` → 18:00 IST.

**Examples:** threshold 40% and also include closed-but-unlisted →
`run: GMP_THRESHOLD=40 INCLUDE_STATUSES=open,upcoming,close python gmp_alert.py`

---

## Run locally (optional)

```bash
pip install -r requirements.txt

export SMTP_USER="yourname@gmail.com"
export SMTP_PASS="your-16-char-app-password"
export TO_EMAIL="Chatgpt.RS1@gmail.com"
export GMP_THRESHOLD=30
export INCLUDE_STATUSES="open,upcoming"

python gmp_alert.py
```

---

## Notes & disclaimer

- **GMP (Grey Market Premium)** is unofficial, unregulated, and highly volatile.
  This tool is for **informational purposes only** and is **not investment advice**.
- Only **Mainboard** IPOs are scanned (`PARAM_CODE=ipo`). Set `PARAM_CODE=sme`
  for SME instead, or `all` for both.
- Status is read live from the site badge; "Close" means bidding is over but the
  IPO hasn't listed yet. Add it via `INCLUDE_STATUSES` if you want those too.
- GitHub's scheduled Actions can run a few minutes late during peak load, and are
  paused on repos with no activity for 60 days (just push a commit to re-activate).

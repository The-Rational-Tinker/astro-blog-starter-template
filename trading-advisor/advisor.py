"""Cash App trading advisor.

Looks at the last ~6 months of prices for each stock and crypto in
config.json, finds past days that looked like today (trend, momentum,
RSI), and measures how often the price went up enough over the next few
days. If the odds are good enough it recommends a small buy, which you
place yourself in Cash App. It never trades on its own.

Run:  python advisor.py
"""

import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

HERE = Path(__file__).parent
CONFIG = json.loads((HERE / "config.json").read_text())
LOG_FILE = HERE / "picks_log.csv"
REPORT_DIR = HERE / "reports"


# ---------- 1. Get data ----------

def get_history(symbol: str) -> pd.DataFrame:
    # Extra history before the 6-month window so indicators can warm up.
    days = CONFIG["lookback_days"] + 90
    df = yf.download(symbol, period=f"{days}d", interval="1d",
                     progress=False, auto_adjust=True)
    if df.empty:
        raise ValueError("no data returned")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df[["Close"]].dropna()


# ---------- 2. Describe each day ----------

def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + gain / loss.replace(0, np.nan))


def add_signals(df: pd.DataFrame) -> pd.DataFrame:
    h = CONFIG["horizon_days"]
    df = df.copy()
    df["trend_up"] = df["Close"] > df["Close"].rolling(20).mean()
    df["momentum_up"] = df["Close"].pct_change(10) > 0
    df["rsi"] = rsi(df["Close"])
    df["rsi_zone"] = pd.cut(df["rsi"], [0, 35, 65, 100],
                            labels=["oversold", "neutral", "overbought"])
    # What actually happened over the following h days (unknown for recent days).
    df["future_return"] = df["Close"].shift(-h) / df["Close"] - 1
    return df.dropna(subset=["rsi"])


# ---------- 3. Work out the odds ----------

def analyze(symbol: str) -> dict:
    df = add_signals(get_history(symbol))
    today = df.iloc[-1]

    cutoff = df.index[-1] - pd.Timedelta(days=CONFIG["lookback_days"])
    past = df[(df.index >= cutoff)].dropna(subset=["future_return"])

    similar = past[(past["trend_up"] == today["trend_up"])
                   & (past["momentum_up"] == today["momentum_up"])
                   & (past["rsi_zone"] == today["rsi_zone"])]

    target = CONFIG["min_gain_pct"] / 100
    wins = int((similar["future_return"] > target).sum())
    n = len(similar)
    # Smoothed win rate: small samples get pulled toward 50%.
    prob = (wins + 1) / (n + 2)
    base_prob = ((past["future_return"] > target).sum() + 1) / (len(past) + 2)

    return {
        "symbol": symbol,
        "price": float(today["Close"]),
        "trend": "up" if today["trend_up"] else "down",
        "momentum": "up" if today["momentum_up"] else "down",
        "rsi": float(today["rsi"]),
        "rsi_zone": str(today["rsi_zone"]),
        "similar_days": n,
        "wins": wins,
        "probability": prob,
        "base_probability": float(base_prob),
        "avg_return": float(similar["future_return"].mean()) if n else 0.0,
        "worst_return": float(similar["future_return"].min()) if n else 0.0,
        "six_month_change": float(today["Close"] / past["Close"].iloc[0] - 1),
    }


# ---------- 4. Decide, with hard limits ----------

def load_log() -> list[dict]:
    if not LOG_FILE.exists():
        return []
    with LOG_FILE.open() as f:
        return list(csv.DictReader(f))


def decide(results: list[dict], now: datetime) -> list[dict]:
    log = load_log()
    cooldown = now - timedelta(hours=CONFIG["repeat_cooldown_hours"])
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    recent = {r["symbol"] for r in log
              if datetime.fromisoformat(r["time"]) >= cooldown}
    spent_today = sum(float(r["amount"]) for r in log
                      if datetime.fromisoformat(r["time"]) >= day_start)
    budget = CONFIG["max_spend_per_day"] - spent_today

    candidates = sorted(
        (r for r in results
         if r["probability"] >= CONFIG["buy_probability"]
         and r["similar_days"] >= CONFIG["min_similar_days"]
         and r["avg_return"] > 0
         and r["probability"] > r["base_probability"]
         and r["symbol"] not in recent),
        key=lambda r: r["probability"], reverse=True)

    picks = []
    for r in candidates[:CONFIG["max_buys_per_run"]]:
        # Scale the amount with confidence: 60% -> min, 75%+ -> max.
        strength = min(1.0, (r["probability"] - CONFIG["buy_probability"]) / 0.15)
        amount = CONFIG["min_per_buy"] + strength * (CONFIG["max_per_buy"] - CONFIG["min_per_buy"])
        amount = min(round(amount / 5) * 5, CONFIG["max_per_buy"], budget)
        if amount < CONFIG["min_per_buy"]:
            break  # daily budget used up
        budget -= amount
        picks.append({**r, "amount": amount})
    return picks


# ---------- 5. Report ----------

def pct(x: float) -> str:
    return f"{x * 100:+.1f}%"


def display_name(symbol: str) -> str:
    return "Bitcoin" if symbol == "BTC-USD" else symbol


def build_report(results, picks, errors, now) -> str:
    h = CONFIG["horizon_days"]
    lines = [f"# Trading advisor report - {now:%Y-%m-%d %H:%M} UTC", ""]

    if picks:
        lines += ["## Suggested buys (place these yourself in Cash App)", ""]
        for p in picks:
            lines.append(
                f"- **{display_name(p['symbol'])}: buy ${p['amount']:.0f}** "
                f"(price ${p['price']:,.2f}). In {p['wins']} of {p['similar_days']} similar "
                f"days in the last 6 months it rose more than {CONFIG['min_gain_pct']}% within "
                f"{h} days ({p['probability']:.0%} odds). Average move {pct(p['avg_return'])}, "
                f"worst {pct(p['worst_return'])}.")
    else:
        lines += ["## No buys right now",
                  "", "Nothing met the odds threshold. Sitting out is a valid decision.", ""]

    lines += ["", "## Everything it checked", "",
              "| Asset | Price | 6-mo change | Trend | RSI | Similar days | Odds of a gain | Usual odds |",
              "|---|---|---|---|---|---|---|---|"]
    for r in sorted(results, key=lambda r: r["probability"], reverse=True):
        lines.append(
            f"| {display_name(r['symbol'])} | ${r['price']:,.2f} | {pct(r['six_month_change'])} "
            f"| {r['trend']} | {r['rsi']:.0f} ({r['rsi_zone']}) | {r['similar_days']} "
            f"| {r['probability']:.0%} | {r['base_probability']:.0%} |")

    if errors:
        lines += ["", "Could not check: " + ", ".join(errors)]

    lines += ["", "_Odds come from only 6 months of history, so they are rough estimates, "
              "not guarantees. Past patterns often fail to repeat._"]
    return "\n".join(lines)


# ---------- 6. Text alerts ----------
# Settings come from environment variables (or a .env file next to this
# script) so passwords never sit in config.json. Pick ONE method:
#   ALERT_METHOD=ntfy    NTFY_TOPIC=<a long random name you subscribe to in the ntfy app>
#   ALERT_METHOD=email   GMAIL_ADDRESS, GMAIL_APP_PASSWORD, SMS_EMAIL (e.g. 5551234567@vtext.com)
#   ALERT_METHOD=twilio  TWILIO_SID, TWILIO_TOKEN, TWILIO_FROM, ALERT_PHONE (+15551234567)

def load_env():
    import os
    env_file = HERE / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"\''))
    return os.environ


def alert_text(picks) -> str:
    buys = "; ".join(f"{display_name(p['symbol'])} ${p['amount']:.0f} ({p['probability']:.0%})"
                     for p in picks)
    return f"Advisor buys: {buys}. Place in Cash App. Details: reports/latest.md"


def notify(picks):
    import base64
    import smtplib
    import urllib.parse
    import urllib.request
    from email.message import EmailMessage

    env = load_env()
    method = env.get("ALERT_METHOD", "").lower()
    text = alert_text(picks)
    try:
        if method == "ntfy":
            req = urllib.request.Request(
                f"{env.get('NTFY_SERVER', 'https://ntfy.sh')}/{env['NTFY_TOPIC']}", data=text.encode(),
                headers={"Title": "Trading advisor: buy alert"})
            urllib.request.urlopen(req, timeout=20)
        elif method == "email":
            msg = EmailMessage()
            msg["From"] = env["GMAIL_ADDRESS"]
            msg["To"] = env["SMS_EMAIL"]
            msg.set_content(text)
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as s:
                s.login(env["GMAIL_ADDRESS"], env["GMAIL_APP_PASSWORD"])
                s.send_message(msg)
        elif method == "twilio":
            url = f"https://api.twilio.com/2010-04-01/Accounts/{env['TWILIO_SID']}/Messages.json"
            data = urllib.parse.urlencode(
                {"From": env["TWILIO_FROM"], "To": env["ALERT_PHONE"], "Body": text}).encode()
            auth = base64.b64encode(f"{env['TWILIO_SID']}:{env['TWILIO_TOKEN']}".encode()).decode()
            req = urllib.request.Request(url, data=data,
                                         headers={"Authorization": f"Basic {auth}"})
            urllib.request.urlopen(req, timeout=20)
        else:
            print("\n(No text sent: set ALERT_METHOD in .env to turn on alerts.)")
            return
        print(f"\nAlert sent via {method}.")
    except KeyError as e:
        print(f"\nAlert not sent: missing setting {e} for ALERT_METHOD={method}.")
    except Exception as e:  # an alert failure must not hide the report
        print(f"\nAlert not sent ({method}): {e}")


def save_picks(picks, now):
    new_file = not LOG_FILE.exists()
    with LOG_FILE.open("a", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["time", "symbol", "amount", "price", "probability"])
        for p in picks:
            w.writerow([now.isoformat(), p["symbol"], p["amount"],
                        round(p["price"], 4), round(p["probability"], 3)])


def main():
    now = datetime.now(timezone.utc)
    results, errors = [], []
    for symbol in CONFIG["stocks"] + CONFIG["crypto"]:
        try:
            results.append(analyze(symbol))
        except Exception as e:  # one bad symbol shouldn't stop the run
            errors.append(f"{symbol} ({e})")

    picks = decide(results, now)
    report = build_report(results, picks, errors, now)

    REPORT_DIR.mkdir(exist_ok=True)
    (REPORT_DIR / "latest.md").write_text(report)
    (REPORT_DIR / f"{now:%Y-%m-%d_%H%M}.md").write_text(report)
    save_picks(picks, now)
    print(report)
    if picks:
        notify(picks)
    return 0 if results else 1


if __name__ == "__main__":
    sys.exit(main())

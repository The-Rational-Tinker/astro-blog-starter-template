# Cash App trading advisor

A few times a day this script checks a list of stocks and Bitcoin, studies the
last 6 months of prices, and estimates the odds that each one rises more than
1.5% over the next 5 days. When the odds are good it suggests a small buy
($10-$25), and **you place it yourself in Cash App**. It never trades for you.

## How it works
1. Downloads daily prices (free, from Yahoo Finance).
2. Describes today: is the price above its 20-day average? Up over the last 10 days?
   Is RSI oversold, neutral or overbought?
3. Finds days in the last 6 months that looked the same and counts how often the
   price rose more than 1.5% in the following 5 days. That's the "odds".
4. Suggests a buy only if the odds are at least 60%, based on at least 8 similar
   days, beat the asset's usual odds, and the average outcome was positive.
5. Hard limits: max $25 per buy, 3 buys per run, $50 per day, and no repeating
   the same pick within 24 hours.

## Run it
```
pip install -r requirements.txt
python advisor.py
```
The report prints on screen and is saved to `reports/latest.md`. Every
suggestion is logged in `picks_log.csv`.

## Run it a few times a day (Mac/Linux, on a computer that stays on)
`crontab -e`, then add (runs at 10am, 1pm and 3:30pm on weekdays):
```
0 10,13 * * 1-5  cd /path/to/trading-advisor && python3 advisor.py
30 15 * * 1-5    cd /path/to/trading-advisor && python3 advisor.py
```

## Change the settings
Edit `config.json`: the watchlist, `max_per_buy`, `max_spend_per_day`,
`buy_probability` (raise it to be pickier), and so on. Cash App only sells
Bitcoin, so `BTC-USD` is the only crypto included.

## Limits of this approach
Six months is a short history, and price patterns often stop working. The odds
are rough estimates, not guarantees. Track how its picks do (`picks_log.csv`)
for a few weeks before trusting it.

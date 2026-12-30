# NSE F&O ORB Scanner

Streamlit dashboard that scans every NSE F&O stock for a 45-minute opening range breakout
followed by a 10M extension breakout, using real Upstox data. No website login.

## Trading rules as implemented

| Item | Rule |
|---|---|
| Candles | Completed 5-minute candle **closes** only. Times shown are candle close times (IST). |
| 45 ORB | Highest high / lowest low of 09:15-10:00. All nine candles required. |
| 10M High / Low | **09:15-09:25 candles by default** (see below). |
| Bullish | Close above ORB High, then a **later** close above 10M High + (10M High - 10M Low). |
| Bearish | Close below ORB Low, then a **later** close below 10M Low - (10M High - 10M Low). |
| Window | Both closes within 10:00-11:40 inclusive. |
| Change % | (last price - previous close) / previous close x 100, from Upstox LTP V3. |

### Confirm these interpretations

1. **10M window.** The brief did not define it. The default is the first 10 minutes,
   09:15-09:25. To change it set `TEN_M_START` (a 5-minute boundary from 09:15 to 11:25).
   For example `09:50` means 09:50-10:00. With a window after 10:00, an extension close
   counts only once that window has finished.
2. **Extension already crossed before the ORB breakout.** That earlier close is ignored.
   A later candle that closes beyond the extension still qualifies.
3. A stock can appear twice on one day (once BULLISH, once BEARISH).
4. **Data gaps.** A missing 5-minute candle stops evaluation at the gap until it is
   available, because it could change which breakout came first.

## Upstox token

1. Sign in at Upstox > Developer Apps > **Analytics** tab > **Generate Token**.
2. Use it only as the `UPSTOX_ANALYTICS_TOKEN` environment variable.

The Analytics Token is read-only and valid for one year. Upstox lists Market Quote,
Historical Data and Market Information as usable without a static IP
([docs](https://upstox.com/developer/api-documentation/analytics-token/)).
Generating a new token revokes the old one.

| Data | Endpoint |
|---|---|
| Stock list and instrument keys (public file) | `assets.upstox.com/.../NSE.json.gz` |
| Today's 5-minute candles | `GET /v3/historical-candle/intraday/{key}/minutes/5` |
| Price and previous close (all stocks, one call) | `GET /v3/market-quote/ltp` |
| Holidays and special sessions | `GET /v2/market/timings/{date}` |

The stock list is every equity with NSE futures, refreshed daily (224 on 30 Dec 2026).
It changes when NSE adds or removes stocks, so the dashboard shows the live count.

## Run locally (Python 3.11+)

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # Windows: copy .env.example .env
# put your token in .env
python start.py                  # open http://localhost:8501
```

Tests: `pip install -r requirements-dev.txt` then `python -m pytest -q`

## Upload to GitHub

Create an empty repository on github.com, then run inside this folder (so `render.yaml`
is at the repository root):

```bash
git init
git add .
git status          # .env must NOT be listed
git commit -m "NSE F&O ORB scanner"
git branch -M main
git remote add origin https://github.com/YOUR_USER/YOUR_REPO.git
git push -u origin main
```

If a token is ever committed, generate a new one immediately.

## Deploy on Render Free

1. Render dashboard > **New** > **Blueprint** > connect the repository.
2. When prompted, paste the token into `UPSTOX_ANALYTICS_TOKEN`.
3. Apply, then open the `https://....onrender.com` URL.

`render.yaml` sets the free plan, `python start.py` (binds `0.0.0.0` on Render's `PORT`),
the health check and auto-deploy on each commit. To set up manually instead: New > Web
Service, build `pip install -r requirements.txt`, start `python start.py`, and add the
same environment variables.

## Render Free limitations

**Uninterrupted five-minute scanning cannot be guaranteed.**

- The service sleeps after 15 minutes without inbound traffic and takes about a minute
  to wake. It does not scan while asleep. Render may also restart it at any time.
- On waking it rebuilds today's signals, with their original candle times, from today's
  candles. The local disk is wiped, so earlier days are not kept.
- Keeping the dashboard open in a browser normally keeps it awake.
- Free instance hours are capped (750 per workspace per month), and Render may suspend
  free services with unusually high outbound traffic.
- For guaranteed scanning use a paid always-on instance.

See [Render's free tier documentation](https://render.com/docs/free).

## API usage and behaviour

- One scanner thread per server: visitors never add API calls and scans never overlap.
- Scans run 12 seconds after each 5-minute boundary.
- Candle requests run only from 10:05 and stop once the 11:40 window is evaluated;
  after that only the price call repeats.
- Calls are throttled to 8/s, 450/min and 1900/30 min (Upstox allows 50 / 500 / 2000).
  Other programs using your account at the same time share Upstox's limits.
- Anyone with the public URL can view the dashboard. The token stays on the server.

## Troubleshooting

| Message | Meaning |
|---|---|
| Upstox token not configured | Set `UPSTOX_ANALYTICS_TOKEN`, then restart. |
| Upstox rejected the token | Expired, revoked or mistyped. Replace it and redeploy. |
| Skipped: incomplete opening range | Upstox did not return all candles for some stocks. |
| NSE is closed today | Holiday or weekend. |

This tool is for information only and is not investment advice.

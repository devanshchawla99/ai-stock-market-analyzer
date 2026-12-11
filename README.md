# AI Stock Market Analyzer (Python)

Python/Flask port of the original Node/Express project. Same API shape, same
rule engine, same frontend — so `public/index.html`, `public/app.js` and
`public/styles.css` are unchanged from the JS version.

## Layout

```
server.py            Flask app and API routes            (was server.js)
src/market.py        Exchanges, trading hours, time zones (was market.js)
src/cache.py         TTL cache + in-flight de-duplication (was cache.js)
src/providers.py     Data providers with failover         (was providers.js)
src/search.py        Company search, rapidfuzz            (was search.js + fuse.js)
src/signals.py       Indicators + rule engine + backtest  (was indicators/signals/backtest.js)
src/risk.py          Risk metrics                         (was risk.js)
src/ai.py            Gemini chain -> Groq fallback
companies.json       Local company list
public/              Frontend (unchanged)
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then fill in your keys
python server.py
```

Open http://localhost:3000

## Failover

- **History:** Alpha Vantage → Twelve Data → Yahoo Finance
- **Live price:** Finnhub → Yahoo Finance → Alpha Vantage
- **Search:** Yahoo → Twelve Data → Alpha Vantage
- **AI explanation:** gemini-2.5-flash → gemini-2.5-flash-lite → gemini-2.0-flash → Groq llama-3.3-70b-versatile → llama-3.1-8b-instant

Order is set in `.env` (`DATA_PROVIDERS`, `QUOTE_PROVIDERS`, `SEARCH_PROVIDERS`);
the AI chain is the list at the top of `src/ai.py`. Yahoo needs no key, so the
app works with zero keys — it just loses Alpha Vantage's longer history and the
AI panel.

## Notes on the port

- `Promise.allSettled` for history + quote becomes a `ThreadPoolExecutor` with
  two futures in `server.py`.
- The cache's shared in-flight promise becomes a per-key lock plus a re-check.
- Fuse.js scores (0 = perfect, 1 = no match) are reproduced from rapidfuzz
  similarity, so `CONFIDENT_SCORE` / `FALLBACK_SCORE` / `SUGGEST_SCORE` keep
  their original meaning.
- `companies.json` here is a small starter list; drop in the full file your
  `scripts/build-companies.js` generates.

For education only, not financial advice.
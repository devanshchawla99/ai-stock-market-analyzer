"""AI-Based Stock Market Analyzer: Flask server and API routes."""

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()  # must run before any src import, because ai.py reads the keys at import time

from flask import Flask, jsonify, request, send_from_directory  # noqa: E402

from src import ai  # noqa: E402
from src.market import market_status  # noqa: E402
from src.news import NEWS_DAYS, get_news_analysis  # noqa: E402
from src.providers import (  # noqa: E402
    AllProvidersFailed,
    configured_providers,
    get_history,
    get_quote,
    merge_quote,
)
from src.risk import risk_metrics  # noqa: E402
from src.search import company_count, resolve, suggest  # noqa: E402
from src.signals import MIN_DAYS, analyze, backtest  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("server")

PORT = int(os.getenv("PORT") or 3000)
CHART_DAYS = 120

PUBLIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public")
app = Flask(__name__, static_folder=None)
_pool = ThreadPoolExecutor(max_workers=8)


# The AI explanation is optional: if the AI module is missing or fails,
# the analysis is still returned without it.
def explain_safely(symbol, name, currency, analysis, risk):
    if not hasattr(ai, "explain_signal"):
        return None
    try:
        return ai.explain_signal(symbol, name, currency, analysis, risk)
    except Exception as err:  # noqa: BLE001
        log.warning("[AI] Explanation skipped: %s", err)
        return None


# News is optional too: if it fails, the news rule votes 0 and the analysis still runs.
def news_safely(symbol, name):
    try:
        return get_news_analysis(symbol, name)
    except Exception as err:  # noqa: BLE001
        log.warning("[NEWS] News skipped: %s", err)
        return None


# ---- Security headers ----
@app.after_request
def security_headers(response):
    response.headers["Content-Security-Policy"] = "; ".join([
        "default-src 'self'",
        "script-src 'self' https://cdn.jsdelivr.net",
        "style-src 'self'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "frame-ancestors 'none'",
    ])
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# ---- Rate limiting (per IP, per minute) ----
class RateLimit:
    def __init__(self, limit):
        self.limit = limit
        self.hits = {}
        self.window = int(time.time() // 60)
        self.lock = threading.Lock()

    def check(self):
        """Return (allowed, remaining)."""
        with self.lock:
            window = int(time.time() // 60)
            if window != self.window:
                self.window = window
                self.hits.clear()
            count = self.hits.get(request.remote_addr, 0) + 1
            self.hits[request.remote_addr] = count
        return count <= self.limit, max(0, self.limit - count)


analyze_limit = RateLimit(int(os.getenv("RATE_LIMIT_PER_MIN") or 30))
search_limit = RateLimit(int(os.getenv("SEARCH_RATE_LIMIT_PER_MIN") or 120))


def rate_limited(limiter):
    allowed, remaining = limiter.check()
    if allowed:
        return None
    res = jsonify({"error": "Too many requests. Wait a minute and try again."})
    res.status_code = 429
    res.headers["X-RateLimit-Limit"] = limiter.limit
    res.headers["X-RateLimit-Remaining"] = remaining
    return res


# ---- Static files ----
@app.route("/")
def index():
    return send_from_directory(PUBLIC_DIR, "index.html")


@app.route("/<path:filename>")
def static_files(filename):
    return send_from_directory(PUBLIC_DIR, filename)


# ---- Input validation ----
def valid_query(value):
    return bool(value) and len(value) <= 60 and bool(re.fullmatch(r"[\w .&'\-]{1,60}", value, re.UNICODE))


def read_query(param):
    """Return (value, error_response)."""
    value = str(request.args.get(param) or "").strip()
    if not value:
        return None, (jsonify({"error": "Enter a company name or symbol."}), 400)
    if not valid_query(value):
        return None, (jsonify({
            "error": "Use letters, numbers, spaces, dots, hyphens or & only (max 60 characters)."
        }), 400)
    return value, None


# ---- Routes ----

@app.get("/api/health")
def health():
    return jsonify({"status": "ok", "companies": company_count, "providers": configured_providers()})


@app.get("/api/search")
def api_search():
    limited = rate_limited(search_limit)
    if limited:
        return limited

    q = str(request.args.get("q") or "").strip()
    if not q or not valid_query(q):
        return jsonify({"results": []})
    try:
        return jsonify({"results": suggest(q, 6)})
    except Exception as err:  # noqa: BLE001
        log.error("[API] Search failed: %s", err)
        return jsonify({"results": []})


@app.get("/api/analyze")
def api_analyze():
    limited = rate_limited(analyze_limit)
    if limited:
        return limited

    query, error = read_query("symbol")
    if error:
        return error

    match = resolve(query)
    if not match:
        return jsonify({
            "error": (f'No listed stock found for "{query}". Check the spelling, or enter the ticker '
                      "with its exchange suffix (for example ZYDUSLIFE.NS or SAP.DE).")
        }), 404

    symbol = match["company"]["symbol"]
    name = match["company"]["name"]
    status = market_status(symbol)

    # History, quote and news are fetched in parallel.
    history_future = _pool.submit(get_history, symbol)
    quote_future = _pool.submit(get_quote, symbol)
    news_future = _pool.submit(news_safely, symbol, name)

    try:
        history = history_future.result()
    except AllProvidersFailed as err:
        log.error("[API] %s", err)
        return jsonify({
            "error": (f"Price history for {name} is unavailable from all data providers right now. "
                      "Try again in a minute."),
            "attempts": err.attempts,
        }), 503
    except Exception as err:  # noqa: BLE001
        log.error("[API] History failed: %s", err)
        return jsonify({"error": f"Price history for {name} could not be loaded."}), 503

    quote = None
    quote_attempts = []
    try:
        quote = quote_future.result()
        quote_attempts = quote["attempts"]
    except AllProvidersFailed as err:
        quote_attempts = err.attempts
    except Exception as err:  # noqa: BLE001
        log.warning("[API] Quote failed: %s", err)

    news = news_future.result()  # news_safely never raises
    news_summary = news["summary"] if news else {"status": "unavailable", "days": NEWS_DAYS}

    rows, live_applied = merge_quote(history["data"], quote["data"] if quote else None)

    if len(rows) < MIN_DAYS:
        return jsonify({
            "error": (f"Only {len(rows)} days of history are available for {name}; "
                      f"the analysis needs at least {MIN_DAYS}.")
        }), 422

    try:
        analysis = analyze(rows, news_summary)
        risk = risk_metrics(rows)
        test = backtest(history["data"])  # completed days only, no provisional price, no news
        currency = (quote["data"].get("currency") if quote else None) or status["currency"]

        ai_explanation = explain_safely(symbol, name, currency, analysis, risk)

        start = max(0, len(rows) - CHART_DAYS)
        quote_time = None
        if quote and quote["data"].get("timestamp"):
            quote_time = datetime.fromtimestamp(
                quote["data"]["timestamp"] / 1000, tz=timezone.utc
            ).isoformat().replace("+00:00", "Z")

        return jsonify({
            "symbol": symbol,
            "name": name,
            "matchType": match["matchType"],
            "foundVia": match["company"]["source"],
            "alternatives": [{"symbol": c["symbol"], "name": c["name"]} for c in match["alternatives"]],
            "currency": currency,
            "market": status,
            "price": {
                "value": analysis["latest"]["close"],
                "date": analysis["latest"]["date"],
                "isProvisional": bool(rows[-1].get("provisional") and status["isOpen"]),
                "quoteTime": quote_time,
            },
            "recommendation": analysis["recommendation"],
            "score": analysis["score"],
            "maxScore": analysis["maxScore"],
            "agreement": analysis["agreement"],
            "signals": [
                {"id": s["id"], "vote": s["vote"], "weight": s["weight"], "text": s["text"]}
                for s in analysis["signals"]
            ],
            "indicators": analysis["latest"],
            "risk": risk,
            "backtest": test,
            "ai": ai_explanation,
            "news": {
                "source": news["source"],
                "summary": news["summary"],
                "headlines": news["headlines"],
            } if news else None,
            "data": {
                "historySource": history["source"],
                "historyCached": history["cached"],
                "historyAttempts": history["attempts"],
                "quoteSource": quote["source"] if quote else None,
                "quoteAttempts": quote_attempts,
                "liveApplied": live_applied,
            },
            "chart": {
                "dates": [r["date"] for r in rows[start:]],
                "close": [r["close"] for r in rows[start:]],
                "sma20": analysis["indicators"]["sma20"][start:],
                "sma50": analysis["indicators"]["sma50"][start:],
                "ema20": analysis["indicators"]["ema20"][start:],
            },
        })
    except Exception as err:  # noqa: BLE001
        log.exception("[API] Analysis failed: %s", err)
        return jsonify({"error": "The analysis failed on the server. Check the server log for details."}), 500


@app.route("/api/<path:unused>")
def unknown_api(unused):
    return jsonify({"error": "Unknown API route."}), 404


if __name__ == "__main__":
    p = configured_providers()
    print(f"Server running on http://localhost:{PORT}")
    print(f"[INIT] {company_count} companies loaded")
    print(f"[INIT] Keys set: {', '.join(k for k, v in p.items() if v)}")
    if not p["alphavantage"]:
        print("[INIT] ALPHAVANTAGE_API_KEY missing: history will use the backup providers")
    if not p["gemini"] and not p["groq"]:
        print("[INIT] GEMINI_API_KEY and GROQ_API_KEY missing: AI explanations and news sentiment are turned off")
    app.run(host="0.0.0.0", port=PORT, threaded=True)
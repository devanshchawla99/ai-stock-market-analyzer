"""Market data layer with automatic failover.

Daily history:  Alpha Vantage -> Twelve Data -> Yahoo Finance (order set in .env)
Live price:     Finnhub -> Yahoo Finance -> Alpha Vantage

Every provider returns the same shape, so the rest of the app never needs to
know which one answered.
"""

import logging
import os
import re
from urllib.parse import quote

import requests

from .cache import cached
from .market import date_in_zone, market_for, split_symbol
from .signals import MIN_DAYS as MIN_ROWS  # a provider must return enough days for the analysis

log = logging.getLogger(__name__)

TIMEOUT_S = 10


def history_ttl_ms():
    return int(os.getenv("HISTORY_CACHE_MINUTES") or 15) * 60 * 1000


def quote_ttl_ms():
    return int(os.getenv("QUOTE_CACHE_SECONDS") or 60) * 1000


class ProviderError(Exception):
    pass


class AllProvidersFailed(Exception):
    def __init__(self, message, attempts):
        super().__init__(message)
        self.attempts = attempts


# ---- HTTP helpers ----
# Error messages never include the URL, because URLs can contain API keys and
# these messages are shown in the browser and the server log.

def _get(url, headers=None):
    try:
        res = requests.get(url, headers=headers or {}, timeout=TIMEOUT_S)
    except requests.Timeout:
        raise ProviderError(f"timed out after {TIMEOUT_S}s") from None
    except requests.ConnectionError:
        raise ProviderError("could not connect") from None
    except requests.RequestException as err:
        raise ProviderError(f"network error ({type(err).__name__})") from None
    if not res.ok:
        raise ProviderError(f"HTTP {res.status_code}")
    return res


def get_json(url, headers=None):
    try:
        return _get(url, headers).json()
    except ValueError:
        raise ProviderError("response was not JSON") from None


def get_bytes(url, headers=None):
    return _get(url, headers).content


def require_key(name):
    key = os.getenv(name)
    if not key or key.startswith("your_"):
        raise ProviderError(f"{name} is not set")
    return key


def num(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n == n and n not in (float("inf"), float("-inf")) else None


# ---- Symbol formats differ between providers ----
# The app uses Yahoo-style symbols everywhere (RELIANCE.NS, BARC.L, SAP.DE).
# These helpers translate them for each provider, and back for search results.

AV_SUFFIX = {"NS": "BSE", "BO": "BSE", "L": "LON", "DE": "DEX", "TO": "TRT", "V": "TRV", "SS": "SHH", "SZ": "SHZ"}
AV_SUFFIX_BACK = {"BSE": "BO", "LON": "L", "DEX": "DE", "TRT": "TO", "TRV": "V", "SHH": "SS", "SHZ": "SZ"}

MIC = {
    "NS": "XNSE", "BO": "XBOM", "L": "XLON", "DE": "XETR", "F": "XFRA", "PA": "XPAR", "AS": "XAMS",
    "MI": "XMIL", "MC": "XMAD", "SW": "XSWX", "TO": "XTSE", "V": "XTSX", "AX": "XASX", "HK": "XHKG",
    "T": "XJPX", "SS": "XSHG", "SZ": "XSHE", "KS": "XKRX", "SI": "XSES",
}
MIC_BACK = {mic: suffix for suffix, mic in MIC.items()}
US_MICS = {"XNYS", "XNAS", "XASE", "ARCX", "BATS", "XNGS", "XNCM", "XNMS"}


def alpha_vantage_symbol(symbol):
    base, suffix = split_symbol(symbol)
    if not suffix:
        return base
    if suffix not in AV_SUFFIX:
        raise ProviderError(f"{market_for(symbol)['name']} is not covered by Alpha Vantage")
    return f"{base}.{AV_SUFFIX[suffix]}"


def twelve_data_params(symbol):
    base, suffix = split_symbol(symbol)
    if suffix:
        return f"symbol={quote(base)}&mic_code={MIC[suffix]}"
    return f"symbol={quote(base)}"


def yahoo_symbol(symbol):
    base, suffix = split_symbol(symbol)
    return f"{base}.{suffix}" if suffix else base.replace(".", "-")  # BRK.B -> BRK-B


def clean_rows(rows):
    kept = [r for r in rows if r.get("date") and r.get("close") is not None and r["close"] > 0]
    out = [
        {
            "date": r["date"],
            "open": r.get("open") if r.get("open") is not None else r["close"],
            "high": r.get("high") if r.get("high") is not None else r["close"],
            "low": r.get("low") if r.get("low") is not None else r["close"],
            "close": r["close"],
            "volume": r.get("volume"),
        }
        for r in kept
    ]
    out.sort(key=lambda r: r["date"])
    return out


# ---- Daily history providers ----

def _history_alphavantage(symbol):
    key = require_key("ALPHAVANTAGE_API_KEY")
    url = ("https://www.alphavantage.co/query?function=TIME_SERIES_DAILY&outputsize=compact"
           f"&symbol={quote(alpha_vantage_symbol(symbol))}&apikey={key}")
    data = get_json(url)

    # Alpha Vantage returns HTTP 200 even when it refuses, so check the body.
    if data.get("Error Message"):
        raise ProviderError("symbol not supported")
    if data.get("Note") or data.get("Information"):
        raise ProviderError("rate limit reached or premium endpoint")
    series = data.get("Time Series (Daily)")
    if not series:
        raise ProviderError("no time series in response")

    return [
        {
            "date": date,
            "open": num(row.get("1. open")),
            "high": num(row.get("2. high")),
            "low": num(row.get("3. low")),
            "close": num(row.get("4. close")),
            "volume": num(row.get("5. volume")),
        }
        for date, row in series.items()
    ]


def _history_twelvedata(symbol):
    key = require_key("TWELVEDATA_API_KEY")
    url = (f"https://api.twelvedata.com/time_series?{twelve_data_params(symbol)}"
           f"&interval=1day&outputsize=250&apikey={key}")
    data = get_json(url)

    if data.get("status") == "error" or not isinstance(data.get("values"), list):
        raise ProviderError(data.get("message") or "no values in response")
    return [
        {
            "date": str(v.get("datetime"))[:10],
            "open": num(v.get("open")),
            "high": num(v.get("high")),
            "low": num(v.get("low")),
            "close": num(v.get("close")),
            "volume": num(v.get("volume")),
        }
        for v in data["values"]
    ]


def _history_yahoo(symbol):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(yahoo_symbol(symbol))}"
           "?range=1y&interval=1d")
    data = get_json(url, {"User-Agent": "Mozilla/5.0"})
    chart = data.get("chart") or {}
    results = chart.get("result") or []
    result = results[0] if results else None
    if not result or not isinstance(result.get("timestamp"), list):
        raise ProviderError((chart.get("error") or {}).get("description") or "no chart data")

    quotes = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    tz = market_for(symbol)["time_zone"]

    def at(field, i):
        values = quotes.get(field) or []
        return num(values[i]) if i < len(values) else None

    return [
        {
            "date": date_in_zone(ts * 1000, tz),
            "open": at("open", i),
            "high": at("high", i),
            "low": at("low", i),
            "close": at("close", i),
            "volume": at("volume", i),
        }
        for i, ts in enumerate(result["timestamp"])
    ]


HISTORY_PROVIDERS = {
    "alphavantage": _history_alphavantage,
    "twelvedata": _history_twelvedata,
    "yahoo": _history_yahoo,
}


# ---- Live price providers ----
# Each returns price, date (YYYY-MM-DD in exchange time zone), timestamp (ms or None),
# open, high, low, volume.

def _quote_finnhub(symbol):
    if split_symbol(symbol)[1]:
        raise ProviderError("free plan covers US stocks only")
    key = require_key("FINNHUB_API_KEY")
    data = get_json(f"https://finnhub.io/api/v1/quote?symbol={quote(symbol)}&token={key}")
    if not data or not num(data.get("c")) or not num(data.get("t")):
        raise ProviderError("no quote for symbol")
    timestamp = num(data["t"]) * 1000
    return {
        "price": num(data.get("c")),
        "open": num(data.get("o")),
        "high": num(data.get("h")),
        "low": num(data.get("l")),
        "volume": None,
        "timestamp": timestamp,
        "date": date_in_zone(timestamp, market_for(symbol)["time_zone"]),
        "currency": None,
    }


def _quote_yahoo(symbol):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(yahoo_symbol(symbol))}"
           "?range=1d&interval=1d")
    data = get_json(url, {"User-Agent": "Mozilla/5.0"})
    chart = data.get("chart") or {}
    results = chart.get("result") or []
    meta = (results[0].get("meta") if results else None) or {}
    if not num(meta.get("regularMarketPrice")) or not num(meta.get("regularMarketTime")):
        raise ProviderError((chart.get("error") or {}).get("description") or "no quote for symbol")
    timestamp = num(meta["regularMarketTime"]) * 1000
    return {
        "price": num(meta.get("regularMarketPrice")),
        "open": None,
        "high": num(meta.get("regularMarketDayHigh")),
        "low": num(meta.get("regularMarketDayLow")),
        "volume": num(meta.get("regularMarketVolume")),
        "timestamp": timestamp,
        "date": date_in_zone(timestamp, market_for(symbol)["time_zone"]),
        "currency": meta.get("currency"),
    }


def _quote_alphavantage(symbol):
    key = require_key("ALPHAVANTAGE_API_KEY")
    data = get_json("https://www.alphavantage.co/query?function=GLOBAL_QUOTE"
                    f"&symbol={quote(alpha_vantage_symbol(symbol))}&apikey={key}")
    if data.get("Note") or data.get("Information"):
        raise ProviderError("rate limit reached or premium endpoint")
    q = data.get("Global Quote")
    if not q or not num(q.get("05. price")):
        raise ProviderError("no quote for symbol")
    return {
        "price": num(q.get("05. price")),
        "open": num(q.get("02. open")),
        "high": num(q.get("03. high")),
        "low": num(q.get("04. low")),
        "volume": num(q.get("06. volume")),
        "timestamp": None,
        "date": q.get("07. latest trading day"),
        "currency": None,
    }


QUOTE_PROVIDERS = {
    "finnhub": _quote_finnhub,
    "yahoo": _quote_yahoo,
    "alphavantage": _quote_alphavantage,
}


# ---- Failover runner ----

def provider_order(env_name, fallback, available):
    raw = os.getenv(env_name) or fallback
    names = [s.strip().lower() for s in raw.split(",") if s.strip()]
    return [n for n in names if n in available]


def try_providers(kind, symbol, names, providers, validate):
    attempts = []
    for name in names:
        try:
            result = providers[name](symbol)
            validate(result)
            attempts.append({"provider": name, "ok": True})
            log.info("[DATA] %s for %s served by %s", kind, symbol, name)
            return {"source": name, "attempts": attempts, "data": result}
        except ProviderError as err:
            message = str(err)
        except Exception as err:  # noqa: BLE001 - any provider bug must not kill the request
            message = f"unexpected error ({type(err).__name__})"
        attempts.append({"provider": name, "ok": False, "error": message})
        log.warning("[DATA] %s for %s: %s failed (%s), trying next provider", kind, symbol, name, message)

    raise AllProvidersFailed(f"All {kind} providers failed for {symbol}", attempts)


def get_history(symbol):
    names = provider_order("DATA_PROVIDERS", "alphavantage,twelvedata,yahoo", HISTORY_PROVIDERS)

    def validate(rows):
        if not isinstance(rows, list) or len(clean_rows(rows)) < MIN_ROWS:
            count = len(rows) if isinstance(rows, list) else 0
            raise ProviderError(f"too little history ({count} days)")

    def load():
        res = try_providers("history", symbol, names, HISTORY_PROVIDERS, validate)
        return {**res, "data": clean_rows(res["data"])}

    value, from_cache = cached(f"history:{symbol}", history_ttl_ms(), load)
    return {**value, "cached": from_cache}


def get_quote(symbol):
    names = provider_order("QUOTE_PROVIDERS", "finnhub,yahoo,alphavantage", QUOTE_PROVIDERS)

    def validate(q):
        date = (q.get("date") or "") if q else ""
        ok_date = len(date) == 10 and date[4] == "-" and date[7] == "-"
        if not q or not (q.get("price") or 0) > 0 or not ok_date:
            raise ProviderError("invalid quote")

    value, from_cache = cached(
        f"quote:{symbol}",
        quote_ttl_ms(),
        lambda: try_providers("quote", symbol, names, QUOTE_PROVIDERS, validate),
    )
    return {**value, "cached": from_cache}


def merge_quote(rows, quote):
    """Put the live price into the daily history so indicators use today's price.

    - Quote is for a newer day than the history: add it as a new (provisional) row.
    - Quote is for the same day: update that day's close/high/low.
    - Quote is older than the history: ignore it.
    """
    if not quote or not rows:
        return rows, False

    last = rows[-1]
    if quote["date"] < last["date"]:
        return rows, False

    merged = list(rows)
    price = quote["price"]
    if quote["date"] == last["date"]:
        merged[-1] = {
            **last,
            "close": price,
            "high": max(last["high"], quote.get("high") or price, price),
            "low": min(last["low"], quote.get("low") or price, price),
            "volume": quote.get("volume") if quote.get("volume") is not None else last.get("volume"),
            "provisional": True,
        }
    else:
        merged.append({
            "date": quote["date"],
            "open": quote.get("open") if quote.get("open") is not None else last["close"],
            "high": quote.get("high") if quote.get("high") is not None else price,
            "low": quote.get("low") if quote.get("low") is not None else price,
            "close": price,
            "volume": quote.get("volume"),
            "provisional": True,
        })
    return merged, True


# ---- Online company search (for companies not in companies.json) ----
# Each returns [{symbol, name, exchange}] with symbols in the app's format.
# Results on exchanges the app does not support are dropped.

def _search_yahoo(query):
    url = ("https://query1.finance.yahoo.com/v1/finance/search"
           f"?q={quote(query)}&quotesCount=10&newsCount=0&listsCount=0")
    data = get_json(url, {"User-Agent": "Mozilla/5.0"})
    out = []
    for q in data.get("quotes") or []:
        if q.get("quoteType") != "EQUITY" or not q.get("symbol"):
            continue
        symbol = str(q["symbol"]).upper()
        _, suffix = split_symbol(symbol)
        if not suffix and "." in symbol:
            continue  # exchange the app does not support
        if not suffix:
            symbol = symbol.replace("-", ".")  # Yahoo writes BRK-B, the app uses BRK.B
        out.append({
            "symbol": symbol,
            "name": q.get("longname") or q.get("shortname") or symbol,
            "exchange": q.get("exchDisp") or q.get("exchange") or "",
        })
    return out


def _search_twelvedata(query):
    key = os.getenv("TWELVEDATA_API_KEY")
    auth = f"&apikey={key}" if key and not key.startswith("your_") else ""
    data = get_json(f"https://api.twelvedata.com/symbol_search?symbol={quote(query)}&outputsize=10{auth}")
    if data.get("status") == "error":
        raise ProviderError(data.get("message") or "search failed")

    out = []
    for r in data.get("data") or []:
        if "stock" not in str(r.get("instrument_type") or "").lower():
            continue
        mic = r.get("mic_code")
        symbol = str(r.get("symbol") or "").upper()
        if mic in US_MICS:
            out.append({"symbol": symbol, "name": r.get("instrument_name"), "exchange": r.get("exchange")})
        elif mic in MIC_BACK:
            out.append({"symbol": f"{symbol}.{MIC_BACK[mic]}", "name": r.get("instrument_name"), "exchange": r.get("exchange")})
    return out


def _search_alphavantage(query):
    key = require_key("ALPHAVANTAGE_API_KEY")
    data = get_json("https://www.alphavantage.co/query?function=SYMBOL_SEARCH"
                    f"&keywords={quote(query)}&apikey={key}")
    if data.get("Note") or data.get("Information"):
        raise ProviderError("rate limit reached")

    out = []
    for m in data.get("bestMatches") or []:
        if m.get("3. type") != "Equity":
            continue
        raw = str(m.get("1. symbol") or "").upper()
        region = m.get("4. region") or ""
        match = re.match(r"^(.+)\.([A-Z]{3})$", raw)
        if match and match.group(2) in AV_SUFFIX_BACK:
            out.append({"symbol": f"{match.group(1)}.{AV_SUFFIX_BACK[match.group(2)]}",
                        "name": m.get("2. name"), "exchange": region})
        elif "." not in raw and "united states" in region.lower():
            out.append({"symbol": raw, "name": m.get("2. name"), "exchange": region})
    return out


SEARCH_PROVIDERS = {
    "yahoo": _search_yahoo,
    "twelvedata": _search_twelvedata,
    "alphavantage": _search_alphavantage,
}


def search_online(query):
    names = provider_order("SEARCH_PROVIDERS", "yahoo,twelvedata,alphavantage", SEARCH_PROVIDERS)

    def validate(results):
        if not isinstance(results, list) or not results:
            raise ProviderError("no matching stocks")

    def load():
        res = try_providers("search", query, names, SEARCH_PROVIDERS, validate)
        seen = set()
        results = []
        for r in res["data"]:
            if r.get("symbol") and r.get("name") and r["symbol"] not in seen:
                seen.add(r["symbol"])
                results.append(r)
        return {"source": res["source"], "results": results}

    try:
        value, _ = cached(f"search:{query.lower()}", 24 * 60 * 60 * 1000, load)
        return value
    except AllProvidersFailed as err:
        return {"source": None, "results": [], "attempts": err.attempts}


def configured_providers():
    def has(name):
        v = os.getenv(name)
        return bool(v and not v.startswith("your_"))

    return {
        "alphavantage": has("ALPHAVANTAGE_API_KEY"),
        "twelvedata": has("TWELVEDATA_API_KEY"),
        "finnhub": has("FINNHUB_API_KEY"),
        "yahoo": True,
        "gemini": has("GEMINI_API_KEY"),
        "groq": has("GROQ_API_KEY"),
    }
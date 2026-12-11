"""Exchanges, trading hours and time-zone helpers.

Symbols use Yahoo-style suffixes: RELIANCE.NS, BARC.L, SAP.DE, 7203.T ...
A symbol with no known suffix is treated as a US stock (AAPL, BRK.B).
Exchange holidays and lunch breaks are not included.
"""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def t(h, m=0):
    return h * 60 + m


EXCHANGES = {
    "US": {"name": "US (NYSE / Nasdaq)", "time_zone": "America/New_York", "open": t(9, 30), "close": t(16), "currency": "USD"},
    "NS": {"name": "NSE (India)", "time_zone": "Asia/Kolkata", "open": t(9, 15), "close": t(15, 30), "currency": "INR"},
    "BO": {"name": "BSE (India)", "time_zone": "Asia/Kolkata", "open": t(9, 15), "close": t(15, 30), "currency": "INR"},
    "L": {"name": "London Stock Exchange", "time_zone": "Europe/London", "open": t(8), "close": t(16, 30), "currency": "GBp"},
    "DE": {"name": "XETRA (Germany)", "time_zone": "Europe/Berlin", "open": t(9), "close": t(17, 30), "currency": "EUR"},
    "F": {"name": "Frankfurt", "time_zone": "Europe/Berlin", "open": t(8), "close": t(20), "currency": "EUR"},
    "PA": {"name": "Euronext Paris", "time_zone": "Europe/Paris", "open": t(9), "close": t(17, 30), "currency": "EUR"},
    "AS": {"name": "Euronext Amsterdam", "time_zone": "Europe/Amsterdam", "open": t(9), "close": t(17, 30), "currency": "EUR"},
    "MI": {"name": "Borsa Italiana", "time_zone": "Europe/Rome", "open": t(9), "close": t(17, 30), "currency": "EUR"},
    "MC": {"name": "Bolsa de Madrid", "time_zone": "Europe/Madrid", "open": t(9), "close": t(17, 30), "currency": "EUR"},
    "SW": {"name": "SIX Swiss Exchange", "time_zone": "Europe/Zurich", "open": t(9), "close": t(17, 30), "currency": "CHF"},
    "TO": {"name": "Toronto Stock Exchange", "time_zone": "America/Toronto", "open": t(9, 30), "close": t(16), "currency": "CAD"},
    "V": {"name": "TSX Venture", "time_zone": "America/Toronto", "open": t(9, 30), "close": t(16), "currency": "CAD"},
    "AX": {"name": "ASX (Australia)", "time_zone": "Australia/Sydney", "open": t(10), "close": t(16), "currency": "AUD"},
    "HK": {"name": "Hong Kong Exchange", "time_zone": "Asia/Hong_Kong", "open": t(9, 30), "close": t(16), "currency": "HKD"},
    "T": {"name": "Tokyo Stock Exchange", "time_zone": "Asia/Tokyo", "open": t(9), "close": t(15, 30), "currency": "JPY"},
    "SS": {"name": "Shanghai Stock Exchange", "time_zone": "Asia/Shanghai", "open": t(9, 30), "close": t(15), "currency": "CNY"},
    "SZ": {"name": "Shenzhen Stock Exchange", "time_zone": "Asia/Shanghai", "open": t(9, 30), "close": t(15), "currency": "CNY"},
    "KS": {"name": "Korea Exchange", "time_zone": "Asia/Seoul", "open": t(9), "close": t(15, 30), "currency": "KRW"},
    "SI": {"name": "Singapore Exchange", "time_zone": "Asia/Singapore", "open": t(9), "close": t(17), "currency": "SGD"},
}

SUFFIXES = [k for k in EXCHANGES if k != "US"]
SUFFIX_PATTERN = re.compile(r"^(.+)\.(" + "|".join(SUFFIXES) + r")$")


def split_symbol(symbol):
    """"RELIANCE.NS" -> ("RELIANCE", "NS");  "BRK.B" -> ("BRK.B", None)."""
    s = str(symbol).upper().strip()
    m = SUFFIX_PATTERN.match(s)
    return (m.group(1), m.group(2)) if m else (s, None)


def market_for(symbol):
    _, suffix = split_symbol(symbol)
    market_id = suffix or "US"
    return {"id": market_id, **EXCHANGES[market_id]}


def parts_in_zone(time_zone, moment=None):
    moment = moment or datetime.now(timezone.utc)
    local = moment.astimezone(ZoneInfo(time_zone))
    return {
        "is_weekend": local.weekday() >= 5,
        "date": local.strftime("%Y-%m-%d"),
        "minutes": local.hour * 60 + local.minute,
    }


def date_in_zone(epoch_ms, time_zone):
    """Calendar date (YYYY-MM-DD) of a moment, as seen in the exchange's time zone."""
    moment = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc)
    return parts_in_zone(time_zone, moment)["date"]


def market_status(symbol, now=None):
    market = market_for(symbol)
    local = parts_in_zone(market["time_zone"], now)
    weekday = not local["is_weekend"]
    is_open = weekday and market["open"] <= local["minutes"] < market["close"]
    return {
        "id": market["id"],
        "name": market["name"],
        "timeZone": market["time_zone"],
        "currency": market["currency"],
        "isOpen": is_open,
        "exchangeDate": local["date"],
    }
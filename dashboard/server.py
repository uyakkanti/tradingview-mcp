"""
Local web dashboard for tradingview-mcp.

Wraps the same core services the MCP server exposes, behind a small REST API
plus a single-page UI. Run with:

    ./dashboard/run.sh          # or:
    uv run --with fastapi --with "uvicorn[standard]" python dashboard/server.py

Then open http://127.0.0.1:8420
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse

from tradingview_mcp.core.services.backtest_service import (
    compare_strategies,
    run_backtest,
)
from tradingview_mcp.core.services.backtest_service import _fetch_ohlcv
from tradingview_mcp.core.services.indicators_calc import (
    calc_bollinger,
    calc_ema,
    calc_macd,
    calc_rsi,
    calc_sma,
)
from tradingview_mcp.core.services.news_service import fetch_news
from tradingview_mcp.core.services.screener_service import analyze_coin
from tradingview_mcp.core.services.sentiment_service import analyze_sentiment
from tradingview_mcp.core.services.yahoo_finance_service import (
    get_market_snapshot,
    get_prices_bulk,
)
from tradingview_mcp.core.utils.validators import (
    sanitize_exchange,
    sanitize_timeframe,
)

STATIC_DIR = Path(__file__).parent / "static"

# Common crypto bases so "BTC" or "BTCUSDT" route to crypto exchanges,
# everything else to US stock exchanges.
_CRYPTO_BASES = {
    "BTC", "ETH", "SOL", "XRP", "ADA", "DOGE", "AVAX", "DOT", "LINK", "MATIC",
    "LTC", "BCH", "ATOM", "UNI", "XLM", "TRX", "NEAR", "APT", "ARB", "OP",
    "SUI", "PEPE", "SHIB", "TON", "HBAR", "RENDER", "INJ", "FIL",
}


def normalize_symbol(raw: str) -> dict:
    """Map free-form user input to (TA symbol+exchanges, Yahoo symbol, kind)."""
    s = raw.strip().upper()
    m = re.fullmatch(r"([A-Z0-9]{2,10})[-/]?(USDT|USD)", s)
    base = m.group(1) if m else s
    if (m and base in _CRYPTO_BASES) or (not m and base in _CRYPTO_BASES):
        return {
            "input": raw,
            "kind": "crypto",
            "ta_symbol": f"{base}USDT",
            "ta_exchanges": ["BINANCE", "KUCOIN", "MEXC"],
            "yahoo_symbol": f"{base}-USD",
        }
    return {
        "input": raw,
        "kind": "stock",
        "ta_symbol": s,
        "ta_exchanges": ["NASDAQ", "NYSE", "AMEX"],
        "yahoo_symbol": s,
    }


app = FastAPI(title="tradingview-mcp dashboard")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/normalize")
def api_normalize(symbol: str) -> dict:
    return normalize_symbol(symbol)


@app.get("/api/prices")
def api_prices(symbols: str) -> JSONResponse:
    metas = [normalize_symbol(s) for s in symbols.split(",") if s.strip()]
    quotes = get_prices_bulk([m["yahoo_symbol"] for m in metas])
    for meta, quote in zip(metas, quotes):
        quote["input"] = meta["input"]
    return JSONResponse(quotes)


@app.get("/api/snapshot")
def api_snapshot() -> dict:
    return get_market_snapshot()


@app.get("/api/analysis")
def api_analysis(symbol: str, timeframe: str = "1D") -> dict:
    meta = normalize_symbol(symbol)
    timeframe = sanitize_timeframe(timeframe, "1D")
    last_err: dict = {"error": "no exchange tried"}
    for exchange in meta["ta_exchanges"]:
        result = analyze_coin(meta["ta_symbol"], sanitize_exchange(exchange), timeframe)
        if isinstance(result, dict) and not result.get("error"):
            result["resolved_exchange"] = exchange
            return result
        last_err = result if isinstance(result, dict) else {"error": str(result)}
    return last_err


@app.get("/api/sentiment")
def api_sentiment(symbol: str, limit: int = 15) -> dict:
    meta = normalize_symbol(symbol)
    base = meta["ta_symbol"].replace("USDT", "") if meta["kind"] == "crypto" else meta["ta_symbol"]
    category = "crypto" if meta["kind"] == "crypto" else "stocks"
    return analyze_sentiment(base, category=category, limit=limit)


@app.get("/api/news")
def api_news(symbol: str = "", limit: int = 8) -> list:
    if not symbol:
        return fetch_news(category="all", limit=limit)
    meta = normalize_symbol(symbol)
    base = meta["ta_symbol"].replace("USDT", "") if meta["kind"] == "crypto" else meta["ta_symbol"]
    category = "crypto" if meta["kind"] == "crypto" else "stocks"
    items = fetch_news(symbol=base, category=category, limit=limit)
    # Symbol-filtered feeds are often sparse; pad with general headlines.
    if len(items) < 3:
        items += fetch_news(category=category, limit=limit - len(items))
    return items


@app.get("/api/backtest")
def api_backtest(
    symbol: str,
    strategy: str = "supertrend",
    period: str = "1y",
    interval: str = Query("1d", pattern="^(1d|1h)$"),
) -> dict:
    meta = normalize_symbol(symbol)
    return run_backtest(
        meta["yahoo_symbol"],
        strategy,
        period=period,
        interval=interval,
        include_equity_curve=True,
    )


@app.get("/api/chart")
def api_chart(
    symbol: str,
    period: str = "1y",
    interval: str = Query("1d", pattern="^(1d|1h|1wk)$"),
) -> dict:
    """OHLCV history plus full indicator series for charting."""
    meta = normalize_symbol(symbol)
    try:
        candles = _fetch_ohlcv(meta["yahoo_symbol"], period, interval)
    except Exception as e:
        return {"error": f"Failed to fetch chart data for '{symbol}': {e}"}
    if len(candles) < 30:
        return {"error": f"Not enough data ({len(candles)} bars) for indicators."}

    closes = [c["close"] for c in candles]
    return {
        "symbol": meta["yahoo_symbol"],
        "period": period,
        "interval": interval,
        "candles": candles,
        "indicators": {
            "ema20": calc_ema(closes, 20),
            "ema50": calc_ema(closes, 50),
            "sma200": calc_sma(closes, 200),
            "bollinger": calc_bollinger(closes),
            "rsi": calc_rsi(closes),
            "macd": calc_macd(closes),
        },
    }


@app.get("/api/compare")
def api_compare(symbol: str, period: str = "1y") -> dict:
    meta = normalize_symbol(symbol)
    return compare_strategies(meta["yahoo_symbol"], period=period)


def main() -> None:
    import uvicorn

    host = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
    port = int(os.environ.get("DASHBOARD_PORT", "8420"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()

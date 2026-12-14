"""The trading base inside the hive. First slice, paper only.

Eyes record public 15-minute BTC windows and three public BTC feeds,
and download real settled history with 1-minute in-window prices at
a paced rate, resumable, so a fresh user can test a setup on day one
(adapted from Joshua's own recorder, self-contained here). A strategy
drone only proposes, the Risk drone can refuse anything, paper
execution writes local rows, and the Grader settles them against what
really happened, fees counted. Memory is files; Dreaming is an offline
deterministic report that only proposes.

There is no account, no API key and no code path that places a real
order. Public read-only data and paper money only. The Kalshi paper
book never mixes with production or template money.
"""
import bisect
import hashlib
import json
import math
import re
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

KALSHI_BASE = "https://external-api.kalshi.com/trade-api/v2"
SERIES = "KXBTC15M"
FEED_URLS = {
    "Coinbase": "https://api.exchange.coinbase.com/products/BTC-USD/ticker",
    "Kraken": "https://api.kraken.com/0/public/Ticker?pair=XBTUSD",
    "Bitstamp": "https://www.bitstamp.net/api/v2/ticker/btcusd/",
}
POLL_SECONDS = 20
BOOK = "kalshi-15m-paper"
# Public data is paced by the app itself: one request start every
# 0.55 seconds is under two a second, with backoff if asked to wait.
REQUEST_INTERVAL = 0.55
# Best 50 bid levels a side on every live check: real quantities for
# paper fills without saving the whole book every 20 seconds on 8 GB.
ORDERBOOK_DEPTH = 50
BOOK_STALE_SECONDS = 90
COMPARE_TIMINGS = (12, 10, 7, 5, 3)
COMPARE_EDGES_PCT = (0, 2, 5, 8)

# Named paper setups. Nothing is pre-picked: these are clear choices
# with their numbers shown, and the evidence beside them in the app
# is computed from the history on this computer, never hardcoded.
SETUPS = [
    {"name": "Careful Learner",
     "blurb": "Only trades when the price looks clearly better "
              "than fair, in small size.",
     "paper_money": 100, "contracts": 5, "min_edge_pct": 5,
     "daily_loss": 5, "vault_pct": 50, "entry_minutes_left": 7},
    {"name": "Balanced Tester",
     "blurb": "Decides earlier and accepts a smaller advantage, "
              "so it trades more and pays more fees.",
     "paper_money": 100, "contracts": 10, "min_edge_pct": 3,
     "daily_loss": 10, "vault_pct": 25, "entry_minutes_left": 10},
    {"name": "Picky Late",
     "blurb": "Waits until 3 minutes left and demands the biggest "
              "advantage, so it trades rarely while prices move fast.",
     "paper_money": 100, "contracts": 5, "min_edge_pct": 8,
     "daily_loss": 5, "vault_pct": 50, "entry_minutes_left": 3},
    {"name": "Active Small",
     "blurb": "Decides early and accepts a small advantage, so it "
              "makes the most trades and pays the most fees.",
     "paper_money": 100, "contracts": 5, "min_edge_pct": 1.5,
     "daily_loss": 10, "vault_pct": 25, "entry_minutes_left": 12},
]

# The paper numbers. Nothing is filled in until a named setup is
# picked with one click, or the numbers are typed by hand.
SETTING_FIELDS = {
    "paper_money": "paper starting money in dollars",
    "contracts": "contracts per paper entry",
    "min_edge_pct": "smallest edge after fees, in percent",
    "daily_loss": "daily paper loss limit in dollars",
    "vault_pct": "percent of each paper win swept to the vault",
    "entry_minutes_left": "minutes left in the window when the rule decides",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS kalshi_windows(
 ticker TEXT PRIMARY KEY, event_ticker TEXT, open_ts REAL, close_ts REAL,
 target REAL, status TEXT, result TEXT, expiration_value REAL,
 settlement_ts REAL, volume REAL, source TEXT);
CREATE TABLE IF NOT EXISTS kalshi_snapshots(
 id INTEGER PRIMARY KEY, ticker TEXT, ts REAL, standin REAL,
 coinbase REAL, kraken REAL, bitstamp REAL, feeds_json TEXT,
 yes_bid REAL, yes_ask REAL, no_bid REAL, no_ask REAL, last_price REAL,
 seconds_left REAL, source TEXT DEFAULT 'live');
CREATE INDEX IF NOT EXISTS kalshi_snap_ticker ON kalshi_snapshots(ticker, ts);
CREATE INDEX IF NOT EXISTS kalshi_snap_ts ON kalshi_snapshots(ts);
CREATE TABLE IF NOT EXISTS kalshi_paper(
 id INTEGER PRIMARY KEY, book TEXT, ticker TEXT, side TEXT, contracts REAL,
 entry_ts REAL, entry_price REAL, entry_fee REAL, model_prob REAL,
 edge REAL, reason TEXT, exit_ts REAL, exit_price REAL, exit_fee REAL,
 pnl REAL, vault REAL DEFAULT 0, state TEXT);
CREATE TABLE IF NOT EXISTS kalshi_orderbooks(
 id INTEGER PRIMARY KEY, ticker TEXT, receipt_ts REAL, depth INTEGER,
 yes_bids_json TEXT, no_bids_json TEXT);
CREATE INDEX IF NOT EXISTS kalshi_book_ticker
 ON kalshi_orderbooks(ticker, receipt_ts);
CREATE TABLE IF NOT EXISTS kalshi_paper_orders(
 id INTEGER PRIMARY KEY, book TEXT, ticker TEXT, side TEXT,
 requested REAL, decision_ts REAL, decision_ask REAL, model_prob REAL,
 edge REAL, min_edge REAL, reason TEXT, state TEXT, execution_ts REAL,
 orderbook_id INTEGER, filled REAL DEFAULT 0, avg_price REAL,
 worst_price REAL, fee REAL DEFAULT 0, levels_json TEXT,
 outcome_reason TEXT, trade_id INTEGER);
CREATE TABLE IF NOT EXISTS trading_audit(
 id INTEGER PRIMARY KEY, ts REAL, book TEXT, kind TEXT, reason TEXT,
 payload TEXT, prev_hash TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS trading_memory_versions(
 id INTEGER PRIMARY KEY, path TEXT, version INTEGER, hash TEXT,
 author TEXT, created REAL, reason TEXT);
"""


def parse_iso(text):
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def iso(ts):
    return "" if ts is None else datetime.fromtimestamp(
        ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fnum(value):
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def http_get_json(url, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Agent-Farm/1.3 (read-only public data)",
        "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class PublicDataError(Exception):
    """A public feed problem in plain words, with the fix attached."""


class RateLimitedGetter:
    """Every public market request goes through here.

    Requests are serialized and paced under two a second. A 429
    (the feed asking us to slow down) waits the time the feed asked
    for, or backs off 2, 4, 8, 16, 32, then 60 seconds, in plain
    words, then carries on. If the feed still will not answer, the
    download stops with everything already saved, and pressing the
    same button again resumes without re-downloading a window.
    """

    def __init__(self, getter=http_get_json, min_interval=REQUEST_INTERVAL,
                 sleeper=time.sleep, clock=time.monotonic, max_retries=8,
                 on_wait=None):
        self.getter, self.min_interval = getter, min_interval
        self.sleeper, self.clock = sleeper, clock
        self.max_retries, self.on_wait = max_retries, on_wait
        self._next = 0.0
        self._lock = threading.Lock()
        self.stats = {"requests": {}, "waits": 0, "waited_seconds": 0.0,
                      "rate_limited": 0}

    def _throttle(self):
        now = self.clock()
        start = max(now, self._next)
        if start > now:
            self.sleeper(start - now)
        self._next = start + self.min_interval

    def _wait(self, seconds, why):
        seconds = max(0.0, float(seconds))
        self.stats["waits"] += 1
        self.stats["waited_seconds"] += seconds
        if self.on_wait:
            self.on_wait("%s Waiting %.0f seconds, then carrying on. "
                         "Everything downloaded so far is saved."
                         % (why, seconds))
        self.sleeper(seconds)

    def __call__(self, url):
        host = urllib.parse.urlparse(url).netloc
        with self._lock:
            attempt = 0
            while True:
                self._throttle()
                self.stats["requests"][host] = \
                    self.stats["requests"].get(host, 0) + 1
                try:
                    return self.getter(url)
                except urllib.error.HTTPError as e:
                    if e.code == 429:
                        self.stats["rate_limited"] += 1
                    retryable = e.code == 429 or e.code >= 500
                    if not retryable or attempt >= self.max_retries:
                        if e.code == 429:
                            raise PublicDataError(
                                "The public feed asked us to slow down "
                                "(429) and is still not answering. "
                                "Everything downloaded so far is saved. "
                                "Wait a minute, then press the same "
                                "button again and it resumes where it "
                                "left off.") from e
                        raise
                    asked = None
                    if e.headers:
                        asked = fnum(e.headers.get("Retry-After"))
                    backoff = min(60, 2 ** (attempt + 1))
                    self._wait(max(asked or 0, backoff) if e.code == 429
                               else backoff,
                               "The public feed asked us to slow down "
                               "(429)." if e.code == 429 else
                               "The public feed had a problem (%d)."
                               % e.code)
                    attempt += 1
                except (urllib.error.URLError, TimeoutError, OSError) as e:
                    if attempt >= self.max_retries:
                        raise PublicDataError(
                            "The public feed could not be reached (%s). "
                            "Check the internet, then press the same "
                            "button again. Everything downloaded so far "
                            "is saved and it resumes where it left off."
                            % e) from e
                    self._wait(min(60, 2 ** (attempt + 1)),
                               "The public feed did not answer.")
                    attempt += 1


@dataclass
class FeedReading:
    name: str
    price: float = None
    source_ts: float = None
    fetched_ts: float = None
    error: str = ""

    @property
    def ok(self):
        return self.price is not None and not self.error

    def age(self, now=None):
        now = time.time() if now is None else now
        ref = self.source_ts or self.fetched_ts
        return None if ref is None else max(0.0, now - ref)


def parse_feed(name, data, fetched_ts):
    if name == "Coinbase":
        return FeedReading(name, fnum(data.get("price")),
                           parse_iso(data.get("time")), fetched_ts)
    if name == "Kraken":
        if data.get("error"):
            return FeedReading(name, error=str(data["error"]), fetched_ts=fetched_ts)
        pair = (data.get("result") or {}).get("XXBTZUSD") or {}
        c = pair.get("c") or [None]
        # Kraken's public ticker carries no timestamp; fetch time is
        # the honest freshness reference.
        return FeedReading(name, fnum(c[0]), None, fetched_ts)
    if name == "Bitstamp":
        return FeedReading(name, fnum(data.get("last")),
                           fnum(data.get("timestamp")), fetched_ts)
    raise ValueError("unknown feed " + name)


def fetch_feeds(getter=http_get_json, now=None):
    now = time.time() if now is None else now
    out = []
    for name, url in FEED_URLS.items():
        try:
            reading = parse_feed(name, getter(url), now)
            if reading.price is None and not reading.error:
                reading.error = "no price in the reply"
        except Exception as e:  # one feed down must never stop the rest
            reading = FeedReading(name, fetched_ts=now,
                                  error="%s: %s" % (type(e).__name__, e))
        out.append(reading)
    return out


class PublicMarkets:
    """Public, read-only endpoints. No credentials exist to pass.

    One paced getter is shared by the settled pages, the candle
    history and the BTC closes, so the whole app stays under two
    public market requests a second however it is used.
    """

    def __init__(self, getter=None):
        self.getter = RateLimitedGetter() if getter is None else getter

    def markets(self, status, limit=100, cursor="", min_close_ts=None):
        q = {"series_ticker": SERIES, "status": status, "limit": limit}
        if cursor:
            q["cursor"] = cursor
        if min_close_ts is not None:
            q["min_close_ts"] = int(min_close_ts)
        return self.getter(KALSHI_BASE + "/markets?" + urllib.parse.urlencode(q))

    def open_market(self, now=None):
        now = time.time() if now is None else now
        rows = self.markets("open", limit=10).get("markets") or []
        live = [m for m in rows if (parse_iso(m.get("close_time")) or 0) > now]
        live.sort(key=lambda m: parse_iso(m.get("close_time")) or 0)
        # Rollover can briefly list only the window that just ended.
        # No live window, no snapshot; the next poll picks it up.
        return live[0] if live else None

    def orderbook(self, ticker, depth=ORDERBOOK_DEPTH):
        """Current public book: real Yes and No bid levels with the
        contract quantity at each price. Current only; the feed does
        not serve past books, so history never invents depth."""
        return self.getter(
            KALSHI_BASE + "/markets/%s/orderbook?depth=%d"
            % (urllib.parse.quote(ticker, safe=""), int(depth)))

    def settled_pages(self, limit=200, max_windows=None, min_close_ts=None):
        """Settled windows, newest first, paced by the shared getter.
        Only as many pages as the amount asked for needs."""
        cursor, seen = "", 0
        while True:
            want = limit if max_windows is None else min(limit, max_windows - seen)
            if want <= 0:
                return
            data = self.markets("settled", limit=want, cursor=cursor,
                                min_close_ts=min_close_ts)
            rows = data.get("markets") or []
            older = False
            if min_close_ts is not None:
                kept = []
                for m in rows:
                    close = parse_iso(m.get("close_time"))
                    if close is not None and close < min_close_ts:
                        older = True
                    else:
                        kept.append(m)
                rows = kept
            if max_windows is not None:
                rows = rows[:max_windows - seen]
            seen += len(rows)
            yield rows
            cursor = data.get("cursor") or ""
            if older or not cursor or not rows:
                return
            if max_windows is not None and seen >= max_windows:
                return

    def candlesticks(self, ticker, open_ts, close_ts):
        """Real 1-minute in-window prices for one settled window.

        The live endpoint first; old markets move behind a historical
        cutoff, so an empty or missing live answer falls back to the
        historical endpoint. Returns (candles, where they came from).
        """
        q = urllib.parse.urlencode(
            {"start_ts": int(open_ts), "end_ts": int(close_ts),
             "period_interval": 1})
        paths = ("/series/%s/markets/%s/candlesticks?" % (SERIES, ticker),
                 "/historical/markets/%s/candlesticks?" % ticker)
        for i, path in enumerate(paths):
            try:
                data = self.getter(KALSHI_BASE + path + q)
            except urllib.error.HTTPError as e:
                if e.code == 404 and i == 0:
                    continue
                raise
            candles = (data or {}).get("candlesticks") or []
            if candles:
                return candles, "historical" if i else "live"
        return [], "none"

    def candlesticks_batch(self, windows):
        """Many windows in one request, the polite way.

        The feed allows 100 tickers but at most 10,000 candle periods
        a request, counting the whole time span for every ticker, so
        the caller keeps batches near 20 contiguous 15-minute
        windows. A week of history is then dozens of requests, not
        hundreds. Windows missing from the answer fall back to the
        one-window and historical endpoints.
        """
        q = urllib.parse.urlencode({
            "market_tickers": ",".join(w["ticker"] for w in windows),
            "start_ts": int(min(w["open_ts"] for w in windows)),
            "end_ts": int(max(w["close_ts"] for w in windows)),
            "period_interval": 1})
        data = self.getter(KALSHI_BASE + "/markets/candlesticks?" + q)
        return {m.get("market_ticker"): m.get("candlesticks") or []
                for m in (data or {}).get("markets") or []}

    def coinbase_closes(self, start_ts, end_ts, progress=None):
        """BTC 1-minute closes, keyed by the minute they close.

        The feed stamps each candle with the minute it starts, so a
        candle stamped T closed at T+60. That is the close that lines
        up with a window price stamped at its end. Chunks stay well
        inside the feed's per-request candle cap.
        """
        closes, at = {}, int(start_ts)
        while at < int(end_ts):
            chunk_end = min(at + 240 * 60, int(end_ts))
            q = urllib.parse.urlencode(
                {"granularity": 60, "start": iso(at), "end": iso(chunk_end)})
            rows = self.getter(
                "https://api.exchange.coinbase.com/products/BTC-USD/"
                "candles?" + q)
            for row in rows or []:
                # [start, low, high, open, close, volume]
                if len(row) >= 5 and fnum(row[4]):
                    closes[int(row[0]) + 60] = float(row[4])
            at = chunk_end
            if progress:
                progress(len(closes))
        return closes


KalshiPublic = PublicMarkets

def market_row(m, source):
    return {
        "ticker": m.get("ticker"), "event_ticker": m.get("event_ticker"),
        "open_ts": parse_iso(m.get("open_time")),
        "close_ts": parse_iso(m.get("close_time")),
        "target": fnum(m.get("floor_strike")), "status": m.get("status") or "",
        "result": m.get("result") or "",
        "expiration_value": fnum(m.get("expiration_value")),
        "settlement_ts": parse_iso(m.get("settlement_ts")),
        "volume": fnum(m.get("volume_fp")), "source": source,
    }


def taker_fee(contracts, price, multiplier=1.0):
    """Verified Kalshi fee schedule, effective July 7, 2026:
    round up(0.07 x C x P x (1-P)), where round up means fee plus
    position cost is rounded up to a centicent ($0.0001). The live
    series record showed quadratic, multiplier 1. Paper math; real
    account balance rounding can differ by a cent."""
    if contracts <= 0 or price is None or not (0 < price < 1):
        return 0.0
    cost = contracts * price
    raw = multiplier * 0.07 * contracts * price * (1 - price)
    total = math.ceil((cost + raw) * 10000 - 1e-9) / 10000.0
    return round(total - cost, 6)


def parse_orderbook(data):
    """Verified public shape (2026-12-14): orderbook_fp with
    yes_dollars / no_dollars, each [price, quantity] string pairs.
    Bad levels are dropped, never repaired or invented."""
    book = (data or {}).get("orderbook_fp") or {}
    out = {}
    for side in ("yes", "no"):
        levels = []
        for row in book.get(side + "_dollars") or []:
            if len(row) < 2:
                continue
            price, qty = fnum(row[0]), fnum(row[1])
            if price is not None and qty and 0 < price < 1 and qty > 0:
                levels.append([round(price, 4), qty])
        out[side] = sorted(levels)
    return out


def book_asks(book, side):
    """Asks for one side from the other side's real bids: a No bid
    at p is a Yes ask at 1-p, same quantity, and the reverse.
    Cheapest ask first."""
    opposite = book.get("no" if side == "yes" else "yes") or []
    return [[round(1 - p, 4), q] for p, q in reversed(opposite)
            if 0 < 1 - p < 1 and q > 0]


def walk_book(asks, requested, passes, available=None):
    """Immediate-or-cancel fake buy against recorded levels.

    Only levels whose price still passes are taken, only the
    quantity really there, and only what the paper money covers.
    The published taker fee is applied to each level separately
    and summed, so its centicent rounding is never hidden by
    averaging first. The remainder is cancelled, not chased.
    """
    levels, filled, cost, fee = [], 0.0, 0.0, 0.0
    money = None if available is None else max(0.0, float(available))
    for price, qty in asks:
        if filled >= requested - 1e-12:
            break
        if not passes(price):
            break  # asks rise; nothing later can pass a price bar
        take = min(float(qty), requested - filled)
        if money is not None:
            each = price + 0.07 * price * (1 - price)
            take = min(take, money / each if each else 0.0)
            while take > 1e-9 and take * price + taker_fee(take, price) > money + 1e-9:
                take = max(0.0, take - 0.0001)
        if take <= 1e-9:
            continue
        level_fee = taker_fee(take, price)
        levels.append({"price": price, "contracts": round(take, 6),
                       "fee": level_fee})
        filled += take; cost += take * price; fee += level_fee
        if money is not None:
            money -= take * price + level_fee
    return {"filled": round(filled, 6), "levels": levels,
            "avg_price": round(cost / filled, 6) if filled else None,
            "worst_price": levels[-1]["price"] if levels else None,
            "fee": round(fee, 6)}


def realized_vol(snapshots, minimum_returns=10):
    """Measured from recorded snapshots only; gaps over 5 minutes
    are dropped, never bridged."""
    rows = [s for s in snapshots if s.get("standin")]
    scaled = []
    for a, b in zip(rows, rows[1:]):
        dt = b["ts"] - a["ts"]
        if 0 < dt <= 300:
            scaled.append(math.log(b["standin"] / a["standin"]) / math.sqrt(dt))
    if len(scaled) < minimum_returns:
        return None, len(scaled)
    return statistics.pstdev(scaled), len(scaled)


def fair_probability(standin, target, seconds_left, vol):
    """z = ln(stand-in/target) / (volatility x sqrt(seconds left));
    fair chance of Up is the normal curve up to z. No drift.
    Settlement is a 60-second average of the official index, not
    one spot print, and the stand-in is not that index."""
    if not standin or not target or not vol or not seconds_left or seconds_left <= 0:
        return None
    z = math.log(standin / target) / (vol * math.sqrt(seconds_left))
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


@dataclass
class PollResult:
    ts: float
    readings: list = field(default_factory=list)
    standin: float = None
    market: dict = None
    snapshot: dict = None
    settled_seen: int = 0
    graded: int = 0
    errors: list = field(default_factory=list)
    paper: dict = None
    orderbook: dict = None
    executions: list = field(default_factory=list)

    @property
    def ok(self):
        return self.market is not None and self.standin is not None


class TradingHive:
    def __init__(self, farm, client=None, feed_getter=http_get_json):
        self.farm = farm
        self.client = client or KalshiPublic()
        self.feed_getter = feed_getter
        with farm.lock:
            farm.db.executescript(SCHEMA)
            # Farms made before history existed gain the source column:
            # everything already recorded live stays marked live.
            cols = [r[1] for r in farm.db.execute(
                "PRAGMA table_info(kalshi_snapshots)")]
            if "source" not in cols:
                farm.db.execute(
                    "ALTER TABLE kalshi_snapshots ADD COLUMN source "
                    "TEXT DEFAULT 'live'")
            farm.db.execute(
                "UPDATE kalshi_snapshots SET source='live' "
                "WHERE source IS NULL OR source=''")
            farm.db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS kalshi_snap_historical "
                "ON kalshi_snapshots(ticker, ts) WHERE source='historical'")
            farm.db.commit()
        self._evidence_cache = None
        self.memory = Path(farm.data_dir) / "memory"
        self._ensure_memory()

    # -- record ----------------------------------------------------------
    def upsert_window(self, row, commit=True):
        if not row.get("ticker"):
            return False
        old = self.farm.one("SELECT * FROM kalshi_windows WHERE ticker=?",
                            (row["ticker"],))
        if old:
            merged = dict(old)
            for k, v in row.items():
                if v not in (None, ""):
                    merged[k] = v
            if old["source"] == "recorded":
                merged["source"] = "recorded"
            row = merged
        cols = ["ticker", "event_ticker", "open_ts", "close_ts", "target",
                "status", "result", "expiration_value", "settlement_ts",
                "volume", "source"]
        with self.farm.lock:
            self.farm.db.execute(
                "INSERT OR REPLACE INTO kalshi_windows(%s) VALUES(%s)"
                % (",".join(cols), ",".join("?" * len(cols))),
                [row.get(c) for c in cols])
            if commit:
                self.farm.db.commit()
        return True

    def windows(self, settled_only=False, limit=None, newest_first=True):
        q = "SELECT * FROM kalshi_windows"
        if settled_only:
            q += " WHERE result IN ('yes','no')"
        q += " ORDER BY close_ts " + ("DESC" if newest_first else "ASC")
        if limit:
            q += " LIMIT %d" % int(limit)
        return self.farm.q(q)

    def window(self, ticker):
        return self.farm.one("SELECT * FROM kalshi_windows WHERE ticker=?",
                             (ticker,))

    def snapshots(self, ticker=None, since=None, until=None, source=None):
        q, args = "SELECT * FROM kalshi_snapshots WHERE 1=1", []
        if ticker:
            q += " AND ticker=?"; args.append(ticker)
        if source:
            q += " AND source=?"; args.append(source)
        if since is not None:
            q += " AND ts>=?"; args.append(since)
        if until is not None:
            q += " AND ts<=?"; args.append(until)
        return self.farm.q(q + " ORDER BY ts", args)

    def latest_snapshot(self, source="live"):
        # Live by default, on purpose: a downloaded historical price
        # must never be shown or traded as if it were live.
        return self.farm.one(
            "SELECT * FROM kalshi_snapshots WHERE source=? "
            "ORDER BY ts DESC, id DESC LIMIT 1", (source,))

    def counts(self):
        one = lambda q: self.farm.one(q)["c"]
        return {
            "windows": one("SELECT COUNT(*) c FROM kalshi_windows"),
            "settled": one("SELECT COUNT(*) c FROM kalshi_windows "
                           "WHERE result IN ('yes','no')"),
            "snapshots": one("SELECT COUNT(*) c FROM kalshi_snapshots"),
            "recorded": one("SELECT COUNT(DISTINCT ticker) c "
                            "FROM kalshi_snapshots WHERE source='live'"),
            "live_snapshots": one("SELECT COUNT(*) c FROM kalshi_snapshots "
                                  "WHERE source='live'"),
            "historical_windows": one(
                "SELECT COUNT(DISTINCT ticker) c FROM kalshi_snapshots "
                "WHERE source='historical'"),
            "historical_snapshots": one(
                "SELECT COUNT(*) c FROM kalshi_snapshots "
                "WHERE source='historical'"),
            "paper": one("SELECT COUNT(*) c FROM kalshi_paper"),
            "orderbooks": one("SELECT COUNT(*) c FROM kalshi_orderbooks"),
        }

    def paper_trades(self):
        return self.farm.q("SELECT * FROM kalshi_paper WHERE book=? "
                           "ORDER BY entry_ts DESC, id DESC", (BOOK,))

    def paper_orders(self, state=None):
        q, args = "SELECT * FROM kalshi_paper_orders WHERE book=?", [BOOK]
        if state:
            q += " AND state=?"; args.append(state)
        return self.farm.q(q + " ORDER BY decision_ts, id", args)

    def orderbooks(self, ticker=None):
        rows = self.farm.q(
            "SELECT * FROM kalshi_orderbooks"
            + (" WHERE ticker=?" if ticker else "")
            + " ORDER BY receipt_ts, id", [ticker] if ticker else [])
        for r in rows:
            r["yes"] = json.loads(r["yes_bids_json"] or "[]")
            r["no"] = json.loads(r["no_bids_json"] or "[]")
        return rows

    def audit(self, kind, reason, payload=None, ts=None, book=BOOK):
        ts = time.time() if ts is None else ts
        prev = self.farm.one("SELECT hash FROM trading_audit "
                             "ORDER BY id DESC LIMIT 1")
        prev_hash = prev["hash"] if prev else ""
        body = json.dumps(payload or {}, sort_keys=True, default=str)
        digest = hashlib.sha256(
            ("%s|%s|%s|%s|%s|%s" % (prev_hash, ts, book, kind, reason, body)).encode()
        ).hexdigest()
        return self.farm.ex(
            "INSERT INTO trading_audit(ts,book,kind,reason,payload,"
            "prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
            (ts, book, kind, reason, body, prev_hash, digest))

    def audit_rows(self, limit=200):
        return self.farm.q("SELECT * FROM trading_audit ORDER BY id DESC "
                           "LIMIT %d" % int(limit))

    # -- Joshua's numbers --------------------------------------------------
    def settings(self):
        out = {}
        for key in SETTING_FIELDS:
            out[key] = fnum(self.farm.get_setting("trading_" + key, ""))
        return out

    def save_settings(self, values):
        saved = {}
        for key, value in values.items():
            if key not in SETTING_FIELDS:
                continue
            text = str(value).strip()
            if text == "":
                self.farm.set_setting("trading_" + key, "")
                continue
            number = float(text)  # plain ValueError is caught by the GUI
            if key in ("paper_money", "contracts", "daily_loss") and number <= 0:
                raise ValueError(SETTING_FIELDS[key] + " must be above zero.")
            if key == "vault_pct" and not (0 <= number <= 100):
                raise ValueError("Vault percent must be from 0 to 100.")
            if key == "min_edge_pct" and number < 0:
                raise ValueError("Smallest edge cannot be below zero.")
            if key == "entry_minutes_left" and (
                    number != int(number) or not 1 <= number <= 14):
                raise ValueError(
                    "Entry timing must be a whole number of minutes "
                    "left, from 1 to 14, because the saved prices are "
                    "one a minute. Example: 7 decides with 7 minutes "
                    "left in the window.")
            self.farm.set_setting("trading_" + key, text)
            saved[key] = number
        if saved:
            self.audit("settings", "Joshua typed paper numbers: "
                       + ", ".join("%s=%s" % kv for kv in sorted(saved.items())),
                       saved)
        return self.settings()

    def missing(self, auto=False):
        s = self.settings()
        needed = ["paper_money", "contracts", "daily_loss", "vault_pct"]
        if auto:
            needed += ["min_edge_pct", "entry_minutes_left"]
        return [SETTING_FIELDS[k] for k in needed if s[k] is None]

    def balance(self):
        s = self.settings()
        trades = self.paper_trades()
        settled = [t for t in trades if t["state"] != "open"]
        open_rows = [t for t in trades if t["state"] == "open"]
        pnl = sum(t["pnl"] or 0 for t in settled)
        vault = sum(t["vault"] or 0 for t in settled)
        committed = sum(t["contracts"] * t["entry_price"] + (t["entry_fee"] or 0)
                        for t in open_rows)
        starting = s["paper_money"]
        return {"starting": starting, "pnl": round(pnl, 6),
                "vault": round(vault, 6), "committed": round(committed, 6),
                "available": None if starting is None else
                round(starting + pnl - vault - committed, 6),
                "fees": round(sum((t["entry_fee"] or 0) + (t["exit_fee"] or 0)
                                  for t in trades), 6)}

    # -- real book, fake order ---------------------------------------------
    def _record_orderbook(self, ticker):
        data = self.client.orderbook(ticker)
        receipt = time.time()  # when it arrived, not when the poll began
        book = parse_orderbook(data)
        book_id = self.farm.ex(
            "INSERT INTO kalshi_orderbooks(ticker,receipt_ts,depth,"
            "yes_bids_json,no_bids_json) VALUES(?,?,?,?,?)",
            (ticker, receipt, ORDERBOOK_DEPTH,
             json.dumps(book["yes"], separators=(",", ":")),
             json.dumps(book["no"], separators=(",", ":"))))
        return {"id": book_id, "ticker": ticker, "receipt_ts": receipt,
                "depth": ORDERBOOK_DEPTH, **book}

    def _finish_order(self, order, state, reason, ts, book=None,
                      fill=None, trade_id=None):
        fill = fill or {"filled": 0.0, "levels": [], "avg_price": None,
                        "worst_price": None, "fee": 0.0}
        self.farm.ex(
            "UPDATE kalshi_paper_orders SET state=?,execution_ts=?,"
            "orderbook_id=?,filled=?,avg_price=?,worst_price=?,fee=?,"
            "levels_json=?,outcome_reason=?,trade_id=? WHERE id=?",
            (state, ts, book["id"] if book else None, fill["filled"],
             fill["avg_price"], fill["worst_price"], fill["fee"],
             json.dumps(fill["levels"]), reason, trade_id, order["id"]))
        self.audit("paper_fill" if fill["filled"] else "paper_no_fill",
                   reason, {"order": order["id"], "trade": trade_id,
                            "filled": fill["filled"],
                            "levels": fill["levels"]}, ts=ts)
        self._transcript(reason)
        return {"ok": bool(fill["filled"]), "reason": reason,
                "order_id": order["id"], "trade_id": trade_id,
                "filled": fill["filled"], "state": state}

    def _execute_order(self, order, book, now):
        window = self.window(order["ticker"]) or {}
        ts = book["receipt_ts"] if book else now
        if self.farm.get_setting("trading_stopped") == "1":
            return self._finish_order(
                order, "no_fill", "Paper order not filled: new paper "
                "trades are stopped by you. Remainder cancelled.", ts, book)
        if not window.get("close_ts") or window["close_ts"] <= ts:
            return self._finish_order(
                order, "no_fill", "Paper order not filled: the window "
                "was closed at the next check. Remainder cancelled.", ts, book)
        if book is None:
            return self._finish_order(
                order, "no_fill", "Paper order not filled: no order "
                "book arrived at the next check. Remainder cancelled.", ts)
        if now - book["receipt_ts"] > BOOK_STALE_SECONDS:
            return self._finish_order(
                order, "no_fill", "Paper order not filled: the order "
                "book was stale. Remainder cancelled.", ts, book)
        s = self.settings()
        day = datetime.fromtimestamp(ts).date()
        today = sum(t["pnl"] or 0 for t in self.paper_trades()
                    if t["state"] != "open" and t["exit_ts"]
                    and datetime.fromtimestamp(t["exit_ts"]).date() == day)
        if s["daily_loss"] is not None and today <= -s["daily_loss"]:
            return self._finish_order(
                order, "no_fill", "Paper order not filled: the daily "
                "paper loss limit was hit. Remainder cancelled.", ts, book)
        requested = float(order["requested"])
        if order["min_edge"] is not None and order["model_prob"] is not None:
            # The rule's own bar, judged at each real level. No chasing
            # past a price that no longer clears it after fees.
            passes = lambda p: (order["model_prob"] - p
                                - taker_fee(requested, p) / requested
                                >= order["min_edge"] - 1e-12)
        else:
            # Your button: the asking price you saw is the limit.
            passes = lambda p: p <= order["decision_ask"] + 1e-12
        asks = book_asks(book, order["side"])
        fill = walk_book(asks, requested, passes,
                         self.balance()["available"])
        if not fill["filled"]:
            why = ("the book had no %s contracts" % order["side"].title()
                   if not asks else
                   "no contracts were left at a price that still passed")
            return self._finish_order(
                order, "no_fill", "Paper order not filled: %s at the "
                "next check. Remainder cancelled." % why, ts, book, fill)
        trade_id = self.farm.ex(
            "INSERT INTO kalshi_paper(book,ticker,side,contracts,entry_ts,"
            "entry_price,entry_fee,model_prob,edge,reason,state) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,'open')",
            (BOOK, order["ticker"], order["side"], fill["filled"], ts,
             fill["avg_price"], fill["fee"], order["model_prob"],
             order["edge"], order["reason"]))
        partial = fill["filled"] < requested - 1e-9
        text = ("Paper %s %s: %g of %g contracts at %.2f cents average "
                "(worst %.2f), fee $%.4f, from the real order book at "
                "the next check.%s Local row only; no real order exists."
                % (order["side"].title(),
                   "partly filled" if partial else "filled",
                   fill["filled"], requested, fill["avg_price"] * 100,
                   fill["worst_price"] * 100, fill["fee"],
                   " The rest was not there at a price that still "
                   "passed, so it was cancelled." if partial else ""))
        return self._finish_order(
            order, "partial" if partial else "filled", text, ts, book,
            fill, trade_id)

    def _execute_pending(self, book, now, ticker=None):
        out = []
        for order in self.paper_orders(state="pending"):
            if book and order["ticker"] == book["ticker"]:
                if order["decision_ts"] < book["receipt_ts"]:
                    out.append(self._execute_order(order, book, now))
            elif ticker and order["ticker"] == ticker:
                out.append(self._execute_order(order, None, now))
            else:
                w = self.window(order["ticker"]) or {}
                if w.get("close_ts") and w["close_ts"] <= now:
                    out.append(self._execute_order(order, None, now))
        return out

    # -- Eyes --------------------------------------------------------------
    def poll_once(self, now=None, refresh_settled=True):
        now = time.time() if now is None else now
        result = PollResult(ts=now)
        result.readings = fetch_feeds(self.feed_getter, now=now)
        prices = [r.price for r in result.readings if r.ok]
        result.standin = statistics.median(prices) if prices else None
        result.errors += ["%s feed: %s" % (r.name, r.error)
                          for r in result.readings if r.error]
        try:
            market = self.client.open_market(now=now)
        except Exception as e:
            market = None
            result.errors.append("Market feed: %s: %s" % (type(e).__name__, e))
        if market:
            row = market_row(market, "recorded")
            self.upsert_window(row)
            result.market = self.window(row["ticker"]) or row
            by = {r.name: r for r in result.readings}
            snap = {
                "ticker": row["ticker"], "ts": now, "standin": result.standin,
                "coinbase": by["Coinbase"].price, "kraken": by["Kraken"].price,
                "bitstamp": by["Bitstamp"].price,
                "feeds_json": json.dumps([{
                    "name": r.name, "price": r.price, "source_ts": r.source_ts,
                    "fetched_ts": r.fetched_ts, "error": r.error}
                    for r in result.readings]),
                "yes_bid": fnum(market.get("yes_bid_dollars")),
                "yes_ask": fnum(market.get("yes_ask_dollars")),
                "no_bid": fnum(market.get("no_bid_dollars")),
                "no_ask": fnum(market.get("no_ask_dollars")),
                "last_price": fnum(market.get("last_price_dollars")),
                "seconds_left": (row["close_ts"] - now) if row["close_ts"] else None,
                "source": "live",
            }
            cols = list(snap)
            snap["id"] = self.farm.ex(
                "INSERT INTO kalshi_snapshots(%s) VALUES(%s)"
                % (",".join(cols), ",".join("?" * len(cols))),
                [snap[c] for c in cols])
            result.snapshot = snap
            try:
                result.orderbook = self._record_orderbook(row["ticker"])
            except Exception as e:
                result.errors.append("Order book: %s: %s"
                                     % (type(e).__name__, e))
            # Orders decided before this check meet this fresh book,
            # before any new decision below. That is the whole point:
            # no instant fill at the price that made the decision.
            at = max(now, result.orderbook["receipt_ts"]) \
                if result.orderbook else now
            result.executions = self._execute_pending(
                result.orderbook, at, ticker=row["ticker"])
        elif not result.errors:
            result.errors.append("Market feed returned no open 15-minute window")
        if not market:
            result.executions = self._execute_pending(None, now)
        if refresh_settled:
            try:
                rows = self.client.markets("settled", limit=12).get("markets") or []
                for m in rows:
                    self.upsert_window(market_row(m, "backfilled"))
                result.settled_seen = len(rows)
            except Exception as e:
                result.errors.append("Settlement check: %s: %s"
                                     % (type(e).__name__, e))
        result.graded = self.grade(now=now)
        # The edge rule, only if it was switched on and a setup is
        # picked. It waits for the setup's own entry timing, the same
        # minutes-left the backtest judged, then decides once per
        # window on the first poll at or after that moment. The
        # fake order then waits for the next check's real order book.
        timing = self.settings()["entry_minutes_left"]
        left = result.snapshot.get("seconds_left") if result.snapshot else None
        if (result.snapshot and timing is not None and left is not None
                and 0 < left <= timing * 60
                and self.farm.get_setting("trading_auto") == "1"
                and self.farm.get_setting("trading_last_rule_window")
                != result.market["ticker"]):
            if self.model_view(result.snapshot, result.market).get("prob") is not None:
                self.farm.set_setting("trading_last_rule_window",
                                      result.market["ticker"])
                result.paper = self.run_edge_rule(now=now)
        return result

    def backfill(self, progress=None, max_windows=None, since=None):
        """The settled-windows step of a history download.

        Paced pages, only the amount asked for. On its own this is
        targets and results; download_history adds the real
        in-window prices, and that is what every button runs.
        """
        total = pages = 0
        earliest = latest = None
        tickers = []
        for rows in self.client.settled_pages(max_windows=max_windows,
                                              min_close_ts=since):
            pages += 1
            for m in rows:
                row = market_row(m, "backfilled")
                if since is not None and (row["close_ts"] or 0) < since:
                    continue
                if max_windows is not None and total >= max_windows:
                    break
                if self.upsert_window(row, commit=False):
                    total += 1
                    tickers.append(row["ticker"])
                    c = row["close_ts"]
                    if c:
                        earliest = c if earliest is None else min(earliest, c)
                        latest = c if latest is None else max(latest, c)
            with self.farm.lock:
                self.farm.db.commit()
            if progress:
                progress("Step 1 of 3: %d settled windows found so far. "
                         "A window is one 15-minute Up or Down market."
                         % total, None, None)
        self.audit("backfill", "Downloaded %d settled windows in %d pages."
                   % (total, pages))
        self.grade()
        return {"windows": total, "pages": pages, "tickers": tickers,
                "earliest": earliest, "latest": latest}

    def _historical_rows(self, window, candles, btc_closes):
        """Candle closes become snapshots. Nothing is invented.

        A candle's Yes bid and ask closes are stamped at its end, the
        No side is their complement (checked live: Yes ask 65c with
        No bid 35c), and the BTC price is the Coinbase 1-minute close
        for that same minute. Degenerate 0 or 1 quotes, crossed
        quotes and minutes with no BTC close are skipped and counted.
        """
        rows, skipped = [], {"degenerate": 0, "no_btc": 0}
        seen = set()
        for candle in sorted(candles, key=lambda c: c.get("end_period_ts") or 0):
            ts = fnum(candle.get("end_period_ts"))
            if ts is None or ts in seen:
                continue
            seen.add(ts)
            if not (window["open_ts"] < ts <= window["close_ts"]):
                continue
            yes_bid = fnum((candle.get("yes_bid") or {}).get("close_dollars"))
            yes_ask = fnum((candle.get("yes_ask") or {}).get("close_dollars"))
            if (yes_bid is None or yes_ask is None
                    or not 0 < yes_bid < 1 or not 0 < yes_ask < 1
                    or yes_bid > yes_ask):
                skipped["degenerate"] += 1
                continue
            btc = btc_closes.get(int(ts))
            if not btc:
                skipped["no_btc"] += 1
                continue
            last = fnum((candle.get("price") or {}).get("close_dollars"))
            rows.append({
                "ticker": window["ticker"], "ts": ts, "standin": btc,
                "coinbase": btc, "kraken": None, "bitstamp": None,
                "feeds_json": json.dumps([{
                    "name": "Coinbase historical", "price": btc,
                    "source_ts": ts, "fetched_ts": time.time(),
                    "error": ""}]),
                "yes_bid": yes_bid, "yes_ask": yes_ask,
                "no_bid": round(1 - yes_ask, 4),
                "no_ask": round(1 - yes_bid, 4),
                "last_price": last if last is not None and 0 < last < 1 else None,
                "seconds_left": window["close_ts"] - ts,
                "source": "historical"})
        return rows, skipped

    def download_history(self, days=None, windows=None, progress=None,
                         now=None):
        """History that works on day one, and resumes.

        Settled windows plus their real 1-minute in-window Yes and No
        prices, lined up with Coinbase BTC 1-minute closes. The BTC
        price here is a historical stand-in from one feed; live
        recording uses the median of three feeds, and settlement is
        the official 60-second average either way.

        A window that already has historical prices is never
        downloaded again, each window is saved whole before the next
        is asked for, and a feed problem stops the download with a
        plain resume message instead of losing the work.
        """
        now = time.time() if now is None else now
        if (days is None) == (windows is None):
            raise ValueError("Pick one amount: days of history, or a "
                             "number of windows.")
        if days is not None and (fnum(days) is None or float(days) <= 0):
            raise ValueError("Days must be a number above zero. "
                             "Example: 3 gets about 288 windows.")
        if windows is not None and (fnum(windows) is None
                                    or int(windows) <= 0):
            raise ValueError("Windows must be a whole number above zero.")
        started = time.monotonic()
        getter = getattr(self.client, "getter", None)
        before = json.loads(json.dumps(getter.stats)) \
            if isinstance(getter, RateLimitedGetter) else None
        result = {"settled": 0, "pages": 0, "asked_windows": 0,
                  "already_had": 0, "downloaded_windows": 0,
                  "snapshots": 0, "empty_windows": 0,
                  "historical_endpoint": 0, "degenerate": 0, "no_btc": 0,
                  "error": "", "days": days, "windows_asked": windows}

        def say(text, done=None, total=None):
            if progress:
                progress(text, done, total)

        old_on_wait = getattr(getter, "on_wait", None)
        if isinstance(getter, RateLimitedGetter):
            getter.on_wait = lambda text: say(text)
        try:
            since = now - float(days) * 86400 if days is not None else None
            settled = self.backfill(
                progress=say,
                max_windows=int(windows) if windows is not None else None,
                since=since)
            result["settled"], result["pages"] = (settled["windows"],
                                                  settled["pages"])
            targets = [self.window(t) for t in settled["tickers"]]
            targets = [w for w in targets if w and w["result"] in ("yes", "no")
                       and w["open_ts"] and w["close_ts"]]
            targets.sort(key=lambda w: w["close_ts"])
            result["asked_windows"] = len(targets)
            have = {r["ticker"] for r in self.farm.q(
                "SELECT DISTINCT ticker FROM kalshi_snapshots "
                "WHERE source='historical'")}
            missing = [w for w in targets if w["ticker"] not in have]
            result["already_had"] = len(targets) - len(missing)
            if not missing:
                say("Done. Every one of the %d windows asked for already "
                    "has its in-window prices, so nothing was downloaded "
                    "again." % len(targets), 1, 1)
                return self._finish_download(result, started, before, say)
            # BTC closes only for the stretches actually missing.
            say("Step 2 of 3: BTC 1-minute closes for %d windows. "
                "%d already saved and skipped."
                % (len(missing), result["already_had"]))
            btc = {}
            groups = [[missing[0]]]
            for w in missing[1:]:
                if w["open_ts"] - groups[-1][-1]["close_ts"] > 3600:
                    groups.append([w])
                else:
                    groups[-1].append(w)
            for group in groups:
                btc.update(self.client.coinbase_closes(
                    group[0]["open_ts"], group[-1]["close_ts"],
                    progress=lambda n: say(
                        "Step 2 of 3: %d BTC 1-minute closes saved in "
                        "memory for this download." % (len(btc) + n))))
            cols = ["ticker", "ts", "standin", "coinbase", "kraken",
                    "bitstamp", "feeds_json", "yes_bid", "yes_ask",
                    "no_bid", "no_ask", "last_price", "seconds_left",
                    "source"]
            # Batches sized to the feed's own period cap, each window
            # still saved whole before the next batch is asked for.
            batches, batch = [], []
            for w in missing:
                trial = batch + [w]
                span = (max(x["close_ts"] for x in trial)
                        - min(x["open_ts"] for x in trial)) / 60.0
                if batch and (len(trial) > 20 or span * len(trial) > 9000):
                    batches.append(batch); batch = [w]
                else:
                    batch = trial
            if batch:
                batches.append(batch)
            result["batches"] = len(batches)
            done = 0
            for batch in batches:
                fetched = self.client.candlesticks_batch(batch) \
                    if hasattr(self.client, "candlesticks_batch") else {}
                for w in batch:
                    candles, where = fetched.get(w["ticker"]) or [], "batch"
                    if not candles:
                        candles, where = self.client.candlesticks(
                            w["ticker"], w["open_ts"], w["close_ts"])
                    if where == "historical":
                        result["historical_endpoint"] += 1
                    rows, skipped = self._historical_rows(w, candles, btc)
                    result["degenerate"] += skipped["degenerate"]
                    result["no_btc"] += skipped["no_btc"]
                    if rows:
                        with self.farm.lock:
                            self.farm.db.executemany(
                                "INSERT OR IGNORE INTO kalshi_snapshots(%s) "
                                "VALUES(%s)" % (",".join(cols),
                                                ",".join("?" * len(cols))),
                                [[r[c] for c in cols] for r in rows])
                            self.farm.db.commit()
                        result["downloaded_windows"] += 1
                        result["snapshots"] += len(rows)
                    else:
                        result["empty_windows"] += 1
                    done += 1
                say("Step 3 of 3: in-window prices, %d of %d windows. "
                    "Batched and paced under two requests a second on "
                    "purpose; you can leave this running."
                    % (done, len(missing)), done, len(missing))
        except Exception as e:
            # Never die without a resume path: each finished window is
            # already saved whole, and the same button skips them.
            result["error"] = str(e) if isinstance(e, PublicDataError) else (
                "The download stopped (%s: %s). Everything finished is "
                "saved. Press the same button again and it resumes "
                "without re-downloading a window."
                % (type(e).__name__, e))
        finally:
            if isinstance(getter, RateLimitedGetter):
                getter.on_wait = old_on_wait
        return self._finish_download(result, started, before, say)

    def _finish_download(self, result, started, before, say):
        result["seconds"] = round(time.monotonic() - started, 1)
        getter = getattr(self.client, "getter", None)
        result["requests"], result["rate_limited"] = {}, 0
        if before is not None and isinstance(getter, RateLimitedGetter):
            for host, n in getter.stats["requests"].items():
                if n - before["requests"].get(host, 0):
                    result["requests"][host] = n - before["requests"].get(host, 0)
            result["rate_limited"] = (getter.stats["rate_limited"]
                                      - before["rate_limited"])
            result["waited_seconds"] = round(
                getter.stats["waited_seconds"] - before["waited_seconds"], 1)
        self._evidence_cache = None
        counts = self.counts()
        result["historical_windows"] = counts["historical_windows"]
        result["historical_snapshots"] = counts["historical_snapshots"]
        text = result["error"] or (
            "History ready: %d windows now have real 1-minute "
            "in-window prices (%d prices). Next: pick a setup and see "
            "how it would have done, fees counted."
            % (counts["historical_windows"], counts["historical_snapshots"]))
        result["text"] = text
        self.audit("history", text, {k: v for k, v in result.items()
                                     if k != "text"})
        say(text, 1, 1)
        return result

    def scoreboard(self):
        settled = self.windows(settled_only=True)
        up = sum(1 for w in settled if w["result"] == "yes")
        closes = {w["ticker"]: w["close_ts"] for w in settled}
        last = {}
        for snap in self.snapshots():
            c = closes.get(snap["ticker"])
            if snap["standin"] is not None and (c is None or snap["ts"] <= c + 1):
                last[snap["ticker"]] = snap
        checked = agreed = 0
        missed = set()
        for w in settled:
            s = last.get(w["ticker"])
            if not s or w["target"] is None:
                continue
            checked += 1
            if (s["standin"] >= w["target"]) == (w["result"] == "yes"):
                agreed += 1
            else:
                missed.add(w["ticker"])
        return {"windows": len(settled), "up": up, "down": len(settled) - up,
                "up_pct": (100.0 * up / len(settled)) if settled else None,
                "checked": checked, "agreed": agreed, "missed": missed}

    # -- backtest: real history, fees counted, no lookahead ---------------
    def _backtest_data(self):
        windows = [w for w in self.windows(settled_only=True,
                                           newest_first=False)
                   if w["close_ts"] and w["target"]]
        by_ticker, btc = {}, {}
        for snap in self.snapshots(source="historical"):
            by_ticker.setdefault(snap["ticker"], []).append(snap)
            if snap["standin"]:
                btc[snap["ts"]] = snap["standin"]
        windows = [w for w in windows if by_ticker.get(w["ticker"])]
        # Volatility from measured BTC steps only, as prefix sums so a
        # decision can read the 24 hours up to itself and nothing after
        # itself. Gaps over 5 minutes are dropped, never bridged.
        times = sorted(btc)
        ends, sums, squares = [], [0.0], [0.0]
        for a, b in zip(times, times[1:]):
            dt = b - a
            if 0 < dt <= 300:
                r = math.log(btc[b] / btc[a]) / math.sqrt(dt)
                ends.append(b)
                sums.append(sums[-1] + r)
                squares.append(squares[-1] + r * r)
        return {"windows": windows, "snaps": by_ticker, "ends": ends,
                "sums": sums, "squares": squares}

    @staticmethod
    def _vol_at(data, ts):
        """Measured volatility from steps ending at or before ts."""
        hi = bisect.bisect_right(data["ends"], ts)
        lo = bisect.bisect_right(data["ends"], ts - 86400)
        n = hi - lo
        if n < 10:
            return None, n
        total = data["sums"][hi] - data["sums"][lo]
        square = data["squares"][hi] - data["squares"][lo]
        var = max(0.0, square / n - (total / n) ** 2)
        return math.sqrt(var), n

    def _decisions(self, data, cfg):
        """One judgment per window, from the decision minute only.

        The price, the BTC close and the volatility are all at or
        before the decision snapshot. Only the exact decision+60s
        snapshot, before close, is carried along for the price
        screen; it never informs the decision. Past order books do
        not exist here, so this is not fill proof.
        """
        out = []
        minutes = int(cfg["entry_minutes_left"])
        for w in data["windows"]:
            snaps = data["snaps"][w["ticker"]]
            at = w["close_ts"] - minutes * 60
            i = next((j for j, x in enumerate(snaps) if x["ts"] == at), None)
            if i is None:
                continue
            snap = snaps[i]
            vol, n = self._vol_at(data, at)
            prob = fair_probability(snap["standin"], w["target"],
                                    minutes * 60, vol)
            if prob is None:
                continue
            best = None
            for side, chance, ask in (("yes", prob, snap.get("yes_ask")),
                                      ("no", 1 - prob, snap.get("no_ask"))):
                if ask is None or not 0 < ask < 1:
                    continue
                edge = (chance - ask
                        - taker_fee(cfg["contracts"], ask) / cfg["contracts"])
                if best is None or edge > best["edge"]:
                    best = {"side": side, "chance": chance, "ask": ask,
                            "edge": edge}
            if best is None:
                continue
            nxt = next((x for x in snaps if x["ts"] == at + 60), None)
            out.append({"window": w, "decision": snap,
                        "next": nxt if nxt and at + 60 < w["close_ts"] else None,
                        "prob_up": prob, "vol": vol, "vol_steps": n, **best})
        return out

    @staticmethod
    def _simulate(decisions, cfg):
        """Paper money through judged windows, in time order.

        Edge below the bar means sit in cash. A taken trade is priced
        only at the exact decision+60s ask before close, otherwise
        it counts no-fill; it pays the published taker fee, settles
        against the real result, and obeys the same daily loss
        limit, available money and vault sweep as live paper. This
        is a price screen, not fill proof: no past depth is invented.
        Cash is the benchmark: it makes $0.
        """
        trades, skipped = [], {"below_edge": 0, "no_fill": 0,
                               "daily_loss": 0, "not_enough_money": 0}
        pnl = vault = fees = 0.0
        peak = equity = float(cfg["paper_money"])
        drawdown = 0.0
        by_day = {}
        for d in decisions:
            w = d["window"]
            if d["edge"] < cfg["min_edge_pct"] / 100.0:
                skipped["below_edge"] += 1
                continue
            day = datetime.fromtimestamp(w["close_ts"]).date()
            if by_day.get(day, 0.0) <= -cfg["daily_loss"]:
                skipped["daily_loss"] += 1
                continue
            fill = d["next"]
            if fill and (fill["ts"] != d["decision"]["ts"] + 60
                         or fill["ts"] >= w["close_ts"]):
                fill = None
            ask = fill.get("yes_ask" if d["side"] == "yes" else "no_ask") \
                if fill else None
            if ask is None or not 0 < ask < 1:
                skipped["no_fill"] += 1
                continue
            fee = taker_fee(cfg["contracts"], ask)
            if cfg["contracts"] * ask + fee > cfg["paper_money"] + pnl - vault:
                skipped["not_enough_money"] += 1
                continue
            won = w["result"] == d["side"]
            result = round((cfg["contracts"] if won else 0.0)
                           - cfg["contracts"] * ask - fee, 6)
            swept = round(result * cfg["vault_pct"] / 100.0, 6) \
                if result > 0 else 0.0
            pnl += result; vault += swept; fees += fee
            by_day[day] = by_day.get(day, 0.0) + result
            equity = cfg["paper_money"] + pnl
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
            trades.append({
                "ticker": w["ticker"], "close_ts": w["close_ts"],
                "decision_ts": d["decision"]["ts"], "fill_ts": fill["ts"],
                "side": d["side"], "chance": d["chance"], "edge": d["edge"],
                "decision_ask": d["ask"], "fill_price": ask, "fee": fee,
                "result": w["result"], "won": won, "pnl": result,
                "vault": swept})
        wins = sum(1 for t in trades if t["won"])
        return {"windows": len(decisions), "trades": trades,
                "trade_count": len(trades), "wins": wins,
                "win_pct": 100.0 * wins / len(trades) if trades else None,
                "net": round(pnl, 6), "fees": round(fees, 6),
                "vault": round(vault, 6),
                "max_drawdown": round(drawdown, 6), "skipped": skipped}

    def backtest(self, cfg=None, data=None):
        """A setup against the downloaded history, with the sample cut
        in time order into an earlier and a later half, each run fresh
        with the same paper money. A setup that only worked in the
        half it was picked from says so in its own numbers."""
        cfg = dict(cfg or self.settings())
        missing = [SETTING_FIELDS[k] for k in SETTING_FIELDS
                   if cfg.get(k) is None]
        if missing:
            raise ValueError(
                "No setup to test yet. Pick a named setup with one "
                "click, or fill in: " + ", ".join(missing) + ".")
        data = data or self._backtest_data()
        decisions = self._decisions(data, cfg)
        half = len(decisions) // 2
        out = self._simulate(decisions, cfg)
        out.update({
            "settings": {k: cfg[k] for k in SETTING_FIELDS},
            "history_windows": len(data["windows"]),
            "earlier": self._simulate(decisions[:half], cfg),
            "later": self._simulate(decisions[half:], cfg),
            "split_ts": decisions[half]["window"]["close_ts"]
            if half < len(decisions) else None,
            "first_close": decisions[0]["window"]["close_ts"]
            if decisions else None,
            "last_close": decisions[-1]["window"]["close_ts"]
            if decisions else None,
            "cash_net": 0.0})
        out["status"] = self.evidence_status(out)
        return out

    @staticmethod
    def evidence_status(result):
        n, net = result["trade_count"], result["net"]
        if not result["windows"]:
            return "no history yet"
        if n < 30:
            return "too few trades to judge"
        if net <= 0:
            return "lost after fees; doing nothing made $0"
        if result["later"]["net"] <= 0:
            return "unproven: not ahead in the later half"
        if result["earlier"]["net"] <= 0:
            return "unproven: not ahead in the earlier half"
        return "ahead in both halves; evidence, not proof"

    def compare_setups(self, cfg=None, data=None):
        """The same money and size over a small stated grid: decide
        with %s minutes left, demand %s percent edge after fees.
        Picking the best row after seeing all of them flatters it,
        which is why every row carries its later half too.""" % (
            ", ".join(str(x) for x in COMPARE_TIMINGS),
            ", ".join(str(x) for x in COMPARE_EDGES_PCT))
        base = dict(cfg or self.settings())
        data = data or self._backtest_data()
        rows = []
        for minutes in COMPARE_TIMINGS:
            for edge in COMPARE_EDGES_PCT:
                rows.append(self.backtest(
                    dict(base, entry_minutes_left=minutes,
                         min_edge_pct=edge), data=data))
        return rows

    def setup_evidence(self):
        """Every named setup tested on the history on this computer.
        Cached against the record, so screens stay cheap on 8 GB."""
        counts = self.counts()
        key = (counts["historical_windows"], counts["historical_snapshots"])
        if self._evidence_cache and self._evidence_cache[0] == key:
            return self._evidence_cache[1]
        if not key[0]:
            evidence = {}
        else:
            data = self._backtest_data()
            evidence = {s["name"]: self.backtest(s, data=data)
                        for s in SETUPS}
        self._evidence_cache = (key, evidence)
        return evidence

    def pick_setup(self, name):
        setup = next((s for s in SETUPS if s["name"] == name), None)
        if setup is None:
            raise ValueError("That setup does not exist.")
        self.save_settings({k: str(setup[k]) for k in SETTING_FIELDS})
        self.farm.set_setting("trading_setup_name", name)
        self.audit("settings", "Setup picked with one click: %s. "
                   "Paper only, nothing was pre-picked." % name)
        return setup

    def setup_name(self):
        if any(v is None for v in self.settings().values()):
            return ""
        return self.farm.get_setting("trading_setup_name", "") \
            or "My own numbers"

    def next_step(self):
        """The one next click: how to do it and what it gets you."""
        counts = self.counts()
        if not counts["historical_windows"]:
            return {"key": "history", "button": "Get Real History",
                    "text": "Click Get Real History, then pick how "
                            "many days to download. You get each past "
                            "window's target, its minute-by-minute Yes "
                            "and No prices, and how it ended, so a rule "
                            "can be tested on what really happened."}
        if counts["historical_windows"] < 50:
            return {"key": "history", "button": "Get More History",
                    "text": "You have only %d past windows, too few to "
                            "tell luck from a rule that works. Click "
                            "Get More History and pick more days; "
                            "windows already saved are skipped."
                            % counts["historical_windows"]}
        if not self.setup_name():
            return {"key": "setup", "button": "Pick a Setup",
                    "text": "You have %d past windows to test on. "
                            "Click Pick a Setup and choose one rule; "
                            "each card shows what it would have made or "
                            "lost on your history, and nothing trades "
                            "yet." % counts["historical_windows"]}
        if not self.farm.get_setting("trading_last_backtest"):
            return {"key": "test", "button": "Test My Setup",
                    "text": "%s is picked. Click Test My Setup to "
                            "replay it over your past windows with fake "
                            "money and fees counted, so you see the "
                            "result before using it live."
                            % self.setup_name()}
        if self.farm.get_setting("trading_recording") != "1":
            return {"key": "live", "button": "Start Live Recording",
                    "text": "Your rule is tested. Click Start Live "
                            "Recording to save the current window's "
                            "prices every 20 seconds; recording alone "
                            "never trades."}
        return {"key": "paper", "button": "See Live and Paper",
                "text": "Prices are being saved every 20 seconds. "
                        "Click See Live and Paper to watch the current "
                        "window, or open Paper to turn your rule on "
                        "with fake money."}

    # -- proposer, Risk, paper execution, Grader ---------------------------
    def model_view(self, snapshot=None, window=None, now=None):
        snapshot = snapshot or self.latest_snapshot()
        if not snapshot:
            return {"prob": None, "why": "No snapshot yet. Start recording."}
        window = window or self.window(snapshot["ticker"])
        if not window:
            return {"prob": None, "why": "No live window in the record."}
        at = snapshot["ts"]
        vol, n = realized_vol(self.snapshots(since=at - 86400, until=at))
        if vol is None:
            return {"prob": None, "returns": n,
                    "why": "Not enough of your own snapshots yet to measure "
                           "volatility (%d price steps, 10 needed)." % n}
        left = (window["close_ts"] - at) if window.get("close_ts") else None
        prob = fair_probability(snapshot["standin"], window["target"], left, vol)
        out = {"prob": prob, "vol": vol, "returns": n,
               "seconds_left": left, "why": "" if prob is not None else
               "The window is closed or a price is missing."}
        if prob is not None:
            for side, p, ask in (("yes", prob, snapshot.get("yes_ask")),
                                 ("no", 1 - prob, snapshot.get("no_ask"))):
                out[side + "_edge"] = (p - ask - taker_fee(1, ask)) \
                    if ask is not None and 0 < ask < 1 else None
        return out

    def _refuse(self, reason, payload=None, ts=None):
        self.audit("risk_refusal", reason, payload, ts=ts)
        return {"ok": False, "reason": reason}

    def risk_check(self, window, snapshot, side, contracts, now,
                   edge=None, min_edge=None):
        """Risk disposes. Returns (True, fee) or (False, plain reason)."""
        if self.farm.get_setting("trading_stopped") == "1":
            return False, "New paper trades are stopped by you. Resume them first."
        if not window or not snapshot:
            return False, "No live window and snapshot. Start recording first."
        if now - snapshot["ts"] > 90:
            return False, ("The snapshot is %d seconds old. Stale data "
                           "means stop; record a fresh one."
                           % int(now - snapshot["ts"]))
        if not window.get("close_ts") or window["close_ts"] <= now:
            return False, "That window is already closed."
        feeds = [snapshot.get(k) for k in ("coinbase", "kraken", "bitstamp")]
        feeds = [f for f in feeds if f]
        if snapshot.get("standin") is None or len(feeds) < 2:
            return False, "Fewer than two BTC feeds answered. Unknown means stop."
        try:
            sources = [f.get("source_ts") for f in
                       json.loads(snapshot.get("feeds_json") or "[]")]
        except Exception:
            sources = []
        if any(v and now - v > 180 for v in sources):
            return False, "A BTC feed timestamp is stale. Unknown means stop."
        if max(feeds) - min(feeds) > 0.01 * snapshot["standin"]:
            return False, "The BTC feeds disagree by more than 1 percent. Stop."
        ask = snapshot.get("yes_ask" if side == "yes" else "no_ask")
        if ask is None or not (0 < ask < 1):
            return False, "There is no live %s price." % side.title()
        if not contracts or contracts <= 0:
            return False, "Contracts must be a number you typed, above zero."
        if (any(t["ticker"] == window["ticker"] for t in self.paper_trades())
                or any(o["ticker"] == window["ticker"]
                       for o in self.paper_orders(state="pending"))):
            return False, "This window already has a paper entry. One per window."
        if min_edge is not None and (edge is None or edge < min_edge):
            return False, ("Edge after fees is %s, below your %s. No intent."
                           % ("unknown" if edge is None else "%.2f%%" % (edge * 100),
                              "%.2f%%" % (min_edge * 100)))
        s = self.settings()
        day = datetime.fromtimestamp(now).date()
        today = sum(t["pnl"] or 0 for t in self.paper_trades()
                    if t["state"] != "open" and t["exit_ts"]
                    and datetime.fromtimestamp(t["exit_ts"]).date() == day)
        if s["daily_loss"] is not None and today <= -s["daily_loss"]:
            return False, ("Daily paper loss limit hit: $%.2f today against "
                           "your $%.2f limit." % (today, s["daily_loss"]))
        fee = taker_fee(contracts, ask)
        cost = contracts * ask + fee
        available = self.balance()["available"]
        if available is None:
            return False, "Paper starting money is not typed yet."
        if cost > available:
            return False, ("Cost plus fee is $%.2f but only $%.2f paper "
                           "money is available. The vault is untouched."
                           % (cost, available))
        return True, fee

    def enter_paper(self, side, reason="your button", now=None,
                    window=None, snapshot=None, min_edge=None):
        now = time.time() if now is None else now
        missing = self.missing(auto=min_edge is not None)
        if missing:
            return self._refuse(
                "No setup picked yet, so there are no paper numbers. "
                "Open Trading Base, 2 Pick Setup, and pick a named "
                "setup with one click (or change the numbers "
                "yourself). Missing: " + ", ".join(missing) + ".",
                ts=now)
        snapshot = snapshot or self.latest_snapshot()
        window = window or (self.window(snapshot["ticker"]) if snapshot else None)
        s = self.settings()
        model = self.model_view(snapshot, window) if snapshot else {"prob": None}
        prob = model.get("prob")
        shown = None if prob is None else (prob if side == "yes" else 1 - prob)
        ask = snapshot.get("yes_ask" if side == "yes" else "no_ask") if snapshot else None
        edge = None
        if shown is not None and ask is not None and 0 < ask < 1:
            edge = shown - ask - taker_fee(s["contracts"], ask) / s["contracts"]
        self.audit("intent", "15-Minute Edge proposed paper %s, %s contracts "
                   "(%s)." % (side.title(), s["contracts"], reason),
                   {"ticker": window["ticker"] if window else None,
                    "side": side, "ask": ask, "edge": edge}, ts=now)
        ok, verdict = self.risk_check(window, snapshot, side, s["contracts"],
                                      now, edge=edge, min_edge=min_edge)
        if not ok:
            return self._refuse("Risk drone refused: " + verdict, ts=now)
        order_id = self.farm.ex(
            "INSERT INTO kalshi_paper_orders(book,ticker,side,requested,"
            "decision_ts,decision_ask,model_prob,edge,min_edge,reason,"
            "state) VALUES(?,?,?,?,?,?,?,?,?,?,'pending')",
            (BOOK, window["ticker"], side, s["contracts"], now, ask,
             shown, edge, min_edge, reason))
        text = ("Paper %s queued: %g contracts decided at %.1f cents, "
                "window %s. It meets the real order book at the next "
                "live check, so it may fill partly or not at all; "
                "recording must be on for that check. Local row only; "
                "no real order exists."
                % (side.title(), s["contracts"], ask * 100,
                   window["ticker"]))
        self.audit("paper_entry", text, {"order": order_id}, ts=now)
        self._transcript(text)
        return {"ok": True, "reason": text, "order_id": order_id,
                "pending": True}

    def run_edge_rule(self, now=None):
        now = time.time() if now is None else now
        missing = self.missing(auto=True)
        if missing:
            return self._refuse(
                "The edge rule cannot run without a setup. Open "
                "Trading Base, 2 Pick Setup, and pick one with one "
                "click. Missing: " + ", ".join(missing) + ".", ts=now)
        snapshot = self.latest_snapshot()
        window = self.window(snapshot["ticker"]) if snapshot else None
        model = self.model_view(snapshot, window) if snapshot else {}
        if model.get("prob") is None:
            return self._refuse("15-Minute Edge proposed nothing: "
                                + model.get("why", "no model reading"), ts=now)
        best = None
        for side in ("yes", "no"):
            edge = model.get(side + "_edge")
            if edge is not None and (best is None or edge > best[0]):
                best = (edge, side)
        if not best:
            return self._refuse("No live Yes or No price to judge.", ts=now)
        return self.enter_paper(
            best[1], reason="your edge rule", now=now, window=window,
            snapshot=snapshot,
            min_edge=self.settings()["min_edge_pct"] / 100.0)

    def grade(self, now=None):
        now = time.time() if now is None else now
        graded = 0
        for t in self.paper_trades():
            if t["state"] != "open":
                continue
            w = self.window(t["ticker"])
            if not w or w["result"] not in ("yes", "no"):
                continue
            won = w["result"] == t["side"]
            pnl = round((t["contracts"] if won else 0.0)
                        - t["contracts"] * t["entry_price"]
                        - (t["entry_fee"] or 0), 6)
            vault_pct = self.settings()["vault_pct"] or 0
            vault = round(pnl * vault_pct / 100.0, 6) if pnl > 0 else 0.0
            self.farm.ex(
                "UPDATE kalshi_paper SET state='settled',exit_ts=?,"
                "exit_price=?,exit_fee=0,pnl=?,vault=? WHERE id=?",
                (w["settlement_ts"] or w["close_ts"], 1.0 if won else 0.0,
                 pnl, vault, t["id"]))
            text = ("Grader settled %s %s: window went %s, paper result "
                    "$%.2f after $%.4f fee%s." % (
                        t["ticker"], t["side"].title(),
                        "Up" if w["result"] == "yes" else "Down", pnl,
                        t["entry_fee"] or 0,
                        ", $%.2f swept to the untouched vault" % vault
                        if vault else ""))
            self.audit("grade", text, {"trade": t["id"], "pnl": pnl,
                                       "vault": vault}, ts=now)
            self._transcript(text)
            graded += 1
        if graded:
            self._write_record_memory()
        return graded

    # -- memory and Dreaming ------------------------------------------------
    def _ensure_memory(self):
        for rel in ("rules", "hive", "bases/trading", "bases/eyes",
                    "drones/risk", "transcripts", "dreams"):
            (self.memory / rel).mkdir(parents=True, exist_ok=True)
        rules = self.memory / "rules" / "trading-rules.md"
        if not rules.exists():
            self.write_memory(
                "rules/trading-rules.md",
                "# Trading rules (read-only to agents)\n\n"
                "- Paper only. No live orders, keys or accounts in this build.\n"
                "- Mix the hive, never the books.\n"
                "- Strategies propose; Risk disposes. Unknown means stop.\n"
                "- Nothing preselected. Joshua types every amount and rule.\n"
                "- The vault is untouched. Dreaming only proposes.\n"
                "- No guaranteed profit. Fees are counted every time.\n",
                "Librarian Drone", "Joshua's trading invariants")
        playbook = self.memory / "bases" / "trading" / "playbook.md"
        if not playbook.exists():
            self.write_memory(
                "bases/trading/playbook.md",
                "# Trading base playbook\n\nNothing learned yet. Lessons "
                "land here only after Joshua approves a Dreaming proposal.\n",
                "Librarian Drone", "empty playbook")

    def write_memory(self, rel, body, author, reason):
        path = self.memory / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        m = re.search(r"^Version: (\d+)$", old, re.M)
        version = int(m.group(1)) + 1 if m else 1
        digest = hashlib.sha256(body.encode()).hexdigest()
        text = ("Version: %d\nAuthor: %s\nTime: %s\nReason: %s\n"
                "Body hash: %s\n\n%s" % (version, author, iso(time.time()),
                                         reason, digest, body))
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
        self.farm.ex(
            "INSERT INTO trading_memory_versions(path,version,hash,author,"
            "created,reason) VALUES(?,?,?,?,?,?)",
            (rel, version, digest, author, time.time(), reason))
        return path

    def _transcript(self, text):
        path = self.memory / "transcripts" / "trading.md"
        with open(path, "a", encoding="utf-8") as f:
            f.write("- %s %s\n" % (iso(time.time()), text))

    def _write_record_memory(self):
        c, b = self.counts(), self.balance()
        settled = [t for t in self.paper_trades() if t["state"] != "open"]
        self.write_memory(
            "bases/trading/record.md",
            "# Trading record (from the database)\n\n"
            "- Windows: %d (%d settled, %d recorded live by you)\n"
            "- Snapshots: %d\n- Paper trades: %d (%d settled)\n"
            "- Paper result after fees: $%.2f\n- Fees: $%.2f\n"
            "- Vault: $%.2f\n\nSource: kalshi tables in the hive database. "
            "A short paper sample is not an edge.\n"
            % (c["windows"], c["settled"], c["recorded"], c["snapshots"],
               c["paper"], len(settled), b["pnl"], b["fees"], b["vault"]),
            "Grader Drone", "graded record changed")

    def dreaming(self, client=None, model="", now=None):
        now = time.time() if now is None else now
        c, b, board = self.counts(), self.balance(), self.scoreboard()
        trades = self.paper_trades()
        settled = [t for t in trades if t["state"] != "open"]
        wins = [t for t in settled if (t["pnl"] or 0) > 0]
        refusals = {}
        for a in self.farm.q("SELECT reason FROM trading_audit "
                             "WHERE kind='risk_refusal'"):
            key = a["reason"].split(":")[-1].strip().split(".")[0]
            refusals[key] = refusals.get(key, 0) + 1
        predicted = [t for t in settled if t["model_prob"] is not None]
        calibration = ("no settled trade carried a model chance yet"
                       if not predicted else
                       "model said %.1f%% on average; %d of %d won" % (
                           100 * sum(t["model_prob"] for t in predicted)
                           / len(predicted),
                           sum(1 for t in predicted if (t["pnl"] or 0) > 0),
                           len(predicted)))
        fee_eaten = sum(1 for t in settled
                        if (t["pnl"] or 0) <= 0
                        and (t["pnl"] or 0) + (t["entry_fee"] or 0) > 0)
        note = ("On %s the 15-minute book held %d settled paper trades, "
                "$%.2f after $%.2f fees, vault $%.2f. Sample size %d; "
                "that is evidence, not an edge."
                % (iso(now)[:10], len(settled), b["pnl"], b["fees"],
                   b["vault"], len(settled)))
        lines = [
            "# Dreaming report", "",
            "Deterministic pass. Every number below came from code reading "
            "the record. Nothing was changed.", "",
            "- Windows: %d (%d settled, %d recorded live by you, %d snapshots)"
            % (c["windows"], c["settled"], c["recorded"], c["snapshots"]),
            "- Up: %s of settled windows. Near 50 percent is close to a "
            "coin flip." % ("unknown" if board["up_pct"] is None
                            else "%.1f%%" % board["up_pct"]),
            "- Paper: %d trades, %d settled, %d ahead after fees"
            % (len(trades), len(settled), len(wins)),
            "- Paper result: $%.2f. Fees paid: $%.2f. Vault: $%.2f."
            % (b["pnl"], b["fees"], b["vault"]),
            "- Trades the fee alone turned negative: %d" % fee_eaten,
            "- Chance against outcomes: %s." % calibration,
            "- Risk refusals: %s" % (", ".join(
                "%s x%d" % kv for kv in sorted(refusals.items()))
                or "none recorded"),
            "", "## Proposal only", "",
            "PROPOSED MEMORY NOTE: " + note, "",
            "No rule, limit or setting changes from this report. Approving "
            "it in Approvals lets the Librarian add the note above to the "
            "trading playbook. Parameter ideas still need replay testing "
            "and your click.", ""]
        if client is not None and model:
            try:
                summary = client.chat(
                    model,
                    "Summarize these computed facts in plain words. Invent "
                    "no numbers. Promise no profit. You may propose; you "
                    "decide nothing.",
                    "\n".join(lines))
                if summary:
                    lines += ["## Local model summary (explanation only)",
                              "", summary, ""]
            except Exception as e:
                lines += ["Local model summary skipped: %s" % e, ""]
        stamp = datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S")
        path = self.write_memory("dreams/dream-%s.md" % stamp,
                                 "\n".join(lines), "Dreaming Drone",
                                 "offline deterministic review")
        self.farm.ex(
            "INSERT INTO approvals(kind,detail,payload,created) "
            "VALUES('dreaming',?,?,?)",
            ("Dreaming proposes one memory note. No rule or setting "
             "changes. Approve to let the Librarian add it to the "
             "trading playbook.", str(path),
             time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))))
        self.audit("dream", "Dreaming report written; proposal waits for "
                   "Joshua's click.", {"path": str(path)}, ts=now)
        return path

    def apply_dream(self, path):
        text = Path(path).read_text(encoding="utf-8")
        m = re.search(r"PROPOSED MEMORY NOTE: (.+)", text)
        if not m:
            return "That dream report carries no memory note to apply."
        playbook = self.memory / "bases" / "trading" / "playbook.md"
        old = playbook.read_text(encoding="utf-8") if playbook.exists() else ""
        body = old.split("\n\n", 1)[-1] if old.startswith("Version:") else old
        if m.group(1).strip() in body:
            return "That note is already in the trading playbook."
        self.write_memory("bases/trading/playbook.md",
                          body.rstrip() + "\n- " + m.group(1).strip() + "\n",
                          "Librarian Drone", "Joshua approved a Dreaming note")
        self.audit("memory", "Librarian applied Joshua's approved Dreaming note.")
        return ("Approved note added to the trading playbook. No rule, "
                "limit or setting was changed.")

    # -- plain answers --------------------------------------------------------
    def status_text(self, now=None):
        now = time.time() if now is None else now
        c, b = self.counts(), self.balance()
        snap = self.latest_snapshot()
        lines = [
            "Trading base, paper only. Recording is %s. New paper trades "
            "are %s." % ("on" if self.farm.get_setting("trading_recording") == "1"
                         else "off",
                         "stopped" if self.farm.get_setting("trading_stopped") == "1"
                         else "allowed"),
            "Record: %d windows, %d settled, %d with real 1-minute "
            "history, %d live snapshots of your own."
            % (c["windows"], c["settled"], c["historical_windows"],
               c["live_snapshots"]),
            "Kalshi paper book (separate from production money): %d trades, "
            "$%.2f after $%.2f fees, vault $%.2f%s."
            % (c["paper"], b["pnl"], b["fees"], b["vault"],
               "" if b["available"] is None
               else ", $%.2f available" % b["available"])]
        if snap:
            w = self.window(snap["ticker"])
            lines.append(
                "Last snapshot %d seconds ago: BTC stand-in %s, target %s, "
                "Yes %s, No %s." % (
                    max(0, int(now - snap["ts"])),
                    "$%.2f" % snap["standin"] if snap["standin"] else "missing",
                    "$%.2f" % w["target"] if w and w["target"] else "missing",
                    "%.1fc" % (snap["yes_ask"] * 100) if snap["yes_ask"] else "missing",
                    "%.1fc" % (snap["no_ask"] * 100) if snap["no_ask"] else "missing"))
        step = self.next_step()
        lines.append("Next step: " + step["text"] + " Button: "
                     + step["button"] + " (Start Here tab).")
        return "\n".join(lines)

    def why_last_loss(self):
        losses = [t for t in self.paper_trades()
                  if t["state"] != "open" and (t["pnl"] or 0) < 0]
        if not losses:
            return ("No settled paper loss is in the record. Nothing to "
                    "explain, and nothing was guessed.")
        t = losses[0]
        w = self.window(t["ticker"]) or {}
        return ("From the record: paper %s, %s contracts at %.1f cents, "
                "fee $%.4f. The window settled %s (target %s, settlement "
                "%s), so the paper result was $%.2f. Model chance at entry: "
                "%s. Settlement is a 60-second average of the official "
                "index, so close calls can go the other way." % (
                    t["side"].title(), t["contracts"], t["entry_price"] * 100,
                    t["entry_fee"] or 0,
                    "Up" if w.get("result") == "yes" else "Down",
                    "$%.2f" % w["target"] if w.get("target") else "missing",
                    "$%.2f" % w["expiration_value"]
                    if w.get("expiration_value") else "missing", t["pnl"],
                    "not recorded" if t["model_prob"] is None
                    else "%.1f%%" % (t["model_prob"] * 100)))

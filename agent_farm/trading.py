"""The trading base inside the hive. First slice, paper only.

Eyes record public 15-minute BTC windows and three public BTC feeds
(adapted from Joshua's own recorder, self-contained here). A strategy
drone only proposes, the Risk drone can refuse anything, paper
execution writes local rows, and the Grader settles them against what
really happened, fees counted. Memory is files; Dreaming is an offline
deterministic report that only proposes.

There is no account, no API key and no code path that places a real
order. Public read-only data and paper money only. The Kalshi paper
book never mixes with production or template money.
"""
import hashlib
import json
import math
import re
import statistics
import time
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

# Numbers Joshua types. There are no defaults for any of them.
SETTING_FIELDS = {
    "paper_money": "paper starting money in dollars",
    "contracts": "contracts per paper entry",
    "min_edge_pct": "smallest edge after fees, in percent",
    "daily_loss": "daily paper loss limit in dollars",
    "vault_pct": "percent of each paper win swept to the vault",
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
 seconds_left REAL);
CREATE INDEX IF NOT EXISTS kalshi_snap_ticker ON kalshi_snapshots(ticker, ts);
CREATE INDEX IF NOT EXISTS kalshi_snap_ts ON kalshi_snapshots(ts);
CREATE TABLE IF NOT EXISTS kalshi_paper(
 id INTEGER PRIMARY KEY, book TEXT, ticker TEXT, side TEXT, contracts REAL,
 entry_ts REAL, entry_price REAL, entry_fee REAL, model_prob REAL,
 edge REAL, reason TEXT, exit_ts REAL, exit_price REAL, exit_fee REAL,
 pnl REAL, vault REAL DEFAULT 0, state TEXT);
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


def http_get_json(url, timeout=12):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Agent-Farm/1.2 (read-only public data)",
        "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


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


class KalshiPublic:
    """Public, read-only endpoints. No credentials exist to pass."""

    def __init__(self, getter=http_get_json):
        self.getter = getter

    def markets(self, status, limit=100, cursor=""):
        q = {"series_ticker": SERIES, "status": status, "limit": limit}
        if cursor:
            q["cursor"] = cursor
        return self.getter(KALSHI_BASE + "/markets?" + urllib.parse.urlencode(q))

    def open_market(self, now=None):
        now = time.time() if now is None else now
        rows = self.markets("open", limit=10).get("markets") or []
        live = [m for m in rows if (parse_iso(m.get("close_time")) or 0) > now]
        live.sort(key=lambda m: parse_iso(m.get("close_time")) or 0)
        # Rollover can briefly list only the window that just ended.
        # No live window, no snapshot; the next poll picks it up.
        return live[0] if live else None

    def settled_pages(self, limit=1000, pause=0.25, sleeper=time.sleep):
        cursor = ""
        while True:
            data = self.markets("settled", limit=limit, cursor=cursor)
            rows = data.get("markets") or []
            yield rows
            cursor = data.get("cursor") or ""
            if not cursor or not rows:
                return
            sleeper(pause)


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
            farm.db.commit()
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

    def snapshots(self, ticker=None, since=None, until=None):
        q, args = "SELECT * FROM kalshi_snapshots WHERE 1=1", []
        if ticker:
            q += " AND ticker=?"; args.append(ticker)
        if since is not None:
            q += " AND ts>=?"; args.append(since)
        if until is not None:
            q += " AND ts<=?"; args.append(until)
        return self.farm.q(q + " ORDER BY ts", args)

    def latest_snapshot(self):
        return self.farm.one(
            "SELECT * FROM kalshi_snapshots ORDER BY ts DESC, id DESC LIMIT 1")

    def counts(self):
        one = lambda q: self.farm.one(q)["c"]
        return {
            "windows": one("SELECT COUNT(*) c FROM kalshi_windows"),
            "settled": one("SELECT COUNT(*) c FROM kalshi_windows "
                           "WHERE result IN ('yes','no')"),
            "snapshots": one("SELECT COUNT(*) c FROM kalshi_snapshots"),
            "recorded": one("SELECT COUNT(DISTINCT ticker) c "
                            "FROM kalshi_snapshots"),
            "paper": one("SELECT COUNT(*) c FROM kalshi_paper"),
        }

    def paper_trades(self):
        return self.farm.q("SELECT * FROM kalshi_paper WHERE book=? "
                           "ORDER BY entry_ts DESC, id DESC", (BOOK,))

    def audit(self, kind, reason, payload=None, ts=None):
        ts = time.time() if ts is None else ts
        prev = self.farm.one("SELECT hash FROM trading_audit "
                             "ORDER BY id DESC LIMIT 1")
        prev_hash = prev["hash"] if prev else ""
        body = json.dumps(payload or {}, sort_keys=True, default=str)
        digest = hashlib.sha256(
            ("%s|%s|%s|%s|%s" % (prev_hash, ts, kind, reason, body)).encode()
        ).hexdigest()
        return self.farm.ex(
            "INSERT INTO trading_audit(ts,book,kind,reason,payload,"
            "prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
            (ts, BOOK, kind, reason, body, prev_hash, digest))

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
            needed.append("min_edge_pct")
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
            }
            cols = list(snap)
            snap["id"] = self.farm.ex(
                "INSERT INTO kalshi_snapshots(%s) VALUES(%s)"
                % (",".join(cols), ",".join("?" * len(cols))),
                [snap[c] for c in cols])
            result.snapshot = snap
        elif not result.errors:
            result.errors.append("Market feed returned no open 15-minute window")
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
        # The edge rule, only if Joshua switched it on and typed every
        # number. One decision per window, so refusals do not spam.
        if (result.snapshot and self.farm.get_setting("trading_auto") == "1"
                and self.farm.get_setting("trading_last_rule_window")
                != result.market["ticker"]):
            if self.model_view(result.snapshot, result.market).get("prob") is not None:
                self.farm.set_setting("trading_last_rule_window",
                                      result.market["ticker"])
                result.paper = self.run_edge_rule(now=now)
        return result

    def backfill(self, progress=None):
        total = pages = 0
        earliest = latest = None
        for rows in self.client.settled_pages():
            pages += 1
            for m in rows:
                row = market_row(m, "backfilled")
                if self.upsert_window(row, commit=False):
                    total += 1
                    c = row["close_ts"]
                    if c:
                        earliest = c if earliest is None else min(earliest, c)
                        latest = c if latest is None else max(latest, c)
            with self.farm.lock:
                self.farm.db.commit()
            if progress:
                progress(total, pages)
        self.audit("backfill", "Downloaded %d settled windows in %d pages. "
                   "Targets and results only; no snapshots were invented."
                   % (total, pages))
        self.grade()
        return {"windows": total, "pages": pages,
                "earliest": earliest, "latest": latest}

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
        if any(t["ticker"] == window["ticker"] for t in self.paper_trades()):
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
            return self._refuse("Missing numbers you have to type: "
                                + ", ".join(missing) + ".", ts=now)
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
        fee = verdict
        trade_id = self.farm.ex(
            "INSERT INTO kalshi_paper(book,ticker,side,contracts,entry_ts,"
            "entry_price,entry_fee,model_prob,edge,reason,state) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,'open')",
            (BOOK, window["ticker"], side, s["contracts"], snapshot["ts"],
             ask, fee, shown, edge, reason))
        text = ("Paper %s entered: %s contracts at %.1f cents, fee $%.4f, "
                "window %s. Local row only; no real order exists."
                % (side.title(), s["contracts"], ask * 100, fee, window["ticker"]))
        self.audit("paper_entry", text, {"trade": trade_id}, ts=now)
        self._transcript(text)
        return {"ok": True, "reason": text, "trade_id": trade_id}

    def run_edge_rule(self, now=None):
        now = time.time() if now is None else now
        missing = self.missing(auto=True)
        if missing:
            return self._refuse("Edge rule cannot run. Missing numbers you "
                                "have to type: " + ", ".join(missing) + ".",
                                ts=now)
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
            "- Windows: %d (%d settled, %d with your snapshots)\n"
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
            "- Windows: %d (%d settled, %d with your snapshots, %d snapshots)"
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
            "Record: %d windows, %d settled, %d snapshots of your own."
            % (c["windows"], c["settled"], c["snapshots"]),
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
        missing = self.missing(auto=True)
        if missing:
            lines.append("Numbers still yours to type in Trading Base: "
                         + ", ".join(missing) + ".")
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

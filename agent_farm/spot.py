"""Joshua's crypto spot and arbitrage lanes. Paper only, public data.

Built from his Crypto Trading Bot Master Specification: a scanner finds
suitable coins instead of assuming one is good, a supervisor names the
market state (cash is a valid position), limited campaigns carry their
own money, goal, drawdown, time and invalidation, the full cost stack
must clear, buy-back needs a fee-aware price after a fresh scan, part
of each win is swept to an untouched vault, and true arbitrage keeps
separate money and records. Formulas are the spec's own tested
reference (calculations.py), not re-invented here.

Invariants in this build: spot only, no account, no key, no order code
of any kind, no raw market orders (limit levels, or a marketable limit
inside the typed slippage bound), no martingale (equal lots, a cash
reserve), strategies propose and the risk check disposes, unknown or
stale data means stop, and every decision lands in the same
hash-chained audit under its own book. Live is disabled with its
reason shown; the four validation gates are visible, never asserted.
"""
import json
import math
import statistics
import threading
import time
import urllib.error
import urllib.parse
from datetime import datetime, timezone

from . import calculations as calc
from .trading import PublicDataError, fnum, http_get_json, iso

SPOT_BOOK = "spot-paper"
ARB_BOOK = "arbitrage-paper"
COINBASE = "https://api.exchange.coinbase.com"
KRAKEN = "https://api.kraken.com/0/public"
# Liquid USD spot pairs both public feeds carry. The scanner judges
# each one every pass; being listed here earns a coin nothing.
COINS = [("BTC", "XBTUSD"), ("ETH", "ETHUSD"), ("SOL", "SOLUSD"),
         ("XRP", "XRPUSD"), ("DOGE", "XDGUSD"), ("ADA", "ADAUSD"),
         ("AVAX", "AVAXUSD"), ("LINK", "LINKUSD"), ("LTC", "LTCUSD"),
         ("BCH", "BCHUSD")]
HOUR = 3600
FRESH_SECONDS = 600       # a scan older than this cannot open anything
MIN_CANDLES = 120         # 5 days of hourly candles, a hard gate
GRID_LOTS = 4             # equal lots plus a cash reserve; never bigger

# The numbers Joshua types. Nothing is filled in for him, and the loss
# policy is a separate explicit choice with nothing pre-picked.
SPOT_FIELDS = {
    "paper_money": ("Fake spot money ($)", "example 1000"),
    "campaign_money": ("Money per campaign ($)", "example 250"),
    "goal_pct": ("Profit goal (%)", "example 3"),
    "drawdown_pct": ("Drawdown limit (%)", "example 6"),
    "days": ("Campaign days", "example 7"),
    "vault_pct": ("Win swept to vault (%)", "example 25"),
    "fee_pct": ("Fee each side (%)", "example 0.6"),
    "slippage_pct": ("Slippage allowance (%)", "example 0.1"),
    "margin_pct": ("Safety margin (%)", "example 0.2"),
    "max_spacing_pct": ("Widest grid spacing (%)", "example 6"),
    "arb_money": ("Fake arbitrage money ($)", "example 500"),
}
LOSS_POLICIES = ("HOLD_FOR_PROFIT", "CUT_LOSSES")
GATES = (
    "Gate 1 backtest: no-lookahead test on real history, reviewed by you.",
    "Gate 2 paper: your declared time and campaign count on live prices, "
    "nothing unreconciled.",
    "Gate 3 read-only and shadow: real account, trade-only key, no orders.",
    "Gate 4 tiny live: an amount you can afford to lose entirely. "
    "Arbitrage has its own Gate 4.")

SCHEMA = """
CREATE TABLE IF NOT EXISTS spot_candles(
 product TEXT, ts REAL, low REAL, high REAL, open REAL, close REAL,
 volume REAL, PRIMARY KEY(product, ts));
CREATE TABLE IF NOT EXISTS spot_scans(
 id INTEGER PRIMARY KEY, ts REAL, product TEXT, state TEXT,
 passed INTEGER, price REAL, bid REAL, ask REAL, spread_pct REAL,
 volume_usd REAL, atr_pct REAL, spacing_pct REAL, grid_ok INTEGER,
 score REAL, reasons TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS spot_campaigns(
 id INTEGER PRIMARY KEY, book TEXT, product TEXT, strategy TEXT,
 state TEXT, loss_policy TEXT, start_money REAL, cash REAL, vault REAL,
 realized REAL, fees REAL, hwm REAL, started REAL, ends REAL,
 params TEXT, lots TEXT, last_price REAL, last_ts REAL,
 close_reason TEXT);
CREATE TABLE IF NOT EXISTS spot_fills(
 id INTEGER PRIMARY KEY, campaign_id INTEGER, ts REAL, side TEXT,
 price REAL, quantity REAL, fee REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS arb_scans(
 id INTEGER PRIMARY KEY, ts REAL, book TEXT, product TEXT,
 direction TEXT, quantity REAL, buy_vwap REAL, sell_vwap REAL,
 net REAL, executable INTEGER, reason TEXT);
"""


class PacedGetter:
    """Ordinary paced public use, and a 429 stops that provider cold.

    One request start every 0.6 seconds across providers. If a provider
    answers 429 it is not retried, not slowed-and-continued: that host
    is stopped for the rest of this run and the reason is said plainly.
    """

    def __init__(self, getter=http_get_json, interval=0.6,
                 sleeper=time.sleep, clock=time.monotonic):
        self.getter, self.interval = getter, interval
        self.sleeper, self.clock = sleeper, clock
        self._next, self._lock = 0.0, threading.Lock()
        self.stopped, self.requests = set(), {}

    def __call__(self, url):
        host = urllib.parse.urlparse(url).netloc
        with self._lock:
            if host in self.stopped:
                raise PublicDataError(
                    "%s asked us to slow down (429) earlier this run, so "
                    "it stays stopped. Saved data is untouched; try "
                    "again later." % host)
            now = self.clock()
            if self._next > now:
                self.sleeper(self._next - now)
            self._next = max(now, self._next) + self.interval
            self.requests[host] = self.requests.get(host, 0) + 1
            try:
                return self.getter(url)
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    self.stopped.add(host)
                    raise PublicDataError(
                        "%s asked us to slow down (429), so this run "
                        "stopped asking it at once. Everything saved "
                        "stays saved." % host) from e
                raise


# ----------------------------------------------------------------------
# Market state: filtered HMM probabilities plus plain trend checks.
# Data available at that moment only; nothing smoothed, no hindsight.
# ----------------------------------------------------------------------

def _ou(closes):
    """Measured mean reversion, or None. A random walk disqualifies."""
    if len(closes) < 60:
        return None
    centre = calc.ema([math.log(c) for c in closes], 50)
    x = [math.log(c) - m for c, m in zip(closes, centre)][30:]
    a, b = x[:-1], x[1:]
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    var = sum((v - ma) ** 2 for v in a)
    if var <= 0:
        return None
    phi = sum((u - ma) * (v - mb) for u, v in zip(a, b)) / var
    intercept = mb - phi * ma
    resid = [v - (intercept + phi * u) for u, v in zip(a, b)]
    sd = statistics.pstdev(resid)
    if sd <= 0:
        return None
    try:
        p = calc.ou_from_ar1(phi, intercept, sd)
    except ValueError:
        return None
    return {"phi": phi, "half_life_hours": p.half_life,
            "z": calc.ou_zscore(x[-1], p)}


def classify(candles):
    """RANGE / UPTREND / DOWNTREND / UNCLEAR from closed candles only.

    A three-state HMM is filtered forward over hourly log returns
    (fixed, volatility-scaled emissions -- not fitted, and said so),
    then plain EMA trend, volatility and CUSUM checks must agree.
    Disagreement, low confidence or a CUSUM alarm is UNCLEAR. The
    candidate must also hold on the two candles before this one, so
    the state does not flip on one candle.
    """
    if len(candles) < MIN_CANDLES:
        return {"state": "UNCLEAR", "why": "not enough history",
                "probs": {}, "atr": None, "atr_pct": None}
    closes = [c["close"] for c in candles]
    price = closes[-1]
    atr = calc.atr([(c["high"], c["low"], c["close"]) for c in candles], 14)
    ema20, ema50 = calc.ema(closes, 20), calc.ema(closes, 50)
    returns = [calc.log_return(a, b) for a, b in zip(closes, closes[1:])]
    sd = statistics.pstdev(returns[-168:]) or 1e-9
    means = (-0.4 * sd, 0.0, 0.4 * sd)          # down, range, up
    trans = [[0.97, 0.02, 0.01], [0.015, 0.97, 0.015], [0.01, 0.02, 0.97]]
    probs, history = [1 / 3] * 3, []
    for r in returns[-168:]:
        like = [math.exp(-0.5 * ((r - m) / sd) ** 2) for m in means]
        try:
            probs = calc.hmm_forward_step(probs, trans, like)
        except ValueError:
            return {"state": "UNCLEAR", "why": "model does not fit",
                    "probs": {}, "atr": atr, "atr_pct": atr / price * 100}
        history.append(list(probs))
    # CUSUM: last day against the conditions before it, never re-fitted.
    ref, alarm = returns[-192:-24] or returns[:-24], False
    if len(ref) >= 24 and statistics.pstdev(ref) > 0:
        st = calc.CusumState(0.0, 0.0, False)
        for r in returns[-24:]:
            st = calc.cusum_step(st, r, statistics.fmean(ref),
                                 statistics.pstdev(ref), 0.5, 6.0)
        alarm = st.alarm
    slope = (ema20[-1] - ema20[-25]) / price if len(ema20) > 25 else 0.0
    gap = (ema20[-1] - ema50[-1]) / price

    def candidate(p, g, s):
        if p[2] >= 0.5 and g > 0 and s > 0:
            return "UPTREND"
        if p[0] >= 0.5 and g < 0 and s < 0:
            return "DOWNTREND"
        if p[1] == max(p) and abs(g) < 2.5 * atr / price:
            return "RANGE"
        return "UNCLEAR"

    state = candidate(probs, gap, slope)
    why = ("filtered chances down %.0f%% range %.0f%% up %.0f%%, "
           "EMA gap %+.2f%%, day slope %+.2f%%"
           % (probs[0] * 100, probs[1] * 100, probs[2] * 100,
              gap * 100, slope * 100))
    if state != "UNCLEAR" and len(history) >= 3:
        held = [candidate(p, gap, slope) for p in history[-3:]]
        if held.count(state) < 2:
            state, why = "UNCLEAR", why + "; not confirmed yet"
    if alarm and state == "RANGE":
        state, why = "UNCLEAR", why + "; CUSUM change alarm"
    return {"state": state, "why": why, "atr": atr,
            "atr_pct": atr / price * 100, "ema20": ema20[-1],
            "ema50": ema50[-1], "swing_high": max(c["high"]
                                                  for c in candles[-48:]),
            "probs": {"down": probs[0], "range": probs[1], "up": probs[2]},
            "ou": _ou(closes), "cusum_alarm": alarm}


# ----------------------------------------------------------------------
# One campaign engine for live paper and backtest replay, so the test
# exercises the real decision path, not a second copy of it.
# ----------------------------------------------------------------------

def make_campaign(product, strategy, cfg, scan, started):
    """Dynamic per-coin settings, inside the typed limits, fixed at open."""
    fee = cfg["fee_pct"] / 100
    hurdle = float(calc.cost_hurdle(fee, fee, cfg["margin_pct"] / 100,
                                    cfg["slippage_pct"] / 100))
    price, atr = scan["price"], scan["detail"]["atr"]
    daily_vol = max(scan["atr_pct"] / 100 * math.sqrt(24), 1e-6)
    deploy = calc.volatility_target_size(cfg["campaign_money"], 0.035,
                                         daily_vol, 0.8)
    c = {"product": product, "strategy": strategy, "state": "ACTIVE",
         "loss_policy": cfg["loss_policy"],
         "start_money": cfg["campaign_money"], "cash": cfg["campaign_money"],
         "vault": 0.0, "realized": 0.0, "fees": 0.0,
         "hwm": cfg["campaign_money"], "started": started,
         "ends": started + cfg["days"] * 86400, "close_reason": "",
         "last_price": price, "last_ts": started,
         "params": {"fee": fee, "hurdle": hurdle, "atr": atr,
                    "deploy": deploy, "cfg": dict(cfg),
                    "state_at_open": scan["state"]},
         "lots": []}
    if strategy == "CYCLE_GRID":
        spacing = calc.grid_spacing(hurdle, scan["atr_pct"] / 100, 1.5,
                                    hurdle, cfg["max_spacing_pct"] / 100)
        c["params"]["spacing"] = spacing
        # Geometric levels below price, equal lots, 20%+ stays cash.
        c["lots"] = [{"level": price * (1 - spacing) ** (i + 1),
                      "money": deploy / GRID_LOTS, "qty": 0.0,
                      "cost": 0.0, "sold_ts": None, "sold_price": None}
                     for i in range(GRID_LOTS)]
    else:
        d = scan["detail"]
        c["params"].update(
            entry_limit=min(d["ema20"] + 0.5 * atr,
                            d["swing_high"] - 0.5 * atr),
            invalidation=d["ema50"] - atr, peak=None, trail=None,
            partial_done=False, entered=False)
        c["lots"] = [{"level": c["params"]["entry_limit"], "money": deploy,
                      "qty": 0.0, "cost": 0.0, "sold_ts": None,
                      "sold_price": None}]
    return c


def _buy(c, lot, ts, price, reason, fills):
    fee_rate = c["params"]["fee"]
    money = min(lot["money"], c["cash"])
    if money < 10:                      # minimum notional, after sizing
        return False
    qty = float(calc.buy_quantity_from_budget(money, price, fee_rate))
    cost = float(calc.buy_cost(price, qty, fee_rate))
    lot.update(qty=qty, cost=cost)
    c["cash"] -= cost
    c["fees"] += cost - price * qty
    fills.append({"ts": ts, "side": "buy", "price": price, "quantity": qty,
                  "fee": cost - price * qty, "reason": reason})
    return True


def _sell(c, lot, ts, price, reason, fills, fraction=1.0):
    fee_rate, cfg = c["params"]["fee"], c["params"]["cfg"]
    qty = lot["qty"] * fraction
    if qty <= 0:
        return False
    proceeds = float(calc.sell_proceeds(price, qty, fee_rate))
    cost = lot["cost"] * fraction
    profit = proceeds - cost
    sweep = float(calc.profit_sweep(profit, cfg["vault_pct"] / 100))
    c["cash"] += proceeds - sweep
    c["vault"] += sweep                 # untouched from here on
    c["realized"] += profit
    c["fees"] += price * qty - proceeds
    lot["qty"] -= qty
    lot["cost"] -= cost
    if lot["qty"] <= 1e-12:
        lot.update(qty=0.0, cost=0.0, sold_ts=ts, sold_price=price)
    fills.append({"ts": ts, "side": "sell", "price": price,
                  "quantity": qty, "fee": price * qty - proceeds,
                  "reason": reason + ("; $%.2f to vault" % sweep
                                      if sweep else "")})
    return True


def campaign_equity(c, bid):
    held = [(l["qty"], bid, c["params"]["fee"])
            for l in c["lots"] if l["qty"] > 0]
    return float(calc.equity(c["cash"], held)) if held else c["cash"]


def advance(c, ts, low, high, close, scan_ts=None, regime_valid=True):
    """One tick. low/high are what really traded (a candle), or the
    live ask/bid. Sells of held lots go first, stops before profits,
    and a lot bought this tick is never sold this tick."""
    fills = []
    if c["state"] == "CLOSED":
        return fills
    p, cfg = c["params"], c["params"]["cfg"]
    fee, hold = p["fee"], c["loss_policy"] == "HOLD_FOR_PROFIT"
    active = c["state"] == "ACTIVE"
    if c["strategy"] == "CYCLE_GRID":
        for lot in c["lots"]:
            if lot["qty"] > 0:
                target = max(
                    lot["level"] * (1 + p["spacing"]),
                    float(calc.target_price_net_fraction(
                        lot["cost"], lot["qty"], fee,
                        cfg["margin_pct"] / 100)))
                if high >= target:
                    _sell(c, lot, ts, target, "grid target, fees cleared",
                          fills)
        if active:
            held = sum(l["qty"] for l in c["lots"])
            skew = calc.inventory_skew_fraction(
                held * close, max(p["deploy"], 1e-9), p["spacing"] / 2)
            for lot in c["lots"]:
                if lot["qty"] > 0:
                    continue
                level = lot["level"] * (1 + skew)
                if lot["sold_ts"] is not None:
                    # Buy-back: fee-aware below the actual sale, and
                    # only after a fresh scanner pass. Money sitting
                    # there is never a reason.
                    if not scan_ts or scan_ts <= lot["sold_ts"]:
                        continue
                    level = min(level, float(calc.rebuy_ceiling(
                        lot["sold_price"], p["hurdle"])))
                if low <= level:
                    _buy(c, lot, ts, level, "grid limit level", fills)
    else:                               # TREND_PULLBACK
        lot = c["lots"][0]
        if lot["qty"] > 0:
            p["peak"] = max(p["peak"] or high, high)
            p["trail"] = calc.trailing_stop_update(
                p["trail"], p["peak"], p["atr"], 2.5)
            break_even = float(calc.break_even_price(lot["cost"],
                                                     lot["qty"], fee))
            if low <= p["trail"] and (not hold or p["trail"] >= break_even):
                price = max(p["trail"] * (1 - cfg["slippage_pct"] / 100), low)
                if not hold or price >= break_even:
                    _sell(c, lot, ts, price, "ratchet ATR trailing exit",
                          fills)
                    c["state"], c["close_reason"] = "CLOSED", "trailing exit"
            elif not p["partial_done"]:
                target = float(calc.target_price_net_fraction(
                    lot["cost"], lot["qty"], fee, 2 * p["hurdle"]))
                if high >= target:
                    _sell(c, lot, ts, target, "partial profit, half",
                          fills, fraction=0.5)
                    p["partial_done"] = True
        elif active and not p["entered"]:
            if low <= p["entry_limit"] and close >= p["invalidation"]:
                if _buy(c, lot, ts, p["entry_limit"],
                        "pullback limit, trend still up", fills):
                    p.update(entered=True, peak=close)
    c["last_price"], c["last_ts"] = close, ts
    if c["state"] == "CLOSED":
        return fills
    value = campaign_equity(c, close)
    c["hwm"] = max(c["hwm"], value)
    boundary = calc.campaign_boundary_check(
        start_equity=c["start_money"], current_equity=value,
        high_water_mark=c["hwm"], profit_goal_fraction=cfg["goal_pct"] / 100,
        max_drawdown_fraction=cfg["drawdown_pct"] / 100,
        max_high_water_drawdown_fraction=cfg["drawdown_pct"] / 100,
        started_ms=int(c["started"] * 1000), now_ms=int(ts * 1000),
        max_duration_ms=int(cfg["days"] * 86400000),
        regime_valid=regime_valid)
    if boundary:
        held = any(l["qty"] > 0 for l in c["lots"])
        # Detection is identical under both policies; the action differs.
        if boundary == "PROFIT_GOAL" or not held or not hold:
            price = close * (1 - cfg["slippage_pct"] / 100)
            for lot in c["lots"]:
                if lot["qty"] > 0 and not (
                        hold and price < float(calc.break_even_price(
                            lot["cost"], lot["qty"], fee))):
                    _sell(c, lot, ts, price,
                          "campaign close: " + boundary, fills)
            if any(l["qty"] > 0 for l in c["lots"]):
                c["state"] = "SUSPENDED"
                c["close_reason"] = boundary + "; holding, no sale below break-even"
            else:
                c["state"], c["close_reason"] = "CLOSED", boundary
        else:
            c["state"] = "SUSPENDED"
            c["close_reason"] = (boundary + "; additions stopped, "
                                 "unrealised loss stands until price recovers")
    elif c["state"] == "SUSPENDED" and not any(l["qty"] > 0
                                               for l in c["lots"]):
        c["state"] = "CLOSED"
        c["close_reason"] = (c["close_reason"] or "suspended") + "; now flat"
    return fills


class SpotLanes:
    def __init__(self, farm, getter=None):
        self.farm = farm
        self.get = getter or PacedGetter()
        with farm.lock:
            farm.db.executescript(SCHEMA)
            farm.db.commit()

    def audit(self, kind, reason, payload=None, book=SPOT_BOOK):
        return self.farm.trading.audit(kind, reason, payload, book=book)

    # -- Joshua's numbers -------------------------------------------------
    def settings(self):
        out = {k: fnum(self.farm.get_setting("spot_" + k, ""))
               for k in SPOT_FIELDS}
        out["loss_policy"] = self.farm.get_setting("spot_loss_policy", "")
        return out

    def save_settings(self, values):
        for key, value in values.items():
            if key not in SPOT_FIELDS:
                continue
            text = str(value).strip()
            if not text:
                self.farm.set_setting("spot_" + key, "")
                continue
            n = float(text)
            label = SPOT_FIELDS[key][0]
            if key in ("paper_money", "campaign_money", "arb_money",
                       "days", "max_spacing_pct", "drawdown_pct") and n <= 0:
                raise ValueError(label + " must be above zero.")
            if key in ("goal_pct", "fee_pct", "slippage_pct",
                       "margin_pct") and n < 0:
                raise ValueError(label + " cannot be below zero.")
            if key == "vault_pct" and not 0 <= n <= 100:
                raise ValueError("Vault percent must be from 0 to 100.")
            if key in ("fee_pct", "drawdown_pct") and n >= 100:
                raise ValueError(label + " must be under 100.")
            self.farm.set_setting("spot_" + key, text)
        self.audit("spot-settings", "Joshua typed spot paper numbers.",
                   {k: v for k, v in self.settings().items() if v not in
                    (None, "")})
        return self.settings()

    def pick_loss_policy(self, policy):
        if policy not in LOSS_POLICIES:
            raise ValueError("Pick hold for profit or cut losses.")
        self.farm.set_setting("spot_loss_policy", policy)
        self.audit("spot-loss-policy", "Loss policy chosen: " + policy)
        return policy

    def missing(self, arb=False):
        s = self.settings()
        keys = (["arb_money", "fee_pct", "margin_pct"] if arb else
                [k for k in SPOT_FIELDS if k != "arb_money"])
        out = [SPOT_FIELDS[k][0] for k in keys if s[k] is None]
        if not arb and s["loss_policy"] not in LOSS_POLICIES:
            out.append("hold for profit or cut losses")
        if not arb and s["campaign_money"] and s["paper_money"] and \
                s["campaign_money"] > s["paper_money"]:
            out.append("campaign money no bigger than the spot money")
        return out

    # -- public data --------------------------------------------------------
    def _save_candles(self, product, rows):
        with self.farm.lock:
            self.farm.db.executemany(
                "INSERT OR REPLACE INTO spot_candles VALUES(?,?,?,?,?,?,?)",
                [(product, r[0], r[1], r[2], r[3], r[4], r[5])
                 for r in rows if len(r) >= 6])
            self.farm.db.commit()

    def candles(self, product, until=None):
        q = "SELECT * FROM spot_candles WHERE product=?"
        args = [product]
        if until is not None:
            q += " AND ts<=?"; args.append(until)
        return self.farm.q(q + " ORDER BY ts", args)

    def fetch_candles(self, coin, days=13, now=None):
        """Hourly closed candles, paged 300 at a time, paced."""
        now = time.time() if now is None else now
        end = int(now // HOUR * HOUR)
        start, got = end - int(days * 86400), 0
        while start < end:
            chunk_end = min(end, start + 300 * HOUR)
            url = ("%s/products/%s-USD/candles?granularity=3600&start=%s"
                   "&end=%s" % (COINBASE, coin, iso(start), iso(chunk_end)))
            rows = self.get(url)
            rows = [r for r in rows if r[0] + HOUR <= now]
            self._save_candles(coin + "-USD", rows)
            got += len(rows)
            start = chunk_end
        return got

    def ticker(self, coin):
        return self.get("%s/products/%s-USD/ticker" % (COINBASE, coin))

    # -- scanner -------------------------------------------------------------
    def _judge(self, coin, tick, candles, cfg, now):
        d = classify(candles)
        bid, ask = fnum(tick.get("bid")), fnum(tick.get("ask"))
        price = fnum(tick.get("price")) or bid
        reasons = []
        if not bid or not ask or ask < bid:
            reasons.append("bad or missing book")
            bid = ask = price or 0
        spread = calc.spread_bps(bid, ask) / 100 if bid else 99
        volume_usd = (fnum(tick.get("volume")) or 0) * (price or 0)
        if len(candles) < MIN_CANDLES:
            reasons.append("not enough history")
        if candles and now - (candles[-1]["ts"] + HOUR) > 2 * HOUR:
            reasons.append("stale candles")
        if volume_usd < 1_000_000:
            reasons.append("thin 24h volume")
        if spread > 0.5:
            reasons.append("wide spread")
        atr_pct = d["atr_pct"] or 0
        if not 0.03 <= atr_pct <= 3.0:
            reasons.append("volatility outside band")
        spacing, grid_ok = None, False
        if cfg.get("fee_pct") is None or cfg.get("max_spacing_pct") is None \
                or cfg.get("margin_pct") is None \
                or cfg.get("slippage_pct") is None:
            reasons.append("type your numbers to judge costs")
        else:
            fee = cfg["fee_pct"] / 100
            hurdle = float(calc.cost_hurdle(
                fee, fee, cfg["margin_pct"] / 100,
                cfg["slippage_pct"] / 100))
            if not calc.cycle_is_feasible(
                    atr_pct / 100 * math.sqrt(24), fee, fee,
                    cfg["margin_pct"] / 100, cfg["slippage_pct"] / 100,
                    spread / 100):
                reasons.append("typical move does not clear fees, spread, "
                               "slippage and margin")
            try:
                spacing = calc.grid_spacing(
                    hurdle, atr_pct / 100, 1.5, hurdle,
                    cfg["max_spacing_pct"] / 100) * 100
            except ValueError:
                reasons.append("cost hurdle wider than your widest spacing")
            ou = d.get("ou")
            grid_ok = bool(ou and ou["half_life_hours"] <= 72)
            if d["state"] == "RANGE" and not grid_ok:
                reasons.append("range, but mean reversion not measured")
        if d["state"] in ("DOWNTREND", "UNCLEAR"):
            reasons.append(d["state"].lower() + ": cash")
        score = calc.weighted_score(
            {"volume": min(1.0, volume_usd / 50_000_000),
             "spread": max(0.0, 1 - spread / 0.5),
             "movement": min(1.0, atr_pct / 0.6)},
            {"volume": 1, "spread": 1, "movement": 1})
        return {"ts": now, "product": coin + "-USD", "state": d["state"],
                "passed": 0 if reasons else 1, "price": price, "bid": bid,
                "ask": ask, "spread_pct": spread, "volume_usd": volume_usd,
                "atr_pct": atr_pct, "spacing_pct": spacing,
                "grid_ok": 1 if grid_ok else 0, "score": score,
                "reasons": "; ".join(reasons) or "passes", "detail": d}

    def scan(self, now=None, progress=None):
        now = time.time() if now is None else now
        cfg, rows, errors = self.settings(), [], []
        for i, (coin, _pair) in enumerate(COINS):
            if progress:
                progress("Scanning %s (%d of %d), public prices, paced."
                         % (coin, i + 1, len(COINS)), i, len(COINS))
            try:
                self.fetch_candles(coin, days=12, now=now)
                row = self._judge(coin, self.ticker(coin),
                                  self.candles(coin + "-USD")[-336:],
                                  cfg, now)
            except PublicDataError:
                raise
            except Exception as e:      # unknown means stop, for that coin
                errors.append("%s: %s" % (coin, e))
                continue
            self.farm.ex(
                "INSERT INTO spot_scans(ts,product,state,passed,price,bid,"
                "ask,spread_pct,volume_usd,atr_pct,spacing_pct,grid_ok,"
                "score,reasons,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (row["ts"], row["product"], row["state"], row["passed"],
                 row["price"], row["bid"], row["ask"], row["spread_pct"],
                 row["volume_usd"], row["atr_pct"], row["spacing_pct"],
                 row["grid_ok"], row["score"], row["reasons"],
                 json.dumps(row["detail"], default=str)))
            rows.append(row)
        rows.sort(key=lambda r: (not r["passed"], -r["score"]))
        passed = [r["product"] for r in rows if r["passed"]]
        self.audit("spot-scan",
                   "Scanned %d coins: %s." % (len(rows),
                   ", ".join(passed) + " pass" if passed
                   else "nothing qualifies, stay in cash"),
                   {"errors": errors})
        return {"rows": rows, "errors": errors, "ts": now}

    def latest_scans(self):
        last = self.farm.one("SELECT MAX(ts) ts FROM spot_scans")
        if not last or last["ts"] is None:
            return []
        rows = self.farm.q("SELECT * FROM spot_scans WHERE ts=? "
                           "ORDER BY passed DESC, score DESC", (last["ts"],))
        for r in rows:
            r["detail"] = json.loads(r["detail"] or "{}")
        return rows

    # -- campaigns -----------------------------------------------------------
    def campaigns(self):
        rows = self.farm.q("SELECT * FROM spot_campaigns WHERE book=? "
                           "ORDER BY id DESC", (SPOT_BOOK,))
        for r in rows:
            r["params"], r["lots"] = json.loads(r["params"]), json.loads(r["lots"])
        return rows

    def _store(self, c):
        vals = (SPOT_BOOK, c["product"], c["strategy"], c["state"],
                c["loss_policy"], c["start_money"], c["cash"], c["vault"],
                c["realized"], c["fees"], c["hwm"], c["started"], c["ends"],
                json.dumps(c["params"]), json.dumps(c["lots"]),
                c["last_price"], c["last_ts"], c["close_reason"])
        if c.get("id"):
            self.farm.ex(
                "UPDATE spot_campaigns SET book=?,product=?,strategy=?,"
                "state=?,loss_policy=?,start_money=?,cash=?,vault=?,"
                "realized=?,fees=?,hwm=?,started=?,ends=?,params=?,lots=?,"
                "last_price=?,last_ts=?,close_reason=? WHERE id=?",
                vals + (c["id"],))
            return c["id"]
        c["id"] = self.farm.ex(
            "INSERT INTO spot_campaigns(book,product,strategy,state,"
            "loss_policy,start_money,cash,vault,realized,fees,hwm,started,"
            "ends,params,lots,last_price,last_ts,close_reason) "
            "VALUES(%s)" % ",".join("?" * 18), vals)
        return c["id"]

    def balance(self):
        cfg, rows = self.settings(), self.campaigns()
        open_rows = [r for r in rows if r["state"] != "CLOSED"]
        closed = [r for r in rows if r["state"] == "CLOSED"]
        vault = sum(r["vault"] for r in rows)
        available = None if cfg["paper_money"] is None else round(
            cfg["paper_money"]
            - sum(r["start_money"] for r in open_rows)
            + sum(r["cash"] - r["start_money"] for r in closed), 6)
        return {"available": available, "vault": round(vault, 6),
                "open": len(open_rows),
                "realized": round(sum(r["realized"] for r in rows), 6),
                "fees": round(sum(r["fees"] for r in rows), 6)}

    def start_campaign(self, product, now=None):
        """Strategy proposes; this risk check disposes, in words."""
        now = time.time() if now is None else now
        def refuse(why):
            self.audit("spot-refused", why, {"product": product})
            return {"ok": False, "reason": why}
        missing = self.missing()
        if missing:
            return refuse("Still needed: " + ", ".join(missing) + ".")
        if self.farm.get_setting("trading_stopped") == "1":
            return refuse("New trades are stopped. Resume paper trades first.")
        scan = next((r for r in self.latest_scans()
                     if r["product"] == product), None)
        if not scan:
            return refuse("No scan for %s yet. Press Scan Coins." % product)
        if now - scan["ts"] > FRESH_SECONDS:
            return refuse("That scan is stale. Press Scan Coins again; "
                          "unknown means stop.")
        if not scan["passed"]:
            return refuse("Risk refuses %s: %s." % (product, scan["reasons"]))
        if any(r["product"] == product and r["state"] != "CLOSED"
               for r in self.campaigns()):
            return refuse("%s already has an open campaign." % product)
        cfg = self.settings()
        if (self.balance()["available"] or 0) < cfg["campaign_money"]:
            return refuse("Not enough fake spot money free; the vault is "
                          "never spent.")
        strategy = ("CYCLE_GRID" if scan["state"] == "RANGE"
                    else "TREND_PULLBACK")
        c = make_campaign(product, strategy, cfg, scan, now)
        self._store(c)
        why = ("%s campaign on %s: $%.2f of its own money, %.2f%% goal, "
               "%.2f%% drawdown, %g days, %s. %s"
               % (strategy, product, cfg["campaign_money"], cfg["goal_pct"],
                  cfg["drawdown_pct"], cfg["days"], cfg["loss_policy"],
                  ("Equal limit lots at %.2f%% spacing, cash reserve kept."
                   % (c["params"]["spacing"] * 100)
                   if strategy == "CYCLE_GRID" else
                   "Waits for a pullback to $%.4f; no averaging down."
                   % c["params"]["entry_limit"])))
        self.audit("spot-campaign-open", why, {"id": c["id"]})
        return {"ok": True, "reason": why, "campaign": c}

    def update_paper(self, now=None):
        now = time.time() if now is None else now
        scans = {r["product"]: r for r in self.latest_scans()}
        notes = []
        for c in self.campaigns():
            if c["state"] == "CLOSED":
                continue
            coin = c["product"].split("-")[0]
            tick = self.ticker(coin)
            bid, ask = fnum(tick.get("bid")), fnum(tick.get("ask"))
            if not bid or not ask or ask < bid:
                notes.append("%s: bad book, stopped, nothing guessed"
                             % c["product"])
                continue
            scan = scans.get(c["product"])
            fresh = scan and now - scan["ts"] <= FRESH_SECONDS
            regime_valid = True
            if fresh:
                regime_valid = scan["state"] == c["params"]["state_at_open"]
            fills = advance(c, now, ask, bid, bid,
                            scan_ts=scan["ts"] if fresh and scan["passed"]
                            else None, regime_valid=regime_valid)
            self._store(c)
            for f in fills:
                self.farm.ex("INSERT INTO spot_fills(campaign_id,ts,side,"
                             "price,quantity,fee,reason) VALUES(?,?,?,?,?,?,?)",
                             (c["id"], f["ts"], f["side"], f["price"],
                              f["quantity"], f["fee"], f["reason"]))
                self.audit("spot-fill", "%s %s %.8f at $%.4f: %s"
                           % (c["product"], f["side"], f["quantity"],
                              f["price"], f["reason"]), {"id": c["id"]})
            notes.append("%s $%.4f, %s, %d fill(s)%s"
                         % (c["product"], bid, c["state"], len(fills),
                            "; " + c["close_reason"] if c["close_reason"]
                            else ""))
        return notes or ["No open spot campaigns. Cash is a valid position."]

    # -- backtest ---------------------------------------------------------------
    def backtest(self, days=30, now=None, progress=None, download=True):
        """Real hourly history, decisions on closed candles only.

        Every day each coin is judged on the candles before that day;
        a qualifying coin runs one campaign through the candles after
        it, limit fills inside those candles, fees, spread allowance
        in the hurdle, slippage on closes, daily fresh-scan and regime
        rechecks. Campaigns never overlap on a coin. Each campaign
        reuses the typed campaign money, so totals are campaign
        results added up, not one portfolio, and a coin still holding
        at the end is reported stuck, never quietly sold at a profit.
        """
        now = time.time() if now is None else now
        missing = self.missing()
        if missing:
            raise ValueError("Still needed: " + ", ".join(missing) + ".")
        cfg = self.settings()
        results, candle_count = [], 0
        for i, (coin, _pair) in enumerate(COINS):
            if progress:
                progress("Testing %s on real hourly history (%d of %d)."
                         % (coin, i + 1, len(COINS)), i, len(COINS))
            if download:
                self.fetch_candles(coin, days=days + 14, now=now)
            rows = [r for r in self.candles(coin + "-USD")
                    if r["ts"] >= now - (days + 14) * 86400]
            candle_count += len(rows)
            idx = max(MIN_CANDLES + 48, len(rows) - days * 24)
            while idx < len(rows) - 1:
                past, at = rows[:idx], rows[idx]["ts"]
                tick = {"bid": past[-1]["close"], "ask": past[-1]["close"],
                        "price": past[-1]["close"],
                        "volume": sum(r["volume"] for r in past[-24:])}
                scan = self._judge(coin, tick, past[-336:], cfg, at)
                # Backtest spread is unknown, not zero: the hurdle
                # already carries fees, slippage and margin, and the
                # report says spread could not be measured.
                if not scan["passed"]:
                    idx += 24
                    continue
                strategy = ("CYCLE_GRID" if scan["state"] == "RANGE"
                            else "TREND_PULLBACK")
                c = make_campaign(coin + "-USD", strategy, cfg, scan, at)
                j, scan_ts, fills = idx, at, 0
                while j < len(rows) and c["state"] != "CLOSED":
                    r = rows[j]
                    regime_valid = True
                    if (j - idx) % 24 == 0 and j > idx:
                        d = classify(rows[:j][-336:])
                        regime_valid = d["state"] == scan["state"]
                        if regime_valid:
                            scan_ts = r["ts"]
                    fills += len(advance(
                        c, r["ts"] + HOUR, r["low"], r["high"], r["close"],
                        scan_ts=scan_ts, regime_valid=regime_valid))
                    j += 1
                    if c["state"] == "SUSPENDED" and \
                            r["ts"] > c["ends"] + 14 * 86400:
                        break
                held = sum(l["qty"] for l in c["lots"])
                results.append({
                    "product": c["product"], "strategy": strategy,
                    "state": c["state"], "started": at,
                    "realized": round(c["realized"], 4),
                    "vault": round(c["vault"], 4),
                    "fees": round(c["fees"], 4), "fills": fills,
                    "equity": round(campaign_equity(c, c["last_price"]), 4),
                    "stuck": bool(held), "reason": c["close_reason"]})
                idx = max(j, idx + 24)
        closed = [r for r in results if r["state"] == "CLOSED"]
        summary = {
            "days": days, "candles": candle_count,
            "campaigns": len(results), "closed": len(closed),
            "stuck": sum(r["stuck"] for r in results),
            "fills": sum(r["fills"] for r in results),
            "realized": round(sum(r["realized"] for r in results), 2),
            "fees": round(sum(r["fees"] for r in results), 2),
            "vault": round(sum(r["vault"] for r in results), 2),
            "equity_change": round(sum(r["equity"] + r["vault"]
                                       - cfg["campaign_money"]
                                       for r in results), 2),
            "results": results}
        summary["text"] = (
            "%d coins, %d real hourly candles, %d campaigns (%d closed, "
            "%d still holding), %d fills. Campaign results added up: "
            "%s realised, $%.2f fees, $%.2f to vault, %s marked "
            "change including coins still held. Hourly candles cannot "
            "show the real spread or the order inside an hour, so this "
            "is a test, not proof of an edge and not a promise."
            % (len(COINS), candle_count, len(results), len(closed),
               summary["stuck"], summary["fills"],
               "-$%.2f" % abs(summary["realized"])
               if summary["realized"] < 0 else "$%.2f" % summary["realized"],
               summary["fees"], summary["vault"],
               "-$%.2f" % abs(summary["equity_change"])
               if summary["equity_change"] < 0
               else "$%.2f" % summary["equity_change"]))
        self.farm.set_setting("spot_last_backtest",
                              json.dumps(summary, default=str))
        self.audit("spot-backtest", summary["text"],
                   {k: summary[k] for k in summary if k != "results"})
        return summary

    def last_backtest(self):
        text = self.farm.get_setting("spot_last_backtest", "")
        return json.loads(text) if text else None

    # -- true arbitrage, separate money and records ----------------------------
    def arbitrage_scan(self, now=None, progress=None):
        """Executable depth on both books, both fees, strict margin.

        Paper detection and grading only: it assumes the typed fake
        money already sits as cash on one venue and coin on the other,
        because a transfer never arrives in time. No legs are placed,
        so one-leg risk is named, not simulated away.
        """
        now = time.time() if now is None else now
        missing = self.missing(arb=True)
        if missing:
            raise ValueError("Still needed: " + ", ".join(missing) + ".")
        cfg = self.settings()
        fee = cfg["fee_pct"] / 100
        rows = []
        for i, (coin, pair) in enumerate(COINS):
            if progress:
                progress("Checking both books for %s (%d of %d)."
                         % (coin, i + 1, len(COINS)), i, len(COINS))
            cb = self.get("%s/products/%s-USD/book?level=2" % (COINBASE, coin))
            kr = self.get("%s/Depth?pair=%s&count=25" % (KRAKEN, pair))
            if kr.get("error"):
                raise PublicDataError("Kraken said: %s" % kr["error"])
            book = next(iter(kr["result"].values()))
            books = {
                "Coinbase": {"bids": [(float(a), float(b))
                                      for a, b, *_ in cb["bids"][:25]],
                             "asks": [(float(a), float(b))
                                      for a, b, *_ in cb["asks"][:25]]},
                "Kraken": {"bids": [(float(a), float(b))
                                    for a, b, *_ in book["bids"][:25]],
                           "asks": [(float(a), float(b))
                                    for a, b, *_ in book["asks"][:25]]}}
            best = None
            for buy_at, sell_at in (("Coinbase", "Kraken"),
                                    ("Kraken", "Coinbase")):
                asks, bids = books[buy_at]["asks"], books[sell_at]["bids"]
                if not asks or not bids:
                    continue
                qty = calc.depth_limited_quantity(
                    sum(q for _p, q in asks), sum(q for _p, q in bids),
                    cfg["arb_money"], asks[0][0], fee,
                    cfg["arb_money"] / asks[0][0],
                    cfg["arb_money"] / asks[0][0])
                qty = float(qty)
                if qty * asks[0][0] < 10:
                    continue
                bw, sw = calc.walk_book(asks, qty), calc.walk_book(bids, qty)
                if bw.unfilled or sw.unfilled:
                    continue
                ev = calc.direct_arbitrage(
                    bw.vwap, sw.vwap, qty, fee, fee,
                    cfg["arb_money"] * cfg["margin_pct"] / 100)
                row = {"ts": now, "product": coin + "-USD",
                       "direction": "buy %s, sell %s" % (buy_at, sell_at),
                       "quantity": qty, "buy_vwap": float(bw.vwap),
                       "sell_vwap": float(sw.vwap),
                       "net": float(ev.net_profit),
                       "executable": 1 if ev.executable else 0,
                       "reason": ("clears both fees and your margin on "
                                  "real depth; paper only, one-leg risk "
                                  "not simulated" if ev.executable else
                                  "does not clear both fees plus your margin")}
                if best is None or row["net"] > best["net"]:
                    best = row
            if best:
                rows.append(best)
                self.farm.ex(
                    "INSERT INTO arb_scans(ts,book,product,direction,"
                    "quantity,buy_vwap,sell_vwap,net,executable,reason) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (now, ARB_BOOK, best["product"], best["direction"],
                     best["quantity"], best["buy_vwap"], best["sell_vwap"],
                     best["net"], best["executable"], best["reason"]))
        found = [r for r in rows if r["executable"]]
        self.audit("arbitrage-scan",
                   "Checked %d coins on both books: %d clear both fees "
                   "plus margin. Separate fake money, no legs placed."
                   % (len(rows), len(found)), book=ARB_BOOK)
        return rows

    def latest_arbitrage(self):
        last = self.farm.one("SELECT MAX(ts) ts FROM arb_scans")
        if not last or last["ts"] is None:
            return []
        return self.farm.q("SELECT * FROM arb_scans WHERE ts=? "
                           "ORDER BY net DESC", (last["ts"],))

    def status_text(self):
        scans, b, arb = self.latest_scans(), self.balance(), \
            self.latest_arbitrage()
        return ("Spot paper: %s. %d coins in the last scan, %d pass; "
                "%d open campaigns, $%.2f realised, $%.2f fees, $%.2f "
                "untouched vault. Arbitrage is separate money: %d coins "
                "checked, %d clear both fees plus margin. Live is "
                "disabled until the four gates are earned."
                % ("no numbers typed yet" if b["available"] is None
                   else "$%.2f free" % b["available"], len(scans),
                   sum(r["passed"] for r in scans), b["open"],
                   b["realized"], b["fees"], b["vault"], len(arb),
                   sum(r["executable"] for r in arb)))

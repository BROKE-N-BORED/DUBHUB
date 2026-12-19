"""Learned allocation: how much of each platform's own money a
pick may use, decided by that platform's own record -- not by
fixed constants.

Joshua's order (2026-12-18): the 5% per-trade cap and the 10%
event-group cap in governor.py were the assistant's fixed
numbers, and he rejected them. What replaces them:

* Every platform has its own paper account (money.py). Sizing
  for a pick is judged against ITS platform's balance, never
  the whole pot.
* Each platform has sizing parameters -- an effective Kelly
  fraction, a per-trade risk bound and an event-group bound as
  fractions of the platform's own balance, and a share weight
  that splits new money between platforms. They START at the
  old research priors (fractional Kelly 0.10-0.25 by graded
  skill, 5% per-trade, 10% per-group -- the numbers that used
  to be constants) and are then ADJUSTED, per platform, by an
  allocation analyst reading that platform's own allocation
  outcomes: size chosen vs result after fees. Every adjustment
  is written to ``allocation_adjustments`` with its before and
  after values and the evidence behind it, so the Learning map
  can show exactly what changed and what happened next.
* A trade also has a MINIMUM VIABLE SIZE computed from its own
  numbers (the venue's own minimum and enough contracts that
  one contract's granularity and the exact fee stop dominating
  the trade). The learned bound never sizes below it: if the
  platform's free cash cannot fund the minimum viable size,
  the pick is refused and the reason says so in plain words.
  On a small balance the minimum viable size is therefore a
  LARGER share of the account than on a big one -- the sizing
  follows the fee math, not a fixed percent.
* The hard safety floor is NOT here and did not move: the
  governor's drawdown taper, loss-streak cooldown and narrow
  lockout, the Emergency Stop, fresh-quote rechecks, real
  executable prices and exact fees all still bind exactly as
  before. This module only decides size bounds; it never
  picks, never analyzes a market, and never places anything.

The AllocationAnalyst is an ANALYZER role (architecture.py's
rule: analyzers only analyze). It reads the platform's settled
record and the governor's metrics, and writes parameter
adjustments. It is run by the history/records crew's pass, the
same crew that runs the learning cycle -- never by a picker.
"""
import json
import math
import time

PLATFORMS = ("kalshi", "polymarket", "coins")
PLATFORM_LANES = {"kalshi": ("kalshi", "shadow-kalshi"),
                  "polymarket": ("polymarket",),
                  "coins": ("coins", "shadow-coins")}


def _platform_of_lane(lane):
    for p, lanes in PLATFORM_LANES.items():
        if lane in lanes:
            return p
    return None

# Starting priors -- the values the old constants held, kept
# ONLY as the values a platform starts from before its own
# allocation record exists. Every one of them is adjustable by
# the analyst, per platform, from recorded evidence.
PRIOR_MAX_RISK_FRACTION = 0.05    # was governor.PER_TRADE_CAP
PRIOR_GROUP_FRACTION = 0.10       # was governor.EVENT_GROUP_CAP
PRIOR_SHARE_WEIGHT = 1.0

# The learned ranges the analyst may move a parameter inside.
# They are the guardrails of the learning itself (a parameter
# cannot be learned to zero or to the whole account in one
# step), stated here once, in the open.
FRACTION_MIN, FRACTION_MAX = 0.05, 0.35
MAX_RISK_MIN, MAX_RISK_MAX = 0.02, 0.20
GROUP_MIN, GROUP_MAX = 0.04, 0.30
SHARE_MIN, SHARE_MAX = 0.5, 2.0
MAX_STEP = 0.10            # biggest relative move per review
MIN_NEW_SETTLED = 20       # outcomes before sizing learns
MIN_SHARE_SETTLED = 10     # outcomes before share weights learn
REVIEW_THROTTLE = 600      # seconds between analyst passes

SCHEMA = """
CREATE TABLE IF NOT EXISTS allocation_params(
 platform TEXT PRIMARY KEY, kelly_fraction REAL,
 max_risk_fraction REAL, group_fraction REAL, share_weight REAL,
 updated_ts REAL, version INTEGER);
CREATE TABLE IF NOT EXISTS allocation_adjustments(
 id INTEGER PRIMARY KEY, ts REAL, platform TEXT, param TEXT,
 before_value REAL, after_value REAL, evidence TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS allocation_reviews(
 id INTEGER PRIMARY KEY, ts REAL, platform TEXT, plain TEXT,
 evidence TEXT);
"""


def ensure_schema(farm):
    if getattr(farm, "_alloc_schema_done", False):
        return
    farm.db.executescript(SCHEMA)
    farm._alloc_schema_done = True


def _num(v):
    try:
        out = float(v)
        return out if math.isfinite(out) else None
    except (TypeError, ValueError):
        return None


def _clamp(v, lo, hi):
    return max(lo, min(hi, float(v)))


def _seed_fraction(farm, platform, now):
    """The prior Kelly fraction: the governor's current
    skill-based fraction for the lane (itself 0.10 at the
    floor, up to 0.25 earned). Falls back to the floor when
    the governor cannot judge."""
    try:
        from . import governor
        verdict = governor.evaluate(farm, platform, now)
        frac = _num(verdict.get("fraction"))
        if frac and frac > 0:
            return frac
    except Exception:
        pass
    return 0.10


def params_for(farm, platform, now=None, create=True):
    """This platform's current allocation parameters, seeded
    from the priors on first read. The seed row records where
    the platform started. With create=False the call is
    strictly read-only -- no schema, no seed row, no commit --
    which is the only form the pick allocator may use inside
    its one-commit batch; an unseeded platform reads as its
    priors with version 0."""
    now = time.time() if now is None else now
    if not create:
        tables = {r[0] for r in farm.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "allocation_params" not in tables:
            return {"platform": platform,
                    "kelly_fraction": _seed_fraction(
                        farm, platform, now),
                    "max_risk_fraction": PRIOR_MAX_RISK_FRACTION,
                    "group_fraction": PRIOR_GROUP_FRACTION,
                    "share_weight": PRIOR_SHARE_WEIGHT,
                    "version": 0, "updated_ts": now}
    else:
        ensure_schema(farm)
    row = farm.one("SELECT * FROM allocation_params WHERE "
                   "platform=?", (platform,))
    if row:
        return {"platform": platform,
                "kelly_fraction": float(row["kelly_fraction"]),
                "max_risk_fraction": float(row["max_risk_fraction"]),
                "group_fraction": float(row["group_fraction"]),
                "share_weight": float(row["share_weight"]),
                "version": int(row.get("version") or 1),
                "updated_ts": row.get("updated_ts")}
    seed = {"platform": platform,
            "kelly_fraction": _seed_fraction(farm, platform, now),
            "max_risk_fraction": PRIOR_MAX_RISK_FRACTION,
            "group_fraction": PRIOR_GROUP_FRACTION,
            "share_weight": PRIOR_SHARE_WEIGHT,
            "version": 1, "updated_ts": now}
    if not create:
        seed["version"] = 0
        return seed
    with farm.lock:
        was = farm.db.in_transaction
        farm.db.execute(
            "INSERT OR IGNORE INTO allocation_params(platform,"
            "kelly_fraction,max_risk_fraction,group_fraction,"
            "share_weight,updated_ts,version) VALUES(?,?,?,?,?,?,1)",
            (platform, seed["kelly_fraction"],
             seed["max_risk_fraction"], seed["group_fraction"],
             seed["share_weight"], now))
        if not was:
            farm.db.commit()
    return seed


def share_weights(farm, now=None):
    """{platform: weight} for splitting new money (a fresh
    start, or fake money added later) between the platforms.
    Equal until the analyst has evidence to move them."""
    now = time.time() if now is None else now
    return {p: params_for(farm, p, now)["share_weight"]
            for p in PLATFORMS}


def minimum_viable_size(lane, price=None, min_order_size=None):
    """The smallest size at which this trade's own fee math
    stops dominating it, from the trade's own numbers: the
    venue's own minimum order, in dollars.

    Where the venue charges a fixed minimum (coins: a $10
    minimum order; Polymarket: a minimum share count), that
    minimum IS the floor -- under it the trade cannot exist
    at all, and just above it the fixed minimum still eats
    the trade's economics, which is exactly what strangles
    a too-small account.  Where the fee is per contract
    (Kalshi), the fee drag per dollar is the same at any
    size, so the floor is one contract at its real
    fee-loaded cost -- inventing a larger floor would be a
    fixed choke of exactly the kind Joshua removed."""
    from . import ev
    platform = _platform_of_lane(lane)
    price = float(price or 0.0)
    venue = ev.venue_minimum(lane or "kalshi", price=price,
                             min_order_size=min_order_size)
    dollars = float(venue.get("dollars") or 0.0)
    if platform == "kalshi" and price and 0 < price < 1:
        # One contract at its real fee-loaded cost.
        from .money import kalshi_taker_fee
        dollars = max(dollars, price + kalshi_taker_fee(1, price))
    return round(dollars, 4)


def bound_for(params, platform_worth, min_viable, cash_left):
    """The most this one pick may use, in dollars: the learned
    per-trade bound (a fraction of the platform's own balance),
    never below the trade's minimum viable size, never above
    the platform's free cash. Returns (dollars, which_bound) so
    the refusal text can name the real cause."""
    learned = float(params["max_risk_fraction"]) \
        * float(platform_worth or 0.0)
    bound = max(learned, float(min_viable or 0.0))
    which = "learned bound" if learned >= float(min_viable or 0.0) \
        else "fee minimum"
    if cash_left is not None and bound > float(cash_left):
        bound = max(0.0, float(cash_left))
        which = "platform cash"
    return round(bound, 4), which


def campaign_bound_for(params, platform_worth, viable_minimum,
                       cash_left):
    """The learned bound for a whole coin campaign. A campaign
    is one coin's entire shared bet -- a group, not a single
    trade -- so it is bound by the platform's learned GROUP
    fraction over its own balance (never under the campaign's
    own viable minimum, never over its free cash). Each lot
    inside the campaign is still sized by the campaign engine's
    own dynamic money."""
    learned = float(params["group_fraction"]) \
        * float(platform_worth or 0.0)
    bound = max(learned, float(viable_minimum or 0.0))
    if cash_left is not None and bound > float(cash_left):
        return max(0.0, float(cash_left)), "platform cash"
    if float(viable_minimum or 0.0) >= learned:
        return bound, "campaign minimum"
    return bound, "learned bound"


def group_bound_for(params, platform_worth, already):
    """The most one event group may hold in total, in dollars:
    the learned group bound for the platform minus what the
    group already holds."""
    return round(max(0.0, float(params["group_fraction"])
                     * float(platform_worth or 0.0)
                     - float(already or 0.0)), 4)


# ------------------------------------------------------------------
# The allocation analyst: one per platform, analyzes only.
# ------------------------------------------------------------------

def _settled_since(farm, platform, since_ts):
    lanes = PLATFORM_LANES[platform]
    marks = ",".join("?" * len(lanes))
    rows = farm.q(
        "SELECT * FROM dynamic_picks WHERE lane IN (%s) AND "
        "state IN ('settled','closed') AND pnl IS NOT NULL AND "
        "COALESCE(outcome_ts, created)>? ORDER BY "
        "COALESCE(outcome_ts, created), id" % marks,
        tuple(lanes) + (since_ts,)) or []
    return rows


def _outcome_stats(rows):
    n = len(rows)
    net = sum(float(r.get("pnl") or 0) for r in rows)
    cost = 0.0
    fees = 0.0
    for r in rows:
        filled = float(r.get("filled") or 0)
        if filled and r.get("avg_price") is not None:
            cost += filled * float(r["avg_price"]) \
                + float(r.get("fee") or 0)
        else:
            cost += float(r.get("dollars") or 0)
        fees += float(r.get("fee") or 0) \
            + float(r.get("exit_fee") or 0)
    return {"n": n, "net": round(net, 4),
            "cost": round(cost, 4), "fees": round(fees, 4),
            "ret_on_cost": round(net / cost, 6) if cost > 0 else None,
            "fee_drag": round(fees / cost, 6) if cost > 0 else None}


class AllocationAnalyst:
    """One platform's allocation analyst. ANALYZES ONLY: it
    reads the platform's settled allocation outcomes (what size
    was chosen, what came back after fees) and the governor's
    metrics, and adjusts the platform's sizing parameters
    within their learned ranges. Every adjustment is recorded
    with before/after values and the evidence behind it. It
    never picks, never sizes a live pick, and never touches
    another platform's parameters."""

    def __init__(self, farm, platform):
        if platform not in PLATFORMS:
            raise ValueError("unknown platform %r" % platform)
        self.farm = farm
        self.platform = platform
        ensure_schema(farm)

    def _adjust(self, param, before, after, evidence, reason, now):
        farm = self.farm
        farm.ex("INSERT INTO allocation_adjustments(ts, platform,"
                " param, before_value, after_value, evidence, "
                "reason) VALUES(?,?,?,?,?,?,?)",
                (now, self.platform, param, before, after,
                 json.dumps(evidence, default=str), reason))
        farm.ex("UPDATE allocation_params SET %s=?, "
                "updated_ts=?, version=COALESCE(version,1)+1 "
                "WHERE platform=?" % param, (after, now,
                                            self.platform))
        return {"param": param, "before": before, "after": after,
                "reason": reason}

    def review(self, now=None):
        now = time.time() if now is None else now
        farm = self.farm
        params = params_for(farm, self.platform, now)
        last = farm.one("SELECT MAX(ts) ts FROM allocation_reviews "
                        "WHERE platform=?", (self.platform,))
        since = float((last or {}).get("ts") or 0.0)
        rows = _settled_since(farm, self.platform, since)
        stats = _outcome_stats(rows)
        adjustments = []
        evidence = {"platform": self.platform, "since": since,
                    "new_settled": stats,
                    "params_before": {k: params[k] for k in (
                        "kelly_fraction", "max_risk_fraction",
                        "group_fraction", "share_weight")}}
        if stats["n"] >= MIN_NEW_SETTLED \
                and stats["ret_on_cost"] is not None:
            prior = _seed_fraction(farm, self.platform, now)
            ret = stats["ret_on_cost"]
            factor = 1.0 + (MAX_STEP if ret > 0.02 else
                            -MAX_STEP if ret < -0.02 else 0.0)
            target = _clamp(0.75 * params["kelly_fraction"] * factor
                            + 0.25 * prior,
                            FRACTION_MIN, FRACTION_MAX)
            step_cap = params["kelly_fraction"] * MAX_STEP
            new = params["kelly_fraction"] + _clamp(
                target - params["kelly_fraction"],
                -step_cap, step_cap)
            new = round(_clamp(new, FRACTION_MIN, FRACTION_MAX), 6)
            if abs(new - params["kelly_fraction"]) >= 0.002:
                adjustments.append(self._adjust(
                    "kelly_fraction", params["kelly_fraction"], new,
                    evidence,
                    "%s allocation review: %d new settled picks "
                    "returned %+.2f%% on the money they used after "
                    "fees, so its Kelly fraction moves %.3f -> "
                    "%.3f (the governor's skill prior is %.3f; the "
                    "learned range is %.2f-%.2f)."
                    % (self.platform.capitalize(), stats["n"],
                       100 * ret, params["kelly_fraction"], new,
                       prior, FRACTION_MIN, FRACTION_MAX), now))
                params = dict(params, kelly_fraction=new)
            drag = stats["fee_drag"]
            if drag is not None:
                new_risk = params["max_risk_fraction"]
                if drag > 0.08 and stats["net"] < 0:
                    new_risk = params["max_risk_fraction"] * 0.95
                elif drag < 0.03 and stats["net"] > 0:
                    new_risk = params["max_risk_fraction"] * 1.05
                new_risk = round(_clamp(new_risk, MAX_RISK_MIN,
                                        MAX_RISK_MAX), 6)
                if abs(new_risk - params["max_risk_fraction"]) \
                        >= 0.001:
                    adjustments.append(self._adjust(
                        "max_risk_fraction",
                        params["max_risk_fraction"], new_risk,
                        evidence,
                        "%s allocation review: fees took %.1f%% "
                        "of the money its %d new settled picks "
                        "used and they netted $%+.2f, so its "
                        "per-trade bound moves %.1f%% -> %.1f%% "
                        "of its own balance."
                        % (self.platform.capitalize(), 100 * drag,
                           stats["n"], stats["net"],
                           100 * params["max_risk_fraction"],
                           100 * new_risk), now))
                    params = dict(params, max_risk_fraction=new_risk)
            ret_g = stats["ret_on_cost"]
            new_group = params["group_fraction"]
            if ret_g < -0.05:
                new_group = params["group_fraction"] * 0.95
            elif ret_g > 0.05:
                new_group = params["group_fraction"] * 1.05
            new_group = round(_clamp(new_group, GROUP_MIN,
                                     GROUP_MAX), 6)
            if abs(new_group - params["group_fraction"]) >= 0.001:
                adjustments.append(self._adjust(
                    "group_fraction", params["group_fraction"],
                    new_group, evidence,
                    "%s allocation review: its new settled picks "
                    "returned %+.2f%% on their money, so the most "
                    "one event group may hold moves %.1f%% -> "
                    "%.1f%% of its own balance."
                    % (self.platform.capitalize(), 100 * ret_g,
                       100 * params["group_fraction"],
                       100 * new_group), now))
                params = dict(params, group_fraction=new_group)
        plain = ("%s allocation review: %d new settled picks "
                 "(net $%+.2f on $%.2f used, fees $%.2f); %s."
                 % (self.platform.capitalize(), stats["n"],
                    stats["net"], stats["cost"], stats["fees"],
                    ("adjustments: " + "; ".join(
                        "%s %.4g -> %.4g" % (a["param"], a["before"],
                                             a["after"])
                        for a in adjustments))
                    if adjustments else
                    "no parameter moved (needs %d new settled "
                    "picks with a clear result; it has %d)"
                    % (MIN_NEW_SETTLED, stats["n"])))
        farm.ex("INSERT INTO allocation_reviews(ts, platform, "
                "plain, evidence) VALUES(?,?,?,?)",
                (now, self.platform, plain,
                 json.dumps(evidence, default=str)))
        return {"platform": self.platform, "stats": stats,
                "adjustments": adjustments, "plain": plain,
                "params": params_for(farm, self.platform, now)}


def review_all(farm, now=None):
    """Every platform's allocation analyst reviews its own
    record, then share weights are re-judged across platforms:
    a platform whose settled picks return more per dollar than
    the cross-platform average earns a larger share of new
    money, and one returning less earns a smaller share. Run
    by the history/records crew, throttled; the analysts write
    parameters and records, never picks."""
    now = time.time() if now is None else now
    ensure_schema(farm)
    try:
        last = float(farm.get_setting("allocation_last_review", "")
                     or 0)
    except Exception:
        last = 0.0
    if now - last < REVIEW_THROTTLE:
        return {"skipped": "the allocation analysts reviewed "
                           "%.0fs ago" % (now - last)}
    farm.set_setting("allocation_last_review", str(now))
    out = {"ran": True, "ts": now, "platforms": {}}
    stats = {}
    for p in PLATFORMS:
        try:
            res = AllocationAnalyst(farm, p).review(now)
            out["platforms"][p] = res
            stats[p] = res["stats"]
        except Exception as e:
            out["platforms"][p] = {"error": "%s: %s"
                                   % (type(e).__name__, e)}
    # Share weights across platforms, from the same windows the
    # analysts just read (all settled since the epoch is too
    # blunt; each analyst's window is since its last review --
    # for the share judgment use the full settled record's
    # return per dollar, which is the standing evidence).
    full = {}
    for p in PLATFORMS:
        rows = _settled_since(farm, p, 0.0)
        full[p] = _outcome_stats(rows)
    judged = [p for p in PLATFORMS
              if full[p]["n"] >= MIN_SHARE_SETTLED
              and full[p]["ret_on_cost"] is not None]
    if len(judged) >= 2:
        mean_ret = sum(full[p]["ret_on_cost"] for p in judged) \
            / len(judged)
        for p in judged:
            params = params_for(farm, p, now)
            target = _clamp(1.0 + (full[p]["ret_on_cost"]
                                   - mean_ret), SHARE_MIN, SHARE_MAX)
            step = _clamp(target - params["share_weight"],
                          -0.1, 0.1)
            new = round(_clamp(params["share_weight"] + step,
                               SHARE_MIN, SHARE_MAX), 6)
            if abs(new - params["share_weight"]) >= 0.01:
                AllocationAnalyst(farm, p)._adjust(
                    "share_weight", params["share_weight"], new,
                    {"platform": p, "ret_on_cost":
                     full[p]["ret_on_cost"],
                     "mean_ret_on_cost": round(mean_ret, 6),
                     "settled": full[p]["n"]},
                    "%s allocation review: its settled picks "
                    "returned %+.2f%% per dollar against a "
                    "cross-platform average of %+.2f%%, so its "
                    "share of new money moves %.2f -> %.2f."
                    % (p.capitalize(), 100 * full[p]["ret_on_cost"],
                       100 * mean_ret, params["share_weight"], new),
                    now)
    return out


def analyst_status(farm, now=None):
    """Plain per-platform lines for screens: the parameters in
    force and the newest adjustment's reason, if any."""
    now = time.time() if now is None else now
    ensure_schema(farm)
    lines = []
    for p in PLATFORMS:
        params = params_for(farm, p, now)
        adj = farm.one("SELECT * FROM allocation_adjustments "
                       "WHERE platform=? ORDER BY ts DESC, id DESC "
                       "LIMIT 1", (p,))
        line = ("%s allocation: Kelly %.3fx, per-trade bound "
                "%.1f%% of its own balance, event-group bound "
                "%.1f%%, share of new money %.2f."
                % (p.capitalize(), params["kelly_fraction"],
                   100 * params["max_risk_fraction"],
                   100 * params["group_fraction"],
                   params["share_weight"]))
        if adj:
            line += " Last learned change: %s" % adj["reason"]
        lines.append(line)
    return lines

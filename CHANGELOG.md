# Changelog

## 1.4.1
- Kalshi fake fills meet the real book. Every live check records the current public order book (best 50 bid levels a side, real quantities, actual receipt time). A paper order decided now waits for the next check, takes only contracts really there at prices that still pass the rule (or, for your button, the asking price you saw), may fill partly or not at all, and cancels the rest. Levels, average and worst price, per-level fees and the reason are recorded; grading uses the actual filled size. History is plainly a price screen, not fill proof: only the exact decision+60s price before close counts, otherwise no trade, and no past depth is invented. Paper only; no profit promised.

## 1.4.0
- Joshua's crypto master specification, working as paper lanes inside the Trading Base. Coins: type your own numbers and pick hold-for-profit or cut-losses (nothing pre-picked), scan 10 real coins on public prices with a market-state supervisor (range, uptrend, downtrend, unclear; cash is valid), start limited campaigns with their own money, goal, drawdown, time and invalidation, a fee-aware cycle grid or trend pullback, buy-back only below the actual sale after a fresh scan, and an untouched vault. Test 30 Days replays the same engine over real hourly history with no lookahead and fees counted. Arbitrage is separate fake money: both real order books walked for depth, both fees plus your margin, detection only. Formulas are the specification's own tested reference. Spot only, no account, no key, no order code; the four validation gates are shown and live stays disabled with its reason. A provider that asks us to slow down is stopped at once. No profit promised.

## 1.3.1
- Much simpler screens. Start Here now says the actual question (will Bitcoin finish at or above the target, Yes or No pays $1), one next step that says how to do it and what it gets you, and one line of real state. The walkthrough panels, repeated next-step text, and page essays are gone; every remaining line is short and concrete, and "edge" is explained where it sits. Same features, data and paper-only rules.

## 1.3.0
- History that works on day one: real settled windows with 1-minute in-window Yes and No prices lined up with BTC closes, batched and paced under two public requests a second, backoff when the feed asks us to slow down, and resume that never re-downloads a saved window. Named one-click paper setups with evidence tested on your own history and nothing pre-picked, explained manual numbers, a fee-aware no-lookahead backtest that fills a minute after deciding, and a 20-row timing and edge comparison with earlier and later halves. The live edge rule now waits for the setup's entry timing.
- The whole UI is assistive: Start Here always shows the one next click, and the main chat, hive, every base, Creep Board, Money Board, Approvals, trading screens, Search, Settings, dialogs, empty states and errors say what they are, what to do, and the fix in plain words. A new feature slice, not a patch, so 1.3.0. Paper only; no profit promised.

## 1.2.0
- Trading base inside the hive, first slice and paper only: Eyes record public 15-minute BTC windows and three public feeds, live window and price line, torus and spiral from real windows, 15-Minute Edge proposer, Risk drone that can refuse, paper entries with numbers Joshua types, fee-aware Grader and untouched vault, hash-chained audit, memory files, deterministic Dreaming proposals in Approvals. Kalshi paper books stay separate from production money. No live orders, keys or accounts; spot campaigns and arbitrage are not in this slice.

## 1.1.1
- One restrained polish pass, same look and layout: readable chat (who spoke in colour, quiet times, spacing, opens at the newest message), the same status light everywhere, Approvals tab shows how many wait for your click, tables pick whole rows and one long column no longer squeezes the files out, hive tree fits without a stray scrollbar, visible keyboard focus, plain empty states. See ENHANCEMENTS.md for what was deliberately left alone.

## 1.1.0
- Glass, vision blur and 3D look: baked blurred hive glow behind frosted glass panels, a painted 3D core with production spots, drone orbs and creep tendrils driven by the real bases and status, beveled buttons. Same features, pipelines, gates and data as 1.0.0. Blur is cached and nothing repaints at rest, so it stays cheap on 8 GB.

## 1.0.0
- Main coordinator chat, bases, drones, creep board, money board, approvals, local models, real file work.

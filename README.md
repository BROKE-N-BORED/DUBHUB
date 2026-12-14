# Agent Farm

A local chat interface for Linux Mint. One main chat is the main
coordinator, the main base. Under it, like bullet points, are the
bases and production spots, the drones and swarm agents, and their
chats and tasks. You go to the main chat, say what you want, and it
distributes the tasks, sends the swarm, and reports back what was made
and where. Drones can be promoted to bases. New bases, drones and
chats can be made by hand.

It is set up to make money and get real work done. The trading
base is paper first, and file work is one production base. Agents work on real
files in a folder you pick: they inventory folders, copy and package
real deliverables, build pages and documents, organize assets, and
check what they made. Every task ends with files on disk and a plain
report, not just chat text.

## Start Here

The app opens on Start Here. It states the actual question - will
Bitcoin finish at or above a target price, with Yes or No paying $1 -
then one next step that says how to do it and what it gets you, and
one line of real state. Nothing is picked for you.

## Trading Base (paper only)

The hive has an Eyes Base, a Trading Base and a Memory Base, and the
trading screens are numbered steps.

1. **Get History** - press 1, 3, 7 or 14 days, or type a number of
   days. You get real settled 15-minute BTC windows with the actual
   Yes and No prices inside each window, one a minute, lined up with
   Coinbase BTC 1-minute closes. Requests are batched and paced
   under two a second. If the public feed asks us to slow down, the
   app waits and carries on by itself. If a download stops, press
   the same button again: saved windows are skipped, never
   downloaded twice. No account and no key. The BTC price in history
   is one feed's close, a stand-in; live recording uses three feeds,
   and settlement is the official 60-second average.
2. **Pick Setup** - named paper setups in one click. Each card shows
   what it does, its numbers, and evidence tested on the history on
   this computer, fees counted, including its later half. Weak or
   losing evidence says so. Nothing is pre-picked. Change the
   numbers myself is there for anyone who wants it, with each number
   explained where it sits.
3. **Test It** - the setup replayed over real history. It decides
   from one minute's prices only, is priced at the exact next
   minute's ask before close (missing minute means no trade), pays
   the published taker fee, obeys the daily loss limit and available
   money, and settles against what really happened. History is a
   price screen, not fill proof, because past order books are not
   available. No peeking at the future. Sitting in cash makes $0.
   Compare shows 20 timing and edge-bar rows, each cut into an
   earlier and a later half, because picking the best row after
   seeing all of them flatters it.

Then Live records public prices and the real order book (best 50 bid
levels a side, with quantities and the time it arrived) every 20
seconds. A fake order, yours or the rule's, never fills instantly:
at the next live check it takes only contracts really in that book
at prices that still pass, so it may fill partly or not at all, and
the rest is cancelled. Average and worst price, levels and fees are
recorded, and Paper grades the actual filled size against the real
settlement. The edge rule is off until you switch it on; it waits
for your setup's entry timing and decides on the first live poll at
or after that minute.
The Risk drone can refuse stale data, feed disagreement, limits or
cost, and says why. The paper book is separate from production money
and is never added to real income.

Memory is files in the app data folder. Dream Now runs an offline
deterministic review of the graded record and proposes one memory
note in Approvals. It changes no rule, limit or setting by itself,
and it does not train model weights. A picked local model may only
summarize the computed facts.

**Coins** is the crypto spot lane from Joshua's master specification.
Type your own fake money, campaign money, goal, drawdown, days, vault
percent, fee, slippage, safety margin and widest grid spacing, then
pick hold-for-profit or cut-losses; nothing is pre-picked, because no
bot can promise both always profit and stop on a loss. Scan Coins
judges 10 liquid coins on public Coinbase prices: volume, spread,
volatility, measured mean reversion, and whether a typical move clears
both fees, spread, slippage and margin. A supervisor names each market
RANGE, UPTREND, DOWNTREND or UNCLEAR from filtered probabilities and
plain trend checks; down or unclear stays in cash. Click a passing coin
to start a limited paper campaign with its own money and limits: an
equal-lot fee-aware grid in a range, or a pullback with partial profit
and a ratchet-only ATR trail in an uptrend. Buy-back needs a fee-aware
price below the actual sale after a fresh scan, part of each win is
swept to an untouched vault, and Update Paper Campaigns marks them
against live public prices. Test 30 Days replays the same engine over
real hourly history, deciding only on closed candles, fees counted,
coins still held reported as held. Hourly candles cannot show the real
spread or the order inside an hour.

**Arbitrage** keeps separate fake money and records. Check Both Books
walks the real Coinbase and Kraken order books for depth and counts
both fees plus your margin; it detects and grades only, and places no
legs. The Kalshi, coin, arbitrage and production books never mix, and
every decision lands in one hash-chained audit. The four validation
gates are shown on Coins; live is disabled with its reason.

There are no live orders, API keys or accounts in this build, and no
code path that places a real order. Spot only, no margin, no raw market
orders, no martingale. No profit is promised; paper results are
evidence, not proof.

In the main chat you can say: download 3 days of settled history,
backtest, start recording, what is the hive doing, paper trade the
15-minute windows, why did we lose that window, dream on the record,
stop new trades, sit in cash, scan coins, or check arbitrage.

## The money pipelines

1. **Templates First** — inventory the template folder, pick what is
   sellable (real, non-empty, not exact duplicates), package the pack
   with a README, license note and contents list, build a checked zip
   ready to upload, and write the listing text, pricing sheet,
   checklist and the exact upload step.
2. **Studio Services** — service sheet, portfolio pack from real
   project folders, and outreach drafts from a leads list you provide.
   No leads are invented.
3. **Products and Releases** — release readiness, product and download
   pages, content and merch packs.
4. **Grants and Funding** — tracker and facts sheet. Applications that
   reject AI-written proposals are written by Joshua himself; the farm
   only organizes facts and proofreads.

The Money Board tracks lanes, what is ready to sell, what is listed,
what is blocked and on what, and income Joshua records. Real numbers
only. No income is promised.

## Approval gates

Shell commands, destructive file actions, and anything outward-facing
(sending, posting, listing, publishing) wait in Approvals for a click.
The farm never sends, posts, lists or sells anything, creates no
accounts, and holds no keys. Where a storefront step is Joshua's, the
farm produces the finished pack plus the exact click-by-click next
step. Local, reversible work runs without babysitting. Originals are
copied, never moved or deleted.

## Local models

Ollama on this computer. The model list is read live and nothing is
selected by default. There is a memory check, one drone at a time by
default on 8 GB with the number adjustable in Settings, and plain
errors when Ollama is down. With no model running, the coordinator
still breaks work up and the file work still runs.

## Install

Double-click **Install Agent Farm**. No terminal. Then open Agent Farm
from the app menu or the desktop icon. It opens on Start Here.

## Use

1. Open **Start Here** and press the next-step button, or choose real
   file work there.
2. For file work, press **Pick Work Folder**, then a job button or type
   the job, for example "get my templates ready to sell".
3. Press **Send the Swarm**. The Creep Board shows what is running,
   queued, done and failed. Tasks can be stopped and retried.
4. Finished files land in the output folder. State is kept in SQLite
   across restarts, and chats, tasks and the money board are searchable.

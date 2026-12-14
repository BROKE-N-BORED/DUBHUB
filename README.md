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

## Trading Base (paper only)

The hive now has an Eyes Base, a Trading Base and a Memory Base.
Eyes record public 15-minute BTC windows and three public BTC feeds,
with no account and no key. Download Settled History gets every
settled window the public feed pages out; those have targets and
results, and no snapshots are invented for them. The live window,
price line, torus and spiral all come from the real record.

Paper entries use numbers Joshua types: paper starting money,
contracts, smallest edge after fees, daily paper loss limit and the
percent of each win swept to the untouched vault. Nothing is filled
in. The strategy drone only proposes, the Risk drone can refuse stale
data, feed disagreement, limits or cost, and the Grader settles every
paper trade against what really happened with the published taker fee
counted. The Kalshi paper book is separate from production money and
is never added to real income.

Memory is files in the app data folder. Dream Now runs an offline
deterministic review of the graded record and proposes one memory
note in Approvals. It changes no rule, limit or setting by itself,
and it does not train model weights. A picked local model may only
summarize the computed facts.

There are no live orders, API keys or accounts in this build, and no
code path that places a real order. Spot scanner, campaigns and
arbitrage are later slices. No profit is promised; a short paper
sample is evidence, not an edge. Fees, spread movement, outages and
the 60-second settlement average are real.

In the main chat you can say: start recording, what is the hive
doing, paper trade the 15-minute windows, why did we lose that
window, dream on the record, stop new trades, or sit in cash.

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
from the app menu or the desktop icon.

## Use

1. Press **Pick Work Folder** and choose the real folder.
2. Type what you want in the main chat, for example "get my templates
   ready to sell", or press one of the buttons.
3. Press **Send the Swarm**. The Creep Board shows what is running,
   queued, done and failed. Tasks can be stopped and retried.
4. Finished files land in the output folder. State is kept in SQLite
   across restarts, and chats, tasks and the money board are searchable.

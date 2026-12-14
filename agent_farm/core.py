"""Agent Farm core: coordinator, swarm runner, real file tools, money board.

The shape Joshua asked for: one main coordinator chat (the main base),
bases / production spots under it, drones and swarm agents under those.
He says what he wants in the main chat; the coordinator breaks it into
subtasks, creates or assigns drones, runs the swarm, and brings back
one result. Agents do real work on real files in folders he picks.
Anything destructive, any shell command, and anything outward-facing
waits for his click in Approvals. Nothing is ever sent, posted, listed
or sold automatically, and no income is ever promised or invented.
"""
import csv
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .spot import SpotLanes
from .trading import TradingHive

APP_NAME = "Agent Farm"
VERSION = "1.4.0"

TEMPLATE_EXTS = {".als", ".alp", ".adg", ".adv", ".alc", ".wav", ".aif",
                 ".aiff", ".mp3", ".flac", ".mid", ".midi", ".fxp", ".zip"}
KNOWN_EXTS = TEMPLATE_EXTS | {
    ".py", ".md", ".txt", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".pdf",
    ".html", ".css", ".js", ".json", ".csv", ".blend", ".obj", ".stl",
    ".mp4", ".mov", ".desktop", ".toml", ".sh"}

HIVE_BASES = [
    ("Eyes Base", "eyes",
     "Public market recording and data quality. No account, no key.",
     [("Kalshi Recorder Drone", "15-minute windows, snapshots and settlement"),
      ("Freshness Drone", "Stale data, gaps and feed disagreement mean stop")]),
    ("Trading Base", "trading",
     "Paper first. Strategies propose, Risk disposes, the Grader settles "
     "every paper trade against what really happened, fees counted.",
     [("15-Minute Edge Drone", "Fair chance against the ask after fees; proposes only"),
      ("Risk Drone", "Can refuse anything: stale data, limits, cost, vault"),
      ("Paper Execution Drone", "Local paper rows, fees and the untouched vault"),
      ("Grader Drone", "Settles and explains every paper result"),
      ("Coin Scanner Drone", "Public coins, market state, cost stack; cash is valid"),
      ("Campaign Drone", "Paper grid and pullback campaigns, own money and limits"),
      ("Arbitrage Drone", "Both books, both fees, separate paper money")]),
    ("Memory Base", "memory",
     "Memory files Joshua can open, and offline Dreaming that only proposes.",
     [("Librarian Drone", "Memory files, hashes and versions"),
      ("Dreaming Drone", "Offline review of the graded record; proposals only"),
      ("Reporter Drone", "Plain reports back to the main chat")]),
]

SEED_BASES = [
    ("Templates First", "templates",
     "First money lane: inventory music templates, pick what is "
     "sellable, package packs, listing pack ready to upload.",
     [("Inventory Drone", "Reads the folder you point at and catalogs every file"),
      ("Packaging Drone", "Builds the product pack and the zip ready to upload"),
      ("Listing Drone", "Writes the listing text, pricing sheet and checklist")]),
    ("Studio Services", "services",
     "Design and build services for businesses, with Code Forge as the model.",
     [("Service Sheet Drone", "Service sheets from your real projects"),
      ("Portfolio Drone", "Portfolio packs from real project folders"),
      ("Outreach Drone", "Lead lists you import, outreach drafts for your approval")]),
    ("Products and Releases", "products",
     "Code Forge, Stella, SKULLPT, Reblend, Pixel Forge, MIMIK, "
     "MultiTooth, games, merch and content packs.",
     [("Release Drone", "Release readiness checks and release packs"),
      ("Page Drone", "Product and download pages as real files"),
      ("Content Drone", "Content and merch packs from your assets")]),
    ("Grants and Funding", "funding",
     "Funding tracker. Applications that reject AI-written proposals "
     "you write yourself; the farm only organizes facts and proofreads.",
     [("Tracker Drone", "Deadlines, status and facts, kept straight"),
      ("Proofread Drone", "Proofreads your own words, never writes the proposal")]),
    ("Games", "games",
     "Meridian Origins, DUEL, APEX and the rest of the game work.",
     [("Build Drone", "Inventories, checklists and packs for game builds")]),
    ("Music and Content", "content",
     "Music, templates, videos and posts, prepared as files.",
     [("Catalog Drone", "Catalogs and organizes music and content files")]),
]

GRANT_ROWS = [
    ["Awesome Foundation", "1000", "", "not started",
     "You write it. The farm organizes facts and proofreads only."],
    ["Emergent Ventures", "", "", "not started",
     "You write it in your own words. They reject AI-written proposals. "
     "Proofread only."],
    ["NLnet", "", "2027-01-03", "not started",
     "You write it. They reject AI-written proposals. Proofread only."],
]

GUARD = ("Plain facts only. No ad copy. No promised income. No invented "
         "numbers, prices, sales or people. Nothing outward-facing is "
         "sent, posted, listed or sold; those land as drafts for "
         "Joshua to approve. Never propose work exchange and never "
         "pitch Joshua as a cook for hire.")


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def slug(text, fallback="item"):
    s = re.sub(r"[^A-Za-z0-9]+", "-", str(text)).strip("-").lower()
    return (s[:60] or fallback)


def ram_status():
    """Real headroom from /proc/meminfo, in plain words."""
    info = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, _, v = line.partition(":")
            info[k] = int(v.strip().split()[0]) * 1024
    except Exception:
        return {"total": 0, "available": 0,
                "text": "Memory could not be read on this computer."}
    total = info.get("MemTotal", 0)
    avail = info.get("MemAvailable", 0)
    gb = lambda n: "%.1f GB" % (n / 1e9)
    if avail < 1_500_000_000:
        verdict = ("Tight. Close some programs before loading a model, "
                   "or run with no model; the file work still runs.")
    elif avail < 3_000_000_000:
        verdict = "Enough for one small local model at a time."
    else:
        verdict = "Good headroom for a local model."
    return {"total": total, "available": avail,
            "text": "Memory: %s free of %s. %s" % (gb(avail), gb(total), verdict)}


class OllamaError(Exception):
    pass


class OllamaClient:
    def __init__(self, base="http://127.0.0.1:11434", timeout=180):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            raise OllamaError(
                "Ollama is not answering at %s (%s). Start Ollama, then "
                "press Refresh models. The farm still does its file "
                "work with no model." % (self.base, e))

    def list_models(self):
        data = self._get("/api/tags")
        return sorted(m.get("name", "") for m in data.get("models", [])
                      if m.get("name"))

    def chat(self, model, system, user):
        body = json.dumps({
            "model": model, "stream": False,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "options": {"temperature": 0.3}}).encode()
        req = urllib.request.Request(
            self.base + "/api/chat", data=body,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
        except Exception as e:
            raise OllamaError(
                "The local model did not answer (%s). On an 8 GB "
                "computer that is usually memory: close some programs, "
                "pick a smaller model, or run with no model." % e)
        return (data.get("message") or {}).get("content", "").strip()


SCHEMA = """
CREATE TABLE IF NOT EXISTS bases(id INTEGER PRIMARY KEY, name TEXT, lane TEXT,
  description TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS agents(id INTEGER PRIMARY KEY, base_id INTEGER,
  name TEXT, role TEXT, status TEXT DEFAULT 'idle', created TEXT);
CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY, base_id INTEGER,
  agent_id INTEGER, title TEXT, kind TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, chat_id INTEGER,
  speaker TEXT, text TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, request TEXT,
  status TEXT, summary TEXT, created TEXT, finished TEXT);
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, run_id INTEGER,
  base_id INTEGER, agent_id INTEGER, chat_id INTEGER, title TEXT,
  instruction TEXT, tool TEXT, status TEXT DEFAULT 'queued',
  output_path TEXT DEFAULT '', report TEXT DEFAULT '', error TEXT DEFAULT '',
  created TEXT, finished TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS money_items(id INTEGER PRIMARY KEY, lane TEXT,
  name TEXT, status TEXT, blocked_on TEXT DEFAULT '', path TEXT DEFAULT '',
  price TEXT DEFAULT '', updated TEXT);
CREATE TABLE IF NOT EXISTS income(id INTEGER PRIMARY KEY, day TEXT, lane TEXT,
  amount REAL, note TEXT);
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, kind TEXT,
  detail TEXT, payload TEXT DEFAULT '', status TEXT DEFAULT 'waiting',
  result TEXT DEFAULT '', created TEXT);
"""


class Farm:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.data_dir / "agent-farm.db"),
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()
        self.cancel_flag = threading.Event()
        self.trading = TradingHive(self)
        self.spot = SpotLanes(self)
        self._seed()

    # -- storage helpers -------------------------------------------------
    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def ex(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.lastrowid

    def get_setting(self, key, default=""):
        r = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return r["value"] if r else default

    def set_setting(self, key, value):
        self.ex("INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))

    def _ensure_hive_bases(self):
        for name, lane, desc, drones in HIVE_BASES:
            base = self.base_by_lane(lane)
            bid = base["id"] if base else self.create_base(name, lane, desc)
            have = {r["name"] for r in self.q(
                "SELECT name FROM agents WHERE base_id=?", (bid,))}
            for dname, role in drones:
                if dname not in have:
                    self.create_agent(bid, dname, role)

    def bases_ordered(self):
        return self.q(
            "SELECT * FROM bases ORDER BY CASE lane WHEN 'eyes' THEN 0 "
            "WHEN 'trading' THEN 1 WHEN 'memory' THEN 2 ELSE 3 END, id")

    def _seed(self):
        if self.one("SELECT id FROM chats WHERE kind='main'"):
            self._ensure_hive_bases()  # existing farms gain the trading hive
            return
        main = self.ex("INSERT INTO chats(base_id,agent_id,title,kind,created)"
                       " VALUES(NULL,NULL,'Main Chat - Coordinator','main',?)",
                       (now(),))
        self.add_message(main, "coordinator",
                         "Main base online. New here? The Start Here tab "
                         "always shows the one next click. Paper trading "
                         "starts with real history, then a named setup "
                         "in one click. Real file work starts by picking "
                         "a work folder and pressing a job button. I send "
                         "the swarm and report exactly what was made, "
                         "recorded or graded.")
        self._ensure_hive_bases()
        for name, lane, desc, drones in SEED_BASES:
            bid = self.create_base(name, lane, desc)
            for dname, role in drones:
                self.create_agent(bid, dname, role)
        for row in GRANT_ROWS:
            self.upsert_money("funding", row[0], "tracked",
                              blocked_on=row[4])

    # -- bases, drones, chats --------------------------------------------
    def main_chat_id(self):
        return self.one("SELECT id FROM chats WHERE kind='main'")["id"]

    def create_base(self, name, lane="general", description=""):
        bid = self.ex("INSERT INTO bases(name,lane,description,created) "
                      "VALUES(?,?,?,?)", (name, lane, description, now()))
        self.ex("INSERT INTO chats(base_id,agent_id,title,kind,created) "
                "VALUES(?,NULL,?,'base',?)", (bid, name + " chat", now()))
        return bid

    def create_agent(self, base_id, name, role=""):
        aid = self.ex("INSERT INTO agents(base_id,name,role,created) "
                      "VALUES(?,?,?,?)", (base_id, name, role, now()))
        self.ex("INSERT INTO chats(base_id,agent_id,title,kind,created) "
                "VALUES(?,?,?,'agent',?)",
                (base_id, aid, name + " chat", now()))
        return aid

    def create_chat(self, title, base_id=None, agent_id=None):
        return self.ex("INSERT INTO chats(base_id,agent_id,title,kind,created)"
                       " VALUES(?,?,?,'chat',?)",
                       (base_id, agent_id, title, now()))

    def promote_agent(self, agent_id):
        """A drone becomes a base / production spot of its own."""
        a = self.one("SELECT * FROM agents WHERE id=?", (agent_id,))
        if not a:
            raise ValueError("That drone does not exist.")
        bid = self.create_base(a["name"] + " Base", "general",
                               "Promoted from a drone. " + (a["role"] or ""))
        self.ex("UPDATE agents SET base_id=? WHERE id=?", (bid, agent_id))
        self.ex("UPDATE chats SET base_id=? WHERE agent_id=?", (bid, agent_id))
        return bid

    def add_message(self, chat_id, speaker, text):
        return self.ex("INSERT INTO messages(chat_id,speaker,text,created) "
                       "VALUES(?,?,?,?)", (chat_id, speaker, text, now()))

    def base_by_lane(self, lane):
        return self.one("SELECT * FROM bases WHERE lane=? ORDER BY id", (lane,))

    def agent_for(self, base_id, hint=""):
        agents = self.q("SELECT * FROM agents WHERE base_id=? ORDER BY id",
                        (base_id,))
        for a in agents:
            if hint and hint.lower() in (a["name"] + " " + a["role"]).lower():
                return a
        if agents:
            return agents[0]
        aid = self.create_agent(base_id, "Worker Drone", "General work")
        return self.one("SELECT * FROM agents WHERE id=?", (aid,))

    # -- money board -------------------------------------------------------
    def upsert_money(self, lane, name, status, blocked_on="", path="",
                     price=""):
        r = self.one("SELECT id FROM money_items WHERE lane=? AND name=?",
                     (lane, name))
        if r:
            self.ex("UPDATE money_items SET status=?,blocked_on=?,path=?,"
                    "updated=? WHERE id=?",
                    (status, blocked_on, path or self.one(
                        "SELECT path FROM money_items WHERE id=?",
                        (r["id"],))["path"], now(), r["id"]))
            return r["id"]
        return self.ex("INSERT INTO money_items(lane,name,status,blocked_on,"
                       "path,price,updated) VALUES(?,?,?,?,?,?,?)",
                       (lane, name, status, blocked_on, path, price, now()))

    def record_income(self, lane, amount, note="", day=""):
        amount = float(amount)
        return self.ex("INSERT INTO income(day,lane,amount,note) VALUES(?,?,?,?)",
                       (day or time.strftime("%Y-%m-%d"), lane, amount, note))

    def income_total(self):
        r = self.one("SELECT COALESCE(SUM(amount),0) t FROM income")
        return float(r["t"])

    def search(self, text):
        like = "%" + text + "%"
        out = []
        for r in self.q("SELECT c.title,m.speaker,m.text,m.created FROM messages m "
                        "JOIN chats c ON c.id=m.chat_id WHERE m.text LIKE ? "
                        "ORDER BY m.id DESC LIMIT 100", (like,)):
            out.append("[chat] %s - %s: %s" % (r["title"], r["speaker"],
                                                r["text"][:200]))
        for r in self.q("SELECT * FROM tasks WHERE title LIKE ? OR report LIKE ? "
                        "OR instruction LIKE ? ORDER BY id DESC LIMIT 100",
                        (like, like, like)):
            out.append("[task] %s (%s) %s" % (r["title"], r["status"],
                                               r["output_path"]))
        for r in self.q("SELECT * FROM money_items WHERE name LIKE ? OR lane LIKE ?",
                        (like, like)):
            out.append("[money] %s / %s (%s)" % (r["lane"], r["name"], r["status"]))
        return out


# ----------------------------------------------------------------------
# Coordinator planning. Money lanes are deterministic on purpose: they
# must work the same with no model running, a small model, or a model
# that answers nonsense. A model, when Joshua picks one, may plan
# general work; every plan is validated against real tools.
TOOLS = {"inventory", "catalog", "package_templates", "listing_pack",
         "service_sheet", "portfolio_pack", "outreach_drafts",
         "release_pack", "landing_page", "content_pack", "grants_tracker",
         "proofread", "organize", "write_document", "checklist"}

LANE_PLANS = {
    "templates": [
        ("Inventory the template folder", "inventory", "Inventory"),
        ("Pick what is sellable", "catalog", "Inventory"),
        ("Package the product pack and zip", "package_templates", "Packaging"),
        ("Listing text, pricing sheet and upload checklist", "listing_pack", "Listing"),
    ],
    "services": [
        ("Inventory the project folder", "inventory", "Service"),
        ("Service sheet", "service_sheet", "Service"),
        ("Portfolio pack", "portfolio_pack", "Portfolio"),
        ("Leads and outreach drafts for approval", "outreach_drafts", "Outreach"),
    ],
    "products": [
        ("Inventory the project folder", "inventory", "Release"),
        ("Release readiness and release pack", "release_pack", "Release"),
        ("Product and download page", "landing_page", "Page"),
        ("Content pack", "content_pack", "Content"),
    ],
    "funding": [
        ("Grants and funding tracker", "grants_tracker", "Tracker"),
        ("Facts sheet and proofread setup", "proofread", "Proofread"),
    ],
    "games": [
        ("Inventory the game folder", "inventory", "Build"),
        ("Build checklist and pack", "release_pack", "Build"),
        ("Game page", "landing_page", "Build"),
    ],
    "content": [
        ("Catalog the files", "catalog", "Catalog"),
        ("Organize copies by kind", "organize", "Catalog"),
        ("Content pack", "content_pack", "Catalog"),
    ],
}


def detect_lane(request):
    r = request.lower()
    rules = [
        ("templates", ("template", "ableton", "sample pack", "preset",
                       "beats", "loops")),
        ("funding", ("grant", "funding", "emergent", "nlnet", "awesome foundation",
                     "sponsor", "donation")),
        ("services", ("client", "service", "businesses", "outreach", "leads",
                      "portfolio", "freelance", "studio services")),
        ("games", ("meridian", "duel", "apex", "game")),
        ("products", ("release", "code forge", "stella", "skullpt", "reblend",
                      "pixel forge", "mimik", "multitooth", "app", "product",
                      "merch", "download page", "landing")),
        ("content", ("organize", "catalog", "music", "content", "video",
                     "rename", "tag")),
    ]
    for lane, words in rules:
        if any(w in r for w in words):
            return lane
    if any(w in r for w in ("sell", "money", "income", "store", "listing")):
        return "templates"  # his chosen first money lane
    return None


def plan_request(request, client=None, model=""):
    """Returns (lane_or_None, [(title, tool, agent_hint), ...])."""
    lane = detect_lane(request)
    if lane:
        return lane, list(LANE_PLANS[lane])
    if client is not None and model:
        try:
            raw = client.chat(
                model,
                "You break one request into at most 5 concrete file-work "
                "subtasks. Reply with JSON only: a list of objects with "
                "title and tool. Tool must be one of: "
                + ", ".join(sorted(TOOLS)) + ". " + GUARD,
                request)
            m = re.search(r"\[.*\]", raw, re.S)
            items = json.loads(m.group(0)) if m else []
            plan = [(str(i["title"])[:90], i["tool"], "")
                    for i in items if isinstance(i, dict)
                    and i.get("tool") in TOOLS and i.get("title")][:5]
            if plan:
                return None, plan
        except Exception:
            pass  # deterministic fallback below, always
    return None, [
        ("Look at the folder and list what is there", "inventory", ""),
        ("Do the work and write the result", "write_document", ""),
        ("Checklist of what is done and what is next", "checklist", ""),
    ]


# ----------------------------------------------------------------------
# Real file tools. Every tool writes checked files on disk and returns
# (main_output_path, plain_report). Sources are never moved or deleted;
# packs are copies.
def scan_files(source, output_root=None):
    source = Path(source)
    rows = []
    if not source.is_dir():
        return rows
    skip = Path(output_root).resolve() if output_root else None
    for p in sorted(source.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        if skip and skip in p.resolve().parents:
            continue
        if "__pycache__" in p.parts or ".git" in p.parts:
            continue
        st = p.stat()
        rows.append({"path": p, "rel": str(p.relative_to(source)),
                     "name": p.name, "ext": p.suffix.lower(),
                     "size": st.st_size,
                     "modified": time.strftime("%Y-%m-%d",
                                               time.localtime(st.st_mtime))})
    return rows


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_csv(path, header, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sellable(rows):
    seen, out, dupes = {}, [], []
    # Shortest path first, so an original beats its "copy-of-" twin.
    for r in sorted(rows, key=lambda r: (len(r["rel"]), r["rel"])):
        if r["size"] == 0 or r["ext"] not in KNOWN_EXTS:
            continue
        key = (r["size"], r["ext"])
        digest = None
        if key in seen:
            digest = sha256(r["path"])
            if digest in seen[key]:
                dupes.append(r)
                continue
            seen[key].add(digest)
        else:
            seen[key] = {sha256(r["path"])}
        out.append(r)
    return out, dupes


def make_zip(folder, zip_path):
    """Zip with real file-type bits, so GUI extractors keep permissions."""
    folder, zip_path = Path(folder), Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(folder.rglob("*")):
            if p.is_file() and p.resolve() != zip_path.resolve():
                info = zipfile.ZipInfo(str(p.relative_to(folder)))
                mode = 0o100755 if (p.suffix in (".sh", ".desktop")
                                    or os.access(p, os.X_OK)) else 0o100644
                info.external_attr = mode << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, p.read_bytes())
    with zipfile.ZipFile(zip_path) as z:  # checked, not assumed
        bad = z.testzip()
        names = z.namelist()
    if bad:
        raise IOError("The zip failed its own check at %s" % bad)
    return names


class Tools:
    def __init__(self, farm, request, source, out_dir, lane):
        self.farm, self.request = farm, request
        self.source, self.out, self.lane = Path(source), Path(out_dir), lane or "general"
        self.out.mkdir(parents=True, exist_ok=True)

    def rows(self):
        return scan_files(self.source, self.out)

    def need_source(self):
        if not self.source.is_dir():
            raise ValueError(
                "No work folder is picked, or it is not there anymore: "
                "%s. Pick the folder in the main chat, then retry."
                % self.source)

    def inventory(self):
        self.need_source()
        rows = self.rows()
        csvp = write_csv(self.out / "inventory.csv",
                         ["file", "kind", "bytes", "modified"],
                         [[r["rel"], r["ext"], r["size"], r["modified"]]
                          for r in rows])
        kinds = {}
        for r in rows:
            kinds[r["ext"] or "(none)"] = kinds.get(r["ext"] or "(none)", 0) + 1
        md = write(self.out / "inventory.md",
                   "# Inventory\n\nFolder: %s\nFiles: %d\nTotal: %.1f MB\n\n"
                   "## By kind\n%s\n\n## Files\n%s\n" % (
                       self.source, len(rows),
                       sum(r["size"] for r in rows) / 1e6,
                       "\n".join("- %s: %d" % kv for kv in sorted(kinds.items())),
                       "\n".join("- %s (%d bytes)" % (r["rel"], r["size"])
                                 for r in rows) or "- nothing found"))
        return md, "Inventoried %d real files. %s and %s" % (len(rows), md, csvp)

    def catalog(self):
        self.need_source()
        rows = self.rows()
        good, dupes = sellable(rows)
        p = write_csv(self.out / "catalog.csv",
                      ["file", "kind", "bytes", "sellable", "note"],
                      [[r["rel"], r["ext"], r["size"], "yes", ""] for r in good]
                      + [[r["rel"], r["ext"], r["size"], "no", "exact duplicate"]
                         for r in dupes]
                      + [[r["rel"], r["ext"], r["size"], "no",
                          "empty or unknown kind"] for r in rows
                         if r not in good and r not in dupes])
        md = write(self.out / "sellable.md",
                   "# Sellable\n\n%d of %d files are real, non-empty and not "
                   "exact duplicates.\n\n%s\n" % (
                       len(good), len(rows),
                       "\n".join("- %s" % r["rel"] for r in good)
                       or "- none yet. Point the farm at the real folder."))
        return md, "%d sellable files, %d duplicates set aside. %s" % (
            len(good), len(dupes), p)

    def package_templates(self):
        self.need_source()
        good, _ = sellable(self.rows())
        templates = [r for r in good if r["ext"] in TEMPLATE_EXTS] or good
        if not templates:
            raise ValueError("Nothing sellable was found in %s, so no pack "
                             "was faked. Point the farm at the real "
                             "template folder and retry." % self.source)
        pack = self.out / "template-pack"
        if pack.exists():
            shutil.rmtree(pack)
        for r in templates:
            dest = pack / "files" / r["rel"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(r["path"], dest)
        write(pack / "README.md",
              "# Template Pack\n\nBy Broke n' Bored Studio.\n\n"
              "What is inside: %d files.\n\n%s\n\n"
              "How to use: unzip, then open the template files in your "
              "music program. Samples and MIDI can be dragged into a "
              "project.\n" % (len(templates),
                              "\n".join("- %s" % r["rel"] for r in templates)))
        write(pack / "LICENSE.txt",
              "Template Pack - Broke n' Bored Studio\n\n"
              "You may use these templates and sounds in your own music, "
              "including music you release and sell.\n"
              "You may not resell, share or redistribute the pack itself, "
              "or the files in it, as templates or sounds.\n"
              "Joshua: read this before listing. Change any line you "
              "do not agree with.\n")
        write(pack / "contents.csv", "")
        write_csv(pack / "contents.csv", ["file", "bytes", "sha256"],
                  [[r["rel"], r["size"], sha256(r["path"])] for r in templates])
        z = self.out / "template-pack.zip"
        names = make_zip(pack, z)
        self.farm.upsert_money(
            "templates", "Template Pack", "ready to sell",
            blocked_on="Your price and your storefront upload. "
                       "See listing/NEXT-STEP.txt", path=str(z))
        return z, ("Pack built from %d real files, copied not moved, zip "
                   "checked (%d entries): %s" % (len(templates), len(names), z))

    def listing_pack(self):
        rows = self.rows() if self.source.is_dir() else []
        good, _ = sellable(rows)
        d = self.out / "listing"
        write(d / "listing.txt",
              "TITLE (yours to set): Template Pack\n\n"
              "What it is: %d template and sound files by Broke n' "
              "Bored Studio.\n\nWhat is inside:\n%s\n\n"
              "You get a zip. Unzip it and open the templates in your "
              "music program.\n\nLicense: use in your own music, "
              "including releases you sell. Do not resell the pack.\n\n"
              "DRAFT. Nothing has been listed. Read it, set the title "
              "and price, then upload it yourself.\n" % (
                  len(good), "\n".join("- " + r["rel"] for r in good[:60])))
        write_csv(d / "pricing.csv", ["item", "your price", "notes"],
                  [["Template Pack", "", "You set the price. The farm "
                                         "does not invent numbers."]])
        write(d / "checklist.md",
              "# Before it goes up\n\n- [ ] Open the zip and check the files\n"
              "- [ ] Read LICENSE.txt and agree with it\n"
              "- [ ] Set the title\n- [ ] Set the price in pricing.csv\n"
              "- [ ] Add a cover image\n- [ ] Upload it yourself\n"
              "- [ ] Record the listing and any income on the Money Board\n")
        write(d / "cover.txt",
              "Cover image still needed: a square image with the pack "
              "name on it. Make it in Pixel Forge, or point a content "
              "drone at your art folder.\n")
        nxt = write(d / "NEXT-STEP.txt",
                    "The pack is finished. The storefront step is yours, "
                    "because the farm creates no accounts and holds no "
                    "keys.\n\n1. Open your storefront in the browser and "
                    "sign in.\n2. Press the button to add a new product.\n"
                    "3. Paste the title and text from listing.txt.\n"
                    "4. Type the price you set in pricing.csv.\n"
                    "5. Upload template-pack.zip and your cover image.\n"
                    "6. Press publish only when it reads right.\n"
                    "7. Come back to the Money Board and mark it listed.\n")
        self.farm.ex("INSERT INTO approvals(kind,detail,payload,created) "
                     "VALUES('outward',?,?,?)",
                     ("Listing draft is ready. Nothing is listed until "
                      "you approve and upload it yourself.", str(d), now()))
        return nxt, "Listing pack written as a draft, with the exact upload step: %s" % d

    def service_sheet(self):
        p = write(self.out / "service-sheet.md",
                  "# Broke n' Bored Studio - Services\n\n"
                  "Design and build work for businesses. Code Forge is "
                  "the model: a real, finished, native desktop program, "
                  "built end to end.\n\n## What Joshua builds\n"
                  "- Native Linux desktop programs with double-click installers\n"
                  "- Local AI tools that run on the customer's own computer\n"
                  "- Design and 3D tools (SKULLPT, Reblend, Pixel Forge)\n"
                  "- Games and interactive work\n"
                  "- Music templates and sound work\n"
                  "- Websites and product pages\n\n"
                  "## Real projects\nCode Forge, Stella, SKULLPT, Reblend, "
                  "Pixel Forge, MIMIK, MultiTooth, Meridian Origins, DUEL, "
                  "APEX.\n\n## Prices\nLeft blank on purpose. Joshua sets "
                  "every price.\n\nDRAFT for Joshua to approve.\n")
        self.farm.upsert_money("services", "Service sheet", "ready",
                               blocked_on="Your prices and who it goes to",
                               path=str(p))
        return p, "Service sheet written: %s" % p

    def portfolio_pack(self):
        self.need_source()
        rows = self.rows()
        shots = [r for r in rows if r["ext"] in
                 (".png", ".jpg", ".jpeg", ".gif", ".svg", ".mp4")]
        d = self.out / "portfolio"
        for r in shots:
            dest = d / "images" / r["rel"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(r["path"], dest)
        p = write(d / "portfolio.md",
                  "# Portfolio\n\nSource folder: %s\nFiles found: %d\n"
                  "Images and video copied in: %d\n\n%s\n" % (
                      self.source, len(rows), len(shots),
                      "\n".join("- " + r["rel"] for r in shots)
                      or "- no images in that folder yet"))
        return p, "Portfolio pack with %d real images/video copied: %s" % (
            len(shots), d)

    def outreach_drafts(self):
        d = self.out / "outreach"
        leads = []
        for cand in (self.source / "leads.csv", self.source / "clients.csv"):
            if cand.is_file():
                with open(cand, newline="", encoding="utf-8") as f:
                    leads = [r for r in csv.DictReader(f) if any(r.values())]
                break
        if not leads:
            write_csv(d / "leads.csv", ["business", "contact", "what they need"],
                      [])
            p = write(d / "NEXT-STEP.txt",
                      "No leads.csv was in the work folder, so no leads "
                      "were invented. Fill in leads.csv next to this file "
                      "(business, contact, what they need), copy it into "
                      "your work folder, and run this again. Drafts will "
                      "be written for each real lead and will wait for "
                      "your approval.\n")
            self.farm.upsert_money("services", "Outreach", "blocked",
                                   blocked_on="A real leads.csv from you",
                                   path=str(d))
            return p, "No leads invented. A blank leads.csv and the next step are in %s" % d
        made = []
        for lead in leads:
            name = (lead.get("business") or "business").strip()
            need = (lead.get("what they need") or "").strip()
            made.append(write(
                d / ("draft-" + slug(name) + ".txt"),
                "To: %s\nContact: %s\n\nHi, I am Joshua with Broke n' "
                "Bored Studio. I design and build software and design "
                "work for businesses. Code Forge is a finished example "
                "of my work.\n%s\nIf it is useful, I can send my service "
                "sheet and portfolio.\n\nJoshua\n\nDRAFT. Not sent.\n" % (
                    name, lead.get("contact", ""),
                    ("I saw you may need: %s.\n" % need) if need else "")))
        self.farm.ex("INSERT INTO approvals(kind,detail,payload,created) "
                     "VALUES('outward',?,?,?)",
                     ("%d outreach drafts are ready. None are sent until "
                      "you approve and send them." % len(made), str(d), now()))
        self.farm.upsert_money("services", "Outreach drafts", "ready",
                               blocked_on="Your approval", path=str(d))
        return d, "%d outreach drafts written, none sent: %s" % (len(made), d)

    def release_pack(self):
        self.need_source()
        rows = self.rows()
        names = {r["rel"].lower() for r in rows}
        checks = [
            ("README", any(n.startswith("readme") for n in names)),
            ("License", any(n.startswith("license") for n in names)),
            ("Installer", any("installer" in n or n == "install.sh" for n in names)),
            ("Double-click launcher", any(n.endswith(".desktop") for n in names)),
            ("Icon", any("icon" in n and n.endswith(".png") for n in names)),
            ("Tests", any(n.startswith("tests") or "/test" in n for n in names)),
        ]
        p = write(self.out / "release-checklist.md",
                  "# Release readiness\n\nFolder: %s\nFiles: %d\n\n%s\n\n"
                  "Ship rule: GitHub only, on Joshua's approval, with a "
                  "release carrying an icon and a double-click installer. "
                  "The farm does not push or publish anything.\n" % (
                      self.source, len(rows),
                      "\n".join("- [%s] %s" % ("x" if ok else " ", n)
                                for n, ok in checks)))
        missing = [n for n, ok in checks if not ok]
        self.farm.upsert_money(
            self.lane if self.lane in ("products", "games") else "products",
            self.source.name or "Product",
            "blocked" if missing else "ready to release",
            blocked_on=(", ".join(missing) if missing else
                        "Your go-ahead to ship"), path=str(p))
        return p, ("Release check done: %s. %s" % (
            "all pieces present" if not missing
            else "missing " + ", ".join(missing), p))

    def landing_page(self):
        name = html.escape(self.source.name or "Product")
        rows = self.rows() if self.source.is_dir() else []
        p = write(self.out / "product-page.html",
                  "<!doctype html>\n<html lang=\"en\"><head><meta "
                  "charset=\"utf-8\"><meta name=\"viewport\" "
                  "content=\"width=device-width, initial-scale=1\">"
                  "<title>%s</title><style>body{font-family:system-ui;"
                  "margin:0;background:#14161a;color:#eee}main{max-width:"
                  "760px;margin:auto;padding:32px 20px}a{color:#8fd14f}"
                  "</style></head><body><main><h1>%s</h1>"
                  "<p>By Broke n' Bored Studio.</p>"
                  "<p>Files in the current build folder: %d.</p>"
                  "<p>Joshua: replace this line with what it does, in "
                  "your words, and point the download button at the real "
                  "release when you ship it.</p>"
                  "<p><a href=\"#\">Download</a></p>"
                  "</main></body></html>\n" % (name, name, len(rows)))
        return p, "Product page written as a real file, not published: %s" % p

    def content_pack(self):
        rows = self.rows() if self.source.is_dir() else []
        media = [r for r in rows if r["ext"] in
                 (".png", ".jpg", ".jpeg", ".mp4", ".mov", ".wav", ".mp3")]
        d = self.out / "content"
        for r in media:
            dest = d / "media" / r["rel"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(r["path"], dest)
        p = write(d / "posts.md",
                  "# Content pack\n\n%d real media files copied in.\n\n%s\n\n"
                  "## Draft posts\nWrite these in your words, or pick a "
                  "local model and run it again for drafts. Nothing is "
                  "posted by the farm.\n" % (
                      len(media), "\n".join("- " + r["rel"] for r in media)))
        return p, "Content pack with %d media files: %s" % (len(media), d)

    def grants_tracker(self):
        d = self.out / "funding"
        p = write_csv(d / "grants.csv",
                      ["name", "amount", "deadline", "status", "rule"],
                      GRANT_ROWS)
        write(d / "funding.md",
              "# Grants and funding\n\n%s\n\nHard rule: applications that "
              "reject AI-written proposals are written by Joshua himself. "
              "The farm organizes facts and proofreads only.\n" %
              "\n".join("- %s: %s %s (%s)" % (r[0], r[1] or "amount not set",
                                              r[2] or "no deadline on record",
                                              r[3]) for r in GRANT_ROWS))
        for r in GRANT_ROWS:
            self.farm.upsert_money("funding", r[0], "tracked",
                                   blocked_on=r[4], path=str(p))
        return p, "Funding tracker written with your writes-it-yourself rule intact: %s" % p

    def proofread(self):
        d = self.out / "funding"
        facts = write(d / "facts-sheet.md",
                      "# Facts you can use\n\n- Broke n' Bored Studio: "
                      "40+ projects, music, games and tools.\n"
                      "- Code Forge is public and finished; it is the model "
                      "for the studio's work.\n- Other real projects: Stella, "
                      "SKULLPT, Reblend, Pixel Forge, MIMIK, MultiTooth, "
                      "Meridian Origins, DUEL, APEX.\n- Everything is built "
                      "on an 8 GB Linux Mint computer, at $0.\n"
                      "- Roadmap: real income, then a better computer, "
                      "then a mini data center for his own models.\n\n"
                      "These are facts, not a proposal. You write the "
                      "proposal in your own words.\n")
        drafts = [r for r in (self.rows() if self.source.is_dir() else [])
                  if r["ext"] in (".md", ".txt")]
        notes = []
        for r in drafts[:20]:
            text = r["path"].read_text(encoding="utf-8", errors="ignore")
            notes.append("- %s: %d words, %d double spaces, %d lines over "
                         "120 characters" % (
                             r["rel"], len(text.split()), text.count("  "),
                             sum(1 for ln in text.splitlines() if len(ln) > 120)))
        p = write(d / "proofread-notes.md",
                  "# Proofread notes\n\nYour words were not rewritten.\n\n%s\n"
                  % ("\n".join(notes) or
                     "- no draft text files in the work folder yet"))
        return facts, "Facts sheet and proofread notes written. No proposal was written for you."

    def organize(self):
        self.need_source()
        rows = self.rows()
        d = self.out / "organized"
        plan = []
        for r in rows:
            kind = (r["ext"].lstrip(".") or "other")
            dest = d / kind / r["name"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            n = 2
            while dest.exists():
                dest = d / kind / ("%s-%d%s" % (Path(r["name"]).stem, n,
                                                r["ext"]))
                n += 1
            shutil.copy2(r["path"], dest)
            plan.append([r["rel"], str(dest.relative_to(d))])
        p = write_csv(self.out / "organize-map.csv", ["from", "copied to"], plan)
        return p, ("%d files copied into organized folders. Originals were "
                   "not moved or renamed." % len(plan))

    def write_document(self):
        p = write(self.out / "result.md",
                  "# %s\n\nWork folder: %s\n\nWhat was asked:\n%s\n\n"
                  "Files the swarm could see: %d\n\n%s\n" % (
                      self.request[:90], self.source, self.request,
                      len(self.rows()) if self.source.is_dir() else 0,
                      "Pick a local model in the main chat and run this "
                      "again if you want a model to write this out. The "
                      "file work, inventory and checklist are real either "
                      "way."))
        return p, "Result document written: %s" % p

    def checklist(self):
        p = write(self.out / "checklist.md",
                  "# Checklist\n\nRequest: %s\n\n- [x] Swarm ran\n"
                  "- [x] Files written to %s\n- [ ] Joshua opens the "
                  "files and gives the verdict\n- [ ] Anything outward-"
                  "facing waits in Approvals for his click\n"
                  % (self.request, self.out))
        return p, "Checklist written: %s" % p


# ----------------------------------------------------------------------
class Coordinator:
    def __init__(self, farm, client=None, model="", on_event=None,
                 trading=None):
        self.farm, self.client, self.model = farm, client, model
        self.trading = trading or farm.trading
        self.on_event = on_event or (lambda text: None)


    _TRADING_WORDS = ("kalshi", "trading base", "paper trade", "paper trades",
                      "15-minute", "15 minute", "recording", "dream",
                      "hive doing", "why did we lose", "stop new trades",
                      "sit in cash", "resume paper", "torus", "spiral",
                      "settled history", "history", "backtest", "setup",
                  "edge rule", "trading status", "scan coins", "arbitrage",
                      "spot", "campaign")

    def _trading_task(self, request, lane, hint, title, summary, output=""):
        farm = self.farm
        base = farm.base_by_lane(lane)
        agent = farm.agent_for(base["id"], hint)
        chat = farm.one("SELECT id FROM chats WHERE agent_id=? ORDER BY id",
                        (agent["id"],))
        run_id = farm.ex("INSERT INTO runs(request,status,summary,created,"
                         "finished) VALUES(?,'done',?,?,?)",
                         (request, summary, now(), now()))
        tid = farm.ex(
            "INSERT INTO tasks(run_id,base_id,agent_id,chat_id,title,"
            "instruction,tool,status,output_path,report,created,finished) "
            "VALUES(?,?,?,?,?,?,'trading','done',?,?,?,?)",
            (run_id, base["id"], agent["id"], chat["id"] if chat else None,
             title, request, str(output), summary, now(), now()))
        if chat:
            farm.add_message(chat["id"], "agent", summary)
        farm.add_message(farm.main_chat_id(), "coordinator", summary)
        self.on_event("Trading base finished")
        return {"run_id": run_id, "summary": summary,
                "tasks": [farm.one("SELECT * FROM tasks WHERE id=?", (tid,))],
                "out_dir": str(output), "lane": lane, "base": base}

    def _trading_submit(self, request):
        low = request.lower()
        if not any(w in low for w in self._TRADING_WORDS):
            return None
        t, farm = self.trading, self.farm
        self.on_event("Trading base working")
        try:
            if "scan coins" in low or "spot scan" in low:
                r = farm.spot.scan()
                passed = [x["product"] for x in r["rows"] if x["passed"]]
                return self._trading_task(
                    request, "trading", "Coin Scanner", "Coin scan",
                    "Scanned %d coins on public prices. %s Full reasons "
                    "are in Trading Base, Coins."
                    % (len(r["rows"]), ", ".join(passed) + " pass."
                       if passed else
                       "Nothing qualifies; cash is a valid position."))
            if "arbitrage" in low:
                if "scan" in low or "check" in low:
                    rows = farm.spot.arbitrage_scan()
                    return self._trading_task(
                        request, "trading", "Arbitrage", "Arbitrage check",
                        "Checked %d coins on both books, both fees and "
                        "your margin counted: %d clear. Separate fake "
                        "money, no legs placed."
                        % (len(rows), sum(x["executable"] for x in rows)))
                return self._trading_task(request, "trading", "Arbitrage",
                                          "Spot and arbitrage report",
                                          farm.spot.status_text())
            if "spot" in low or "campaign" in low:
                return self._trading_task(request, "trading", "Campaign",
                                          "Spot campaign report",
                                          farm.spot.status_text())
            if "dream" in low:
                path = t.dreaming(self.client, self.model)
                return self._trading_task(
                    request, "memory", "Dreaming", "Dreaming report",
                    "Dreaming report written: %s\nIt only proposes one "
                    "memory note, waiting in Approvals. No rule, limit or "
                    "setting was changed." % path, path)
            if "why did we lose" in low:
                return self._trading_task(request, "memory", "Reporter",
                                          "Explain the last paper loss",
                                          t.why_last_loss())
            if "stop recording" in low:
                farm.set_setting("trading_recording", "0")
                return self._trading_task(
                    request, "eyes", "Recorder", "Stop recording",
                    "Recording is off. The record already saved stays saved.")
            if "stop new trades" in low or "sit in cash" in low:
                farm.set_setting("trading_stopped", "1")
                farm.set_setting("trading_auto", "0")
                return self._trading_task(
                    request, "trading", "Risk", "Stop new paper trades",
                    "New paper trades are stopped and the edge rule is off. "
                    "Open paper rows still settle and get graded; nothing "
                    "real was ever placed.")
            if "resume paper" in low:
                farm.set_setting("trading_stopped", "0")
                return self._trading_task(
                    request, "trading", "Risk", "Resume paper trades",
                    "New paper trades are allowed again. Risk can still "
                    "refuse anything.")
            if "history" in low or "backfill" in low:
                amount = re.search(r"(\d+(?:\.\d+)?)\s*days?", low)
                if not amount:
                    return self._trading_task(
                        request, "eyes", "Recorder", "Get real history",
                        "Pick how much, so nothing huge runs by surprise: "
                        "open Trading Base, 1 Get History, and press 1, "
                        "3, 7 or 14 days, or type here: download 3 days "
                        "of settled history. You get real in-window "
                        "prices, batched and paced, and a stopped "
                        "download resumes.")
                r = t.download_history(days=float(amount.group(1)))
                return self._trading_task(
                    request, "eyes", "Recorder", "Download settled history",
                    r["text"])
            if "backtest" in low or "test my setup" in low:
                if not t.setup_name() or not t.counts()["historical_windows"]:
                    return self._trading_task(
                        request, "trading", "Grader", "Test a setup",
                        t.status_text())
                r = t.backtest()
                farm.set_setting("trading_last_backtest", json.dumps(
                    {k: r[k] for k in ("windows", "trade_count", "net",
                                       "fees", "status")}))
                return self._trading_task(
                    request, "trading", "Grader", "Backtest",
                    "%s on %d judged windows: %d trades, $%.2f after "
                    "$%.2f fees, later half $%.2f. %s. Full graded "
                    "trades are in Trading Base, 3 Test It."
                    % (t.setup_name(), r["windows"], r["trade_count"],
                       r["net"], r["fees"], r["later"]["net"], r["status"]))
            if "paper trade" in low or "edge rule" in low:
                missing = t.missing(auto=True)
                if missing:
                    return self._trading_task(
                        request, "trading", "Risk", "Paper trade numbers",
                        "Nothing is pre-picked, and there is no manual "
                        "setup to figure out: open Trading Base, 2 Pick "
                        "Setup, and pick a named setup with one click. "
                        "Each card shows its numbers and tested evidence. "
                        "Missing until then: " + ", ".join(missing)
                        + ".")
                poll = t.poll_once()
                result = t.run_edge_rule()
                return self._trading_task(
                    request, "trading", "Edge", "15-Minute Edge paper rule",
                    result["reason"] + ("\nFeed problems: "
                    + "; ".join(poll.errors) if poll.errors else ""))
            if "recording" in low or "record" in low:
                farm.set_setting("trading_recording", "1")
                poll = t.poll_once()
                head = ("Recording is on, every 20 seconds while the farm "
                        "is open." if poll.snapshot else
                        "Recording is switched on, but this poll got no "
                        "live snapshot.")
                return self._trading_task(
                    request, "eyes", "Recorder", "Record live 15-minute window",
                    head + ("\nFeed problems: " + "; ".join(poll.errors)
                            if poll.errors else ""))
            return self._trading_task(request, "memory", "Reporter",
                                      "Trading base report", t.status_text())
        except Exception as e:
            return self._trading_task(
                request, "trading", "Risk", "Trading base problem",
                "The trading base hit a real problem and stopped: %s" % e)

    def submit(self, request, source, output_root):
        """Plan, create drones/tasks, run the swarm, report back. Real."""
        farm = self.farm
        farm.cancel_flag.clear()
        main = farm.main_chat_id()
        farm.add_message(main, "joshua", request)
        low = request.lower()
        if low.startswith("run command:"):
            cmd = request.split(":", 1)[1].strip()
            farm.ex("INSERT INTO approvals(kind,detail,payload,created) "
                    "VALUES('shell',?,?,?)",
                    ("Run this command in the work folder?", cmd, now()))
            msg = ("That is a shell command, so it is waiting for your "
                   "click in Approvals. Nothing ran yet.")
            farm.add_message(main, "coordinator", msg)
            return {"summary": msg, "tasks": []}
        trading = self._trading_submit(request)
        if trading is not None:
            return trading
        lane, plan = plan_request(request, self.client, self.model)
        base = farm.base_by_lane(lane) if lane else None
        if base is None:
            bid = farm.create_base(
                (request[:40].strip() or "New") + " Production Spot",
                "general", "Created by the coordinator for: " + request)
            farm.create_agent(bid, "Worker Drone", "General work")
            base = farm.one("SELECT * FROM bases WHERE id=?", (bid,))
        run_id = farm.ex("INSERT INTO runs(request,status,created) "
                         "VALUES(?,'running',?)", (request, now()))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out_dir = Path(output_root) / ("%s-%s" % (stamp, slug(request, "run")))
        task_ids = []
        for title, tool, hint in plan:
            agent = farm.agent_for(base["id"], hint)
            chat = farm.one("SELECT id FROM chats WHERE agent_id=? ORDER BY id",
                            (agent["id"],))
            tid = farm.ex(
                "INSERT INTO tasks(run_id,base_id,agent_id,chat_id,title,"
                "instruction,tool,status,created) VALUES(?,?,?,?,?,?,?,"
                "'queued',?)",
                (run_id, base["id"], agent["id"], chat["id"] if chat else None,
                 title, request, tool, now()))
            task_ids.append(tid)
            if chat:
                farm.add_message(chat["id"], "coordinator",
                                 "Task: %s\nRequest: %s" % (title, request))
        farm.add_message(
            main, "coordinator",
            "Swarm sent to %s: %s. Watch the Creep Board."
            % (base["name"], "; ".join(t for t, _, _ in plan)))
        self.on_event("Swarm running in %s" % base["name"])
        workers = max(1, int(farm.get_setting("concurrency", "1") or 1))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(self._run_task, tid, request, source,
                                   out_dir, lane) for tid in task_ids]
            for f in as_completed(futures):
                f.result()
        tasks = farm.q("SELECT * FROM tasks WHERE run_id=? ORDER BY id", (run_id,))
        done = [t for t in tasks if t["status"] == "done"]
        failed = [t for t in tasks if t["status"] not in ("done",)]
        lines = ["Done: %d of %d tasks." % (len(done), len(tasks)),
                 "Files are in: %s" % out_dir]
        lines += ["- %s: %s" % (t["title"], t["report"] or t["error"])
                  for t in tasks]
        if failed:
            lines.append("Failed or stopped tasks can be retried from the "
                         "Creep Board.")
        lines.append("Nothing was sent, posted, listed or sold. Anything "
                     "outward-facing is waiting in Approvals.")
        summary = "\n".join(lines)
        farm.ex("UPDATE runs SET status=?,summary=?,finished=? WHERE id=?",
                ("done" if not failed else "finished with problems",
                 summary, now(), run_id))
        farm.add_message(main, "coordinator", summary)
        self.on_event("Swarm finished")
        return {"run_id": run_id, "summary": summary, "tasks": tasks,
                "out_dir": str(out_dir), "lane": lane, "base": base}

    def _run_task(self, task_id, request, source, out_dir, lane):
        farm = self.farm
        t = farm.one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if farm.cancel_flag.is_set():
            farm.ex("UPDATE tasks SET status='stopped',finished=? WHERE id=?",
                    (now(), task_id))
            return
        farm.ex("UPDATE tasks SET status='running' WHERE id=?", (task_id,))
        farm.ex("UPDATE agents SET status='working' WHERE id=?", (t["agent_id"],))
        self.on_event("Running: " + t["title"])
        try:
            tools = Tools(farm, request, source, out_dir, lane)
            path, report = getattr(tools, t["tool"])()
            if self.client is not None and self.model:
                report += self._model_notes(t, request, out_dir)
            farm.ex("UPDATE tasks SET status='done',output_path=?,report=?,"
                    "error='',finished=? WHERE id=?",
                    (str(path), report, now(), task_id))
            if t["chat_id"]:
                farm.add_message(t["chat_id"], "agent", report)
        except Exception as e:
            farm.ex("UPDATE tasks SET status='failed',error=?,finished=? "
                    "WHERE id=?", (str(e), now(), task_id))
        finally:
            farm.ex("UPDATE agents SET status='idle' WHERE id=?", (t["agent_id"],))
            self.on_event("Finished: " + t["title"])

    def _model_notes(self, task, request, out_dir):
        try:
            text = self.client.chat(
                self.model,
                "You are one drone in Joshua's local agent farm. Do the "
                "writing part of this subtask in plain words. " + GUARD,
                "Request: %s\nYour subtask: %s" % (request, task["title"]))
        except Exception as e:
            return " Model note skipped: %s" % e
        if not text:
            return ""
        p = write(Path(out_dir) / "agent-notes" /
                  (slug(task["title"]) + ".md"),
                  "# %s\n\n%s\n\nDraft by a local model. Joshua approves "
                  "before anything leaves this computer.\n"
                  % (task["title"], text))
        return " Model draft: %s" % p

    def retry_task(self, task_id, source, output_root):
        t = self.farm.one("SELECT * FROM tasks WHERE id=?", (task_id,))
        run = self.farm.one("SELECT * FROM runs WHERE id=?", (t["run_id"],))
        base = self.farm.one("SELECT * FROM bases WHERE id=?", (t["base_id"],))
        out = Path(t["output_path"]).parent if t["output_path"] else \
            Path(output_root) / ("retry-%s" % task_id)
        self.farm.cancel_flag.clear()
        self._run_task(task_id, run["request"], source, out,
                       base["lane"] if base else None)
        return self.farm.one("SELECT * FROM tasks WHERE id=?", (task_id,))


def approve(farm, approval_id, source, output_root):
    """His click. Shell runs for real; outward stays his manual step."""
    a = farm.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    if not a or a["status"] != "waiting":
        return a
    if a["kind"] == "shell":
        p = subprocess.run(a["payload"], shell=True, cwd=str(source)
                           if Path(source).is_dir() else None,
                           capture_output=True, text=True, timeout=300)
        result = "Exit %d\n%s%s" % (p.returncode, p.stdout[-4000:],
                                    p.stderr[-2000:])
        out = write(Path(output_root) / ("command-%d.txt" % approval_id),
                    a["payload"] + "\n\n" + result)
        result += "\nSaved to %s" % out
    elif a["kind"] == "destructive":
        target = Path(a["payload"])
        trash = Path(output_root) / "trash"
        trash.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.move(str(target), str(trash / target.name))
            result = "Moved to %s. Reversible; nothing was deleted." % trash
        else:
            result = "That file was not there anymore."
    elif a["kind"] == "dreaming":
        result = farm.trading.apply_dream(a["payload"])
    else:
        result = ("Approved by you. The farm still does not send, post or "
                  "list it: open %s and do the outward step yourself, "
                  "then mark it on the Money Board." % a["payload"])
    farm.ex("UPDATE approvals SET status='approved',result=? WHERE id=?",
            (result, approval_id))
    return farm.one("SELECT * FROM approvals WHERE id=?", (approval_id,))

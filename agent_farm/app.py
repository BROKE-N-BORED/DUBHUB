"""Agent Farm window. Native Qt, simple on top, complex underneath."""
import html
import logging
import os
import subprocess
import sys
import time
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import Qt, QSettings, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QPainter, QTextCursor, QTextOption
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter,
    QHeaderView, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget)

from .core import (APP_NAME, VERSION, Coordinator, Farm, OllamaClient,
                   OllamaError, approve, ram_status)
from .theme import STYLE, GlassPanel, HiveView, backdrop
from .trading import POLL_SECONDS, SETTING_FIELDS
from .trading_views import PriceChart, Spiral, Torus

STATUS_COLORS = {"running": "#ffd166", "working": "#ffd166", "done": "#8fd14f",
                 "failed": "#ff7b72", "queued": "#a9b09c", "stopped": "#ff7b72",
                 "ready to sell": "#8fd14f", "ready": "#8fd14f",
                 "blocked": "#ffd166", "online": "#63dcc2",
                 "idle": "#9db3a4", "tracked": "#9db3a4",
                 "listed": "#63dcc2", "waiting": "#ffd166",
                 "approved": "#8fd14f", "rejected": "#ff7b72"}


def status_color(status):
    if status in STATUS_COLORS:
        return STATUS_COLORS[status]
    if status.endswith(" done") and not status.startswith("0 "):
        return STATUS_COLORS["done"]
    return "#9db3a4" if status else None


def data_dir():
    return Path(os.environ.get(
        "AGENT_FARM_DATA",
        Path.home() / ".local" / "share" / "agent-farm"))


def setup_log(folder):
    folder.mkdir(parents=True, exist_ok=True)
    h = RotatingFileHandler(folder / "agent-farm.log", maxBytes=500000,
                            backupCount=3)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log = logging.getLogger("agent_farm")
    log.setLevel(logging.INFO)
    log.addHandler(h)
    sys.excepthook = lambda *a: log.error("".join(traceback.format_exception(*a)))
    return log


class SwarmThread(QThread):
    event = Signal(str)
    finished_run = Signal(dict)

    def __init__(self, window, request):
        super().__init__(window)
        self.w, self.request = window, request

    def run(self):
        w = self.w
        client = OllamaClient(w.farm.get_setting(
            "ollama_url", "http://127.0.0.1:11434")) if w.model() else None
        coord = Coordinator(w.farm, client=client, model=w.model(),
                            on_event=self.event.emit)
        try:
            result = coord.submit(self.request, w.source(), w.output())
        except Exception as e:
            result = {"summary": "The swarm hit a real problem: %s" % e}
            w.log.exception("swarm")
        self.finished_run.emit(result)


class TradingThread(QThread):
    done = Signal(str)

    def __init__(self, window, fn):
        super().__init__(window)
        self.fn = fn

    def run(self):
        try:
            self.done.emit(str(self.fn() or ""))
        except Exception as e:
            self.done.emit("Trading base problem, stopped plainly: %s" % e)


class Window(QMainWindow):
    def __init__(self, farm=None):
        super().__init__()
        self.data = data_dir()
        self.log = setup_log(self.data)
        self.farm = farm or Farm(self.data)
        self.current_chat = self.farm.main_chat_id()
        self.thread = None
        self.setWindowTitle("%s %s" % (APP_NAME, VERSION))
        self.resize(1280, 720)
        settings = QSettings("BrokeNBored", "AgentFarm")
        geo = settings.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        self._menus()
        split = QSplitter()
        split.addWidget(self._left())
        self.tabs = QTabWidget()
        self.tabs.addTab(self._chat_tab(), "Main Chat")
        self.tabs.addTab(self._trading_tab(), "Trading Base")
        self.tabs.addTab(self._creep_tab(), "Creep Board")
        self.tabs.addTab(self._money_tab(), "Money Board")
        self.tabs.addTab(self._approvals_tab(), "Approvals")
        self.tabs.addTab(self._search_tab(), "Search")
        self.tabs.addTab(self._settings_tab(), "Settings")
        split.addWidget(self.tabs)
        split.setSizes([396, 1000])
        split.setHandleWidth(10)
        split.setContentsMargins(10, 4, 10, 4)
        self.setCentralWidget(split)
        self.activity = QLabel("● idle")
        self.activity.setObjectName("activity")
        self.statusBar().addPermanentWidget(self.activity)
        self.trade_thread = None
        self.trade_timer = QTimer(self)
        self.trade_timer.timeout.connect(self._poll_trading)
        self.refresh_all()
        self._sync_recording()

    def paintEvent(self, _event):
        # The vision-blur hive glow the glass floats on. Baked and
        # cached in theme.backdrop, so this is one pixmap blit.
        p = QPainter(self)
        p.drawPixmap(0, 0, backdrop(self.width(), self.height()))
        p.end()

    # -- pieces ----------------------------------------------------------
    def _menus(self):
        farm_menu = self.menuBar().addMenu("Farm")
        for label, fn in (("New Base", self.new_base),
                          ("New Drone", self.new_drone),
                          ("New Chat", self.new_chat),
                          ("Promote Drone to Base", self.promote),
                          ("Refresh", self.refresh_all)):
            a = QAction(label, self); a.triggered.connect(fn)
            farm_menu.addAction(a)
        help_menu = self.menuBar().addMenu("Help")
        for label, fn in (("How This Works", self.how),
                          ("Debug Report", self.debug_report)):
            a = QAction(label, self); a.triggered.connect(fn)
            help_menu.addAction(a)

    def _left(self):
        w = GlassPanel(warm=True); lay = QVBoxLayout(w)
        lay.setContentsMargins(18, 14, 18, 18); lay.setSpacing(7)
        title = QLabel("AGENT FARM"); title.setObjectName("wordmark")
        font = title.font(); font.setLetterSpacing(QFont.AbsoluteSpacing, 3)
        title.setFont(font)
        lay.addWidget(title)
        self.hive_mini = HiveView(compact=True)
        lay.addWidget(self.hive_mini)
        hint = QLabel("Main base on top. Bases, drones and their chats "
                      "under it. The creep spreads as work gets done.")
        hint.setObjectName("hint"); hint.setWordWrap(True); lay.addWidget(hint)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Hive", "Status"])
        self.tree.setColumnWidth(1, 80)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree.setIndentation(11)
        self.tree.setTextElideMode(Qt.ElideRight)
        self.tree.itemClicked.connect(self.tree_clicked)
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        for label, fn in (("New Base", self.new_base),
                          ("New Drone", self.new_drone),
                          ("Promote", self.promote)):
            b = QPushButton(label); b.clicked.connect(fn); row.addWidget(b)
        lay.addLayout(row)
        return w

    def _chat_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        self.chat_title = QLabel("Main Chat - Coordinator")
        self.chat_title.setObjectName("title"); lay.addWidget(self.chat_title)
        folders = QHBoxLayout()
        self.source_label = QLabel(); self.source_label.setWordWrap(True)
        pick = QPushButton("Pick Work Folder")
        pick.clicked.connect(lambda: self.pick_folder("source"))
        out = QPushButton("Pick Output Folder")
        out.clicked.connect(lambda: self.pick_folder("output"))
        folders.addWidget(self.source_label, 1)
        folders.addWidget(pick); folders.addWidget(out)
        lay.addLayout(folders)
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Local model:"))
        self.model_box = QComboBox()
        self.model_box.setPlaceholderText("No model selected - file work still runs")
        self.model_box.setCurrentIndex(-1)
        model_row.addWidget(self.model_box, 1)
        refresh = QPushButton("Refresh Models")
        refresh.clicked.connect(self.refresh_models)
        model_row.addWidget(refresh)
        lay.addLayout(model_row)
        self.ram_label = QLabel(ram_status()["text"])
        self.ram_label.setObjectName("hint"); lay.addWidget(self.ram_label)
        self.transcript = QTextBrowser()
        self.transcript.setOpenExternalLinks(False)
        self.transcript.setWordWrapMode(
            QTextOption.WrapAtWordBoundaryOrAnywhere)
        lay.addWidget(self.transcript, 1)
        quick = QHBoxLayout()
        for label, text in (
                ("Templates Ready to Sell", "get my templates ready to sell"),
                ("Studio Services", "set up studio services for businesses"),
                ("Release Pack", "make a release pack for this product"),
                ("Funding Tracker", "update the grants and funding tracker")):
            b = QPushButton(label)
            b.setToolTip("Put this request in the box below. Nothing "
                         "runs until you press Send the Swarm.")
            b.clicked.connect(lambda _=False, t=text: self.input.setPlainText(t))
            quick.addWidget(b)
        lay.addLayout(quick)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText(
            "Tell the main base what you want. Example: start recording, "
            "dream on the record, or get my templates ready to sell")
        self.input.setMaximumHeight(74)
        lay.addWidget(self.input)
        row = QHBoxLayout()
        self.send_btn = QPushButton("Send the Swarm"); self.send_btn.setObjectName("send")
        self.send_btn.setToolTip("The main base breaks the request up and "
                                 "sends the drones. Anything outward-facing "
                                 "still waits in Approvals.")
        self.send_btn.clicked.connect(self.send)
        stop = QPushButton("Stop Swarm")
        stop.clicked.connect(lambda: self.farm.cancel_flag.set())
        row.addWidget(self.send_btn); row.addWidget(stop); row.addStretch()
        lay.addLayout(row)
        return w

    def _table(self, headers):
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        t.setAlternatingRowColors(True)
        t.setShowGrid(False)
        t.verticalHeader().setVisible(False)
        t.setSelectionBehavior(QTableWidget.SelectRows)
        t.setSelectionMode(QTableWidget.SingleSelection)
        t.horizontalHeader().setDefaultAlignment(
            Qt.AlignLeft | Qt.AlignVCenter)
        t.horizontalHeader().setStretchLastSection(True)
        return t

    def _creep_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        self.creep_counts = QLabel(); self.creep_counts.setObjectName("title")
        lay.addWidget(self.creep_counts)
        self.hive = HiveView()
        lay.addWidget(self.hive)
        self.task_table = self._table(
            ["Task", "Base", "Drone", "Status", "Output or Problem"])
        lay.addWidget(self.task_table, 1)
        row = QHBoxLayout()
        for label, fn in (("Retry Picked Task", self.retry),
                          ("Open Picked Output", self.open_output),
                          ("Stop Swarm", lambda: self.farm.cancel_flag.set())):
            b = QPushButton(label); b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(); lay.addLayout(row)
        return w

    def _money_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        self.money_summary = QLabel(); self.money_summary.setObjectName("title")
        lay.addWidget(self.money_summary)
        self.money_table = self._table(
            ["Lane", "Item", "Status", "Blocked On", "Files"])
        lay.addWidget(self.money_table, 1)
        lay.addWidget(QLabel("Income you record. Real numbers only; the "
                             "farm never invents or promises income."))
        row = QHBoxLayout()
        self.income_lane = QLineEdit(); self.income_lane.setPlaceholderText("Lane")
        self.income_amount = QDoubleSpinBox()
        self.income_amount.setMaximum(1_000_000_000); self.income_amount.setPrefix("$")
        self.income_note = QLineEdit(); self.income_note.setPlaceholderText("Note")
        add = QPushButton("Record Income"); add.clicked.connect(self.add_income)
        listed = QPushButton("Mark Picked Item Listed")
        listed.clicked.connect(self.mark_listed)
        for x in (self.income_lane, self.income_amount, self.income_note,
                  add, listed):
            row.addWidget(x)
        lay.addLayout(row)
        self.income_table = self._table(["Day", "Lane", "Amount", "Note"])
        self.income_table.setMaximumHeight(150)
        lay.addWidget(self.income_table)
        return w

    def _approvals_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        lay.addWidget(QLabel(
            "Shell commands, destructive actions and anything "
            "outward-facing wait here for your click. Local reversible "
            "work runs without babysitting."))
        self.approval_table = self._table(["Kind", "What", "Status", "Result"])
        lay.addWidget(self.approval_table, 1)
        row = QHBoxLayout()
        for label, fn in (("Approve Picked", self.approve_picked),
                          ("Reject Picked", self.reject_picked)):
            b = QPushButton(label); b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(); lay.addLayout(row)
        return w

    def _search_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        row = QHBoxLayout()
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search chats, tasks and the money board")
        b = QPushButton("Search"); b.clicked.connect(self.do_search)
        self.search_box.returnPressed.connect(self.do_search)
        row.addWidget(self.search_box, 1); row.addWidget(b); lay.addLayout(row)
        self.search_results = QListWidget(); lay.addWidget(self.search_results, 1)
        return w

    def _settings_tab(self):
        w = GlassPanel(); form = QFormLayout(w)
        form.setContentsMargins(20, 18, 20, 20); form.setSpacing(10)
        self.url_box = QLineEdit(self.farm.get_setting(
            "ollama_url", "http://127.0.0.1:11434"))
        form.addRow("Ollama address", self.url_box)
        form.addRow("", QLabel("On this computer. The model list is read "
                               "live; nothing is selected for you."))
        self.concurrency = QSpinBox()
        self.concurrency.setMinimum(1); self.concurrency.setMaximum(999)
        self.concurrency.setValue(int(self.farm.get_setting("concurrency", "1")))
        form.addRow("Drones at once", self.concurrency)
        form.addRow("", QLabel("1 is the safe default on 8 GB, because one "
                               "model at a time is what the computer can "
                               "hold. Raise it if you want; there is no "
                               "hard cap built in."))
        self.settings_ram = QLabel(ram_status()["text"])
        form.addRow("Memory", self.settings_ram)
        save = QPushButton("Save Settings"); save.clicked.connect(self.save_settings)
        form.addRow("", save)
        return w


    # -- trading base ------------------------------------------------------
    def _trading_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 14, 20, 16); lay.setSpacing(7)
        title = QLabel("Trading Base - Paper Only")
        title.setObjectName("title"); lay.addWidget(title)
        self.trading_status = QLabel(); self.trading_status.setWordWrap(True)
        lay.addWidget(self.trading_status)
        row = QHBoxLayout()
        for label, fn, tip in (
                ("Start Recording", self._start_recording,
                 "Public data every 20 seconds. No account and no key."),
                ("Stop Recording", self._stop_recording,
                 "Stops polling. The saved record stays."),
                ("Download Settled History", self._backfill,
                 "Every settled window the public feed pages out."),
                ("Dream Now", self._dream,
                 "Offline report from the graded record. Proposals only.")):
            b = QPushButton(label); b.setToolTip(tip); b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        self.trading_tabs = QTabWidget()
        live = QWidget(); ll = QVBoxLayout(live); ll.setSpacing(7)
        self.live_label = QLabel(); self.live_label.setWordWrap(True)
        ll.addWidget(self.live_label)
        self.price_chart = PriceChart(); ll.addWidget(self.price_chart, 1)
        self.feed_label = QLabel(); self.feed_label.setWordWrap(True)
        self.feed_label.setObjectName("hint"); ll.addWidget(self.feed_label)
        self.trading_tabs.addTab(live, "Live Window")
        dots = QWidget(); dl = QVBoxLayout(dots); dl.setSpacing(5)
        pair = QHBoxLayout()
        self.torus, self.spiral = Torus(), Spiral()
        for name, view in (("Torus: time of day around, day through", self.torus),
                           ("Spiral: one loop per day", self.spiral)):
            box = QVBoxLayout(); box.addWidget(QLabel(name))
            box.addWidget(view, 1); pair.addLayout(box)
            view.picked.connect(self._dot_picked)
        dl.addLayout(pair, 1)
        self.dot_label = QLabel("Green Up, red Down, orange where your last "
                                "snapshot pointed the other way, amber live. "
                                "Click a dot.")
        self.dot_label.setWordWrap(True); dl.addWidget(self.dot_label)
        self.trading_tabs.addTab(dots, "Torus and Spiral")
        paper = QWidget(); pl = QVBoxLayout(paper); pl.setSpacing(6)
        pl.addWidget(QLabel(
            "Your numbers, typed by you. Nothing is filled in. Paper rows "
            "only; Risk can refuse stale data, limits or cost."))
        form = QGridLayout(); form.setSpacing(6)
        self.trade_fields = {}
        labels = {"paper_money": "Paper starting money ($)",
                  "contracts": "Contracts per entry",
                  "min_edge_pct": "Smallest edge after fees (%)",
                  "daily_loss": "Daily paper loss limit ($)",
                  "vault_pct": "Win swept to vault (%)"}
        for i, (key, label) in enumerate(labels.items()):
            box = QLineEdit(self.farm.get_setting("trading_" + key, ""))
            box.setPlaceholderText(SETTING_FIELDS[key])
            box.setMaximumWidth(150)
            self.trade_fields[key] = box
            form.addWidget(QLabel(label), i // 2, (i % 2) * 2)
            form.addWidget(box, i // 2, (i % 2) * 2 + 1)
        pl.addLayout(form)
        self.auto_box = QCheckBox(
            "Run my edge rule once per recorded window")
        self.auto_box.setChecked(
            self.farm.get_setting("trading_auto") == "1")
        pl.addWidget(self.auto_box)
        row = QHBoxLayout()
        for label, fn in (("Save My Numbers", self._save_trade_numbers),
                          ("Paper Yes", lambda: self._paper("yes")),
                          ("Paper No", lambda: self._paper("no")),
                          ("Run Edge Rule", self._edge_rule),
                          ("Stop New Trades", self._stop_trades),
                          ("Resume", self._resume_trades)):
            b = QPushButton(label); b.clicked.connect(fn); row.addWidget(b)
        pl.addLayout(row)
        self.paper_label = QLabel(); self.paper_label.setWordWrap(True)
        pl.addWidget(self.paper_label)
        self.paper_table = self._table(
            ["Window", "Side", "Entry", "Fee", "State", "Result", "Vault"])
        pl.addWidget(self.paper_table, 1)
        self.audit_table = self._table(["Audit", "Reason"])
        self.audit_table.setMaximumHeight(92)
        pl.addWidget(self.audit_table)
        self.trading_tabs.addTab(paper, "Paper and Grading")
        lay.addWidget(self.trading_tabs, 1)
        return w

    def _trade_background(self, fn, label):
        if self.trade_thread is not None and self.trade_thread.isRunning():
            return
        self._activity("● " + label, running=True)
        self.trade_thread = TradingThread(self, fn)
        self.trade_thread.done.connect(self._trade_done)
        self.trade_thread.start()

    def _trade_done(self, text):
        self._activity("● idle")
        if text:
            self.trading_status.setText(text)
        self.refresh_all(); self._sync_recording()

    def _sync_recording(self):
        on = self.farm.get_setting("trading_recording") == "1"
        if on and not self.trade_timer.isActive():
            self.trade_timer.start(POLL_SECONDS * 1000)
        elif not on:
            self.trade_timer.stop()

    def _poll_trading(self):
        def work():
            r = self.farm.trading.poll_once()
            return ("Feed problems: " + "; ".join(r.errors)) if r.errors else ""
        self._trade_background(work, "Eyes recording public data")

    def _start_recording(self):
        self.farm.set_setting("trading_recording", "1")
        self._sync_recording(); self._poll_trading()

    def _stop_recording(self):
        self.farm.set_setting("trading_recording", "0")
        self._sync_recording(); self.refresh_all()

    def _backfill(self):
        def work():
            r = self.farm.trading.backfill()
            return ("Downloaded %d settled windows in %d pages. No "
                    "snapshots were invented." % (r["windows"], r["pages"]))
        self._trade_background(work, "Eyes downloading settled history")

    def _dream(self):
        client = OllamaClient(self.farm.get_setting(
            "ollama_url", "http://127.0.0.1:11434")) if self.model() else None
        model = self.model()
        self._trade_background(
            lambda: "Dreaming report written, proposal in Approvals: %s"
                    % self.farm.trading.dreaming(client, model),
            "Dreaming drone reviewing the record")

    def _save_trade_numbers(self):
        try:
            self.farm.trading.save_settings(
                {k: b.text() for k, b in self.trade_fields.items()})
        except ValueError as e:
            QMessageBox.information(self, "Your numbers", str(e)); return
        self.farm.set_setting("trading_auto",
                              "1" if self.auto_box.isChecked() else "0")
        self.refresh_all()

    def _paper(self, side):
        self._save_trade_numbers()
        result = self.farm.trading.enter_paper(side)
        self.refresh_all(); self.trading_status.setText(result["reason"])

    def _edge_rule(self):
        self._save_trade_numbers()
        result = self.farm.trading.run_edge_rule()
        self.refresh_all(); self.trading_status.setText(result["reason"])

    def _stop_trades(self):
        self.farm.set_setting("trading_stopped", "1")
        self.farm.set_setting("trading_auto", "0")
        self.auto_box.setChecked(False); self.refresh_all()

    def _resume_trades(self):
        self.farm.set_setting("trading_stopped", "0"); self.refresh_all()

    def _dot_picked(self, ticker):
        w = self.farm.trading.window(ticker) or {}
        money = lambda v: "missing" if v is None else "$%.2f" % v
        self.dot_label.setText(
            "%s: %s, target %s, settlement %s, %d snapshots of your own."
            % (ticker, {"yes": "Up", "no": "Down"}.get(w.get("result"),
                                                        "not settled"),
               money(w.get("target")), money(w.get("expiration_value")),
               len(self.farm.trading.snapshots(ticker=ticker))))

    def _refresh_trading(self):
        t = self.farm.trading
        self.trading_status.setText(t.status_text())
        snap = t.latest_snapshot()
        window = t.window(snap["ticker"]) if snap else None
        if snap and window:
            model = t.model_view(snap, window)
            cents = lambda v: "missing" if v is None else "%.1fc" % (v * 100)
            left = max(0, int((window["close_ts"] or 0) - time.time()))
            chance = ("Model: " + model["why"] if model.get("prob") is None else
                      "Fair chance of Up %.1f%% from distance, time and "
                      "measured volatility. Edge after fees: Yes %s, No %s."
                      % (model["prob"] * 100,
                         "missing" if model.get("yes_edge") is None else
                         "%.2f%%" % (model["yes_edge"] * 100),
                         "missing" if model.get("no_edge") is None else
                         "%.2f%%" % (model["no_edge"] * 100)))
            self.live_label.setText(
                "%s   BTC stand-in $%.2f   target $%.2f   %d:%02d left\n"
                "Yes %s   No %s   %s\nSettlement is a 60-second average "
                "of the official index; close calls can go the other way."
                % (window["ticker"], snap["standin"] or 0,
                   window["target"] or 0, left // 60, left % 60,
                   cents(snap["yes_ask"]), cents(snap["no_ask"]), chance))
            import json as _json
            feeds = _json.loads(snap["feeds_json"] or "[]")
            self.feed_label.setText("Feeds: " + "   ".join(
                "%s %s" % (f["name"], f["error"] or "$%.2f" % f["price"])
                for f in feeds) + ". Snapshot %d seconds old."
                % max(0, int(time.time() - snap["ts"])))
        else:
            self.live_label.setText(
                "No live snapshot yet. Press Start Recording. Public data "
                "only, no account and no key.")
            self.feed_label.setText("")
        self.price_chart.set_data(t.snapshots()[-90:],
                                  window["target"] if window else None)
        board = t.scoreboard()
        rows = t.windows(settled_only=True, newest_first=False)
        if window and window["ticker"] not in {r["ticker"] for r in rows}:
            rows.append(window)
        current = window["ticker"] if window else None
        self.torus.set_data(rows, board["missed"], current)
        self.spiral.set_data(rows, board["missed"], current)
        b = t.balance()
        self.paper_label.setText(
            "Separate Kalshi paper book: %s available, $%.2f after $%.2f "
            "fees, $%.2f in the untouched vault. No real order code exists."
            % ("numbers not typed" if b["available"] is None
               else "$%.2f" % b["available"], b["pnl"], b["fees"], b["vault"]))
        trades = t.paper_trades()
        self._fill(self.paper_table,
                   [[x["ticker"], x["side"].title(),
                     "%.1fc x %s" % (x["entry_price"] * 100, x["contracts"]),
                     "$%.4f" % (x["entry_fee"] or 0), x["state"],
                     "" if x["pnl"] is None else "$%.2f" % x["pnl"],
                     "$%.2f" % (x["vault"] or 0)] for x in trades],
                   [x["id"] for x in trades])
        self._fill(self.audit_table,
                   [[a["kind"], a["reason"]] for a in t.audit_rows(30)])

    def _activity(self, text, running=False):
        self.activity.setText(text)
        self.activity.setStyleSheet(
            "color:#ffd166;" if running else "color:#a9e8cf;")

    # -- state -------------------------------------------------------------
    def source(self):
        return self.farm.get_setting("source", "")

    def output(self):
        return self.farm.get_setting(
            "output", str(Path.home() / "Agent Farm Output"))

    def model(self):
        return self.model_box.currentText() if self.model_box.currentIndex() >= 0 else ""

    def pick_folder(self, key):
        folder = QFileDialog.getExistingDirectory(self, "Pick a folder")
        if folder:
            self.farm.set_setting(key, folder)
            self.refresh_all()

    def refresh_models(self):
        picked = self.model()
        try:
            models = OllamaClient(self.farm.get_setting(
                "ollama_url", "http://127.0.0.1:11434")).list_models()
        except OllamaError as e:
            QMessageBox.information(self, "Local models", str(e)); return
        self.model_box.clear(); self.model_box.addItems(models)
        self.model_box.setCurrentIndex(models.index(picked) if picked in models else -1)
        self.activity.setText("● %d local models found; none picked for you"
                              % len(models))

    def refresh_all(self):
        self.source_label.setText(
            "Work folder: %s\nOutput: %s"
            % (self.source() or "not picked yet", self.output()))
        self.ram_label.setText(ram_status()["text"])
        self._refresh_tree(); self._refresh_chat(); self._refresh_tasks()
        self._refresh_money(); self._refresh_approvals()
        if hasattr(self, "trading_status"):
            self._refresh_trading()

    def _item(self, parent, text, status, kind, ident):
        it = QTreeWidgetItem(parent, [text, "● " + status if status else ""])
        it.setData(0, Qt.UserRole, (kind, ident))
        it.setToolTip(0, text)
        if status_color(status):
            it.setForeground(1, QColor(status_color(status)))
        return it

    def _refresh_tree(self):
        self.tree.clear()
        main = self._item(self.tree, "⬢ MAIN BASE", "online",
                          "chat", self.farm.main_chat_id())
        main.setFont(0, QFont("", 13, QFont.Bold))
        for base in self.farm.bases_ordered():
            running = self.farm.one(
                "SELECT COUNT(*) c FROM tasks WHERE base_id=? AND status='running'",
                (base["id"],))["c"]
            done = self.farm.one(
                "SELECT COUNT(*) c FROM tasks WHERE base_id=? AND status='done'",
                (base["id"],))["c"]
            b = self._item(main, "◆ " + base["name"],
                           "working" if running else "%d done" % done,
                           "base", base["id"])
            for chat in self.farm.q(
                    "SELECT * FROM chats WHERE base_id=? AND agent_id IS NULL "
                    "ORDER BY id", (base["id"],)):
                self._item(b, "💬 " + chat["title"], "", "chat", chat["id"])
            for agent in self.farm.q(
                    "SELECT * FROM agents WHERE base_id=? ORDER BY id",
                    (base["id"],)):
                a = self._item(b, "● " + agent["name"], agent["status"],
                               "agent", agent["id"])
                for chat in self.farm.q(
                        "SELECT * FROM chats WHERE agent_id=? ORDER BY id",
                        (agent["id"],)):
                    self._item(a, "💬 " + chat["title"], "", "chat", chat["id"])
                for t in self.farm.q(
                        "SELECT * FROM tasks WHERE agent_id=? ORDER BY id DESC "
                        "LIMIT 6", (agent["id"],)):
                    self._item(a, "↳ " + t["title"], t["status"], "task", t["id"])
        self.tree.expandAll()

    def _refresh_chat(self):
        chat = self.farm.one("SELECT * FROM chats WHERE id=?", (self.current_chat,))
        if not chat:
            self.current_chat = self.farm.main_chat_id()
            chat = self.farm.one("SELECT * FROM chats WHERE id=?", (self.current_chat,))
        self.chat_title.setText(chat["title"])
        colors = {"You": "#ffcf7d", "Main Base": "#6fe3c6",
                  "Drone": "#a9d97a"}
        blocks = []
        for m in self.farm.q("SELECT * FROM messages WHERE chat_id=? ORDER BY id",
                             (self.current_chat,)):
            who = {"joshua": "You", "coordinator": "Main Base",
                   "agent": "Drone"}.get(m["speaker"], m["speaker"])
            body = html.escape(m["text"]).replace("\n", "<br>")
            blocks.append(
                '<p style="margin:0 0 2px 0;">'
                '<span style="color:%s; font-weight:bold;">%s</span>'
                '&nbsp;&nbsp;<span style="color:#86998b; font-size:11px;">'
                '%s</span></p>'
                '<p style="margin:0 0 14px 0; line-height:135%%;">%s</p>'
                % (colors.get(who, "#eef4e7"), html.escape(who),
                   html.escape(str(m["created"])), body))
        self.transcript.setHtml("".join(blocks) or
            '<p style="color:#9db3a4;">No work in this chat yet. Pick a '
            'work folder above, say what you want below, and press '
            'Send the Swarm.</p>')
        self.transcript.moveCursor(QTextCursor.End)

    def _fill(self, table, rows, ids=None):
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                shown = ("● " + str(value) if str(value) in STATUS_COLORS
                         else str(value))
                item = QTableWidgetItem(shown)
                item.setToolTip(str(value))
                if str(value) in STATUS_COLORS:
                    item.setForeground(QColor(STATUS_COLORS[str(value)]))
                if c == 0 and ids:
                    item.setData(Qt.UserRole, ids[r])
                table.setItem(r, c, item)
        table.resizeColumnsToContents()
        # One long column must not squeeze the files column out of sight.
        for c in range(table.columnCount() - 1):
            table.setColumnWidth(c, min(table.columnWidth(c), 380))

    def _refresh_hive(self):
        """Feed the 3D hive the real bases, drones and status."""
        bases = []
        for b in self.farm.bases_ordered():
            row = {"name": b["name"],
                   "drones": self.farm.one(
                       "SELECT COUNT(*) c FROM agents WHERE base_id=?",
                       (b["id"],))["c"]}
            for status in ("running", "done", "failed"):
                row[status] = self.farm.one(
                    "SELECT COUNT(*) c FROM tasks WHERE base_id=? "
                    "AND status=?", (b["id"], status))["c"]
            bases.append(row)
        for view in (getattr(self, "hive_mini", None),
                     getattr(self, "hive", None)):
            if view is not None:
                view.set_data(bases)

    def _refresh_tasks(self):
        self._refresh_hive()
        tasks = self.farm.q(
            "SELECT t.*, b.name base_name, a.name agent_name FROM tasks t "
            "LEFT JOIN bases b ON b.id=t.base_id "
            "LEFT JOIN agents a ON a.id=t.agent_id ORDER BY t.id DESC LIMIT 300")
        counts = {}
        for t in self.farm.q("SELECT status, COUNT(*) c FROM tasks GROUP BY status"):
            counts[t["status"]] = t["c"]
        self.creep_counts.setText(
            "Creep: %d running   %d queued   %d done   %d failed"
            % (counts.get("running", 0), counts.get("queued", 0),
               counts.get("done", 0), counts.get("failed", 0)))
        self._fill(self.task_table,
                   [[t["title"], t["base_name"] or "", t["agent_name"] or "",
                     t["status"], t["error"] or t["output_path"]] for t in tasks],
                   [t["id"] for t in tasks])

    def _refresh_money(self):
        items = self.farm.q("SELECT * FROM money_items ORDER BY lane, id")
        ready = sum(1 for i in items if "ready" in i["status"])
        listed = sum(1 for i in items if i["status"] == "listed")
        blocked = sum(1 for i in items if i["status"] == "blocked")
        self.money_summary.setText(
            "%d ready   %d listed   %d blocked   Income recorded: $%.2f"
            % (ready, listed, blocked, self.farm.income_total())
            + "\nKalshi paper book, separate and never added to real "
              "income: $%.2f after fees, vault $%.2f"
              % (self.farm.trading.balance()["pnl"],
                 self.farm.trading.balance()["vault"]))
        self._fill(self.money_table,
                   [[i["lane"], i["name"], i["status"], i["blocked_on"],
                     i["path"]] for i in items], [i["id"] for i in items])
        self._fill(self.income_table,
                   [[i["day"], i["lane"], "$%.2f" % i["amount"], i["note"]]
                    for i in self.farm.q("SELECT * FROM income ORDER BY id DESC")])

    def _refresh_approvals(self):
        rows = self.farm.q("SELECT * FROM approvals ORDER BY id DESC")
        waiting = sum(1 for a in rows if a["status"] == "waiting")
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i).startswith("Approvals"):
                self.tabs.setTabText(i, "Approvals (%d)" % waiting
                                     if waiting else "Approvals")
        self._fill(self.approval_table,
                   [[a["kind"], a["detail"] + ("  " + a["payload"] if a["payload"] else ""),
                     a["status"], a["result"]] for a in rows],
                   [a["id"] for a in rows])

    # -- actions -------------------------------------------------------------
    def tree_clicked(self, item, _col):
        kind, ident = item.data(0, Qt.UserRole) or (None, None)
        if kind == "chat":
            self.current_chat = ident
            self.tabs.setCurrentIndex(0); self._refresh_chat()
        elif kind in ("base", "agent"):
            chat = self.farm.one(
                "SELECT id FROM chats WHERE %s=? ORDER BY id"
                % ("base_id" if kind == "base" else "agent_id"), (ident,))
            if chat:
                self.current_chat = chat["id"]
                self.tabs.setCurrentIndex(0); self._refresh_chat()
        elif kind == "task":
            self.tabs.setCurrentIndex(2)

    def picked(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item else (None, None)

    def new_base(self):
        name, ok = QInputDialog.getText(self, "New Base", "Base name:")
        if ok and name.strip():
            bid = self.farm.create_base(name.strip())
            self.farm.create_agent(bid, "Worker Drone", "General work")
            self.refresh_all()

    def new_drone(self):
        kind, ident = self.picked()
        base_id = ident if kind == "base" else None
        if kind == "agent":
            base_id = self.farm.one("SELECT base_id FROM agents WHERE id=?",
                                    (ident,))["base_id"]
        if not base_id:
            first = self.farm.one("SELECT id FROM bases ORDER BY id")
            base_id = first["id"] if first else self.farm.create_base("New Base")
        name, ok = QInputDialog.getText(self, "New Drone", "Drone name:")
        if ok and name.strip():
            role, _ = QInputDialog.getText(self, "New Drone", "What does it do?")
            self.farm.create_agent(base_id, name.strip(), role)
            self.refresh_all()

    def new_chat(self):
        name, ok = QInputDialog.getText(self, "New Chat", "Chat name:")
        if ok and name.strip():
            kind, ident = self.picked()
            self.farm.create_chat(name.strip(),
                                  base_id=ident if kind == "base" else None,
                                  agent_id=ident if kind == "agent" else None)
            self.refresh_all()

    def promote(self):
        kind, ident = self.picked()
        if kind != "agent":
            QMessageBox.information(self, "Promote",
                                    "Pick a drone in the hive first.")
            return
        self.farm.promote_agent(ident); self.refresh_all()

    def send(self):
        request = self.input.toPlainText().strip()
        if not request:
            return
        if self.current_chat != self.farm.main_chat_id():
            chat = self.farm.one("SELECT * FROM chats WHERE id=?",
                                 (self.current_chat,))
            self.farm.add_message(self.current_chat, "joshua", request)
            if chat and chat["title"]:
                request = "%s (from %s)" % (request, chat["title"])
            self.current_chat = self.farm.main_chat_id()
        self.input.clear()
        self.send_btn.setEnabled(False)
        self._activity("● swarm running", running=True)
        self.thread = SwarmThread(self, request)
        self.thread.event.connect(self._swarm_event)
        self.thread.finished_run.connect(self._swarm_done)
        self.thread.start()

    def _swarm_event(self, text):
        self._activity("● " + text, running=True)
        self._refresh_tree(); self._refresh_tasks()

    def _swarm_done(self, _result):
        self.send_btn.setEnabled(True)
        self._activity("● idle - swarm finished")
        self.refresh_all(); self._sync_recording()

    def _table_id(self, table):
        row = table.currentRow()
        item = table.item(row, 0) if row >= 0 else None
        return item.data(Qt.UserRole) if item else None

    def retry(self):
        tid = self._table_id(self.task_table)
        if tid:
            client = OllamaClient(self.farm.get_setting(
                "ollama_url", "http://127.0.0.1:11434")) if self.model() else None
            Coordinator(self.farm, client, self.model()).retry_task(
                tid, self.source(), self.output())
            self.refresh_all()

    def open_output(self):
        tid = self._table_id(self.task_table)
        t = self.farm.one("SELECT * FROM tasks WHERE id=?", (tid,)) if tid else None
        if t and t["output_path"]:
            subprocess.Popen(["xdg-open", t["output_path"]])

    def add_income(self):
        if self.income_amount.value() and self.income_lane.text().strip():
            self.farm.record_income(self.income_lane.text().strip(),
                                    self.income_amount.value(),
                                    self.income_note.text())
            self.refresh_all()

    def mark_listed(self):
        ident = self._table_id(self.money_table)
        if ident:
            self.farm.ex("UPDATE money_items SET status='listed',"
                         "blocked_on='' WHERE id=?", (ident,))
            self.refresh_all()

    def approve_picked(self):
        ident = self._table_id(self.approval_table)
        if ident:
            approve(self.farm, ident, self.source(), self.output())
            self.refresh_all()

    def reject_picked(self):
        ident = self._table_id(self.approval_table)
        if ident:
            self.farm.ex("UPDATE approvals SET status='rejected' WHERE id=?",
                         (ident,))
            self.refresh_all()

    def do_search(self):
        self.search_results.clear()
        found = self.farm.search(self.search_box.text())
        self.search_results.addItems(found or
            ["Nothing found. Try a project, a drone, or a word from a task."])

    def save_settings(self):
        self.farm.set_setting("ollama_url", self.url_box.text().strip())
        self.farm.set_setting("concurrency", self.concurrency.value())
        self.settings_ram.setText(ram_status()["text"])
        self.activity.setText("● settings saved")

    def how(self):
        QMessageBox.information(
            self, "How This Works",
            "1. Press Pick Work Folder and choose the real folder, for "
            "example your templates.\n"
            "2. Type what you want in the main chat, or press one of the "
            "buttons.\n"
            "3. Press Send the Swarm. The main base breaks it up, drones "
            "do real file work, and the Creep Board shows every task.\n"
            "4. Finished files land in your output folder. The Money "
            "Board shows what is ready, listed or blocked.\n"
            "5. Anything outward-facing waits in Approvals for your "
            "click. The farm never sends, posts, lists or sells anything.\n\n"
            "Trading Base is paper only: Start Recording for public "
            "15-minute data, type your own paper numbers under Paper and "
            "Grading, and Risk can refuse anything. No live order code "
            "exists. Dream Now only proposes.\n\n"
            "A local model is optional. Press Refresh Models and pick one "
            "yourself if you want model drafts; the file work runs either way.")

    def debug_report(self):
        log = self.data / "agent-farm.log"
        tail = log.read_text(errors="ignore")[-3000:] if log.exists() else "No log yet."
        QMessageBox.information(self, "Debug Report",
                                "%s\n%s\n\n%s" % (APP_NAME + " " + VERSION,
                                                  ram_status()["text"], tail))

    def closeEvent(self, event):
        self.trade_timer.stop()
        QSettings("BrokeNBored", "AgentFarm").setValue(
            "geometry", self.saveGeometry())
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    window = Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

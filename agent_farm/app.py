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
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter,
    QHeaderView, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget)

from .core import (APP_NAME, VERSION, Coordinator, Farm, OllamaClient,
                   OllamaError, approve, ram_status)
from .theme import STYLE, GlassPanel, HiveView, backdrop
from .spot import GATES, SPOT_FIELDS
from .trading import POLL_SECONDS, SETTING_FIELDS, SETUPS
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


def _text(body, name=None):
    label = QLabel(body)
    label.setWordWrap(True)
    if name:
        label.setObjectName(name)
    return label


def _card(name="card"):
    frame = QFrame()
    frame.setObjectName(name)
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(14, 10, 14, 12)
    lay.setSpacing(6)
    return frame, lay


def _price(value):
    return "$%.2f" % value if abs(value) >= 10 else "$%.4f" % value


def _money(value):
    return "-$%.2f" % abs(value) if value < 0 else "$%.2f" % value


# One plain sentence per base, with how to start it.
BASE_GUIDE = {
    "eyes": ("Eyes saves the current Bitcoin window and its prices: "
             "in Trading Base, Live, press Start Recording."),
    "trading": ("Trading tests a rule on past windows, then "
                "paper-trades it with fake money: start in Trading "
                "Base, 1 Get History."),
    "memory": ("Memory keeps the trading record as files; Dream Now "
               "proposes one note for you to approve or reject."),
    "templates": ("Templates packages a picked folder into a checked "
                  "pack ready to sell: press Templates Ready to Sell, "
                  "then Send the Swarm."),
    "services": ("Studio Services builds a service sheet and "
                 "portfolio pack from a picked folder: press Studio "
                 "Services, then Send the Swarm."),
    "products": ("Products checks a picked folder and builds its "
                 "release pack: press Release Pack, then Send the "
                 "Swarm."),
    "funding": ("Grants and Funding builds the tracker and facts "
                "sheet: press Funding Tracker, then Send the Swarm."),
    "general": ("This spot was made for one job: type it below, press "
                "Send the Swarm, and watch the Creep Board."),
}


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
    progress = Signal(str, object, object)

    def __init__(self, window, fn):
        super().__init__(window)
        self.fn = fn

    def run(self):
        try:
            self.done.emit(str(self.fn(self.progress.emit) or ""))
        except Exception as e:
            self.done.emit(
                "That stopped: %s. Saved work stays saved, and "
                "nothing real was traded." % e)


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
        self.tabs.addTab(self._start_tab(), "Start Here")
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

    # -- finding your way --------------------------------------------------
    def _show_tab(self, name):
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i).startswith(name):
                self.tabs.setCurrentIndex(i)
                return

    def _show_trading(self, key):
        self._show_tab("Trading Base")
        if key in getattr(self, "trading_pages", {}):
            self.trading_tabs.setCurrentWidget(self.trading_pages[key])

    def _go_next(self):
        step = self.farm.trading.next_step()
        if step["key"] == "live":
            self._show_trading("live")
            self._start_recording()
        elif step["key"] == "paper":
            self._show_trading("live")
        else:
            self._show_trading(step["key"])

    def _say(self, title, body):
        QMessageBox.information(self, title, body)

    def _start_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 14, 20, 16); lay.setSpacing(8)
        title = QLabel("Start Here")
        title.setObjectName("title"); lay.addWidget(title)
        lay.addWidget(_text(
            "Every 15 minutes there is one question: will Bitcoin "
            "finish at or above a target price? A Yes contract pays "
            "$1 if it does; No pays $1 if it finishes below. This app "
            "runs a rule over real past windows with fake money, so "
            "you can see what it would have made or lost before "
            "trusting it.", "guide"))
        frame, box = _card("next")
        box.addWidget(_text("Your next step", "cardTitle"))
        self.guide_next = _text("", "guide")
        box.addWidget(self.guide_next)
        row = QHBoxLayout()
        self.guide_next_btn = QPushButton("Get Real History")
        self.guide_next_btn.setObjectName("send")
        self.guide_next_btn.setToolTip(
            "Goes to the next step. Only live recording starts "
            "anything by itself.")
        self.guide_next_btn.clicked.connect(self._go_next)
        row.addWidget(self.guide_next_btn); row.addStretch()
        box.addLayout(row)
        lay.addWidget(frame)
        self.guide_state = _text("", "evidence")
        lay.addWidget(self.guide_state)
        row = QHBoxLayout()
        row.addWidget(_text(
            "It also does file jobs: pick a folder in Main Chat, "
            "choose a job, and finished files land in your output "
            "folder.", "guide"), 1)
        chat = QPushButton("Open Main Chat")
        chat.clicked.connect(lambda: self._show_tab("Main Chat"))
        row.addWidget(chat)
        lay.addLayout(row)
        lay.addStretch()
        return w

    def _refresh_guide(self):
        if not hasattr(self, "guide_next"):
            return
        t = self.farm.trading
        counts, step = t.counts(), t.next_step()
        self.guide_next.setText(step["text"])
        self.guide_next_btn.setText(step["button"])
        paper = ("%s after fees (%d trades)"
                 % (_money(t.balance()["pnl"]), counts["paper"])
                 if counts["paper"] else "no trades yet")
        self.guide_state.setText(
            "%d past windows  •  setup: %s  •  paper: %s"
            % (counts["historical_windows"],
               t.setup_name() or "none picked", paper))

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
        for label, fn, tip in (
                ("New Base", self.new_base,
                 "Make a new production spot with its own chat and a "
                 "worker drone."),
                ("New Drone", self.new_drone,
                 "Add a helper to the base picked in the hive."),
                ("Promote", self.promote,
                 "Turn the picked drone into a base of its own.")):
            b = QPushButton(label); b.setToolTip(tip)
            b.clicked.connect(fn); row.addWidget(b)
        lay.addLayout(row)
        return w

    def _chat_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        self.chat_title = QLabel("Main Chat - Coordinator")
        self.chat_title.setObjectName("title"); lay.addWidget(self.chat_title)
        self.chat_guide = _text("", "guide")
        lay.addWidget(self.chat_guide)
        folders = QHBoxLayout()
        self.source_label = QLabel(); self.source_label.setWordWrap(True)
        pick = QPushButton("Pick Work Folder")
        pick.setToolTip("The real folder drones may read, for example "
                        "your templates. Originals are copied, never "
                        "moved or deleted.")
        pick.clicked.connect(lambda: self.pick_folder("source"))
        out = QPushButton("Pick Output Folder")
        out.setToolTip("Where finished files land. The folder shown "
                       "on the left is used until you change it.")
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
        refresh.setToolTip("Optional. Reads local models from Ollama "
                           "on this computer. Nothing is picked for "
                           "you, and file work runs with no model.")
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
            "Example: get my templates ready to sell, or start recording")
        self.input.setMaximumHeight(74)
        lay.addWidget(self.input)
        row = QHBoxLayout()
        self.send_btn = QPushButton("Send the Swarm"); self.send_btn.setObjectName("send")
        self.send_btn.setToolTip("The main base breaks the request up and "
                                 "sends the drones. Anything outward-facing "
                                 "still waits in Approvals.")
        self.send_btn.clicked.connect(self.send)
        stop = QPushButton("Stop Swarm")
        stop.setToolTip("Stops tasks that have not finished. Files "
                        "already made stay where they are.")
        stop.clicked.connect(lambda: self.farm.cancel_flag.set())
        row.addWidget(self.send_btn); row.addWidget(stop)
        row.addStretch()
        lay.addLayout(row)
        return w

    def _table(self, headers):
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        t.setAlternatingRowColors(True)
        t.setShowGrid(False)
        t.verticalHeader().setVisible(False)
        t.verticalHeader().setDefaultSectionSize(24)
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
        self.creep_guide = _text("", "guide")
        lay.addWidget(self.creep_guide)
        self.hive = HiveView()
        lay.addWidget(self.hive)
        self.task_table = self._table(
            ["Task", "Base", "Drone", "Status", "Output or Problem"])
        lay.addWidget(self.task_table, 1)
        row = QHBoxLayout()
        for label, fn, tip in (
                ("Start a Job in Main Chat",
                 lambda: self._show_tab("Main Chat"),
                 "Pick a folder, press a job button, Send the Swarm."),
                ("Retry Picked Task", self.retry,
                 "Run the clicked task again, for example after "
                 "fixing a folder."),
                ("Open Picked Output", self.open_output,
                 "Open the clicked task's finished files."),
                ("Stop Swarm", lambda: self.farm.cancel_flag.set(),
                 "Stops unfinished tasks. Finished files stay.")):
            b = QPushButton(label); b.setToolTip(tip)
            b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(); lay.addLayout(row)
        return w

    def _money_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        self.money_summary = QLabel(); self.money_summary.setObjectName("title")
        lay.addWidget(self.money_summary)
        self.money_guide = _text("", "guide")
        lay.addWidget(self.money_guide)
        self.money_table = self._table(
            ["Lane", "Item", "Status", "Blocked On", "Files"])
        lay.addWidget(self.money_table, 1)
        lay.addWidget(_text(
            "Record income only when real money arrives; fake-money "
            "trading never counts here.", "guide"))
        row = QHBoxLayout()
        self.income_lane = QLineEdit(); self.income_lane.setPlaceholderText("Lane")
        self.income_amount = QDoubleSpinBox()
        self.income_amount.setMaximum(1_000_000_000); self.income_amount.setPrefix("$")
        self.income_note = QLineEdit(); self.income_note.setPlaceholderText("Note")
        add = QPushButton("Record Income")
        add.setToolTip("Saves exactly the lane, amount and note typed.")
        add.clicked.connect(self.add_income)
        listed = QPushButton("Mark Picked Item Listed")
        listed.setToolTip("After you list it yourself: click its row "
                          "above, then this. The farm lists nothing.")
        listed.clicked.connect(self.mark_listed)
        job = QPushButton("Start a Job")
        job.setToolTip("Open the main chat job buttons.")
        job.clicked.connect(lambda: self._show_tab("Main Chat"))
        for x in (self.income_lane, self.income_amount, self.income_note,
                  add, listed, job):
            row.addWidget(x)
        lay.addLayout(row)
        self.income_table = self._table(["Day", "Lane", "Amount", "Note"])
        self.income_table.setMaximumHeight(150)
        lay.addWidget(self.income_table)
        return w

    def _approvals_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        title = QLabel("Approvals - Your Click Decides")
        title.setObjectName("title"); lay.addWidget(title)
        self.approval_guide = _text("", "guide")
        lay.addWidget(self.approval_guide)
        self.approval_table = self._table(["Kind", "What", "Status", "Result"])
        self.approval_table.itemSelectionChanged.connect(
            self._approval_picked)
        lay.addWidget(self.approval_table, 1)
        self.approval_detail = _text(
            "Click a row to read it in full.", "guide")
        lay.addWidget(self.approval_detail)
        row = QHBoxLayout()
        for label, fn, tip in (
                ("Approve Picked", self.approve_picked,
                 "Runs only the clicked row: a Dreaming note, a shell "
                 "command, or an outward step you have read."),
                ("Reject Picked", self.reject_picked,
                 "Drops the clicked row. Nothing runs.")):
            b = QPushButton(label); b.setToolTip(tip)
            b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(); lay.addLayout(row)
        return w

    def _search_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 20); lay.setSpacing(9)
        title = QLabel("Search")
        title.setObjectName("title"); lay.addWidget(title)
        lay.addWidget(_text(
            "Search chats, tasks, and the Money Board on this "
            "computer.", "guide"))
        row = QHBoxLayout()
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search chats, tasks and the money board")
        b = QPushButton("Search"); b.clicked.connect(self.do_search)
        self.search_box.returnPressed.connect(self.do_search)
        row.addWidget(self.search_box, 1); row.addWidget(b); lay.addLayout(row)
        self.search_results = QListWidget()
        lay.addWidget(self.search_results, 1)
        return w

    def _settings_tab(self):
        w = GlassPanel(); form = QFormLayout(w)
        form.setContentsMargins(20, 18, 20, 20); form.setSpacing(10)
        title = QLabel("Settings")
        title.setObjectName("title"); form.addRow(title)
        form.addRow(_text(
            "You can ignore this screen; everything works as it is.",
            "guide"))
        self.url_box = QLineEdit(self.farm.get_setting(
            "ollama_url", "http://127.0.0.1:11434"))
        form.addRow("Ollama address", self.url_box)
        form.addRow("", _text(
            "The optional local model program. Leave this unless "
            "you moved it.", "hint"))
        self.concurrency = QSpinBox()
        self.concurrency.setMinimum(1); self.concurrency.setMaximum(999)
        self.concurrency.setValue(int(self.farm.get_setting("concurrency", "1")))
        form.addRow("Drones at once", self.concurrency)
        form.addRow("", _text(
            "1 is safe on 8 GB; more can be faster but uses more "
            "memory.", "hint"))
        self.settings_ram = QLabel(ram_status()["text"])
        form.addRow("Memory", self.settings_ram)
        save = QPushButton("Save Settings"); save.clicked.connect(self.save_settings)
        form.addRow("", save)
        return w


    # -- trading base ------------------------------------------------------
    # Numbered steps, then the live screens. Short copy: what you
    # click, what happens, and why it is worth doing.
    FIELD_HELP = {
        "paper_money": ("Paper starting money ($)",
                        "Fake money you start with; trades stop when "
                        "it runs out. Example: 100."),
        "contracts": ("Contracts per entry",
                      "Contracts per trade; each pays $1 if right, "
                      "$0 if wrong. Example: 5."),
        "min_edge_pct": ("Smallest edge after fees (%)",
                         "Edge is how much better the price looks "
                         "than fair, fees counted; higher means "
                         "fewer trades. Example: 5."),
        "daily_loss": ("Daily paper loss limit ($)",
                       "New trades stop after this much is lost in "
                       "one day. Example: 5."),
        "vault_pct": ("Win swept to vault (%)",
                      "Share of each win locked away so it cannot "
                      "be traded again. Example: 50."),
        "entry_minutes_left": ("Decide with minutes left",
                               "Whole number, 1 to 14; later is "
                               "clearer, but prices move faster. "
                               "Example: 7."),
    }

    def _trading_tab(self):
        w = GlassPanel(); lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 14, 20, 16); lay.setSpacing(7)
        title = QLabel("Trading Base - Paper Only")
        title.setObjectName("title"); lay.addWidget(title)
        self.trading_status = _text("", "guide")
        lay.addWidget(self.trading_status)
        self.trading_tabs = QTabWidget()
        self.trading_pages = {}
        for key, label, page in (
                ("history", "1 Get History", self._history_page()),
                ("setup", "2 Pick Setup", self._setup_page()),
                ("test", "3 Test It", self._test_page()),
                ("live", "Live", self._live_page()),
                ("paper", "Paper", self._paper_page()),
                ("coins", "Coins", self._coins_page()),
                ("arbitrage", "Arbitrage", self._arbitrage_page()),
                ("dots", "Torus and Spiral", self._dots_page()),
                ("memory", "Memory", self._memory_page())):
            self.trading_pages[key] = page
            self.trading_tabs.addTab(page, label)
        lay.addWidget(self.trading_tabs, 1)
        return w

    def _history_page(self):
        page = QWidget(); lay = QVBoxLayout(page); lay.setSpacing(8)
        lay.addWidget(_text(
            "Pick how many days to download. Each past window "
            "brings its target price, Yes and No prices every "
            "minute, and how it ended, so you can test a rule today "
            "instead of recording for days.", "guide"))
        self.history_record = _text("", "evidence")
        lay.addWidget(self.history_record)
        row = QHBoxLayout()
        for days, windows, minutes in ((1, 96, "under a minute"),
                                       (3, 288, "about a minute"),
                                       (7, 672, "about 2 minutes"),
                                       (14, 1344, "about 3 minutes")):
            b = QPushButton("%d Day%s\nabout %d windows"
                            % (days, "" if days == 1 else "s", windows))
            b.setToolTip("About %d windows, %s. If the feed asks "
                         "for a slowdown, the app waits and continues."
                         % (windows, minutes))
            b.clicked.connect(lambda _=False, d=days: self._download(d))
            row.addWidget(b)
        lay.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("Different amount:"))
        self.history_days = QLineEdit()
        self.history_days.setPlaceholderText("days, example 5")
        self.history_days.setMaximumWidth(150)
        self.history_days.setToolTip(
            "Any number of days above zero. Older windows may simply "
            "not exist; you get what the public feed really has.")
        row.addWidget(self.history_days)
        b = QPushButton("Download This Many Days")
        b.clicked.connect(self._download_typed)
        row.addWidget(b); row.addStretch()
        lay.addLayout(row)
        self.history_bar = QProgressBar()
        self.history_bar.setRange(0, 100); self.history_bar.setValue(0)
        lay.addWidget(self.history_bar)
        self.history_status = _text(
            "No download running.", "guide")
        lay.addWidget(self.history_status)
        row = QHBoxLayout()
        self.history_next = QPushButton("Next: Pick a Setup")
        self.history_next.setObjectName("send")
        self.history_next.clicked.connect(lambda: self._show_trading("setup"))
        row.addWidget(self.history_next); row.addStretch()
        lay.addLayout(row)
        lay.addWidget(_text(
            "Stopped? Press the same button again; saved windows "
            "are skipped. History Bitcoin prices are a Coinbase "
            "stand-in, while the real result uses an official "
            "60-second average, so close calls can go the other way.",
            "hint"))
        lay.addStretch()
        return page

    def _setup_page(self):
        inner = QWidget(); lay = QVBoxLayout(inner); lay.setSpacing(8)
        lay.addWidget(_text(
            "A setup is the rule: when to decide, how good the "
            "price must look, and how much fake money goes on each "
            "trade. Each card shows what it would have done on your "
            "history; pick one, and nothing trades yet.", "guide"))
        self.setup_current = _text("", "evidence")
        lay.addWidget(self.setup_current)
        grid = QGridLayout(); grid.setSpacing(7)
        self.setup_evidence_labels = {}
        self.setup_buttons = {}
        for i, setup in enumerate(SETUPS):
            frame, box = _card()
            box.setSpacing(4)
            box.addWidget(_text(setup["name"], "cardTitle"))
            box.addWidget(_text(setup["blurb"], "guide"))
            box.addWidget(_text(
                "$%s  •  %s contracts  •  edge at least %s%%  •  "
                "%s min left  •  stop after $%s lost in a day  •  "
                "%s%% of wins locked away"
                % (setup["paper_money"], setup["contracts"],
                   setup["min_edge_pct"], setup["entry_minutes_left"],
                   setup["daily_loss"], setup["vault_pct"]), "hint"))
            evidence = _text("", "evidence")
            self.setup_evidence_labels[setup["name"]] = evidence
            box.addWidget(evidence)
            b = QPushButton("Pick " + setup["name"])
            b.setToolTip("Fills in these paper numbers for you. No "
                         "trade runs, and you can change or replace "
                         "them any time.")
            b.clicked.connect(
                lambda _=False, n=setup["name"]: self._pick_setup(n))
            self.setup_buttons[setup["name"]] = b
            box.addWidget(b)
            grid.addWidget(frame, i // 2, i % 2)
        lay.addLayout(grid)
        frame, box = _card()
        box.addWidget(_text("Change the numbers myself", "cardTitle"))
        box.addWidget(_text(
            "Blank means no setup, so no paper trade can run.",
            "guide"))
        form = QGridLayout(); form.setSpacing(7)
        self.trade_fields = {}
        for i, (key, (label, help_text)) in enumerate(self.FIELD_HELP.items()):
            cell = QVBoxLayout(); cell.setSpacing(2)
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            field = QLineEdit(self.farm.get_setting("trading_" + key, ""))
            field.setPlaceholderText("blank")
            field.setMaximumWidth(90)
            field.setToolTip(help_text)
            self.trade_fields[key] = field
            row.addWidget(field)
            cell.addLayout(row)
            cell.addWidget(_text(help_text, "hint"))
            form.addLayout(cell, i // 2, i % 2)
        box.addLayout(form)
        row = QHBoxLayout()
        save = QPushButton("Save My Numbers")
        save.setToolTip("Saves exactly what you typed as your own "
                        "setup. Nothing trades yet.")
        save.clicked.connect(self._save_trade_numbers)
        row.addWidget(save)
        nxt = QPushButton("Next: Test It")
        nxt.clicked.connect(lambda: self._show_trading("test"))
        row.addWidget(nxt); row.addStretch()
        box.addLayout(row)
        lay.addWidget(frame)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        return scroll

    def _test_page(self):
        page = QWidget(); lay = QVBoxLayout(page); lay.setSpacing(7)
        lay.addWidget(_text(
            "Test My Setup replays your rule over past windows, "
            "deciding without seeing the ending and paying the exact "
            "next minute's asking price plus the fee, or no trade if "
            "that minute is missing. History is a price screen, not "
            "fill proof, because past order books are not available; "
            "live fake money tests real fills. The later half shows "
            "whether it only worked on older data. Doing nothing "
            "makes $0.",
            "guide"))
        self.test_current = _text("", "evidence")
        lay.addWidget(self.test_current)
        row = QHBoxLayout()
        for label, fn, tip in (
                ("Test My Setup", self._run_backtest,
                 "One setup, every graded paper trade, and the sample "
                 "cut into an earlier and a later half."),
                ("Compare Timings and Edge Bars", self._run_compare,
                 "The same money and size, deciding with 12, 10, 7, 5 "
                 "or 3 minutes left and demanding 0, 2, 5 or 8 "
                 "percent edge. 20 rows, each with its later half."),
                ("Pick a Different Setup",
                 lambda: self._show_trading("setup"),
                 "Back to the named setups. Nothing changes until "
                 "you pick one.")):
            b = QPushButton(label); b.setToolTip(tip)
            b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(); lay.addLayout(row)
        self.test_summary = _text(
            "No test yet.", "guide")
        lay.addWidget(self.test_summary)
        self.test_table = self._table(
            ["Decide", "Edge", "Windows", "Trades", "Won", "Net",
             "Fees", "Worst fall", "Earlier half", "Later half"])
        lay.addWidget(self.test_table, 1)
        self.test_trades_label = _text(
            "Graded trades appear below.", "hint")
        lay.addWidget(self.test_trades_label)
        self.test_trades = self._table(
            ["Window", "Side", "Decided", "Price +1 min", "Fee",
             "Result", "Paper"])
        self.test_trades.setMaximumHeight(104)
        lay.addWidget(self.test_trades)
        return page

    def _live_page(self):
        page = QWidget(); lay = QVBoxLayout(page); lay.setSpacing(7)
        lay.addWidget(_text(
            "Start Recording saves the current window, its target, "
            "its prices and its real order book every 20 seconds, so "
            "fake orders meet contracts that were really there. "
            "Recording alone never trades.",
            "guide"))
        row = QHBoxLayout()
        start = QPushButton("Start Recording")
        start.setToolTip("Public data every 20 seconds while the farm "
                         "is open. No account and no key.")
        start.clicked.connect(self._start_recording)
        stop = QPushButton("Stop Recording")
        stop.setToolTip("Stops polling. Everything saved stays saved.")
        stop.clicked.connect(self._stop_recording)
        row.addWidget(start); row.addWidget(stop); row.addStretch()
        lay.addLayout(row)
        self.live_label = _text("", "guide")
        lay.addWidget(self.live_label)
        self.price_chart = PriceChart(); lay.addWidget(self.price_chart, 1)
        self.feed_label = _text("", "hint")
        lay.addWidget(self.feed_label)
        return page

    def _paper_page(self):
        page = QWidget(); lay = QVBoxLayout(page); lay.setSpacing(7)
        lay.addWidget(_text(
            "Paper Yes or No queues fake money on the current "
            "window: Yes wins at or above the target, No wins below "
            "it. At the next live check it takes only contracts "
            "really in the order book at a price that still passes, "
            "so it may fill partly or not at all. Trades are graded "
            "when the window ends, and Risk may refuse one and say "
            "why.", "guide"))
        self.paper_setup = _text("", "evidence")
        lay.addWidget(self.paper_setup)
        self.auto_box = QCheckBox(
            "Run my rule by itself, once per window, at its entry time")
        self.auto_box.setToolTip(
            "Off until you switch it on. It waits for the setup's "
            "minutes-left, decides on the first live poll, then the "
            "fake order meets the next check's real order book.")
        self.auto_box.setChecked(
            self.farm.get_setting("trading_auto") == "1")
        self.auto_box.toggled.connect(self._toggle_auto)
        lay.addWidget(self.auto_box)
        row = QHBoxLayout()
        for label, fn, tip in (
                ("Paper Yes", lambda: self._paper("yes"),
                 "Queue one fake-money Yes order for the next real order book."),
                ("Paper No", lambda: self._paper("no"),
                 "Queue one fake-money No order for the next real order book."),
                ("Run Edge Rule Now", self._edge_rule,
                 "Judge this live minute with your setup, whatever "
                 "the timing. Below your edge bar means no trade."),
                ("Stop New Trades", self._stop_trades,
                 "The brake. Open paper rows still settle and grade."),
                ("Resume", self._resume_trades,
                 "Allows new paper trades again. Risk can still "
                 "refuse anything.")):
            b = QPushButton(label); b.setToolTip(tip)
            b.clicked.connect(fn); row.addWidget(b)
        lay.addLayout(row)
        self.paper_label = _text("", "guide")
        lay.addWidget(self.paper_label)
        self.paper_table = self._table(
            ["Window", "Side", "Entry", "Fee", "State", "Result", "Vault"])
        lay.addWidget(self.paper_table, 1)
        self.audit_table = self._table(["Audit", "Reason"])
        self.audit_table.setMaximumHeight(86)
        lay.addWidget(self.audit_table)
        return page

    def _dots_page(self):
        page = QWidget(); lay = QVBoxLayout(page); lay.setSpacing(5)
        lay.addWidget(_text(
            "Each dot is one settled window; click it to see its "
            "target and result.", "guide"))
        pair = QHBoxLayout()
        self.torus, self.spiral = Torus(), Spiral()
        for name, view in (("Torus: time of day around, day through", self.torus),
                           ("Spiral: one loop per day", self.spiral)):
            box = QVBoxLayout(); box.addWidget(QLabel(name))
            box.addWidget(view, 1); pair.addLayout(box)
            view.picked.connect(self._dot_picked)
        lay.addLayout(pair, 1)
        self.dot_label = _text(
            "Green Up, red Down, orange where the last saved price "
            "pointed the other way, amber live.")
        lay.addWidget(self.dot_label)
        row = QHBoxLayout()
        b = QPushButton("Get More History")
        b.clicked.connect(lambda: self._show_trading("history"))
        row.addWidget(b); row.addStretch(); lay.addLayout(row)
        return page

    def _memory_page(self):
        page = QWidget(); lay = QVBoxLayout(page); lay.setSpacing(8)
        lay.addWidget(_text(
            "The trading record is kept as files you can open. "
            "Dream Now reviews graded trades and proposes one note "
            "for you to approve or reject; it changes no rules.",
            "guide"))
        self.memory_label = _text("", "evidence")
        lay.addWidget(self.memory_label)
        row = QHBoxLayout()
        dream = QPushButton("Dream Now")
        dream.setToolTip("Reads the graded record, writes a report, "
                         "and puts one proposal in Approvals for your "
                         "click.")
        dream.clicked.connect(self._dream)
        approvals = QPushButton("Open Approvals")
        approvals.setToolTip("Approve or reject what is waiting. "
                             "Nothing outward-facing runs without "
                             "your click.")
        approvals.clicked.connect(lambda: self._show_tab("Approvals"))
        row.addWidget(dream); row.addWidget(approvals); row.addStretch()
        lay.addLayout(row)
        lay.addStretch()
        return page

    # -- trading actions -----------------------------------------------------
    def _coins_page(self):
        inner = QWidget(); lay = QVBoxLayout(inner); lay.setSpacing(7)
        lay.addWidget(_text(
            "Scan Coins judges 10 real coins: range coins get a fee-aware "
            "grid, uptrends a pullback, down or unclear stays in cash. "
            "Type your numbers, pick the loss rule, scan, then click a "
            "passing coin to start its fake-money campaign.", "guide"))
        form = QGridLayout(); form.setSpacing(6)
        self.spot_fields = {}
        for i, (key, (label, hint)) in enumerate(SPOT_FIELDS.items()):
            cell = QVBoxLayout(); cell.setSpacing(2)
            cell.addWidget(QLabel(label))
            field = QLineEdit(self.farm.get_setting("spot_" + key, ""))
            field.setPlaceholderText(hint)
            field.setMaximumWidth(130)
            self.spot_fields[key] = field
            cell.addWidget(field)
            form.addLayout(cell, i // 4, i % 4)
        lay.addLayout(form)
        row = QHBoxLayout()
        hold = QPushButton("Hold for Profit")
        hold.setToolTip("Never sell below fee-aware break-even. Money may "
                        "be stuck a long time, or for good.")
        hold.clicked.connect(lambda: self._loss_policy("HOLD_FOR_PROFIT"))
        cut = QPushButton("Cut Losses")
        cut.setToolTip("Exit at your drawdown or invalidation. That sale "
                       "is a realised loss, and the money is free.")
        cut.clicked.connect(lambda: self._loss_policy("CUT_LOSSES"))
        save = QPushButton("Save My Numbers")
        save.clicked.connect(self._save_spot)
        for b in (hold, cut, save):
            row.addWidget(b)
        row.addStretch(); lay.addLayout(row)
        self.spot_policy = _text("", "evidence")
        lay.addWidget(self.spot_policy)
        row = QHBoxLayout()
        for label, fn in (("Scan Coins", self._scan_coins),
                          ("Start Campaign on Picked Coin",
                           self._start_campaign),
                          ("Update Paper Campaigns", self._update_spot),
                          ("Test 30 Days of Real History",
                           self._test_spot)):
            b = QPushButton(label); b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(); lay.addLayout(row)
        self.spot_status = _text("", "guide")
        lay.addWidget(self.spot_status)
        self.scan_table = self._table(
            ["Coin", "Market", "Price", "Spread", "Move/hr", "Grid",
             "Verdict"])
        self.scan_table.setMinimumHeight(272)
        lay.addWidget(self.scan_table)
        self.campaign_table = self._table(
            ["Coin", "Campaign", "State", "Money", "Realised", "Fees",
             "Vault", "Why"])
        self.campaign_table.setMinimumHeight(96)
        lay.addWidget(self.campaign_table)
        self.spot_test = _text("No coin test yet.", "guide")
        lay.addWidget(self.spot_test)
        lay.addWidget(_text("  ".join(GATES), "hint"))
        live = QPushButton("Live Trading: Disabled, Gates Not Earned")
        live.setEnabled(False)
        live.setToolTip("No account, no key and no order code in this "
                        "build. Live is earned from recorded evidence.")
        lay.addWidget(live)
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        return scroll

    def _arbitrage_page(self):
        page = QWidget(); lay = QVBoxLayout(page); lay.setSpacing(7)
        lay.addWidget(_text(
            "Check Both Books walks the real Coinbase and Kraken order "
            "books and counts both fees plus your margin, using the "
            "separate fake arbitrage money typed on Coins. It only "
            "detects and grades; no legs are placed.", "guide"))
        row = QHBoxLayout()
        b = QPushButton("Check Both Books")
        b.clicked.connect(self._scan_arb); row.addWidget(b); row.addStretch()
        lay.addLayout(row)
        self.arb_status = _text("", "evidence")
        lay.addWidget(self.arb_status)
        self.arb_table = self._table(
            ["Coin", "Best direction", "Amount", "Buy", "Sell",
             "After fees", "Verdict"])
        lay.addWidget(self.arb_table, 1)
        lay.addWidget(_text(
            "Real arbitrage needs cash and coin already sitting on both "
            "venues, and one leg can fill without the other. That risk "
            "is why this lane has its own Gate 4.", "hint"))
        return page

    def _loss_policy(self, policy):
        self.farm.spot.pick_loss_policy(policy)
        self.refresh_all()

    def _save_spot(self):
        try:
            self.farm.spot.save_settings(
                {k: f.text() for k, f in self.spot_fields.items()})
        except ValueError as e:
            self.trading_status.setText(str(e)); return
        self.refresh_all()
        self.trading_status.setText(
            "Saved exactly what you typed. Nothing trades yet.")

    def _scan_coins(self):
        def work(progress):
            r = self.farm.spot.scan(progress=progress)
            passed = [x["product"] for x in r["rows"] if x["passed"]]
            return ("Scanned %d coins. %s" % (len(r["rows"]),
                    ", ".join(passed) + " pass." if passed else
                    "Nothing qualifies; cash is a valid position."))
        self._trade_background(work, "Scanner judging public coins")

    def _start_campaign(self):
        row = self.scan_table.currentRow()
        item = self.scan_table.item(row, 0) if row >= 0 else None
        if item is None:
            self.trading_status.setText(
                "Click a coin in the scan table first; nothing is "
                "pre-picked.")
            return
        result = self.farm.spot.start_campaign(item.text())
        self.refresh_all(); self.trading_status.setText(result["reason"])

    def _update_spot(self):
        self._trade_background(
            lambda _p: "  ".join(self.farm.spot.update_paper()),
            "Updating paper campaigns")

    def _test_spot(self):
        self._trade_background(
            lambda p: self.farm.spot.backtest(days=30, progress=p)["text"],
            "Testing campaigns on real history")

    def _scan_arb(self):
        def work(progress):
            rows = self.farm.spot.arbitrage_scan(progress=progress)
            return ("Checked %d coins on both books: %d clear both fees "
                    "plus your margin. No legs placed."
                    % (len(rows), sum(r["executable"] for r in rows)))
        self._trade_background(work, "Checking both order books")

    def _refresh_spot(self):
        s = self.farm.spot
        cfg = s.settings()
        self.spot_policy.setText(
            {"HOLD_FOR_PROFIT": "Loss rule: hold for profit. No sale "
             "below fee-aware break-even; money may stay stuck.",
             "CUT_LOSSES": "Loss rule: cut losses. Drawdown or "
             "invalidation exits, and that loss is real on paper."}.get(
                 cfg["loss_policy"],
                 "Loss rule: not picked. No bot can promise both always "
                 "profit and stop on a loss, so you choose."))
        self.spot_status.setText(s.status_text())
        scans = s.latest_scans()
        self._fill(self.scan_table,
                   [[r["product"], r["state"], _price(r["price"]),
                     "%.3f%%" % r["spread_pct"], "%.2f%%" % r["atr_pct"],
                     "" if r["spacing_pct"] is None
                     else "%.2f%%" % r["spacing_pct"], r["reasons"]]
                    for r in scans])
        self.scan_table.clearSelection()
        self.scan_table.setCurrentCell(-1, -1)
        self._fill(self.campaign_table,
                   [[c["product"], c["strategy"], c["state"],
                     _money(c["cash"]), _money(c["realized"]),
                     _money(c["fees"]), _money(c["vault"]),
                     c["close_reason"] or "limit levels working"]
                    for c in s.campaigns()])
        test = s.last_backtest()
        if test:
            self.spot_test.setText("Last 30-day test: " + test["text"])
        arb = s.latest_arbitrage()
        self.arb_status.setText(
            "%d coins checked, %d clear both fees plus margin. Separate "
            "fake money; the Kalshi, coin and production books never mix."
            % (len(arb), sum(r["executable"] for r in arb)) if arb else
            "No check yet. Type the fake arbitrage money, fee and margin "
            "on Coins, then press Check Both Books.")
        self._fill(self.arb_table,
                   [[r["product"], r["direction"], "%.6f" % r["quantity"],
                     _price(r["buy_vwap"]), _price(r["sell_vwap"]),
                     _money(r["net"]), r["reason"]] for r in arb])

    def _trade_background(self, fn, label):
        if self.trade_thread is not None and self.trade_thread.isRunning():
            self.trading_status.setText(
                "Still working on the last press.")
            return False
        self._activity("● " + label, running=True)
        self.trade_thread = TradingThread(self, fn)
        self.trade_thread.done.connect(self._trade_done)
        self.trade_thread.progress.connect(self._trade_progress)
        self.trade_thread.start()
        return True

    def _trade_progress(self, text, done, total):
        self.history_status.setText(text)
        self.trading_status.setText(text)
        if total:
            self.history_bar.setValue(int(100 * done / total))

    def _trade_done(self, text):
        self._activity("● idle")
        self.refresh_all(); self._sync_recording()
        result = getattr(self, "_pending_backtest", None)
        if result is not None:
            self._pending_backtest = None
            self._show_backtest(result)
        rows = getattr(self, "_pending_compare", None)
        if rows is not None:
            self._pending_compare = None
            self._show_compare(rows)
        if text:
            self.trading_status.setText(text)
            self.history_status.setText(text)

    def _sync_recording(self):
        on = self.farm.get_setting("trading_recording") == "1"
        if on and not self.trade_timer.isActive():
            self.trade_timer.start(POLL_SECONDS * 1000)
        elif not on:
            self.trade_timer.stop()

    def _poll_trading(self):
        def work(_progress):
            r = self.farm.trading.poll_once()
            return ("Feed problems: " + "; ".join(r.errors)
                    + ". Recording tries again in 20 seconds."
                    ) if r.errors else ""
        self._trade_background(work, "Eyes recording public data")

    def _start_recording(self):
        self.farm.set_setting("trading_recording", "1")
        self._sync_recording(); self._poll_trading()

    def _stop_recording(self):
        self.farm.set_setting("trading_recording", "0")
        self._sync_recording(); self.refresh_all()

    def _download(self, days):
        self.history_bar.setValue(0)
        def work(progress):
            r = self.farm.trading.download_history(days=days,
                                                   progress=progress)
            if not r["error"]:
                self.farm.trading.setup_evidence()  # warm the cards
            return r["text"]
        self._trade_background(work, "Eyes downloading real history")

    def _download_typed(self):
        text = self.history_days.text().strip()
        try:
            days = float(text)
            if days <= 0:
                raise ValueError
        except ValueError:
            self._say("How many days?",
                      "Type a number above zero, example 5, or press "
                      "a day button. Nothing was downloaded.")
            return
        self._download(days)

    def _dream(self):
        client = OllamaClient(self.farm.get_setting(
            "ollama_url", "http://127.0.0.1:11434")) if self.model() else None
        model = self.model()
        self._trade_background(
            lambda _p: "Dreaming done. One proposal waits in "
                       "Approvals; no rules changed. Report: %s"
                       % self.farm.trading.dreaming(client, model),
            "Dreaming drone reviewing the record")

    def _pick_setup(self, name):
        self.farm.trading.pick_setup(name)
        for key, field in self.trade_fields.items():
            field.setText(self.farm.get_setting("trading_" + key, ""))
        self.refresh_all()
        self.trading_status.setText(
            "%s picked. Nothing traded; test it in 3 Test It." % name)

    def _save_trade_numbers(self):
        try:
            self.farm.trading.save_settings(
                {k: b.text() for k, b in self.trade_fields.items()})
        except ValueError as e:
            self._say("Your numbers", str(e) + " Nothing was traded.")
            return False
        self.farm.set_setting(
            "trading_setup_name",
            "My own numbers" if self.farm.trading.setup_name() else "")
        self.refresh_all()
        return True

    def _toggle_auto(self, on):
        if on and not self.farm.trading.setup_name():
            self.auto_box.setChecked(False)
            self._say("Pick a setup first",
                      "The rule needs a setup. Pick one card in "
                      "2 Pick Setup, then switch this on.")
            return
        self.farm.set_setting("trading_auto", "1" if on else "0")
        self.trading_status.setText(
            "Rule on, fake money only. Recording must be on for it "
            "to see live prices." if on else "Rule off.")

    def _need_setup(self):
        if self.farm.trading.setup_name():
            return False
        self._say("Pick a setup first",
                  "No setup picked yet. Pick one card here; nothing "
                  "trades until you choose.")
        self._show_trading("setup")
        return True

    def _run_backtest(self):
        if self._need_setup():
            return
        if not self.farm.trading.counts()["historical_windows"]:
            self._say("Get history first",
                      "No past windows to test on yet. Pick how many "
                      "days here.")
            self._show_trading("history")
            return
        def work(_progress):
            import json as _json
            r = self.farm.trading.backtest()
            self._pending_backtest = r
            self.farm.set_setting("trading_last_backtest", _json.dumps(
                {k: r[k] for k in ("windows", "trade_count", "net",
                                   "fees", "status")}))
            return ""
        self._trade_background(work, "Testing your setup on real history")

    def _run_compare(self):
        if self._need_setup():
            return
        if not self.farm.trading.counts()["historical_windows"]:
            self._say("Get history first",
                      "No past windows to compare on yet. Pick how "
                      "many days here.")
            self._show_trading("history")
            return
        def work(_progress):
            self._pending_compare = self.farm.trading.compare_setups()
            return ""
        self._trade_background(work, "Comparing timings and edge bars")

    @staticmethod
    def _result_row(r):
        s = r["settings"]
        half = lambda h: "%s (%d)" % (_money(h["net"]),
                                             h["trade_count"])
        return ["%g min left" % s["entry_minutes_left"],
                "%g%%" % s["min_edge_pct"], r["windows"],
                r["trade_count"],
                "-" if r["win_pct"] is None else "%.1f%%" % r["win_pct"],
                _money(r["net"]), _money(r["fees"]),
                _money(r["max_drawdown"]), half(r["earlier"]),
                half(r["later"])]

    def _show_backtest(self, r):
        from datetime import datetime as _dt
        self.test_summary.setText(
            "%s: %d windows judged of %d saved, %d trades, %s won, "
            "%s after %s fees, worst fall %s, locked away %s. "
            "Earlier half %s, later half %s; skipped %d where the "
            "price was not good enough. Verdict: %s."
            % (self.farm.trading.setup_name(), r["windows"],
               r["history_windows"], r["trade_count"],
               "-" if r["win_pct"] is None else "%.1f%%" % r["win_pct"],
               _money(r["net"]), _money(r["fees"]),
               _money(r["max_drawdown"]), _money(r["vault"]),
               _money(r["earlier"]["net"]), _money(r["later"]["net"]),
               r["skipped"]["below_edge"], r["status"]))
        self._fill(self.test_table, [self._result_row(r)])
        self.test_trades_label.setText(
            "Graded trades (%d), newest last." % r["trade_count"])
        when = lambda ts: _dt.fromtimestamp(ts).strftime("%m-%d %H:%M")
        self._fill(self.test_trades,
                   [[when(x["close_ts"]), x["side"].title(),
                     "%.1fc, edge %.1f%%" % (x["decision_ask"] * 100,
                                             x["edge"] * 100),
                     "%.1fc" % (x["fill_price"] * 100),
                     "$%.4f" % x["fee"],
                     "Up" if x["result"] == "yes" else "Down",
                     _money(x["pnl"])] for x in r["trades"][-80:]])

    def _show_compare(self, rows):
        self.test_summary.setText(
            "20 versions with the same money and size. Check the "
            "later half too: the best-looking row can just be the "
            "luckiest, and doing nothing makes $0.")
        self._fill(self.test_table, [self._result_row(r) for r in rows])

    def _paper(self, side):
        if self._need_setup():
            return
        result = self.farm.trading.enter_paper(side)
        self.refresh_all(); self.trading_status.setText(result["reason"])

    def _edge_rule(self):
        if self._need_setup():
            return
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
            "%s: %s, target %s, settlement %s, %d saved prices."
            % (ticker, {"yes": "Up", "no": "Down"}.get(w.get("result"),
                                                        "not settled"),
               money(w.get("target")), money(w.get("expiration_value")),
               len(self.farm.trading.snapshots(ticker=ticker))))

    def _refresh_trading(self):
        t = self.farm.trading
        counts, name = t.counts(), t.setup_name()
        self.trading_status.setText(
            "Fake money only  •  %d past windows  •  setup: %s"
            % (counts["historical_windows"], name or "none picked"))
        self.history_record.setText(
            "%d windows saved (%d minute prices)  •  %d settled in "
            "all  •  %d live readings you recorded."
            % (counts["historical_windows"],
               counts["historical_snapshots"], counts["settled"],
               counts["live_snapshots"]))
        self.history_next.setEnabled(bool(counts["historical_windows"]))
        s = t.settings()
        chosen = ("Picked: %s  •  $%s fake money  •  %s contracts  "
                  "•  edge at least %s%%  •  %s min left."
                  % (name, "%g" % s["paper_money"], "%g" % s["contracts"],
                     "%g" % s["min_edge_pct"],
                     "%g" % s["entry_minutes_left"])
                  if name else
                  "No setup picked yet.")
        self.setup_current.setText(chosen)
        self.test_current.setText(
            chosen + ("  %d past windows." % counts["historical_windows"]
                      if counts["historical_windows"] else
                      "  No past windows yet."))
        self.paper_setup.setText(chosen)
        evidence = t.setup_evidence()
        for setup in SETUPS:
            label = self.setup_evidence_labels[setup["name"]]
            r = evidence.get(setup["name"])
            if r is None:
                label.setText("Download history first to see real "
                              "numbers here.")
            else:
                label.setText(
                    "Tested on your %d windows: %d trades, %s after "
                    "fees, later half %s. %s."
                    % (r["windows"], r["trade_count"], _money(r["net"]),
                       _money(r["later"]["net"]),
                       r["status"][:1].upper() + r["status"][1:]))
            self.setup_buttons[setup["name"]].setText(
                "Picked: " + setup["name"] if name == setup["name"]
                else "Pick " + setup["name"])
        snap = t.latest_snapshot()
        window = t.window(snap["ticker"]) if snap else None
        if snap and window:
            model = t.model_view(snap, window)
            cents = lambda v: "missing" if v is None else "%.1fc" % (v * 100)
            left = max(0, int((window["close_ts"] or 0) - time.time()))
            chance = ("Model: " + model["why"] if model.get("prob") is None else
                      "Estimated chance of Up %.1f%%. Edge after "
                      "fees: Yes %s, No %s."
                      % (model["prob"] * 100,
                         "missing" if model.get("yes_edge") is None else
                         "%.2f%%" % (model["yes_edge"] * 100),
                         "missing" if model.get("no_edge") is None else
                         "%.2f%%" % (model["no_edge"] * 100)))
            self.live_label.setText(
                "%s   Bitcoin $%.2f   target $%.2f   %d:%02d left\n"
                "Yes %s   No %s   %s\nYes wins at or above the "
                "target; the official result is a 60-second average, "
                "so close calls can flip."
                % (window["ticker"], snap["standin"] or 0,
                   window["target"] or 0, left // 60, left % 60,
                   cents(snap["yes_ask"]), cents(snap["no_ask"]), chance))
            import json as _json
            feeds = _json.loads(snap["feeds_json"] or "[]")
            self.feed_label.setText("Feeds: " + "   ".join(
                "%s %s" % (f["name"], f["error"] or "$%.2f" % f["price"])
                for f in feeds) + ". %d seconds old; Bitcoin shown "
                "is the middle feed, not the official price."
                % max(0, int(time.time() - snap["ts"])))
        else:
            self.live_label.setText(
                "No live prices yet. Press Start Recording.")
            self.feed_label.setText("")
        self.price_chart.set_data(t.snapshots(source="live")[-90:],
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
            "Fake money: %s  •  %s after %s fees  •  %s locked "
            "away.%s"
            % ("no setup picked" if b["available"] is None
               else _money(b["available"]) + " available",
               _money(b["pnl"]), _money(b["fees"]), _money(b["vault"]),
               (" %d fake order(s) waiting for the next book."
                % len(t.paper_orders(state="pending")))
               if t.paper_orders(state="pending") else
               " No trades yet." if not counts["paper"] else ""))
        trades = t.paper_trades()
        self._fill(self.paper_table,
                   [[x["ticker"], x["side"].title(),
                     "%.1fc x %s" % (x["entry_price"] * 100, x["contracts"]),
                     "$%.4f" % (x["entry_fee"] or 0), x["state"],
                     "" if x["pnl"] is None else _money(x["pnl"]),
                     _money(x["vault"] or 0)] for x in trades],
                   [x["id"] for x in trades])
        self._fill(self.audit_table,
                   [[a["kind"], a["reason"]] for a in t.audit_rows(30)])
        waiting = self.farm.one(
            "SELECT COUNT(*) c FROM approvals WHERE status='waiting'")["c"]
        self.memory_label.setText(
            "%d past windows  •  %d paper trades  •  %s after fees  "
            "•  %s\nFiles: %s"
            % (counts["historical_windows"], counts["paper"],
               _money(b["pnl"]),
               "%d proposal(s) waiting" % waiting if waiting
               else "no proposals waiting", t.memory))

        self._refresh_spot()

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
        self._refresh_guide()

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
        base = self.farm.one("SELECT * FROM bases WHERE id=?",
                             (chat["base_id"],)) if chat["base_id"] else None
        agent = self.farm.one("SELECT * FROM agents WHERE id=?",
                              (chat["agent_id"],)) if chat["agent_id"] else None
        if agent and base:
            self.chat_guide.setText(
                "%s, in %s. %s"
                % (agent["role"] or agent["name"], base["name"],
                   BASE_GUIDE.get(base["lane"], BASE_GUIDE["general"])))
        elif base:
            self.chat_guide.setText(BASE_GUIDE.get(
                base["lane"], BASE_GUIDE["general"]))
        else:
            self.chat_guide.setText(
                "Pick a folder, press a job button or type the job, "
                "then Send the Swarm; finished files land in the "
                "output folder and originals are copied, never "
                "moved. A local model is optional.")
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
            '<p style="color:#9db3a4;">Nothing here yet.</p>')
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
            "Creep Board: %d running   %d queued   %d done   %d failed"
            % (counts.get("running", 0), counts.get("queued", 0),
               counts.get("done", 0), counts.get("failed", 0)))
        self.creep_guide.setText(
            "Nothing has run yet. Start a job in Main Chat."
            if not tasks else
            "Click a row to open its files or retry it.")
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
            + "\nPaper trading (fake, kept separate): $%.2f after "
              "fees, $%.2f locked away"
              % (self.farm.trading.balance()["pnl"],
                 self.farm.trading.balance()["vault"]))
        self.money_guide.setText(
            "Finished packs land here when a job runs." if not items
            else "Click a row; mark it listed after you list it "
                 "yourself.")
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
        self.approval_guide.setText(
            "%d waiting: click a row, read it, then approve or "
            "reject." % waiting if waiting else
            "Nothing waiting. Commands, outward steps, and Dreaming "
            "notes appear here for your click.")
        self._fill(self.approval_table,
                   [[a["kind"], a["detail"] + ("  " + a["payload"] if a["payload"] else ""),
                     a["status"], a["result"]] for a in rows],
                   [a["id"] for a in rows])

    # -- actions -------------------------------------------------------------
    def tree_clicked(self, item, _col):
        kind, ident = item.data(0, Qt.UserRole) or (None, None)
        if kind == "chat":
            self.current_chat = ident
            self._show_tab("Main Chat"); self._refresh_chat()
        elif kind in ("base", "agent"):
            chat = self.farm.one(
                "SELECT id FROM chats WHERE %s=? ORDER BY id"
                % ("base_id" if kind == "base" else "agent_id"), (ident,))
            if chat:
                self.current_chat = chat["id"]
                self._show_tab("Main Chat"); self._refresh_chat()
        elif kind == "task":
            self._show_tab("Creep Board")

    def picked(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item else (None, None)

    def new_base(self):
        name, ok = QInputDialog.getText(
            self, "New Base",
            "Name it, example Video Packs. It gets its own chat and "
            "a worker drone:")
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
        name, ok = QInputDialog.getText(
            self, "New Drone",
            "Name the helper for the picked base, example Cover Art "
            "Drone:")
        if ok and name.strip():
            role, _ = QInputDialog.getText(
                self, "New Drone",
                "What does it do, in plain words? Example: makes "
                "cover art packs from real images.")
            self.farm.create_agent(base_id, name.strip(), role)
            self.refresh_all()

    def new_chat(self):
        name, ok = QInputDialog.getText(
            self, "New Chat",
            "Name the chat. It sits under the base or drone picked "
            "in the hive:")
        if ok and name.strip():
            kind, ident = self.picked()
            self.farm.create_chat(name.strip(),
                                  base_id=ident if kind == "base" else None,
                                  agent_id=ident if kind == "agent" else None)
            self.refresh_all()

    def promote(self):
        kind, ident = self.picked()
        if kind != "agent":
            self._say("Pick a drone first",
                      "Click a drone on the left, then Promote. It "
                      "becomes a base and keeps its chats.")
            return
        self.farm.promote_agent(ident); self.refresh_all()

    def send(self):
        request = self.input.toPlainText().strip()
        if not request:
            self._say("Nothing to send yet",
                      "Press a job button or type the job, then Send "
                      "the Swarm.")
            return
        trading_words = ("recording", "dream", "paper", "history",
                         "15-minute", "15 minute", "trading", "torus",
                         "spiral", "hive doing", "sit in cash")
        if not self.source() and not any(w in request.lower()
                                         for w in trading_words):
            self._say("Pick a work folder first",
                      "Pick the folder to read next; originals are "
                      "copied, never moved. Your request stays in "
                      "the box.")
            self.pick_folder("source")
            if not self.source():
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
        if not tid:
            self._say("Click a task first",
                      "Click the task row you want to run again, then "
                      "press Retry Picked Task.")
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
        else:
            self._say("No output picked",
                      "Click a finished task first. A failed task "
                      "shows its problem in the last column.")

    def add_income(self):
        if not (self.income_amount.value()
                and self.income_lane.text().strip()):
            self._say("Lane and amount needed",
                      "Type the lane and the amount that really "
                      "arrived. Nothing was recorded.")
            return
        if True:
            self.farm.record_income(self.income_lane.text().strip(),
                                    self.income_amount.value(),
                                    self.income_note.text())
            self.refresh_all()

    def mark_listed(self):
        ident = self._table_id(self.money_table)
        if not ident:
            self._say("Click an item first",
                      "Click the item you listed yourself, then press "
                      "Mark Picked Item Listed.")
        if ident:
            self.farm.ex("UPDATE money_items SET status='listed',"
                         "blocked_on='' WHERE id=?", (ident,))
            self.refresh_all()

    def _approval_picked(self):
        ident = self._table_id(self.approval_table)
        row = self.farm.one("SELECT * FROM approvals WHERE id=?", (ident,))
        if row:
            self.approval_detail.setText(
                "%s, %s. %s %s%s" % (
                    row["kind"], row["status"], row["detail"],
                    row["payload"] or "",
                    " Result: " + row["result"] if row["result"] else ""))

    def approve_picked(self):
        ident = self._table_id(self.approval_table)
        if not ident:
            self._say("Click a row first",
                      "Click the approval row, read what it would do, "
                      "then press Approve Picked. Nothing ran.")
        if ident:
            approve(self.farm, ident, self.source(), self.output())
            self.refresh_all()

    def reject_picked(self):
        ident = self._table_id(self.approval_table)
        if not ident:
            self._say("Click a row first",
                      "Click the approval row you want to drop, then "
                      "press Reject Picked.")
        if ident:
            self.farm.ex("UPDATE approvals SET status='rejected' WHERE id=?",
                         (ident,))
            self.refresh_all()

    def do_search(self):
        self.search_results.clear()
        if not self.search_box.text().strip():
            self.search_results.addItem(
                "Type a word first, example templates, then press "
                "Search.")
            return
        found = self.farm.search(self.search_box.text())
        self.search_results.addItems(found or
            ["Nothing found. Try a project name or a shorter word."])

    def save_settings(self):
        self.farm.set_setting("ollama_url", self.url_box.text().strip())
        self.farm.set_setting("concurrency", self.concurrency.value())
        self.settings_ram.setText(ram_status()["text"])
        self.activity.setText("● settings saved")

    def how(self):
        QMessageBox.information(
            self, "How This Works",
            "Bitcoin windows: Yes pays $1 if Bitcoin finishes at or "
            "above the target, No pays $1 below it. Download past "
            "windows, pick a rule, and test it with fake money and "
            "fees counted before recording live.\n\n"
            "File work: pick a folder in Main Chat, choose a job, and "
            "Send the Swarm. Originals are copied, finished files "
            "land in the output folder, and anything outward-facing "
            "waits in Approvals.\n\n"
            "No account, key, or real order. A local model is "
            "optional.")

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

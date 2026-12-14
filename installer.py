"""Click-only installer for Agent Farm.

Proven pattern from Joshua's other apps: check the real condition
(ensurepip, not `venv --help`), one password window for missing free
system pieces, a broken app folder is removed and recreated, the GUI
toolkit is a core dependency, the install is verified before success
is claimed, and the .desktop entry has the real app folder baked in.
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PREFIX = os.environ.get("AGENT_FARM_PREFIX") or os.path.expanduser(
    "~/.local/share/agent-farm-app")
SKIP = os.environ.get("AGENT_FARM_SKIP_DEPS") == "1"
TOOLKIT = "PySide6-Essentials"


def say(text, error=False):
    print(text, flush=True)
    if os.environ.get("AGENT_FARM_NO_DIALOG") == "1":
        return
    if shutil.which("zenity"):
        subprocess.run(["zenity", "--error" if error else "--info",
                        "--title=Agent Farm", "--width=420",
                        "--text=" + text])
        return
    try:
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk(); root.withdraw()
        (messagebox.showerror if error else messagebox.showinfo)(
            "Agent Farm", text)
        root.destroy()
    except Exception:
        log = os.path.expanduser("~/agent-farm-install.txt")
        with open(log, "w") as f:
            f.write(text + "\n")
        subprocess.run(["xdg-open", log])


def run(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as e:
        return 1, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def venv_package():
    return "python3.%d-venv" % sys.version_info.minor


def ensurepip_ok():
    return run([sys.executable, "-m", "ensurepip", "--version"])[0] == 0


def venv_has_pip(python):
    return os.path.exists(python) and \
        run([python, "-m", "pip", "--version"])[0] == 0


def install_system_pieces(packages):
    if not shutil.which("pkexec"):
        return ("Some free system pieces are missing (%s) and this "
                "computer has no password window. Install them in "
                "Software Manager, then run this installer again."
                % ", ".join(packages))
    say("Agent Farm needs a few free system pieces: %s. The computer "
        "will ask for your password next." % ", ".join(packages))
    cmd = ("apt-get update && DEBIAN_FRONTEND=noninteractive "
           "apt-get install -y " + " ".join(packages))
    pkg = venv_package()
    if pkg in packages:
        alt = ["python3-venv" if p == pkg else p for p in packages]
        cmd += (" || DEBIAN_FRONTEND=noninteractive apt-get install -y "
                + " ".join(alt))
    rc, out = run(["pkexec", "sh", "-c", cmd])
    if rc != 0:
        return ("The free system pieces did not install, so Agent Farm "
                "was not installed. Run this installer again and allow "
                "it when asked.\n\n" + out[-800:])
    return None


def ensure_venv(venv):
    python = os.path.join(venv, "bin", "python")
    if venv_has_pip(python):
        return None
    if not ensurepip_ok():
        err = install_system_pieces([venv_package()])
        if err:
            return err
    if os.path.isdir(venv):
        shutil.rmtree(venv)  # a failed run's folder is never trusted
    rc, out = run([sys.executable, "-m", "venv", venv])
    if not venv_has_pip(python):
        return ("The app folder could not be set up (%s). This is not "
                "an internet problem. Run the installer again.\n\n%s"
                % (venv_package(), out[-800:]))
    return None


def main():
    os.makedirs(PREFIX, exist_ok=True)
    if SKIP:
        python = sys.executable
    else:
        venv = os.path.join(PREFIX, "venv")
        python = os.path.join(venv, "bin", "python")
        err = ensure_venv(venv)
        if err:
            say(err, error=True); return 1
        rc, out = run([python, "-m", "pip", "install", "--quiet", TOOLKIT])
        if rc != 0:
            say("The app folder is set up, but the window toolkit did "
                "not download. Check the internet and run this "
                "installer again.\n\n" + out[-800:], error=True)
            return 1
    app_dir = os.path.join(PREFIX, "app")
    if os.path.isdir(app_dir):
        shutil.rmtree(app_dir)
    shutil.copytree(os.path.join(HERE, "agent_farm"),
                    os.path.join(app_dir, "agent_farm"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("icon.png", "README.md"):
        if os.path.exists(os.path.join(HERE, name)):
            shutil.copy(os.path.join(HERE, name), os.path.join(app_dir, name))
    with open(os.path.join(app_dir, "run.py"), "w") as f:
        f.write("import os, sys\n"
                "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                "from agent_farm.app import main\n"
                "raise SystemExit(main())\n")
    # Fatal presence check, then a real import. Never claim success blind.
    rc, out = run([python, "-c",
                   "import importlib.metadata as m, sys; "
                   "print(m.version('PySide6-Essentials') if "
                   "any(d.metadata['Name']=='PySide6-Essentials' "
                   "for d in m.distributions()) else m.version('PySide6')); "
                   "sys.path.insert(0, %r); import agent_farm.core; "
                   "import PySide6.QtWidgets" % app_dir])
    if rc != 0:
        say("The app files are in place, but the window toolkit will "
            "not start on this computer yet. The exact error:\n\n"
            + out[-800:], error=True)
        return 1
    icon = os.path.join(app_dir, "icon.png")
    if not os.path.exists(icon):
        icon = "utilities-system-monitor"
    entry = ("[Desktop Entry]\nType=Application\nName=Agent Farm\n"
             "Comment=Main base, drones and real work on this computer\n"
             "Exec=%s %s\nIcon=%s\nTerminal=false\n"
             "Categories=Utility;\nStartupWMClass=agent-farm\n"
             % (python, os.path.join(app_dir, "run.py"), icon))
    for place in (os.path.expanduser("~/.local/share/applications"),
                  os.path.expanduser("~/Desktop")):
        try:
            os.makedirs(place, exist_ok=True)
            path = os.path.join(place, "agent-farm.desktop")
            with open(path, "w") as f:
                f.write(entry)
            os.chmod(path, 0o755)
        except OSError:
            pass
    say("Agent Farm is installed.\n\nOpen it from the app menu or "
        "your desktop. Start Here explains the 15-minute Bitcoin "
        "question and shows the first button. Fake money only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

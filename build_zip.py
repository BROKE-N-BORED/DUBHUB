"""Build a release zip with real file-type bits (0o100755 / 0o100644),
so GUI extractors keep the installer and .desktop executable."""
import os, sys, zipfile
from pathlib import Path
HERE = Path(__file__).parent
INCLUDE = ["agent_farm", "tests", "installer.py", "install.sh",
           "Install-Agent-Farm.desktop", "build_zip.py", "pyproject.toml",
           "README.md", "CHANGELOG.md", "icon.png"]
def build(out):
    out = Path(out)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in INCLUDE:
            p = HERE / name
            files = sorted(p.rglob("*")) if p.is_dir() else [p]
            for f in files:
                if not f.is_file() or "__pycache__" in f.parts: continue
                info = zipfile.ZipInfo("agent-farm/" + str(f.relative_to(HERE)))
                mode = 0o100755 if f.suffix in (".sh", ".desktop") else 0o100644
                info.external_attr = mode << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, f.read_bytes())
    with zipfile.ZipFile(out) as z:
        assert z.testzip() is None
        for i in z.infolist():
            mode = i.external_attr >> 16
            assert mode in (0o100755, 0o100644), (i.filename, oct(mode))
    return out
if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else HERE / "Agent-Farm-v1.4.1.zip"))

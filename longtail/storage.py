"""Where snapshot files live.

Locally (and on Fly) everything is in ./data. On read-only hosts such as
Vercel, only /tmp is writable: reads merge the committed ./data file with any
/tmp copy, writes go to /tmp, and a write that still fails is skipped (the
request never breaks because history could not be saved).
"""
import os
import tempfile
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TMP_DIR = Path(os.environ.get("LONGTAIL_TMP_DIR") or (Path(tempfile.gettempdir()) / "longtail-data"))


def _writable(d: Path) -> bool:
    if os.environ.get("VERCEL"):  # read-only deploy bundle; only /tmp is writable
        return False
    try:
        d.mkdir(parents=True, exist_ok=True)
        return os.access(d, os.W_OK)
    except OSError:
        return False


def write_dir() -> Path | None:
    """Directory new snapshot data goes to: ./data if writable, else /tmp, else None."""
    if _writable(DATA_DIR):
        return DATA_DIR
    try:
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        if os.access(TMP_DIR, os.W_OK):
            return TMP_DIR
    except OSError:
        pass
    return None


def read_paths(name: str) -> list[Path]:
    """Existing copies of a data file, committed one first, then /tmp."""
    out = [DATA_DIR / name]
    if TMP_DIR.resolve() != DATA_DIR.resolve():
        out.append(TMP_DIR / name)
    return [p for p in out if p.is_file()]


def iter_lines(name: str):
    for p in read_paths(name):
        try:
            with p.open() as f:
                yield from f
        except OSError:
            continue


def append_line(name: str, line: str) -> Path | None:
    """Append one line; returns the path written, or None if nothing is writable."""
    d = write_dir()
    if d is None:
        return None
    try:
        with (d / name).open("a") as f:
            f.write(line.rstrip("\n") + "\n")
        return d / name
    except OSError:
        return None


def write_text(name: str, text: str) -> Path | None:
    d = write_dir()
    if d is None:
        return None
    try:
        (d / name).write_text(text)
        return d / name
    except OSError:
        return None


def newest(name: str) -> Path | None:
    """The most recently modified copy of a data file (./data or /tmp)."""
    ps = read_paths(name)
    return max(ps, key=lambda p: p.stat().st_mtime) if ps else None

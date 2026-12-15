"""The small files IRCO lookup keeps in its data folder: JSON files replaced in one step, and files of one JSON
object per line. The caller names the file each time and holds the lock that guards it.
"""

import json
from pathlib import Path


def write_text(path: Path, text: str) -> None:
    """Replace the file in one step, so nothing ever reads half of it. The folder is made if it isn't there."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def write_json(path: Path, value) -> None:
    write_text(path, json.dumps(value, ensure_ascii=False, indent=1))


def read_list(path: Path) -> list[dict]:
    """The file's list of objects; empty when the file is missing, unreadable or holds something else."""
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def read_dict(path: Path) -> dict:
    """The file's object; empty when the file is missing, unreadable or holds something else."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def append_line(path: Path, entry: dict) -> None:
    """Add one object as a line at the end of the file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_lines(path: Path) -> list[dict]:
    """Every line's object, oldest first; a line that isn't one is skipped. Empty when there is no file."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def update_lines(path: Path, matches, fields: dict) -> bool:
    """Change the fields of every line's object that matches(entry) is true for. Lines that aren't objects are
    kept as they are. Returns whether any line matched; the file is only rewritten then."""
    if not path.exists():
        return False
    lines, hit = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            lines.append(line)
            continue
        if isinstance(entry, dict) and matches(entry):
            entry.update(fields)
            hit = True
            line = json.dumps(entry, ensure_ascii=False)
        lines.append(line)
    if hit:
        write_text(path, "\n".join(lines) + "\n")
    return hit

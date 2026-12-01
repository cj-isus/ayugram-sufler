"""Explicitly supplied writing examples and corrections for the local prompter."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys


if __package__:
    from .assistant_core import EXAMPLE_LIMIT, PROFILE_LIMIT, QUESTION_LIMIT, checked_text, compose_style_request
else:
    from assistant_core import EXAMPLE_LIMIT, PROFILE_LIMIT, QUESTION_LIMIT, checked_text, compose_style_request

STDIN_LIMIT = 128 * 1024


def default_profile_path():
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return root / "AyuPrompter" / "style.sqlite3"


def _path(path):
    return default_profile_path() if path is None else Path(path).expanduser()


def _writable(path):
    path = _path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # SQLite uses the permissions of the existing file. Create it privately on POSIX.
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=5)
    try:
        db.execute("PRAGMA secure_delete = ON")
        db.execute(
            """CREATE TABLE IF NOT EXISTS style_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL CHECK(kind IN ('example', 'correction')),
                preferred TEXT NOT NULL,
                draft TEXT
            )"""
        )
        return db
    except Exception:
        db.close()
        raise


def load_profile(path=None):
    """Return all saved entries, oldest first. Viewing an absent profile is read-only."""
    path = _path(path)
    if not path.exists():
        return {"entries": []}
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        # A concurrent first write may have created the database file but not the table.
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='style_entries'").fetchone()
        if not exists:
            return {"entries": []}
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT id, kind, preferred, draft FROM style_entries ORDER BY id")
        return {"entries": [dict(row) for row in rows]}


def _add(kind, preferred, draft, path):
    with closing(_writable(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute("SELECT count(*) FROM style_entries WHERE kind = ?", (kind,)).fetchone()[0]
        if count >= PROFILE_LIMIT:
            raise ValueError(f"Сохранено {PROFILE_LIMIT} записей этого типа. Удалите одну командой forget.")
        row = db.execute(
            "INSERT INTO style_entries (kind, preferred, draft) VALUES (?, ?, ?)",
            (kind, preferred, draft),
        )
        return row.lastrowid


def add_example(text, path=None):
    return _add("example", checked_text(text, "Пример"), None, path)


def add_correction(draft, preferred, path=None):
    draft = checked_text(draft, "Черновик")
    preferred = checked_text(preferred, "Мой вариант")
    if draft == preferred:
        raise ValueError("Черновик и ваш вариант совпадают.")
    return _add("correction", preferred, draft, path)


def forget(entry_id, path=None):
    if type(entry_id) is not int or entry_id < 1 or entry_id > 2**63 - 1:
        raise ValueError("ID должен быть положительным целым числом в диапазоне SQLite.")
    if not _path(path).exists():
        return False
    with closing(_writable(path)) as db, db:
        return bool(db.execute("DELETE FROM style_entries WHERE id = ?", (entry_id,)).rowcount)


def clear_profile(path=None):
    if not _path(path).exists():
        return 0
    with closing(_writable(path)) as db, db:
        return db.execute("DELETE FROM style_entries").rowcount


def _stdin_fields(names):
    data = sys.stdin.buffer.read(STDIN_LIMIT + 1)
    if len(data) > STDIN_LIMIT:
        raise ValueError("Слишком большой JSON на входе.")
    obj = json.loads(data.decode("utf-8-sig"))
    if not isinstance(obj, dict) or set(obj) != set(names):
        raise ValueError("Ожидаются поля JSON: " + ", ".join(names))
    return [obj[name] for name in names]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Локальный профиль «Пиши как я».")
    parser.add_argument("--profile", type=Path, help="Путь к файлу SQLite.")
    sub = parser.add_subparsers(dest="command", required=True)
    fields = {"add": ("text",), "correct": ("draft", "preferred"), "compose": ("question",)}
    for name, names in fields.items():
        command = sub.add_parser(name)
        command.add_argument("--stdin-json", action="store_true", help="Прочитать поля из JSON в UTF-8.")
        for field in names:
            command.add_argument(field, nargs="?")
    sub.add_parser("show")
    sub.add_parser("forget").add_argument("id", type=int)
    sub.add_parser("clear")
    args = parser.parse_args()
    try:
        cmd = args.command
        if cmd in fields:
            values = [getattr(args, name) for name in fields[cmd]]
            if args.stdin_json:
                if any(v is not None for v in values):
                    raise ValueError("Выберите один способ ввода: аргументы или --stdin-json.")
                values = _stdin_fields(fields[cmd])
            if cmd == "add":
                result = {"id": add_example(values[0], args.profile)}
            elif cmd == "correct":
                result = {"id": add_correction(*values, path=args.profile)}
            else:
                result = compose_style_request(values[0], load_profile(args.profile))
        elif cmd == "show":
            result = load_profile(args.profile)
        elif cmd == "forget":
            if not forget(args.id, args.profile):
                raise ValueError("Запись с таким ID не найдена.")
            result = {"deleted": 1}
        else:
            result = {"deleted": clear_profile(args.profile)}
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Inspect and edit UTF-8 text files with line-aware operations."""

import argparse
import mimetypes
import shutil
from pathlib import Path
from typing import Optional, Sequence


def read_text(path: Path) -> str:
    """Read text without normalizing line endings."""
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def write_text(path: Path, value: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(value)


def line_with_ending(value: str, lines: Sequence[str]) -> str:
    """Add the file's existing line ending to a replacement line."""
    if value.endswith(("\n", "\r")):
        return value
    for line in lines:
        if line.endswith("\r\n"):
            return value + "\r\n"
        if line.endswith(("\n", "\r")):
            return value + line[-1]
    return value + "\n"


def has_final_newline(lines: Sequence[str]) -> bool:
    return bool(lines) and lines[-1].endswith(("\n", "\r"))


def validate_range(start: int, end: int, line_count: int) -> None:
    if start < 1 or end < start or end > line_count:
        raise ValueError(f"line range must be between 1 and {line_count}")


def add_backup_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--backup", action="store_true", help="write a .bak copy before editing")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)

    info = commands.add_parser("info", help="show basic file information")
    info.add_argument("path", type=Path)

    view = commands.add_parser("view", help="print numbered lines")
    view.add_argument("path", type=Path)
    view.add_argument("start", type=int, nargs="?", default=1)
    view.add_argument("end", type=int, nargs="?")

    search = commands.add_parser("search", help="find lines containing text")
    search.add_argument("path", type=Path)
    search.add_argument("pattern")

    replace = commands.add_parser("replace", help="replace text throughout a file")
    replace.add_argument("path", type=Path)
    replace.add_argument("old")
    replace.add_argument("new")
    replace.add_argument("count", type=int, nargs="?", default=-1)
    add_backup_argument(replace)

    edit = commands.add_parser("edit-lines", help="replace an inclusive line range")
    edit.add_argument("path", type=Path)
    edit.add_argument("start", type=int)
    edit.add_argument("end", type=int)
    edit.add_argument("text")
    add_backup_argument(edit)

    insert = commands.add_parser("insert-lines", help="insert before a one-based line number")
    insert.add_argument("path", type=Path)
    insert.add_argument("line", type=int)
    insert.add_argument("text")
    add_backup_argument(insert)

    delete = commands.add_parser("delete-lines", help="delete an inclusive line range")
    delete.add_argument("path", type=Path)
    delete.add_argument("start", type=int)
    delete.add_argument("end", type=int)
    add_backup_argument(delete)

    copy = commands.add_parser("copy", help="copy a file with metadata")
    copy.add_argument("path", type=Path)
    copy.add_argument("destination", type=Path)
    return parser


def show_info(path: Path) -> None:
    value = read_text(path)
    mime_type = mimetypes.guess_type(str(path))[0] or "unknown"
    print(f"path: {path}")
    print(f"size: {len(value.encode()):,} bytes")
    print(f"lines: {len(value.splitlines())}")
    print(f"characters: {len(value)}")
    print(f"type: {mime_type}")


def show_lines(path: Path, start: int, end: Optional[int]) -> None:
    lines = read_text(path).splitlines(True)
    end = len(lines) if end is None else end
    if lines:
        validate_range(start, end, len(lines))
    elif start != 1 or end != 0:
        raise ValueError("cannot view lines in an empty file")
    print("".join(f"{number}: {line}" for number, line in enumerate(lines[start - 1:end], start)), end="")


def search_lines(path: Path, pattern: str) -> None:
    lines = read_text(path).splitlines(True)
    matches = [(number, line) for number, line in enumerate(lines, 1) if pattern in line]
    print("".join(f"{number}: {line}" for number, line in matches), end="")
    print(f"{len(matches)} match(es)")


def edit_lines(path: Path, start: int, end: int, replacement: str) -> None:
    lines = read_text(path).splitlines(True)
    validate_range(start, end, len(lines))
    selected = lines[start - 1:end]
    if has_final_newline(lines) or end < len(lines):
        replacement = line_with_ending(replacement, selected or lines)
    lines[start - 1:end] = [replacement]
    write_text(path, "".join(lines))


def insert_line(path: Path, line_number: int, value: str) -> None:
    lines = read_text(path).splitlines(True)
    if line_number < 1 or line_number > len(lines) + 1:
        raise ValueError(f"insert line must be between 1 and {len(lines) + 1}")
    lines[line_number - 1:line_number - 1] = [line_with_ending(value, lines)]
    write_text(path, "".join(lines))


def delete_lines(path: Path, start: int, end: int) -> None:
    lines = read_text(path).splitlines(True)
    validate_range(start, end, len(lines))
    del lines[start - 1:end]
    write_text(path, "".join(lines))


def backup(path: Path) -> None:
    shutil.copy2(path, str(path) + ".bak")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.operation == "info":
            show_info(args.path)
        elif args.operation == "view":
            show_lines(args.path, args.start, args.end)
        elif args.operation == "search":
            search_lines(args.path, args.pattern)
        elif args.operation == "replace":
            if args.backup:
                backup(args.path)
            value = read_text(args.path).replace(args.old, args.new, args.count)
            write_text(args.path, value)
        elif args.operation == "edit-lines":
            if args.backup:
                backup(args.path)
            edit_lines(args.path, args.start, args.end, args.text)
        elif args.operation == "insert-lines":
            if args.backup:
                backup(args.path)
            insert_line(args.path, args.line, args.text)
        elif args.operation == "delete-lines":
            if args.backup:
                backup(args.path)
            delete_lines(args.path, args.start, args.end)
        elif args.operation == "copy":
            shutil.copy2(args.path, args.destination)
            print(f"Copied {args.path} to {args.destination}")
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(str(error))
    else:
        if args.operation in {"replace", "edit-lines", "insert-lines", "delete-lines"}:
            print(f"Updated {args.path}")
    return 0


if __name__ == "__main__":
    main()

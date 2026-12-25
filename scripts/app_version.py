#!/usr/bin/env python3
"""Date-based app versions: YY.M.N (26.12.0, 26.12.1, 27.1.0). Policy: ai-toolbox skill `app-version`.

  app_version.py show                               version of every configured file
  app_version.py check                              fail when files disagree or are not YY.M.N
  app_version.py next   [--build] [--released X]    start a new release: this month's .0, or N+1
  app_version.py ensure [--build] [--released X]    move only when the month passed or X is already live
  app_version.py set X                              write an exact version, never a lower one
  app_version.py today                              print this month's YY.M.0; needs no config

Months are UTC. `next`, `ensure` and `set` print only the resulting version on stdout. --build also raises the
pubspec build number by one. Reads app-version.json next to this file (or --config); paths in it are relative to
the repository root. APP_VERSION_DATE=YYYY-MM overrides the month in tests.
Vendored from ai-toolbox with `toolbox.py version-vendor <repo>`; change it there, never in the copy.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

NUMBER = r"\d+(?:\.\d+){1,2}"
# type -> (pattern with the version in group "v", number of matches: an int, or None for one or more)
PATTERNS = {
    "pubspec": (rf"^version:[ \t]*(?P<v>{NUMBER})(?=[+\s])", 1),
    "pbxproj": (rf'\bMARKETING_VERSION = "?(?P<v>{NUMBER})"?;', None),
    "xcodegen": (rf'^[ \t]*MARKETING_VERSION:[ \t]*"?(?P<v>{NUMBER})"?[ \t]*$', None),
    "gradle": (rf'^[ \t]*versionName(?:[ \t]*=)?[ \t]*"(?P<v>{NUMBER})"', 1),
    "csproj-prefix": (rf"<VersionPrefix>(?P<v>{NUMBER})</VersionPrefix>", 1),
    "plain": (rf"\A\s*(?P<v>{NUMBER})\s*\Z", 1),
    "cargo": (rf'^\[(?:workspace\.)?package\]\n(?:(?!\[).*\n)*?version[ \t]*=[ \t]*"(?P<v>{NUMBER})"', 1),
}
# every place that sets the version, readable or not, so an odd value is reported instead of skipped
SETTINGS = {"pbxproj": r"\bMARKETING_VERSION = ", "xcodegen": r"^[ \t]*MARKETING_VERSION:"}
TYPES = sorted([*PATTERNS, "json", "npm-lock", "cargo-lock"])
BUILD = re.compile(r"^(version:[ \t]*[\d.]+\+)(\d+)", re.M)


class VersionError(Exception):
    pass


def parse(text: str) -> tuple[int, int, int]:
    if not re.fullmatch(NUMBER, text):
        raise VersionError(f"not a numeric version: {text!r}")
    parts = [int(part) for part in text.split(".")]
    return (parts[0], parts[1], parts[2] if len(parts) == 3 else 0)


def fmt(version: tuple[int, int, int]) -> str:
    return ".".join(map(str, version))


def is_calver(version: tuple[int, int, int]) -> bool:
    return 26 <= version[0] <= 99 and 1 <= version[1] <= 12


def this_month() -> tuple[int, int]:
    override = os.environ.get("APP_VERSION_DATE")
    if override:
        match = re.fullmatch(r"20(\d\d)-(0[1-9]|1[0-2])", override)
        if not match:
            raise VersionError(f"APP_VERSION_DATE must be YYYY-MM, got {override!r}")
        return int(match[1]), int(match[2])
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.year % 100, now.month


def next_version(current: tuple[int, int, int], month: tuple[int, int]) -> tuple[int, int, int]:
    if month > current[:2]:
        return (*month, 0)
    return (current[0], current[1], current[2] + 1)


def ensure_version(current, month, released=None):
    if released and released >= current:
        return next_version(released, month)
    return (*month, 0) if month > current[:2] else current


def spans(kind: str, text: str, entry: dict) -> list[tuple[int, int]]:
    """Positions of every version string this file must carry."""
    if kind == "npm-lock":
        found = [m.span("v") for m in re.finditer(rf'^[ \t]*"version":[ \t]*"(?P<v>{NUMBER})"', text, re.M)][:2]
        data = json.loads(text)
        expected = [data.get("version"), data.get("packages", {}).get("", {}).get("version")]
        if [text[a:b] for a, b in found] != expected:
            raise VersionError("the first two versions are not the root package's")
        return found
    if kind == "cargo-lock":
        found = []
        for crate in entry["crates"]:
            matches = list(re.finditer(rf'^name = "{re.escape(crate)}"\nversion = "(?P<v>{NUMBER})"', text, re.M))
            if len(matches) != 1:
                raise VersionError(f"expected crate {crate} once, found {len(matches)}")
            found.append(matches[0].span("v"))
        return sorted(found)
    if kind == "json":
        matches = list(re.finditer(rf'^(?P<indent>[ \t]+)"version":[ \t]*"(?P<v>{NUMBER})"', text, re.M))
        outer = min((len(m["indent"]) for m in matches), default=0)
        found = [m.span("v") for m in matches if len(m["indent"]) == outer]
        if len(found) != 1 or json.loads(text).get("version") != text[slice(*found[0])]:
            raise VersionError("no single top-level version")
        return found
    if kind not in PATTERNS:
        raise VersionError(f"unknown type {kind!r}; use one of {', '.join(TYPES)}")
    pattern, count = PATTERNS[kind]
    found = [m.span("v") for m in re.finditer(pattern, text, re.M)]
    if not found or (count is not None and len(found) != count):
        raise VersionError(f"expected {count or 'at least one'} {kind} version, found {len(found)}")
    if kind in SETTINGS and len(re.findall(SETTINGS[kind], text, re.M)) != len(found):
        raise VersionError("a MARKETING_VERSION is not a plain X.Y or X.Y.Z number")
    return found


def file_version(entry: dict, text: str) -> str:
    try:
        values = {text[a:b] for a, b in spans(entry["type"], text, entry)}
    except (VersionError, ValueError, KeyError) as error:
        raise VersionError(f"{entry['path']}: {error}") from None
    if len(values) != 1:
        raise VersionError(f"{entry['path']}: holds different versions: {', '.join(sorted(values))}")
    return values.pop()


def rendered(entry: dict, version: tuple[int, int, int]) -> str:
    return fmt(version).rpartition(".")[0] if entry["type"] == "csproj-prefix" else fmt(version)


def rewrite(entry: dict, text: str, version: tuple[int, int, int]) -> str:
    try:
        found = spans(entry["type"], text, entry)
    except (VersionError, ValueError, KeyError) as error:
        raise VersionError(f"{entry['path']}: {error}") from None
    for start, end in reversed(found):
        text = text[:start] + rendered(entry, version) + text[end:]
    return text


def problems(files: list[dict], read) -> tuple[str | None, list[str]]:
    """The main version and what is wrong with it; `read` maps a configured path to its text."""
    found, main = [], None
    for entry in files:
        try:
            value = file_version(entry, read(entry["path"]))
        except (VersionError, OSError) as error:
            found.append(str(error))
            continue
        if main is None and entry["type"] != "csproj-prefix":
            main = value
            if not is_calver(parse(value)) or fmt(parse(value)) != value:
                found.append(f"{value} is not YY.M.N")
        elif main is not None and value != rendered(entry, parse(main)):
            found.append(f"{entry['path']} has {value}, expected {rendered(entry, parse(main))}")
    return main, found


class Repo:
    def __init__(self, config: Path):
        if not config.is_file():
            raise VersionError(f"no config at {config}")
        self.root = config.resolve().parent.parent
        self.files = json.loads(config.read_text(encoding="utf-8"))["files"]
        if not self.files or self.files[0]["type"] == "csproj-prefix":
            raise VersionError("the first file must carry the full version")

    def read(self, path: str) -> str:
        return (self.root / path).read_bytes().decode("utf-8")

    def current(self) -> tuple[int, int, int]:
        return parse(file_version(self.files[0], self.read(self.files[0]["path"])))

    def write(self, version: tuple[int, int, int], build: bool) -> None:
        """Change every file, or none: the new texts are checked first and a failed write is undone."""
        if not is_calver(version):
            raise VersionError(f"{fmt(version)} is not YY.M.N")
        before = {entry["path"]: self.read(entry["path"]) for entry in self.files}
        after = {entry["path"]: rewrite(entry, before[entry["path"]], version) for entry in self.files}
        if build:
            pubspecs = [entry["path"] for entry in self.files if entry["type"] == "pubspec"]
            if not pubspecs:
                raise VersionError("--build needs a pubspec")
            for path in pubspecs:
                after[path], count = BUILD.subn(lambda m: m[1] + str(int(m[2]) + 1), after[path])
                if count != 1:
                    raise VersionError(f"{path}: no +BUILD number to raise")
        wrong = [e["path"] for e in self.files if file_version(e, after[e["path"]]) != rendered(e, version)]
        if wrong:
            raise VersionError(f"cannot set {fmt(version)} in {', '.join(wrong)}")
        written = []
        try:
            for path, text in after.items():
                if text != before[path]:
                    written.append(path)
                    (self.root / path).write_bytes(text.encode("utf-8"))
                    if self.read(path) != text:
                        raise VersionError(f"read-back differs in {path}")
        except (VersionError, OSError):
            for path in written:
                if self.read(path) != before[path]:
                    (self.root / path).write_bytes(before[path].encode("utf-8"))
            raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["show", "check", "next", "ensure", "set", "today"])
    parser.add_argument("version", nargs="?", help="only for set")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--released", type=str)
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "app-version.json")
    args = parser.parse_args(argv)
    if (args.command == "set") != (args.version is not None):
        parser.error("set needs a version; other commands take none")
    if args.command not in ("next", "ensure") and (args.build or args.released):
        parser.error("--build and --released go with next or ensure")
    try:
        if args.command == "today":
            print(fmt((*this_month(), 0)))
            return 0
        repo = Repo(args.config)
        if args.command == "show":
            for entry in repo.files:
                print(f"{file_version(entry, repo.read(entry['path']))}  {entry['path']}")
            return 0
        if args.command == "check":
            version, found = problems(repo.files, repo.read)
            print(f"{version} " + ("; ".join(found) if found else f"ok ({len(repo.files)} files)"))
            return 1 if found else 0
        current = repo.current()
        released = parse(args.released) if args.released else None
        if args.command == "set":
            target = parse(args.version)
            if not is_calver(target) or fmt(target) != args.version:
                raise VersionError(f"{args.version} is not YY.M.N")
            if target < current:
                raise VersionError(f"{args.version} is lower than {fmt(current)}; versions never go down")
        elif args.command == "next":
            target = next_version(max(current, released or current), this_month())
        else:
            target = ensure_version(current, this_month(), released)
        repo.write(target, args.build)
        print(f"app version: {fmt(current)} -> {fmt(target)}", file=sys.stderr)
        print(fmt(target))
        return 0
    except (VersionError, OSError, ValueError, KeyError) as error:
        print(f"app_version: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

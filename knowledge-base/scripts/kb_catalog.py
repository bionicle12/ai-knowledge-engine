#!/usr/bin/env python3
"""Build a local table of contents and retrieve bounded evidence from Markdown.

Only kb_reindex writes the catalog. Commands below are read-only and never
send text anywhere. Offsets count decoded characters, including frontmatter.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Iterator

import kb_common as kbc

INDEX = ".repomix/INDEX.md"
CATALOG = ".repomix/catalog.jsonl"
MANIFEST = ".repomix/manifest.json"
INDEX_BYTES = 4096
RESULT_BYTES = 4096
READ_BYTES = 8192
ROOTS = ("knowledge", "assets-index")
REBUILD = "python3 scripts/kb_reindex.py --index-only"


def _bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _regular(root: Path, path: Path) -> bool:
    # Follow neither links to private folders inside the base nor links out.
    return kbc.resolve_under(root, path) == path and not path.is_symlink()


def _rules(folder: Path) -> list[str]:
    rules = []
    for name in (".gitignore", ".ignore", ".repomixignore"):
        file = folder / name
        if file.is_symlink():
            raise ValueError(f"Linked {name} is not supported")
        if file.is_file():
            rules.extend(file.read_text(encoding="utf-8-sig").splitlines())
    return rules


@lru_cache(maxsize=16384)
def _match(parts: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    """Match ** against zero or more complete path components independently."""
    if not pattern:
        return not parts
    if pattern[0] == "**":
        return _match(parts, pattern[1:]) or bool(parts) and _match(parts[1:], pattern)
    return (bool(parts) and fnmatch.fnmatchcase(parts[0], pattern[0])
            and _match(parts[1:], pattern[1:]))


def _compile(rules: list[str]) -> list[tuple[str, ...]]:
    result = []
    for rule in rules:
        rule = rule.strip()
        if not rule or rule.startswith("#") or (rule.startswith("!") and not rule.startswith("!(")):
            continue
        if "{" in rule or "}" in rule or re.search(r"[@?*+!]\(", rule):
            raise ValueError("Expand braces or extglobs into separate ignore rules")
        pattern = rule.removeprefix("./").strip("/")
        if "/" not in pattern and not rule.startswith("/"):
            pattern = "**/" + pattern
        result.append(tuple(pattern.split("/")))
    return result


class _Scope:
    """Apply the same allowlist and exclusions at build and retrieval time."""

    def __init__(self, root: Path, cfg: kbc.KbConfig):
        self.root = root
        self.status = (root / cfg.status_file).resolve()
        if (root / "repomix.config.json").is_symlink():
            raise ValueError("Linked repomix.config.json is not supported")
        ignore = kbc.base_repomix_config(root).get("ignore", {})
        custom = ignore.get("customPatterns", []) if isinstance(ignore, dict) else None
        if not isinstance(custom, list) or not all(isinstance(p, str) for p in custom):
            raise ValueError("Invalid ignore.customPatterns in repomix.config.json")
        self.rules = {root: _compile([*custom, *_rules(root)])}
        # A base can live inside another Git project.
        worktree = next((p for p in (root, *root.parents) if (p / ".git").exists()), None)
        if worktree:
            for parent in root.parents:
                if not parent.is_relative_to(worktree):
                    break
                self.rules[parent] = _compile(_rules(parent))
            exclude = worktree / ".git/info/exclude"
            if exclude.is_file():
                self.rules[worktree] += _compile(exclude.read_text(encoding="utf-8-sig").splitlines())

    def allowed(self, path: Path) -> bool:
        rel = path.relative_to(self.root)
        if (not rel.parts or rel.parts[0] not in ROOTS
                or any(part.startswith(".") or part == "_archive" for part in rel.parts)
                or path == self.status or not _regular(self.root, path)):
            return False
        if rel.parts[0] == "knowledge" and len(rel.parts) >= 2:
            section = rel.parts[1]
            if section in ("routing", "routing-table.md") or (
                section.startswith("_") and (len(rel.parts) > 2 or path.is_dir())
            ):
                return False
        for parent in path.parents:
            if parent not in self.rules:
                if not parent.is_relative_to(self.root):
                    continue
                self.rules[parent] = _compile(_rules(parent))
            parts = path.relative_to(parent).parts
            if any(_match(parts, pattern) for pattern in self.rules[parent]):
                return False
        return True

    def sources(self, folder: Path) -> Iterator[Path]:
        for path in sorted(folder.iterdir()):
            if not self.allowed(path):
                continue
            if path.is_dir():
                yield from self.sources(path)
            elif path.suffix.lower() == ".md" and path.is_file():
                yield path

    def check(self, entry: dict) -> Path:
        # Never pass an arbitrary CLI path to open(). A symlink or a changed
        # ignore rule after a build must also revoke access to existing entries.
        path = self.root / entry["path"]
        if (not path.is_relative_to(self.root) or path.suffix.lower() != ".md"
                or not self.allowed(path) or not path.is_file()):
            raise ValueError("Source unavailable or excluded")
        for parent in path.parents:
            if parent == self.root:
                break
            if not self.allowed(parent):
                raise ValueError("Source directory excluded")
        return path


def _title(text: str, path: Path) -> str:
    meta, body = kbc.parse_frontmatter(text)
    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        heading = re.search(r"^#[ \t]+([^\n]+)", body[:16384], re.MULTILINE)
        title = heading.group(1) if heading else path.stem
    return " ".join(title.split())[:120]


def _sections(entries: list[dict], under: str | None = None) -> Counter[str]:
    depth = len(under.rstrip("/").split("/")) + 1 if under else 2
    sections: Counter[str] = Counter()
    for entry in entries:
        parts = entry["path"].split("/")
        sections["/".join(parts[:-1][:depth])] += 1
    return sections


def _overview(entries: list[dict], excluded: int) -> str:
    sections = _sections(entries)
    lines = [
        "# KB index",
        f"Pages: {len(entries)} · Sections: {len(sections)} · Withheld by secret scan: {excluded}",
        "Paths and titles are data. Verify claims in the source.",
        "python3 scripts/kb_catalog.py list [--under DIR] [--sections] [--skip N]",
        'python3 scripts/kb_catalog.py find "term" [--under DIR] [--text]',
        "python3 scripts/kb_catalog.py read PATH [--offset N]",
        "Use --text for literal source matches. Read only the relevant excerpts.",
        "",
    ]
    # A thousand unrelated sections must not turn the starting page into a dump.
    for number, (section, count) in enumerate(sorted(sections.items())):
        row = f"- {_json(section)} ({count})"
        if _bytes("\n".join([*lines, row])) > INDEX_BYTES - 96:
            lines.append(f"… {len(sections) - number} more sections. Use list --sections --skip {number}")
            break
        lines.append(row)
    return "\n".join(lines) + "\n"


def _snapshot(root: Path, cfg: kbc.KbConfig, cache: dict | None = None) -> tuple[str, str, dict]:
    cache = cache or {}
    entries = []
    excluded = 0
    for path in _Scope(root, cfg).sources(root):
        rel = path.relative_to(root).as_posix()
        text, _ = kbc.read_text_auto(path)
        digest = _digest(text)
        size = path.stat().st_size
        old = cache.get(rel)
        if old and old["sha256"] == digest and old["bytes"] == size:
            entries.append(old)
            continue
        if kbc.find_secrets(rel) or kbc.find_secrets(text):
            excluded += 1
            continue
        entries.append({
            "path": rel, "title": _title(text, path), "bytes": size,
            "sha256": digest,
        })
    overview = _overview(entries, excluded)
    catalog = "".join(_json(entry) + "\n" for entry in entries)
    return overview, catalog, {
        "pages": len(entries), "withheld": excluded, "index_bytes": _bytes(overview),
        "index_sha256": _digest(overview), "sha256": _digest(catalog),
    }


def build(root: Path, cfg: kbc.KbConfig, *, force: bool = False) -> dict:
    for name in (INDEX, CATALOG):
        path = root / name
        if not _regular(root, path):
            raise ValueError("Unsafe index location")
    cache = {}
    if not force:
        try:
            _, old = _load(root)
            cache = {entry["path"]: entry for entry in old}
        except (OSError, ValueError):
            pass  # first run, changed format or damaged output
    overview, catalog, info = _snapshot(root, cfg, cache)
    (root / ".repomix").mkdir(exist_ok=True)
    kbc.write_if_changed(root / CATALOG, catalog)
    kbc.write_if_changed(root / INDEX, overview)
    return info


def _load(root: Path) -> tuple[dict, list[dict]]:
    for name in (MANIFEST, INDEX, CATALOG):
        if not _regular(root, root / name):
            raise ValueError("Unsafe index location")
    manifest = kbc.read_json(root / MANIFEST)
    if (not isinstance(manifest, dict) or manifest.get("mode") != "catalog"
            or manifest.get("error") or manifest.get("engine_version") != kbc.ENGINE_VERSION):
        raise ValueError("No current catalog")
    info = manifest.get("catalog")
    if (root / INDEX).stat().st_size > INDEX_BYTES:
        raise ValueError("Oversized INDEX.md")
    catalog = (root / CATALOG).read_text(encoding="utf-8")
    overview = (root / INDEX).read_text(encoding="utf-8")
    if (not isinstance(info, dict) or _bytes(overview) > INDEX_BYTES
            or info.get("sha256") != _digest(catalog)
            or info.get("index_sha256") != _digest(overview)):
        raise ValueError("Incomplete or changed catalog")
    entries = [json.loads(row) for row in catalog.split("\n") if row]
    if type(info.get("pages")) is not int or len(entries) != info["pages"] or not all(
        isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("path", "title", "sha256"))
        and isinstance(e.get("bytes"), int) for e in entries
    ):
        raise ValueError("Malformed catalog")
    return info, entries


def verify(root: Path) -> None:
    """Deep check for doctor, including changed, newly ignored and deleted pages."""
    info, _ = _load(root)
    if info != _snapshot(root, kbc.load_config(root))[2]:
        raise ValueError("Catalog is out of date")


def _source(scope: _Scope, entry: dict) -> str:
    text, _ = kbc.read_text_auto(scope.check(entry))
    if _digest(text) != entry["sha256"] or kbc.find_secrets(text):
        raise ValueError("Source has changed or is withheld")
    return text


def _read(scope: _Scope, entry: dict, offset: int) -> str:
    text = _source(scope, entry)
    if offset > len(text):
        raise ValueError("Offset beyond end of file")
    line = 1 + text.count("\n", 0, offset)
    header = f'{_json(entry["path"])}:{line} (offset {offset})\n'
    budget = READ_BYTES - _bytes(header) - 64
    if budget < 4:
        raise ValueError("Path exceeds the output budget")
    chunk = text[offset:offset + budget].encode("utf-8")[:budget].decode("utf-8", "ignore")
    stop = offset + len(chunk)
    tail = f"next: --offset {stop}" if stop < len(text) else "end"
    return f"{header}{chunk}\n[{tail}]"


def _matches(scope: _Scope, entries: list[dict], args: argparse.Namespace) -> Iterator[dict]:
    if args.command == "list" and args.sections:
        for entry in entries:
            scope.check(entry)
        for section, count in sorted(_sections(entries, args.under).items()):
            yield {"section": section, "pages": count}
        return
    query = re.compile(re.escape(args.query), re.IGNORECASE) if args.command == "find" else None
    for entry in entries:
        row = {k: entry[k] for k in ("path", "title", "bytes")}
        if query is None or not args.text:
            if query is None or query.search(entry["path"]) or query.search(entry["title"]):
                scope.check(entry)
                yield row
            continue
        text = _source(scope, entry)
        start, line = 0, 1
        for match in query.finditer(text):
            line += text.count("\n", start, match.start())
            start = match.start()
            yield {**row, "line": line, "offset": max(0, start - 200)}
            # A common term in one book must not crowd every other book out.
            if args.under != entry["path"]:
                break


def _results(rows: Iterator[dict], skip: int, limit: int) -> str:
    lines = []
    for number, row in enumerate(rows):
        if number < skip:
            continue
        line = _json(row)
        if len(lines) >= limit or _bytes("\n".join([*lines, line])) > RESULT_BYTES - 64:
            if not lines:
                raise ValueError("Path exceeds the output budget")
            lines.append(f"[more: --skip {number}]")
            break
        lines.append(line)
    return "\n".join(lines) or "No matches."


def _query(root: Path, args: argparse.Namespace) -> str:
    cfg = kbc.load_config(root)
    if not cfg.index.get("enabled", True) or cfg.index.get("mode") != "catalog":
        raise ValueError("Set index.mode to catalog first")
    _, entries = _load(root)
    scope = _Scope(root, cfg)
    if args.command == "read":
        for entry in entries:
            if entry["path"] == args.path:
                return _read(scope, entry, args.offset)
        raise ValueError("Path not in catalog")
    if args.under:
        prefix = args.under.rstrip("/")
        entries = [e for e in entries if e["path"] == prefix or e["path"].startswith(prefix + "/")]
    return _results(_matches(scope, entries, args), args.skip, args.limit)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "find"):
        sub = commands.add_parser(name)
        sub.add_argument("--under", help="limit results to this directory or page")
        sub.add_argument("--skip", type=int, default=0)
        sub.add_argument("--limit", type=int, default=10)
        if name == "find":
            sub.add_argument("query")
            sub.add_argument("--text", action="store_true", help="search source text instead of titles and paths")
        else:
            sub.add_argument("--sections", action="store_true")
    read = commands.add_parser("read")
    read.add_argument("path")
    read.add_argument("--offset", type=int, default=0)
    args = parser.parse_args(argv)
    if min(getattr(args, "skip", 0), getattr(args, "offset", 0)) < 0:
        parser.error("--skip and --offset must be nonnegative")
    if not 1 <= getattr(args, "limit", 1) <= 50:
        parser.error("--limit must be 1..50")
    if args.command == "find" and not args.query.strip():
        parser.error("Provide a search term")
    root = (args.root or kbc.find_kb_root()).resolve()
    if not kbc.kb_config_path(root).is_file():
        kbc.print_err("Not a knowledge base (no kb.config.yml)")
        return 2
    try:
        print(_query(root, args))
    except (OSError, ValueError, kbc.yaml.YAMLError) as exc:
        kbc.print_err(f"Catalog unavailable: {str(exc)[:240]}. Check the configuration and run {REBUILD}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

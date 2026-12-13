"""The agent gets a map, bounded metadata, then only the requested evidence."""
import json
import re
import shutil
from pathlib import Path

import pytest

import kb_catalog as catalog
import kb_common as kbc
import kb_reindex
import kb_watch

KIT = Path(__file__).resolve().parents[2]


@pytest.fixture
def base(tmp_path):
    root = tmp_path.resolve()
    for file in ("kb.config.yml", ".gitignore", "repomix.config.json"):
        shutil.copyfile(KIT / "templates" / f"{file}.template", root / file)
    return root


def write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def query(root, capsys, *args, expected=0):
    capsys.readouterr()
    assert catalog.main(["--root", str(root), *args]) == expected
    result = capsys.readouterr()
    if expected:
        assert not result.out
        return result.err
    assert not result.err
    bound = catalog.READ_BYTES if args[0] == "read" else catalog.RESULT_BYTES
    assert len(result.out.encode()) <= bound
    return result.out


def test_catalog_is_default_and_builds_without_repomix(base, monkeypatch, capsys):
    monkeypatch.setattr(kb_reindex, "repomix_command", lambda *_: pytest.fail("XML build"))
    for rel in ("profile/me.md", "principles/a.md", "voice/tone.md", "library/books/novel.md",
                "slides/show.md", "_glossary.md"):
        write(base, "knowledge/" + rel, "# Case study\n" + "large confidential body " * 2500)
    write(base, "assets-index/presentations.md", "---\ntitle: Slides\n---\n## June")
    for rel in ("raw/a.md", "processed/a.md", "review/a.md", "interactions/a.md", "assets/a.md",
                "knowledge/_archive/x.md", "knowledge/old/_archive/a.md", "knowledge/.draft.md",
                "knowledge/_private/a.md", "knowledge/routing/index.md", "knowledge/routing-table.md",
                "KNOWLEDGE_STRUCTURE.md", "DATA_PLACEMENT_EXAMPLES.md", "knowledge/other.json"):
        write(base, rel, "# Excluded")
    assert kb_watch.WatchScope.from_config(kbc.load_config(base)).is_edit("assets-index/documents.md")
    assert kb_reindex.index_only(base) == 0
    catalog.verify(base)
    assert not list((base / ".repomix").glob("*.xml"))
    overview = (base / catalog.INDEX).read_text(encoding="utf-8")
    assert "Pages: 7" in overview and "knowledge/library" in overview and "assets-index" in overview
    assert "Case study" not in overview and "novel.md" not in overview
    for output in (base / ".repomix").glob("*"):
        text = output.read_text(encoding="utf-8")
        assert "large confidential body" not in text and "Excluded" not in text
    assert "presentations.md" in query(base, capsys, "find", "SLIDES", "--under", "assets-index")
    assert "Case study" in query(base, capsys, "list", "--under", "knowledge/library")
    assert "No matches" in query(base, capsys, "find", "confidential")
    assert "No matches" in query(base, capsys, "list", "--under", "knowledge/lib")


def test_large_catalog_is_paginated_without_missing_any_page_or_section(base, capsys):
    for n in range(160):
        write(base, f"knowledge/тема-{n:03}/том.md", "# " + "🍒" * 800 + "\nbody")
    assert kb_reindex.index_only(base) == 0
    start = (base / catalog.INDEX).read_bytes()
    assert len(start) <= 4096 and b"--sections --skip" in start
    for flags, key in ((["--sections"], "section"), ([], "path")):
        rows = []
        while True:
            result = query(base, capsys, "list", *flags, "--limit", "50", "--skip", str(len(rows)))
            rows.extend(json.loads(line)[key] for line in result.splitlines() if line.startswith("{"))
            more = re.search(r"--skip (\d+)", result)
            if not more:
                break
            assert len(rows) == int(more[1])
        assert len(set(rows)) == len(rows) == 160


def test_body_search_and_exact_continuation_inside_one_long_line(base, capsys):
    path = "knowledge/library/второй том.md"
    body = "# Обзор\n\n" + "🐈" * 90000 + "КОНТРОЛЬНАЯ ФРАЗА" + " текст" * 3000
    write(base, path, body)
    write(base, "knowledge/library-old/note.md", "контрольная фраза")
    assert kb_reindex.index_only(base) == 0
    found = query(base, capsys, "find", "контрольная фраза", "--text", "--under", "knowledge/library")
    row = json.loads(found)
    assert row["path"] == path and row["line"] == 3 and row["offset"] > 80000
    assert "КОНТРОЛЬНАЯ" not in found
    offset = row["offset"]
    recovered = ""
    while True:
        result = query(base, capsys, "read", path, "--offset", str(offset))
        head, rest = result.split("\n", 1)
        assert f":3 (offset {offset})" in head
        chunk, tail = rest.rsplit("\n[", 1)
        recovered += chunk
        if tail == "end]\n":
            break
        offset += len(chunk)
        assert tail == f"next: --offset {offset}]\n"
    assert recovered == body[row["offset"]:]


def test_catalog_filters_nested_ignores_credentials_and_untrusted_paths(base, capsys):
    write(base, ".gitignore", "/knowledge/private/\n")
    write(base, "knowledge/.ignore", "*.skip.md\n")
    write(base, "knowledge/sub/.repomixignore", "internal/\n")
    write(base, "repomix.config.json", json.dumps({
        "ignore": {"customPatterns": ["knowledge/**/secret/**/*.md"]},
    }))
    for rel in ["private/file.md", "sub/internal/x.md", "x.skip.md", "sub/secret/file.md",
                "secret/nested/a.md", "secret/file.md", "a/secret/b/file.md"]:
        write(base, "knowledge/" + rel, "# Withheld")
    write(base, "assets-index/secret.md", "# Withheld\n" + "ghp_" + ("t" * 40))
    write(base, "knowledge/a.md", "# Allowed")
    assert kb_reindex.index_only(base) == 0
    assert kbc.read_json(base / catalog.MANIFEST)["catalog"]["withheld"] == 1
    assert "Withheld" not in (base / catalog.CATALOG).read_text(encoding="utf-8")
    assert "Pages: 1" in (base / catalog.INDEX).read_text(encoding="utf-8")
    for rel in ("../outside.md", str(base / "knowledge/a.md"), "knowledge/private/file.md",
                "raw/x.md", "assets-index/secret.md", "knowledge/sub/../a.md"):
        assert "not in catalog" in query(base, capsys, "read", rel, expected=1)
    write(base, ".gitignore", "knowledge/\n")
    assert "excluded" in query(base, capsys, "read", "knowledge/a.md", expected=1)
    with pytest.raises(ValueError):
        catalog.verify(base)


def test_catalog_does_not_follow_links_on_build_or_read(base, capsys):
    private = write(base, "raw/hidden.md", "outside")
    note = write(base, "knowledge/page.md", "allowed")
    try:
        (base / "knowledge/link.md").symlink_to(private)
        (base / "knowledge/sub").symlink_to(private.parent, target_is_directory=True)
    except OSError:
        pytest.skip("This OS does not allow symlinks")
    assert kb_reindex.index_only(base) == 0
    assert len((base / catalog.CATALOG).read_text(encoding="utf-8").splitlines()) == 1
    note.unlink()
    note.symlink_to(private)
    assert "excluded" in query(base, capsys, "read", "knowledge/page.md", expected=1)
    (base / ".repomix").rename(base / "backup")
    (base / ".repomix").symlink_to(private.parent, target_is_directory=True)
    assert kb_reindex.index_only(base) == 1
    assert list(private.parent.iterdir()) == [private]


def test_catalog_reuses_clean_metadata_and_detects_changes(base, monkeypatch, capsys):
    note = write(base, "knowledge/note.md", "# First\n\nold body")
    assert kb_reindex.index_only(base) == 0
    before = (base / catalog.CATALOG).stat().st_mtime_ns
    with monkeypatch.context() as patch:
        patch.setattr(catalog, "_title", lambda *_: pytest.fail("unchanged page reparsed"))
        assert kb_reindex.index_only(base) == 0
    assert (base / catalog.CATALOG).stat().st_mtime_ns == before
    note.write_text("# Other\n\nnew body", encoding="utf-8")
    assert "changed" in query(base, capsys, "read", "knowledge/note.md", expected=1)
    assert kb_reindex.main(["--root", str(base), "--hook"]) == 0
    assert "Other" in query(base, capsys, "list")
    note.unlink()
    assert kb_reindex.index_only(base, force=True) == 0
    assert "No matches" in query(base, capsys, "list")
    catalog.verify(base)


def test_bad_ignore_rules_disable_an_old_catalog_and_report_failure(base, capsys):
    write(base, "knowledge/a.md", "# Old")
    assert kb_reindex.index_only(base) == 0
    for config in ("{", '{"ignore":{"customPatterns":"private/**"}}',
                   '{"ignore":{"customPatterns":["knowledge/{a,b}.md"]}}'):
        write(base, "repomix.config.json", config)
        assert kb_reindex.index_only(base) == 1
        assert kbc.read_json(base / catalog.MANIFEST)["error"]
        assert "catalog unavailable" in (base / "STATUS.md").read_text(encoding="utf-8")
        assert "--index-only" in query(base, capsys, "list", expected=1)
    (base / "repomix.config.json").unlink()
    assert kb_reindex.index_only(base) == 0
    catalog.verify(base)


def test_navigation_drills_down_and_frequent_matches_do_not_hide_other_books(base, capsys):
    for file in ("a/book.md", "a/notes.md", "b/book.md"):
        write(base, "knowledge/library/" + file, "# Excerpts\n" + "needle\n" * 100)
    assert kb_reindex.index_only(base) == 0
    groups = query(base, capsys, "list", "--sections", "--under", "knowledge/library")
    assert [json.loads(row) for row in groups.splitlines()] == [
        {"section": "knowledge/library/a", "pages": 2},
        {"section": "knowledge/library/b", "pages": 1},
    ]
    rows = query(base, capsys, "find", "needle", "--text").splitlines()
    assert len(rows) == 3 and "b/book.md" in rows[-1]
    result = query(base, capsys, "find", "needle", "--text", "--under",
                   "knowledge/library/a/book.md", "--skip", "98")
    assert [json.loads(row)["line"] for row in result.splitlines()] == [100, 101]

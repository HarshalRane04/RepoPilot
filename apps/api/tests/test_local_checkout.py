import subprocess
from pathlib import Path

import pytest

from scripts import repopilot


def run_git(root: Path, *args):
    return subprocess.run([
        "git", "-c", "user.name=Test", "-c", "user.email=local@example.test",
        "-c", "core.autocrlf=false", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args,
    ], check=True, capture_output=True, cwd=root).stdout.decode().strip()


def checkout(root: Path):
    for path in ("edit me.py", "copy.py", "skip.env", ".private.py"):
        (root / path).write_bytes(b"print(1)\r\n")
    run_git(root, "init", "--initial-branch=main")
    run_git(root, "add", ".")
    run_git(root, "commit", "-m", "base")


def test_checkout_reads_only_selected_blobs_in_one_batch(tmp_path, monkeypatch):
    checkout(tmp_path)
    (tmp_path / "new.py").write_bytes(b"untracked")
    (tmp_path / "edit me.py").write_bytes(b"print(2)\r\n")
    git = repopilot.git
    commands = []

    def track(*args, **kwargs):
        commands.append(args[1:])
        return git(*args, **kwargs)

    monkeypatch.setattr(repopilot, "git", track)
    payload = repopilot.prepare(tmp_path, review=True, include=[])
    assert [c for c in commands if "cat-file" in c] == [("cat-file", "--batch")]
    assert payload["files"] == [{"path": path, "content": "print(1)\r\n"} for path in ("copy.py", "edit me.py")]
    assert payload["proposal"]["files"] == [{"path": "edit me.py", "content": "print(2)\r\n"}]
    assert "trusted" not in payload


def test_cli_protects_excluded_and_unrepresentable_edits(tmp_path):
    checkout(tmp_path)
    (tmp_path / "skip.env").write_bytes(b"not for source control")
    with pytest.raises(ValueError, match="unsupported"):
        repopilot.prepare(tmp_path, review=True, include=[])
    (tmp_path / "copy.py").write_bytes(b"password = 'not-real'")
    with pytest.raises(ValueError, match="credentials"):
        repopilot.prepare(tmp_path, review=True, include=["*.py"])
    (tmp_path / "copy.py").unlink()
    with pytest.raises(ValueError, match="regular files"):
        repopilot.prepare(tmp_path, review=True, include=["*.py"])


@pytest.mark.parametrize("reply", [b"bad\n", b"123 blob 3\na", b"123 blob 3\nabc\njunk"])
def test_git_output_must_match_the_requested_object_and_length(monkeypatch, reply):
    monkeypatch.setattr(repopilot, "git", lambda *args, **kwargs: reply)
    with pytest.raises(ValueError):
        list(repopilot.blobs(Path("."), [("app.py", "123", 3)]))


def test_branch_review_uses_only_committed_files_from_merge_base_and_handles_a_new_test(tmp_path):
    checkout(tmp_path)
    shared = run_git(tmp_path, "rev-parse", "HEAD")
    run_git(tmp_path, "switch", "-c", "codex/bug")
    (tmp_path / "edit me.py").write_bytes(b"print(2)\r\n")
    (tmp_path / "test_new.py").write_text("assert True")
    run_git(tmp_path, "add", ".")
    run_git(tmp_path, "commit", "-m", "fix and new test")
    head = run_git(tmp_path, "rev-parse", "HEAD")
    run_git(tmp_path, "switch", "main")
    (tmp_path / "copy.py").write_text("unrelated")
    run_git(tmp_path, "commit", "-am", "unrelated change on main")
    (tmp_path / "edit me.py").write_text("uncommitted work")
    (tmp_path / "test_new.py").write_text("untracked work")
    files = repopilot.prepare(tmp_path, review=True, base="main", head="codex/bug", include=[])
    assert files["base_sha"] == shared and files["proposal"]["head_sha"] == head
    assert files["files"] == [{"path": name, "content": "print(1)\r\n"} for name in ("copy.py", "edit me.py")]
    assert files["proposal"]["files"] == [
        {"path": "edit me.py", "content": "print(2)\r\n"}, {"path": "test_new.py", "content": "assert True"},
    ]
    assert files["proposal"]["added_paths"] == ["test_new.py"]
    assert (tmp_path / "edit me.py").read_text() == "uncommitted work"
    assert (tmp_path / "test_new.py").read_text() == "untracked work"
    assert run_git(tmp_path, "branch", "--show-current") == "main"
    limited = repopilot.prepare(tmp_path, review=True, base="main", head=head, include=["edit me.py"])
    assert limited["proposal"]["excluded_changes"] == 1
    assert "added_paths" not in limited["proposal"]


def test_new_files_must_be_explicitly_included_or_tracked_and_regular(tmp_path):
    checkout(tmp_path)
    new = tmp_path / "new.py"
    new.write_bytes(b"assert True\n")
    with pytest.raises(ValueError, match="Untracked"):
        repopilot.prepare(tmp_path, review=True, include=[])
    run_git(tmp_path, "add", "new.py")
    assert repopilot.prepare(tmp_path, review=True, include=[])["proposal"]["added_paths"] == ["new.py"]
    new.unlink()
    new.symlink_to(tmp_path / "copy.py")
    with pytest.raises(ValueError, match="regular"):
        repopilot.prepare(tmp_path, review=True, include=[])


@pytest.mark.parametrize("ref", ["--help", "missing-branch", "HEAD\n", ""])
def test_branch_review_rejects_invalid_refs(tmp_path, ref):
    checkout(tmp_path)
    with pytest.raises(ValueError, match="local"):
        repopilot.prepare(tmp_path, review=True, base=ref, include=[])


def test_branch_review_rejects_deleted_files_without_reading_the_worktree(tmp_path):
    checkout(tmp_path)
    run_git(tmp_path, "rm", "copy.py")
    run_git(tmp_path, "commit", "-m", "delete")
    (tmp_path / "copy.py").write_text("not in branch")
    with pytest.raises(ValueError, match="regular"):
        repopilot.prepare(tmp_path, review=True, base="HEAD~", include=[])


def test_nested_checkout_reads_only_subfolder_and_keeps_git_root_paths(tmp_path):
    checkout(tmp_path)
    sub = tmp_path / "apps" / "ui [v1]"
    sub.mkdir(parents=True)
    (sub / "package.json").write_text('{"scripts":{"test":"node test.js"}}')
    (sub / "test.js").write_text("assert(false)")
    (tmp_path / "sibling.py").write_text("password = 'not-real'")
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages" / "pyproject.toml").write_text("[project]")
    run_git(tmp_path, "add", ".")
    run_git(tmp_path, "commit", "-m", "packages")
    (tmp_path / "sibling.py").write_text("password = 'changed'")
    (sub / "test.js").write_text("assert(true)")
    review = repopilot.prepare(sub, review=True, include=["*.js", "package.json"])
    assert review["name"] == "ui--v1"
    assert [f["path"] for f in review["files"]] == ["apps/ui [v1]/package.json", "apps/ui [v1]/test.js"]
    proposal = review["proposal"]
    assert proposal["excluded_changes"] == 1
    assert proposal["command"] == "npm test"
    assert proposal["files"] == [{"path": "apps/ui [v1]/test.js", "content": "assert(true)"}]


def test_nested_package_has_consistent_command_and_check_directory():
    from app.services.validation import project_directory

    paths = {"requirements.txt", "apps/ui/package.json", "apps/tools/pyproject.toml"}
    for edits, expected in [
        (["apps/ui/tests/card.test.ts"], ("npm test", "apps/ui")),
        (["apps/tools/test_cli.py", "apps/tools/src/x.py"], ("pytest", "apps/tools")),
        (["root.py"], ("pytest", ".")),
    ]:
        assert repopilot.checks_for(paths, edits) == ([expected[0]], expected[1])
        assert project_directory(edits, paths.__contains__) == expected[1]
    for edits in [["apps/ui/a.js", "apps/tools/b.py"], ["root.py", "apps/ui/a.js"]]:
        with pytest.raises(ValueError, match="multiple projects"):
            repopilot.checks_for(paths, edits)
        with pytest.raises(ValueError, match="multiple projects"):
            project_directory(edits, paths.__contains__)


def test_project_discovery_reads_metadata_only(tmp_path, monkeypatch, capsys):
    checkout(tmp_path)
    sub = tmp_path / "apps" / "ui"
    sub.mkdir(parents=True)
    (sub / "package.json").write_text("{}")
    (sub / "index.js").write_bytes(b"a" * 100001)
    run_git(tmp_path, "add", ".")
    run_git(tmp_path, "commit", "-m", "app")
    monkeypatch.setattr(repopilot, "blobs", lambda *args: pytest.fail("read file contents"))
    repopilot.list_projects(tmp_path)
    assert "apps/ui · 2 files · 100,003 bytes · package.json · narrow" in capsys.readouterr().out


def test_staged_export_reads_only_index_objects_even_when_working_copies_are_missing_or_dirty(tmp_path):
    checkout(tmp_path)
    (tmp_path / "copy.py").write_bytes(b"staged\r\n")
    (tmp_path / "test_new.py").write_bytes(b"test the staged version\n")
    run_git(tmp_path, "add", "copy.py", "test_new.py")
    (tmp_path / "copy.py").write_text("password = 'not-real'")
    (tmp_path / "test_new.py").unlink()
    (tmp_path / "edit me.py").unlink()
    (tmp_path / "other.py").write_bytes(b"\0")
    before = run_git(tmp_path, "status", "--porcelain=v1")
    change = repopilot.prepare(tmp_path, review=False, staged=True, include=[])["proposal"]
    assert change["checkout"] == "staged"
    assert "untracked_paths" not in change and "omitted_untracked" not in change and "head_sha" not in change
    assert change["files"] == [
        {"path": "copy.py", "content": "staged\r\n"}, {"path": "test_new.py", "content": "test the staged version\n"},
    ]
    assert change["added_paths"] == ["test_new.py"]
    assert before == run_git(tmp_path, "status", "--porcelain=v1")


def test_working_tree_counts_but_never_reads_unnamed_untracked_files(tmp_path):
    checkout(tmp_path)
    (tmp_path / "copy.py").write_text("cap = 5")
    run_git(tmp_path, "add", "copy.py")
    (tmp_path / "copy.py").write_text("cap = 4")
    (tmp_path / "other.py").write_bytes(b"\0")
    (tmp_path / ".gitignore").write_text("cache.py\n")
    (tmp_path / "cache.py").write_bytes(b"\0")
    (tmp_path / "credentials.py").write_bytes(b"\0")
    (tmp_path / "test upper.py").write_bytes(b"assert cap == 5\r\n")
    before = run_git(tmp_path, "status", "--porcelain=v1")
    base = repopilot.prepare(tmp_path, review=True, include=[])["proposal"]
    assert base["checkout"] == "worktree"
    assert base["omitted_untracked"] == 2
    assert base["files"] == [{"path": "copy.py", "content": "cap = 4"}]
    update = repopilot.prepare(tmp_path, review=True, include=[], with_untracked=["test upper.py"])["proposal"]
    assert update["files"] == base["files"] + [{"path": "test upper.py", "content": "assert cap == 5\r\n"}]
    assert update["omitted_untracked"] == 1
    assert update["untracked_paths"] == update["added_paths"] == ["test upper.py"]
    assert run_git(tmp_path, "status", "--porcelain=v1") == before


@pytest.mark.parametrize("name", [
    "copy.py", "../sibling.py", "/test.py", ".hidden.py", "secrets.py", "ignored.py", "link.py",
    "executable.py", "new*.py", "no-such-file.py", "build/out.py", "node_modules/main.js", "image.png",
])
def test_exact_untracked_selection_rejects_unsafe_or_missing_paths(tmp_path, name):
    checkout(tmp_path)
    (tmp_path / ".gitignore").write_text("ignored.py\n")
    for path in ("ignored.py", ".hidden.py", "secrets.py", "executable.py", "new.py", "image.png"):
        (tmp_path / path).write_text("data")
    (tmp_path / "executable.py").chmod(0o755)
    (tmp_path / "link.py").symlink_to(tmp_path / "new.py")
    with pytest.raises(ValueError):
        repopilot.prepare(tmp_path, review=True, include=[], with_untracked=[name])


def test_nested_untracked_paths_are_literal_relative_filtered_and_distinct(tmp_path):
    checkout(tmp_path)
    folder = tmp_path / "apps" / "api [2]"
    folder.mkdir(parents=True)
    (folder / "source.py").write_text("data")
    run_git(tmp_path, "add", ".")
    run_git(tmp_path, "commit", "-m", "nested")
    (tmp_path / "sibling.py").write_text("another project")
    (folder / "new test.py").write_text("assert True")
    (folder / "notes.md").write_text("outside selection")
    proposal = repopilot.prepare(folder, review=True, include=["*.py"], with_untracked=["new test.py"])["proposal"]
    assert proposal["files"] == [{"path": "apps/api [2]/new test.py", "content": "assert True"}]
    assert proposal["untracked_paths"] == ["apps/api [2]/new test.py"] and "omitted_untracked" not in proposal
    for names in [["new test.py", "new test.py"], ["sibling.py"], ["notes.md"], ["apps/api [2]/new test.py"]]:
        with pytest.raises(ValueError):
            repopilot.prepare(folder, review=True, include=["*.py"], with_untracked=names)


@pytest.mark.parametrize("options", [
    {"review": True, "staged": True}, {"review": False, "staged": True, "base": "main"},
    {"review": False, "with_untracked": ["test.py"]}, {"review": True, "base": "main", "with_untracked": ["test.py"]},
    {"review": False, "staged": True, "with_untracked": ["test.py"]},
])
def test_review_scope_flags_cannot_silently_override_one_another(tmp_path, options):
    with pytest.raises(ValueError, match="--(review|staged)"):
        repopilot.prepare(tmp_path, include=[], **options)


def test_exclude_wins_before_reading_sources_or_edits(tmp_path, capsys):
    checkout(tmp_path)
    folder = tmp_path / "pkg"
    folder.mkdir()
    (folder / "package.json").write_text("{}")
    (folder / "app.js").write_text("export default 1;")
    (folder / "lock.json").write_text("x" * 100_001)
    (folder / "other.js").write_text("token = placeholder")
    run_git(tmp_path, "add", ".")
    run_git(tmp_path, "commit", "-m", "package")
    repopilot.list_projects(folder)
    assert "lock.json (100,001 bytes)" in capsys.readouterr().out
    with pytest.raises(ValueError, match="pkg/lock.json.*--exclude"):
        repopilot.prepare(folder, include=[], review=False)
    (folder / "app.js").write_text("export default 2;")
    (folder / "other.js").write_text("token = changed")
    (folder / "extra.js").write_text("export default 3;")
    excluded = ["other.js", "lock.*", "extra.js"]
    result = repopilot.prepare(folder, review=True, include=["*"], exclude=excluded)
    assert [item["path"] for item in result["files"]] == ["pkg/app.js", "pkg/package.json"]
    assert result["proposal"]["excluded_changes"] == 1
    assert result["proposal"]["files"] == [{"path": "pkg/app.js", "content": "export default 2;"}]
    with pytest.raises(ValueError, match="matching your selection"):
        repopilot.prepare(folder, review=True, include=[], exclude=excluded, with_untracked=["extra.js"])


@pytest.mark.parametrize("marker", ["pytest.ini", "setup.cfg", "pytest.toml", "tox.ini", "go.mod"])
def test_project_boundaries_survive_export_index_and_capture(tmp_path, marker):
    from app.services.local_projects import validate_files
    from app.services.plan_contract import SourceFile
    from app.services.repo_indexer import RepositoryIndexer
    from app.services.source_types import PROJECT_FILES
    from app.services.validation import project_directory
    from app.services.workspace_evidence import workspace_snapshot

    assert repopilot.PROJECT_FILES == set(PROJECT_FILES)
    checkout(tmp_path)
    config = f"apps/parcels/{marker}"
    code = "apps/parcels/src/rates.go" if marker == "go.mod" else "apps/parcels/src/rates.py"
    (tmp_path / code).parent.mkdir(parents=True)
    (tmp_path / code).write_text("old\n")
    (tmp_path / config).write_text("settings\n")
    (tmp_path / "apps/parcels/database.ini").write_text("private\n")
    run_git(tmp_path, "add", "apps")
    run_git(tmp_path, "commit", "-m", "nested")
    (tmp_path / code).write_text("new\n")
    if marker == "go.mod":
        with pytest.raises(ValueError, match="No matching"):
            repopilot.prepare(tmp_path, review=True, include=[])
    warnings = []
    payload = repopilot.prepare(tmp_path, review=True, include=[], check="pytest" if marker == "go.mod" else None, warnings=warnings)
    if marker == "go.mod":
        assert any("no Go" in warning for warning in warnings)
    files = validate_files([SourceFile(**file) for file in payload["files"]])
    assert files[config] == "settings\n"
    assert "apps/parcels/database.ini" not in files
    assert project_directory([code], files.__contains__) == "apps/parcels"
    indexer = RepositoryIndexer()
    found = indexer._iter_indexable_files(tmp_path, max_files=100, max_file_bytes=100_000)
    assert (tmp_path / config) in found and (tmp_path / "apps/parcels/database.ini") not in found
    assert workspace_snapshot(tmp_path)[config]["content"] == files[config]


@pytest.mark.parametrize("name", ["pytest.ini.old", "dotenv.cfg", "database.ini", "backup.mod", "custom.ini", "PYTEST.INI"])
def test_manifest_exceptions_do_not_enable_general_configuration_files(name):
    from app.services.local_projects import validate_files
    from app.services.plan_contract import SourceFile

    assert not repopilot.supported(name)
    with pytest.raises(ValueError, match="supported"):
        validate_files([SourceFile(path=name, content="private\n")])


@pytest.mark.parametrize("name", ["retry.cjs", "retry.test.cjs", "cli.mts", "server.cts"])
def test_node_modules_supported_through_checkout_and_index(tmp_path, name):
    from app.services.local_projects import validate_files
    from app.services.plan_contract import SourceFile
    from app.services.repo_indexer import RepositoryIndexer

    body = "function retry() {}\n"
    (tmp_path / name).write_text(body)
    assert repopilot.supported(name)
    assert validate_files([SourceFile(path=name, content=body)]) == {name: body}
    indexer = RepositoryIndexer()
    assert indexer._language_counts([tmp_path / name]) == {"JavaScript" if name.endswith("js") else "TypeScript": 1}
    assert indexer._chunk_file(relative_path=name, text=body)[0].symbol_name == "retry"


def test_excluded_config_is_flagged_locally_but_its_name_and_contents_stay_out_of_the_export(tmp_path):
    from app.services.plan_contract import ProposedChange

    checkout(tmp_path)
    (tmp_path / "package.json").write_text("{}\n")
    pkg = tmp_path / "apps/parcels"
    pkg.mkdir(parents=True)
    (pkg / "rates.py").write_text("price = 5\n")
    (pkg / "pytest.ini").write_text("password = 'never-read-this-sentinel'\n")
    run_git(tmp_path, "add", ".")
    run_git(tmp_path, "commit", "-m", "two packages")
    (pkg / "rates.py").write_text("price = 0\n")
    warnings = []
    change = repopilot.prepare(tmp_path, review=True, include=["apps/parcels/*.py"], warnings=warnings)
    assert "apps/parcels/pytest.ini" in warnings[0] and "package.json" not in warnings[0]
    assert "pytest.ini" not in str(change) and "sentinel" not in str(change)
    assert ProposedChange(**change["proposal"]).origin() == {"checkout": "worktree", "omitted_manifests": 1}
    assert repopilot.missing_manifests({"a/src/test.py", "b/main.py", "a/pytest.toml"},
        {"a/pytest.ini", "a/setup.cfg", "a/pytest.toml", "pyproject.toml"}) == [
            "a/pytest.ini", "a/setup.cfg", "pyproject.toml",
        ]


def test_mixed_project_chooses_suites_by_changes_and_preserves_explicit_checks():
    from typing import get_args

    from app.services.plan_contract import ProposedChange, ReviewCommand
    from app.services.planning import PlanningService

    paths = {"package.json", "quote.py", "site.test.mjs"}
    assert set(repopilot.CHECKS) == set(get_args(ReviewCommand))
    assert repopilot.checks_for(paths, ["quote.py"]) == (["pytest"], ".")
    assert repopilot.checks_for(paths, ["site.test.mjs"]) == (["npm test"], ".")
    files = dict.fromkeys(paths, "")
    files["package.json"] = '{"scripts":{"test":"node --test"}}'
    commands = repopilot.review_checks(files, ["quote.py", "site.test.mjs"], None, [])
    assert commands == ["pytest", "npm test"]
    assert PlanningService()._commands_for_files(["site.test.mjs", "quote.py"]) == commands
    assert PlanningService()._commands_for_files(["lib.rs"]) == []
    warnings = []
    override = ["npm test", "npm run lint"]
    assert repopilot.review_checks(files, ["quote.py"], override, warnings) == override
    assert "Python" in warnings[0]
    assert len(warnings) == 2 and "Missing script 'lint'" in warnings[1]
    warnings.clear()
    repopilot.review_checks({"package.json": "null"}, ["main.ts"], None, warnings)
    assert "Cannot read scripts" in warnings[0]
    for invalid in [["pytest", "pytest"], ["python -m pytest", "pytest"], ["npm test", "other"],
                    ["pytest", "npm test", "npm run lint", "mypy ."]]:
        with pytest.raises(ValueError):
            repopilot.review_checks(files, ["quote.py"], invalid, [])
        with pytest.raises(ValueError):
            ProposedChange(title="Check quote", command=invalid[0], additional_commands=invalid[1:],
                           files=[{"path": "quote.py", "content": "pass"}])

import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

import rimeup as r
import rimeup_paths as paths


HDR = '---\nname: demo\nversion: "2026-08-01"\n...\n'


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("RIME_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    # Never contact the real input method in a menu test.
    monkeypatch.setattr(r.squirrel, "is_live_directory", lambda root: False)
    return tmp_path


def inputs(monkeypatch, *items):
    replies = iter(items)
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))


def put(root, name="test.dict.yaml", body=HDR + "词\tci\t1\n"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def test_menu_before_git_config_or_network(monkeypatch, capsys):
    monkeypatch.setattr(r, "fetch_upstream", lambda *args: pytest.fail("should be offline"))
    monkeypatch.setattr(r.shutil, "which", lambda _: pytest.fail("no git needed"))
    inputs(monkeypatch, "x", "0")
    assert r.main([]) == 0
    out = capsys.readouterr().out
    assert out.index("查看本机词库") < out.index("比对并更新词库") < out.index("检查并更新 rimeup")
    assert "管理 Rime 目录" in out and "请输入 0" in out
    assert not paths.config_path().exists()


@pytest.mark.parametrize("columns", [36, 80, 160])
def test_each_menu_and_reply_has_a_distinct_rule(home, monkeypatch, capsys, columns):
    put(home / "Library/Rime")
    monkeypatch.setenv("COLUMNS", str(columns))
    inputs(monkeypatch, "1", "4", "99", "0", "0")
    assert r.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    width = min(columns - 1, 96)
    menus = [i for i, line in enumerate(lines) if line.startswith("rimeup  ")]
    replies = [i for i, line in enumerate(lines)
               if line.startswith(("本机词库  ", "Rime 目录", "没有这个编号"))]
    assert len(menus) == 3 and len(replies) == 4
    assert all(lines[i - 1] == "━" * width for i in menus)
    assert all(lines[i - 1] == "─" * width for i in replies)
    assert r.main(["--local"]) == 0
    assert "─" not in capsys.readouterr().out


def test_offline_report_uses_physical_rows_and_no_cache(home, monkeypatch, capsys):
    root = home / "Library/Rime"
    put(root, body=HDR + "# note\n\na\ta\t1\na\ta\t2\n")
    put(root, "en_dicts/cn_en.txt", "# Rime table\np进数\tpjinshu\n")
    put(root, "opencc/emoji.txt", "虎鲸\t虎鲸 🫍\n")
    put(root, "custom_phrase.txt", "not managed")
    put(root, "demo.userdb/test", "not managed")
    before = sorted(root.rglob("*"))
    monkeypatch.setattr(r.shutil, "which", lambda _: None)
    monkeypatch.setattr(r, "_run", lambda *args: pytest.fail("unexpected subprocess"))
    inputs(monkeypatch, "1", "0")
    assert r.main([]) == 0
    out = capsys.readouterr().out
    assert "3 个文件，4 条记录" in out and "2026-08-01" in out
    assert "本机修改时间" in out and "custom_phrase" not in out
    assert sorted(root.rglob("*")) == before and not (home / ".cache").exists()
    assert r.main(["--local"]) == 0


def test_one_invalid_table_does_not_hide_other_counts(home, capsys):
    put(home)
    put(home, "bad.dict.yaml", HDR + "hello\th\tinvalid\n")
    assert r.main(["--local", "--rime-dir", str(home)]) == 1
    output = capsys.readouterr()
    assert "bad.dict.yaml" in output.err and "1 条记录" in output.out


def test_change_directories_persist_and_forget_without_deleting(home, monkeypatch, capsys):
    first, second = home / "one", home / "目录 two"
    a = put(first, "one.dict.yaml")
    b = put(second, "two.dict.yaml")
    inputs(monkeypatch, "4", "99", "missing", "+", "~/one", "4", '"~/目录 two"', "1", "0")
    assert r.main([]) == 0
    assert paths.saved_paths() == [str(second), str(first)]
    assert "two.dict.yaml" in capsys.readouterr().out
    assert paths.default_path() == str(second)
    inputs(monkeypatch, "4", "2", "4", "-", "2", "0", "0")
    assert r.main([]) == 0
    assert paths.saved_paths() == [str(first)]
    assert a.is_file() and b.is_file()
    assert paths._typed_path(r"~/目录\ two") == str(second)


def test_bad_directory_cannot_replace_preference(home, monkeypatch):
    saved, empty = home / "saved", home / "empty"
    put(saved)
    empty.mkdir()
    inputs(monkeypatch, "4", str(saved), "4", str(empty), "0", "0")
    assert r.main([]) == 0
    assert paths.default_path() == str(saved)
    saved.rename(home / "renamed")
    # Do not silently fall back to a different Rime installation.
    assert r.main(["--local"]) == 2
    inputs(monkeypatch, "4", str(home / "renamed"), "0")
    assert r.main([]) == 0
    assert paths.default_path() == str(home / "renamed")


def test_cli_directory_beats_environment_beats_saved(home, monkeypatch, capsys):
    config = home / "my config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    saved, env, explicit = [home / d for d in ("saved", "env", "explicit")]
    for root in (saved, env, explicit):
        put(root, f"{root.name}.dict.yaml")
    inputs(monkeypatch, "4", str(saved), "0")
    r.main([])
    assert (config / "rimeup/config.json").is_file()
    monkeypatch.setenv("RIME_DIR", str(env))
    assert r.main(["--local"]) == 0
    assert "env.dict.yaml" in capsys.readouterr().out
    assert r.main(["--local", "--rime-dir", str(explicit)]) == 0
    assert "explicit.dict.yaml" in capsys.readouterr().out
    assert paths.saved_paths() == [str(saved)]


def test_self_update_can_run_without_rime_and_exits_after_switch(monkeypatch):
    update = Mock(return_value=10)
    monkeypatch.setattr(r.rimeup_update, "run", update)
    inputs(monkeypatch, "3")
    assert r.main([]) == 0
    update.assert_called_once_with(r._release())
    assert r.main(["--self-update", "--check"]) == 0
    update.assert_called_with(r._release(), check_only=True)


def menu_repo(home, monkeypatch):
    local, up = home / "local", home / "up"
    put(local)
    put(up, body=HDR + "词\tci\t2\n新增\txin zeng\t1\n")
    monkeypatch.setattr(r, "fetch_upstream", lambda *args: (str(up), None))
    return local, up


@pytest.mark.parametrize("replies", [("0",), ("",), ("2", "y")])
def test_compare_and_cancel_before_writes(home, monkeypatch, capsys, replies):
    root, up = menu_repo(home, monkeypatch)
    inputs(monkeypatch, "2", *replies, "0")
    assert r.main(["--rime-dir", str(root)]) == 0
    out = capsys.readouterr().out
    assert "本机词条" in out and "上游词条" in out and "+1" in out
    assert out.index("有更新") < out.index("增量合并")
    assert not (root / ".rimeup.lock").exists()
    assert not Path(r._baseline_default(str(root), r.UPSTREAM_REPO)).exists()
    assert (root / "test.dict.yaml").read_text() != (up / "test.dict.yaml").read_text()


def test_menu_per_directory_baselines_and_incremental_update(home, monkeypatch):
    root, up = menu_repo(home, monkeypatch)
    other = home / "other"
    put(other, body=(up / "test.dict.yaml").read_text())
    first, second = [Path(r._baseline_default(str(p), r.UPSTREAM_REPO)) for p in (root, other)]
    put(first)
    put(root, body=HDR + "词\tci\t9\n")
    inputs(monkeypatch, "2", "1", "4", str(other), "2", "y", "0")
    assert r.main(["--rime-dir", str(root)]) == 0
    assert (root / "test.dict.yaml").read_text() == HDR + "词\tci\t9\n新增\txin zeng\t1\n"
    assert (first / "test.dict.yaml").read_bytes() == (second / "test.dict.yaml").read_bytes()
    assert first != second
    for directory, baseline in [(root, first), (other, second)]:
        assert json.loads((baseline / ".rimeup-source.json").read_text())["rime_dir"] == str(directory)


def test_commit_dates_follow_each_file_and_cache_the_pinned_commit(home, monkeypatch):
    repo = home / "up"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                              check=True, text=True).stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Local Test")
    git("config", "user.email", "test@example.org")
    git("config", "commit.gpgsign", "false")
    names = ["one.dict.yaml", "two.dict.yaml"]
    for n, name in enumerate(names):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"2026-01-0{n+1}T00:00:00+0000")
        put(repo, name)
        git("add", name)
        git("commit", "-qm", name)
    head = {"sha": git("rev-parse", "HEAD")}
    dates = r._commit_dates(str(repo), repo, head, names)
    assert dates[names[1]] - dates[names[0]] == 86400
    monkeypatch.setattr(r, "_run", lambda *args: pytest.fail("cached dates should not need git"))
    assert r._commit_dates(str(repo), repo, head, names) == dates
    assert r._commit_dates(str(repo), repo, {"sha": "?"}, names) == {}


def test_narrow_comparison_keeps_counts_and_dates():
    row = dict(name="cn_dicts/base.dict.yaml", local_ver="old", up_ver="new", status="有更新",
               local_time=1700000000, up_time=1750000000, local_count=1000, up_count=1010, n_new=10, n_local=0)
    for width in (40, 80, 150):
        output = r.render_table([row], None, width=width)
        assert all(token in output for token in ("1,000", "1,010", "2023-", "2025-", "有更新"))


def test_edits_while_choosing_cannot_be_overwritten(home, monkeypatch, capsys):
    root, up = menu_repo(home, monkeypatch)
    items = iter(["2", "2", "OVERWRITE", "0"])

    def reply(prompt):
        value = next(items)
        if value == "OVERWRITE":
            put(root, body=HDR + "保留\tbao liu\t10\n")
        return value

    monkeypatch.setattr("builtins.input", reply)
    assert r.main(["--rime-dir", str(root)]) == 0
    assert "保留" in (root / "test.dict.yaml").read_text()
    assert "重新比对" in capsys.readouterr().err


def test_local_imports_explain_empty_parent_without_double_counting(home, capsys):
    put(home, "root.dict.yaml", HDR.replace("...", "import_tables: [child, extra]\n..."))
    put(home, "child.dict.yaml", HDR.replace("...", "import_tables: [extra]\n...") + "词\tci\n")
    put(home, "extra.dict.yaml")
    assert r.main(["--local", "--rime-dir", str(home)]) == 0
    out = capsys.readouterr().out
    assert "3 个文件，2 条记录" in out
    assert "root.dict.yaml  含 2 个引用表，共 2 条" in out

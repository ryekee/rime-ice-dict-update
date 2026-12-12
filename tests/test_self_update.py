import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

import rimeup_update as u


def git(directory, *args):
    return subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True, text=True).stdout.strip()


def mock_latest(monkeypatch, url):
    response = MagicMock()
    response.__enter__.return_value.geturl.return_value = url
    monkeypatch.setattr(u, "urlopen", MagicMock(return_value=response))


@pytest.fixture
def repository(tmp_path, monkeypatch):
    directory = tmp_path / "repo"
    directory.mkdir()
    git(directory, "init", "-q")
    git(directory, "config", "user.name", "Test")
    git(directory, "config", "user.email", "test@example.org")
    git(directory, "config", "commit.gpgsign", "false")
    (directory / "pyproject.toml").write_text('[project]\nname = "rime-ice-dict-update"\nversion = "2.0.0"\n')
    git(directory, "add", "pyproject.toml")
    git(directory, "commit", "-qm", "first")
    git(directory, "tag", "-a", "v2.0.0", "-m", "Release")
    mock_latest(monkeypatch, u.PROJECT + "/releases/tag/v2.0.0")
    return directory


def test_fetch_reads_commit_without_checkout(repository, tmp_path):
    target = tmp_path / "clone"
    commit, version = u._fetch(repository.as_uri(), target)
    assert commit == git(repository, "rev-parse", "HEAD")
    assert version == "2.0.0"
    assert not (target / "pyproject.toml").exists()
    request = u.urlopen.call_args.args[0]
    assert request.full_url == u.PROJECT + "/releases/latest"
    assert request.get_method() == "HEAD"


def test_release_precedes_newer_branch_and_similarly_named_branch(repository, tmp_path):
    released = git(repository, "rev-parse", "HEAD")
    (repository / "pyproject.toml").write_text('[project]\nname = "rime-ice-dict-update"\nversion = "3.0.0"\n')
    git(repository, "commit", "-am", "unreleased work")
    git(repository, "branch", "v2.0.0")
    git(repository, "tag", "v3.0.0")
    assert u._fetch(repository.as_uri(), tmp_path / "clone") == (released, "2.0.0")


@pytest.mark.parametrize("url", [
    u.PROJECT + "/releases",
    u.PROJECT + "/releases/tag/v2.0.0-rc.1",
    u.PROJECT + "/releases/tag/v2.0.0/extra",
    "https://github.com/another/project/releases/tag/v2.0.0",
])
def test_invalid_release_never_fetches_a_branch(monkeypatch, tmp_path, url):
    mock_latest(monkeypatch, url)
    monkeypatch.setattr(u, "_run", lambda *args: pytest.fail("must not fetch"))
    with pytest.raises(u.UpdateError):
        u._fetch(u.REPOSITORY, tmp_path / "clone")


def test_release_unavailable_does_not_install(monkeypatch, capsys):
    monkeypatch.setattr(u, "urlopen", MagicMock(side_effect=TimeoutError("timeout")))
    monkeypatch.setattr(u, "_run", lambda *args: pytest.fail("must not fetch"))
    assert u.run("1.0.0") == 1
    assert "无法获取" in capsys.readouterr().err


def test_tag_version_must_match_package(repository, tmp_path, monkeypatch):
    git(repository, "tag", "v2.0.1")
    mock_latest(monkeypatch, u.PROJECT + "/releases/tag/v2.0.1")
    with pytest.raises(u.UpdateError, match="不一致"):
        u._fetch(repository.as_uri(), tmp_path / "clone")


@pytest.mark.parametrize("current,remote,message", [
    ("2.0.0", "2.0.0", "已是最新"),
    ("3.0.0", "2.0.0", "比上游新"),
])
def test_same_or_older_remote_never_installs(monkeypatch, capsys, current, remote, message):
    monkeypatch.setattr(u, "_fetch", lambda *args: ("a" * 40, remote))
    monkeypatch.setattr(u, "_install", lambda *args: pytest.fail("must not install"))
    assert u.run(current) == 0
    assert message in capsys.readouterr().out


def test_check_and_cancel_do_not_install(monkeypatch, tmp_path):
    monkeypatch.setattr(u, "_fetch", lambda *args: ("a" * 40, "2.0.0"))
    monkeypatch.setattr(u, "_install", lambda *args: pytest.fail("must not install"))
    monkeypatch.setattr(u, "_managed_installation", lambda: (tmp_path / "rimeup", tmp_path, tmp_path / "old"))
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert u.run("1.0.0", check_only=True) == 0
    assert u.run("1.0.0") == 0


def test_unmanaged_installation_prints_pinned_commands(monkeypatch, capsys):
    monkeypatch.setattr(u, "_fetch", lambda *args: ("a" * 40, "2.0.0"))
    monkeypatch.setattr(u, "_managed_installation", lambda: None)
    assert u.run("1.0.0") == 0
    assert "@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" in capsys.readouterr().out


@pytest.mark.parametrize("version", ["v2.0.0", "2.0", "2.0.0rc1", "2.0.0;rm"])
def test_rejects_invalid_versions(version):
    with pytest.raises(u.UpdateError):
        u._version(version)


def test_only_managed_symlink_is_accepted(monkeypatch, tmp_path):
    home = tmp_path / "home"
    root = home / ".local/share/rimeup"
    prefix = root / "venv-1.0.0"
    entry = home / ".local/bin/rimeup"
    entry.parent.mkdir(parents=True)
    (prefix / "bin").mkdir(parents=True)
    (prefix / "pyvenv.cfg").write_text("home = /python\n")
    entry.symlink_to(prefix / "bin/rimeup")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    assert u._managed_installation() == (entry, root, prefix)
    entry.unlink()
    entry.symlink_to(home / "elsewhere/bin/rimeup")
    assert u._managed_installation() is None


def test_uses_stable_python_link_outside_old_venv(monkeypatch, tmp_path):
    prefix = tmp_path / "venv"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin/python").symlink_to("python3.14")
    stable = tmp_path / "opt/python3.14"
    stable.parent.mkdir()
    stable.symlink_to(tmp_path / "Cellar/python3.14")
    (prefix / "bin/python3.14").symlink_to(stable)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "executable", str(prefix / "bin/python"))
    assert u._base_python() == str(stable)


def test_successful_switch_and_failed_install_keep_old_entry(monkeypatch, tmp_path):
    home = tmp_path / "home"
    root = home / ".local/share/rimeup"
    prefix = root / "venv-1.0.0"
    entry = home / ".local/bin/rimeup"
    entry.parent.mkdir(parents=True)
    (prefix / "bin").mkdir(parents=True)
    (prefix / "pyvenv.cfg").write_text("home = /python\n")
    old = prefix / "bin/rimeup"
    old.write_text("old")
    entry.symlink_to(old)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(u, "_base_python", lambda: "/python")
    commit = "a" * 40
    monkeypatch.setattr(u, "_fetch", lambda *args: (commit, "2.0.0"))
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    failure = [True]

    def run(command, **kwargs):
        if "checkout" in command:
            return ""
        if "rev-parse" in command:
            return commit
        if "-m" in command and "venv" in command:
            environment = Path(command[-1])
            (environment / "bin").mkdir()
            (environment / "bin/rimeup").write_text("new")
        if "install" in command and failure[0]:
            raise u.UpdateError("simulated failure")
        if "--version" in command:
            return "rimeup 2.0.0"
        return ""

    monkeypatch.setattr(u, "_run", run)
    assert u.run("1.0.0") == 1
    assert entry.resolve() == old
    assert not list(root.glob("venv-2.0.0-*"))
    failure[0] = False
    assert u.run("1.0.0") == 10
    assert entry.resolve().read_text() == "new"
    assert old.read_text() == "old"


def test_source_commit_fixed_even_if_repo_advances(repository, tmp_path, monkeypatch):
    target = tmp_path / "source"
    original, version = u._fetch(repository.as_uri(), target)
    (repository / "pyproject.toml").write_text('[project]\nversion = "3.0.0"\n')
    git(repository, "add", "pyproject.toml")
    git(repository, "commit", "-qm", "second")
    git(target, "checkout", "--quiet", "--detach", original)
    assert 'version = "2.0.0"' in (target / "pyproject.toml").read_text()
    assert version == "2.0.0"


def test_unrelated_package_is_rejected(repository, tmp_path, monkeypatch):
    (repository / "pyproject.toml").write_text('[project]\nname = "another"\nversion = "9.0.0"\n')
    git(repository, "commit", "-am", "unrelated package")
    git(repository, "tag", "v9.0.0")
    mock_latest(monkeypatch, u.PROJECT + "/releases/tag/v9.0.0")
    with pytest.raises(u.UpdateError, match="名称"):
        u._fetch(repository.as_uri(), tmp_path / "other-package")

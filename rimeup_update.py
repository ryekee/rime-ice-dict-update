"""Update an isolated rimeup installation from the latest official release."""

from http.client import HTTPException
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen

from rimeup_ui import divider


PROJECT = "https://github.com/ryekee/rime-ice-dict-update"
REPOSITORY = PROJECT + ".git"
PACKAGE = "rime-ice-dict-update"
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")


class UpdateError(Exception):
    pass


def _version(value):
    match = VERSION.fullmatch(value)
    if not match:
        raise UpdateError(f"无法比较版本：{value}。仅支持正式版 x.y.z")
    return tuple(map(int, match.groups()))


def _run(command, **kwargs):
    try:
        return subprocess.run(command, check=True, text=True, capture_output=True, timeout=180, **kwargs).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise UpdateError(f"工具更新失败：{detail.strip()}") from exc


def _latest_tag():
    # GitHub redirects /latest to the published release. Avoid the anonymous API quota.
    releases = PROJECT + "/releases"
    try:
        with urlopen(Request(releases + "/latest", method="HEAD"), timeout=15) as response:
            url = response.geturl()
    except (OSError, HTTPException) as exc:
        raise UpdateError(f"无法获取 rimeup 正式版信息：{exc}") from exc
    if url == releases:
        raise UpdateError("rimeup 暂无正式发布版本")
    prefix = releases + "/tag/"
    if not url.startswith(prefix + "v"):
        raise UpdateError("无法确认 rimeup 的正式版标签")
    tag = url[len(prefix):]
    _version(tag[1:])
    return tag


def _fetch(repository, directory):
    tag = _latest_tag()
    # Fetch the tag explicitly, even if a branch has the same name.
    _run(["git", "init", "--quiet", str(directory)])
    _run(["git", "-C", str(directory), "fetch", "--quiet", "--depth", "1", "--no-tags",
          repository, f"refs/tags/{tag}"])
    commit = _run(["git", "-C", str(directory), "rev-parse", "FETCH_HEAD^{commit}"])
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise UpdateError("无法验证上游提交")
    metadata = _run(["git", "-C", str(directory), "show", f"{commit}:pyproject.toml"])
    project = re.search(r"(?ms)^\[project\]\s*\n(.*?)(?=^\[|\Z)", metadata)
    if not project or re.findall(r'(?m)^name\s*=\s*"([^"]+)"\s*$', project.group(1)) != [PACKAGE]:
        raise UpdateError("上游项目名称缺失或与 rimeup 不符")
    values = re.findall(r'(?m)^version\s*=\s*"([^"]+)"\s*$', project.group(1))
    if len(values) != 1:
        raise UpdateError("上游项目版本缺失或重复")
    if f"v{values[0]}" != tag:
        raise UpdateError(f"正式版标签 {tag} 与项目版本 {values[0]} 不一致")
    return commit, values[0]


def _managed_installation():
    """Recognize only our separate managed environments and their exact entrypoint."""
    home = Path.home()
    entry = home / ".local/bin/rimeup"
    root = home / ".local/share/rimeup"
    if not entry.is_symlink():
        return None
    destination = Path(os.path.abspath(os.path.join(entry.parent, os.readlink(entry))))
    prefix = Path(os.path.abspath(sys.prefix))
    if (destination != prefix / "bin/rimeup" or prefix.parent != root
            or not prefix.name.startswith("venv-") or not (prefix / "pyvenv.cfg").is_file()):
        return None
    return entry, root, prefix


def _base_python():
    # venv Python points to a stable Homebrew opt path; resolving all symlinks
    # would turn it into a versioned Cellar path removed on Homebrew upgrades.
    prefix = Path(os.path.abspath(sys.prefix))
    executable = Path(os.path.abspath(sys.executable))
    visited = set()
    while executable not in visited:
        visited.add(executable)
        if executable.is_symlink():
            target = os.readlink(executable)
            executable = Path(os.path.abspath(os.path.join(executable.parent, target)))
            if os.path.commonpath([str(executable), str(prefix)]) != str(prefix):
                return str(executable)
        else:
            break
    candidate = getattr(sys, "_base_executable", None)
    if (candidate and Path(candidate).is_file()
            and os.path.commonpath([os.path.abspath(candidate), str(prefix)]) != str(prefix)):
        return candidate
    raise UpdateError("无法定位用于创建新环境的 Python")


def _install(directory, commit, remote_version, entry, root):
    python = _base_python()
    # Reserve a unique path. Existing environments are never overwritten.
    environment = Path(tempfile.mkdtemp(prefix=f"venv-{remote_version}-", dir=root))
    switched = False
    try:
        _run(["git", "-C", str(directory), "checkout", "--quiet", "--detach", commit])
        if _run(["git", "-C", str(directory), "rev-parse", "HEAD"]) != commit:
            raise UpdateError("安装源码的提交与检查结果不一致")
        _run([python, "-m", "venv", str(environment)])
        new_python = str(environment / "bin/python")
        _run([new_python, "-m", "pip", "install", "--disable-pip-version-check", str(directory)])
        _run([new_python, "-m", "pip", "check"])
        command = environment / "bin/rimeup"
        if _run([str(command), "--version"], cwd=directory.parent) != f"rimeup {remote_version}":
            raise UpdateError("新版本验证失败")
        _run([new_python, "-c", "import rimeup"], cwd=directory.parent)
        # Switch atomically, only if the entry still points to the environment
        # that initiated this update.
        managed = _managed_installation()
        if managed is None or managed[0] != entry:
            raise UpdateError("更新期间命令入口发生变化")
        fd, link_name = tempfile.mkstemp(prefix=".rimeup-link-", dir=entry.parent)
        os.close(fd)
        os.unlink(link_name)
        try:
            os.symlink(str(command), link_name)
            os.replace(link_name, entry)
            switched = True
        finally:
            if os.path.lexists(link_name):
                os.unlink(link_name)
    finally:
        if not switched:
            shutil.rmtree(environment)
    print(f"已更新到 {remote_version}，请重新运行 rimeup。")


def run(current_version, *, check_only=False):
    """Return 10 after a successful replacement; 0 when no replacement occurs."""
    try:
        current = _version(current_version)
        with tempfile.TemporaryDirectory(prefix="rimeup-self-update-") as directory:
            source = Path(directory) / "source"
            print("正在检查 rimeup 官方更新…", flush=True)
            commit, remote_version = _fetch(REPOSITORY, source)
            remote = _version(remote_version)
            print(f"当前版本 {current_version}  正式版 {remote_version}  提交 {commit[:12]}")
            if remote <= current:
                print("当前版本已是最新。" if remote == current else "当前版本比上游新，保留当前版本。")
                return 0
            if check_only:
                print("发现新版本。")
                return 0
            managed = _managed_installation()
            if managed is None:
                print("当前安装由其他工具管理，请使用原安装工具更新。")
                print(f"pipx：pipx install --force 'git+{REPOSITORY}@{commit}'")
                print(f"虚拟环境：python -m pip install --upgrade 'git+{REPOSITORY}@{commit}'")
                return 0
            choice = input("安装这个版本？[y/N] ").strip().lower()
            divider()
            if choice != "y":
                print("已取消。")
                return 0
            print(f"正在安装并验证 rimeup {remote_version}…", flush=True)
            _install(source, commit, remote_version, managed[0], managed[1])
            return 10
    except (UpdateError, OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

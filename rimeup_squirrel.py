"""Wait for the running Squirrel instance to finish its asynchronous reload."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import yaml


BINARY = Path("/Library/Input Methods/Squirrel.app/Contents/MacOS/Squirrel")
LOG = Path(tempfile.gettempdir()) / "rime.squirrel" / "rime.squirrel.INFO"


class DeploymentError(Exception):
    pass


class DeploymentPending(DeploymentError):
    """The worker may still be reading dictionaries, so don't roll back yet."""


def is_live_directory(root):
    return sys.platform == "darwin" and Path(root).resolve() == (Path.home() / "Library/Rime").resolve()


def preflight(root):
    if not is_live_directory(root):
        raise DeploymentError("只能为本机 ~/Library/Rime 触发鼠须管部署")
    if not os.access(BINARY, os.X_OK) or not os.access(LOG, os.R_OK):
        raise DeploymentError("未找到鼠须管或当前部署日志。请先启用鼠须管，或用 --no-deploy 仅更新文件")
    if not (Path(root) / "user.yaml").is_file():
        raise DeploymentError("缺少 user.yaml，无法验证鼠须管部署")


def _completed(log):
    # Ignore previous sessions and unrelated maintenance jobs.
    if "updating workspace." not in log:
        return None
    workspace = log.rsplit("updating workspace.", 1)[1]
    tasks = re.search(r"(\d+) tasks ran: (\d+) success, (\d+) failure", workspace)
    if not tasks:
        return None
    schemas = re.search(r"finished updating schemas: (\d+) success, (\d+) failure", workspace)
    total, passed, failed = map(int, tasks.groups())
    if not total or failed or passed != total or not schemas or not int(schemas[1]) or int(schemas[2]):
        raise DeploymentError("鼠须管部署失败，请检查当前 rime.squirrel.INFO 日志")
    tables = set(re.findall(r"dictionary '([^']+)' is ready\.", workspace))
    return int(schemas[1]), total, tables


def _verify_build(root, previous_mtime, tables):
    if (root / "user.yaml").stat().st_mtime_ns == previous_mtime:
        raise DeploymentError("部署后 user.yaml 的构建记录未更新")
    build = root / "build"
    try:
        config = yaml.safe_load((build / "default.yaml").read_text(encoding="utf-8"))
        schemas = [item["schema"] for item in config["schema_list"]]
    except (yaml.YAMLError, KeyError, TypeError) as exc:
        raise DeploymentError("无法读取部署后的方案列表") from exc
    if not schemas or not tables:
        raise DeploymentError("没有已部署的方案或已就绪的词典")
    files = [build / f"{name}.schema.yaml" for name in schemas]
    files.extend(build / f"{name}.table.bin" for name in tables)
    for path in files:
        if not path.is_file() or not path.stat().st_size:
            raise DeploymentError(f"部署产物缺失或为空：{path.name}")


def deploy(root, timeout=180):
    preflight(root)
    root = Path(root)
    previous_mtime = (root / "user.yaml").stat().st_mtime_ns
    before = LOG.stat()
    print("正在重新部署鼠须管…", flush=True)
    try:
        subprocess.run([str(BINARY), "--reload"], check=True, timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise DeploymentPending("鼠须管未及时响应") from exc
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with LOG.open("rb") as stream:
                current = os.fstat(stream.fileno())
                if current.st_ino == before.st_ino and current.st_size >= before.st_size:
                    stream.seek(before.st_size)
                result = _completed(stream.read().decode("utf-8", errors="replace"))
        except OSError:
            result = None  # The active log may be rotating.
        if result:
            schemas, tasks, tables = result
            _verify_build(root, previous_mtime, tables)
            print(f"部署验证通过，{schemas} 个方案、{tasks} 项任务成功，词典已就绪：{', '.join(sorted(tables))}")
            return
        time.sleep(0.5)
    raise DeploymentPending("等待鼠须管部署结果超时")

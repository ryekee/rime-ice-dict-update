"""Directory preferences. Choosing a directory never moves or deletes Rime data."""
import json
import os
from pathlib import Path
import shlex
import sys

from rimeup_ui import divider


def config_path():
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "rimeup" / "config.json"


def normalize(path):
    return os.path.realpath(os.path.expanduser(path))


def known_paths():
    locations = ["~/Library/Rime", "~/.config/ibus/rime", "~/.local/share/fcitx5/rime", "~/.config/fcitx/rime"]
    if sys.platform != "darwin":
        locations.append(locations.pop(0))
    return [normalize(p) for p in locations]


def saved_paths():
    path = config_path()
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    paths = data.get("directories") if isinstance(data, dict) else None
    if not isinstance(paths, list) or any(not isinstance(p, str) or not os.path.isabs(p) for p in paths):
        raise ValueError(f"目录配置无效，请检查 {path}")
    return list(dict.fromkeys(normalize(p) for p in paths))


def default_path():
    if os.environ.get("RIME_DIR"):
        return normalize(os.environ["RIME_DIR"])
    saved = saved_paths()
    if saved:
        return saved[0]
    known = known_paths()
    return next((path for path in known if os.path.isdir(path)), known[0])


def _typed_path(raw):
    raw = raw.strip()
    if raw.startswith(("'", '"')) or "\\ " in raw:
        parts = shlex.split(raw)
        if len(parts) == 1:
            raw = parts[0]
    if not raw:
        raise ValueError("请输入目录路径")
    return normalize(raw)


def choose(current, save, find_files):
    saved = saved_paths()
    locations = [p for p in known_paths() if os.path.isdir(p)]

    def persist(paths):
        save(str(config_path()), json.dumps({"directories": paths}, indent=2, ensure_ascii=False) + "\n")

    while True:
        options = list(dict.fromkeys([current, *saved, *locations]))
        divider()
        print("Rime 目录")
        for index, path in enumerate(options, 1):
            label = "  当前" if path == current else ""
            if not os.path.isdir(path):
                label += "  不可用"
            print(f"  {index}  {path}{label}")
        forget = "    -  移除记录" if saved else ""
        print(f"  +  输入其他目录{forget}    0  返回")
        raw = input("选择编号或粘贴路径 › ").strip()
        if raw.lower() in ("", "0", "q"):
            return current
        divider()
        if raw == "-" and saved:
            choice = input("要移除的编号（仅移除记录，保留文件）› ").strip()
            if not choice.isdecimal() or not 1 <= int(choice) <= len(options):
                continue
            removed = options[int(choice) - 1]
            if removed not in saved:
                print("此目录由系统路径自动识别，没有已保存的记录。")
                continue
            saved.remove(removed)
            persist(saved)
            if removed == current:
                current = default_path()
            print(f"已移除记录  {removed}")
            continue
        if raw == "+":
            raw = input("Rime 目录路径 › ").strip()
            if not raw:
                continue
        try:
            if raw.isdecimal():
                if not 1 <= int(raw) <= len(options):
                    print("没有这个编号。")
                    continue
                path = options[int(raw) - 1]
            else:
                path = _typed_path(raw)
            if not os.path.isdir(path):
                print(f"目录不存在或不可用  {path}")
                continue
            if not (find_files(path) or any(Path(path).glob("*.schema.yaml"))
                    or any((Path(path) / name).is_file() for name in ("default.yaml", "installation.yaml"))):
                print("未发现 Rime 方案或词库，请选择配置根目录。")
                continue
        except (ValueError, OSError) as exc:
            print(f"目录不可用  {exc}")
            continue
        paths = list(dict.fromkeys([path, *saved]))
        persist(paths)
        print(f"已选择并保存  {path}")
        if os.environ.get("RIME_DIR") and normalize(os.environ["RIME_DIR"]) != path:
            print("下次启动时，环境变量 RIME_DIR 仍会优先于此选择。")
        return path

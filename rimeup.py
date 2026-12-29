#!/usr/bin/env python3
#
# rimeup — update Rime dictionaries from the iDvel/rime-ice upstream.
# Copyright (C) 2026 Ryekee
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""rimeup — update Rime dictionaries from the iDvel/rime-ice upstream."""
from collections import namedtuple
import os
import hashlib
import tempfile
import shutil
import subprocess
import argparse
import sys
import datetime
import json
import re
import stat
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import yaml
import rimeup_squirrel as squirrel
import rimeup_update
import rimeup_paths
from rimeup_ui import display_width, divider, render_local, render_table

Entry = namedtuple("Entry", ["text", "code", "weight"])
ParsedDict = namedtuple("ParsedDict", ["header", "meta", "entries"])
TextTable = namedtuple("TextTable", ["header", "directives", "rows"])

# Generated runtime data only. Never glob user phrases or OpenCC configuration.
MIXED_TABLES = {
    f"en_dicts/cn_en{suffix}.txt"
    for suffix in ("", "_abc", "_double_pinyin", "_flypy", "_jiajia", "_mspy", "_sogou", "_ziguang")
}
TEXT_TABLES = MIXED_TABLES | {"opencc/emoji.txt", "opencc/others.txt"}

# M9: module constant for the local-only section marker used in merge output
LOCAL_ENTRIES_MARKER = "# === rimeup 保留的本地词条 ==="


class UpdateError(Exception):
    pass


class ParseError(UpdateError):
    pass


class MissingBaselineError(UpdateError):
    pass


DEFAULT_COLUMNS = ("text", "code", "weight")


class _HeaderLoader(yaml.SafeLoader):
    """Reject duplicate YAML keys instead of silently discarding settings."""


def _unique_mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise ParseError("词典头部存在重复或无效的键")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_HeaderLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def _columns(meta):
    columns = meta.get("columns", list(DEFAULT_COLUMNS))
    if (not isinstance(columns, list) or not columns
            or any(c not in DEFAULT_COLUMNS for c in columns)
            or len(set(columns)) != len(columns) or "text" not in columns):
        raise ParseError("不支持的 columns：仅支持 text、code、weight，且必须包含 text")
    return tuple(columns)


def entry_key(e):
    return (e.text, e.code)


def render_entry(e, columns=DEFAULT_COLUMNS):
    values = e._asdict()
    for field in ("code", "weight"):
        if field not in columns and values[field] is not None:
            raise ParseError(f"输出 columns 缺少 {field}，不能丢弃已有数据")
    return "\t".join(values[field] or "" for field in columns).rstrip("\t")


def parse_dict(text):
    # C1: normalize CRLF and bare CR to LF before any processing
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    lines = text.split("\n")
    term = None
    for i, line in enumerate(lines):
        if line.strip() == "...":
            term = i
            break
    if term is None:
        raise ParseError("missing metadata terminator '...'")

    header = "\n".join(lines[: term + 1]) + "\n"

    try:
        meta = yaml.load(header, Loader=_HeaderLoader)
    except yaml.YAMLError as exc:
        raise ParseError(f"无效的 YAML 头部：{exc}") from exc
    if not isinstance(meta, dict):
        raise ParseError("词典头部必须是 YAML 映射")
    for field in ("name", "version"):
        if field not in meta or not isinstance(meta[field], (str, int, float, datetime.date)):
            raise ParseError(f"词典头部缺少有效的 {field}")
        meta[field] = str(meta[field])
        if not meta[field]:
            raise ParseError(f"词典头部的 {field} 不能为空")
    columns = _columns(meta)
    imports = meta.get("import_tables", [])
    if not isinstance(imports, list) or any(not isinstance(s, str) or not s for s in imports):
        raise ParseError("import_tables 必须是词典名称列表")

    entries = [Entry(*row) for row in _entry_rows(lines[term + 1:], columns)]
    return ParsedDict(header=header, meta=meta, entries=entries)


def _entry_rows(lines, columns):
    # Share the same validation between inventory and merge. Inventory streams
    # rows without holding a million Entry instances for the Tencent dictionary.
    text_index = columns.index("text")
    code_index = columns.index("code") if "code" in columns else len(columns)
    weight_index = columns.index("weight") if "weight" in columns else len(columns)
    for line in lines:
        stripped = line.strip()
        if stripped == "# no comment":
            raise ParseError("暂不支持 # no comment 指令，已停止以避免丢失以 # 开头的词条")
        if not stripped or line.startswith("#"):
            continue
        if stripped in ("...", "---"):
            raise ParseError("词条区存在多余的 YAML 文档标记")
        parts = line.rstrip("\n").split("\t")
        if len(parts) > len(columns):
            raise ParseError("词条列数超过 columns 定义")
        text_ = parts[text_index] if text_index < len(parts) else ""
        code = parts[code_index] if code_index < len(parts) else None
        weight = parts[weight_index] if weight_index < len(parts) else None
        if not text_.strip() or (weight and not weight.isdecimal() and not re.fullmatch(r"\d+(?:\.\d+)?%?", weight)):
            raise ParseError("词条文本为空或词频格式无效")
        yield text_, code or None, weight or None


def compare(local_entries, upstream_entries):
    lkeys = {entry_key(e) for e in local_entries}
    ukeys = {entry_key(e) for e in upstream_entries}
    n_new = len(ukeys - lkeys)
    n_local_only = len(lkeys - ukeys)
    return n_new, n_local_only


def parse_table(rel, text):
    """Keep raw rows. Mixed tables can have several codes per phrase.

    OpenCC maps one key to a whole list, including literal tabs (e.g. 'tab').
    """
    mixed = rel in MIXED_TABLES
    header, directives, rows = [], [], {}
    for line in _normalize_newlines(text).split("\n"):
        if mixed and line.startswith("#"):
            if rows:
                raise ParseError("混输词条区不能包含注释")
            header.append(line)
            if line.startswith("#@"):
                directives.append(line)
            continue
        if not line:
            continue
        word, _, value = line.partition("\t")
        if not word.strip() or not value.strip():
            raise ParseError("文本词表需要非空的键和值")
        if mixed:
            code, sep, weight = value.partition("\t")
            if not code.strip() or (sep and not re.fullmatch(r"[0-9]+", weight)):
                raise ParseError("混输编码或权重无效")
            key = (word, code)
        else:
            key = word
        if key in rows:
            raise ParseError("文本词表有重复的键")
        rows[key] = line
    if not rows:
        raise ParseError("文本词表为空")
    return TextTable(header, directives, rows)


def merge_table(rel, up_text, local_text, base_text, mode):
    up = parse_table(rel, up_text)
    if mode == "overwrite" or local_text is None:
        return up_text
    local = parse_table(rel, local_text)
    if _same_data(local, up):
        return local_text
    if base_text is None:
        raise MissingBaselineError("缺少基线，请提供对应历史版本的文本词表")
    base = parse_table(rel, base_text)
    if _same_data(up, base):
        return local_text
    if local == base:
        return up_text
    if local.directives != base.directives and up.directives not in (base.directives, local.directives):
        raise UpdateError("混输词表头部在本地和上游同时修改")
    header = local.header if local.header != base.header and up.directives == base.directives else up.header
    # Preserve local edits and deletions. Start from upstream order, then add local-only keys.
    rows = up.rows.copy()
    for key in base.rows.keys() - local.rows.keys():
        rows.pop(key, None)
    for key, line in local.rows.items():
        if line != base.rows.get(key):
            rows[key] = line
    merged = "\n".join([*header, *rows.values()]) + "\n"
    parse_table(rel, merged)
    return merged


def _entry_groups(entries):
    """Keep duplicate rows and their order; Rime dictionaries can contain them."""
    result = {}
    for e in entries:
        k = entry_key(e)
        if k not in result:
            result[k] = e
        elif isinstance(result[k], Entry):
            result[k] = (result[k], e)
        else:
            result[k] += (e,)
    return result


def merge_incremental(upstream_header, upstream_entries, local_entries, baseline_entries):
    if baseline_entries is None:
        raise MissingBaselineError("缺少基线，不能区分旧上游数据与本地改动；请提供历史基线，或明确选择 --overwrite")
    L = _entry_groups(local_entries)
    U = _entry_groups(upstream_entries)
    B = _entry_groups(baseline_entries)
    columns = _columns(parse_dict(upstream_header).meta)

    out_lines = []
    emitted_local = set()
    for e in upstream_entries:
        k = entry_key(e)
        le = L.get(k)
        if k in B and le is None:
            continue  # A local deletion is a local change, even if upstream reweighted it.
        if le is not None and le != U[k] and le != B.get(k):
            if k not in emitted_local:
                group = (le,) if isinstance(le, Entry) else le
                out_lines.extend(render_entry(row, columns) for row in group)
                emitted_local.add(k)
            continue
        out_lines.append(render_entry(e, columns))

    appended = []
    for le in local_entries:
        k = entry_key(le)
        if k in U:
            continue
        keep = L[k] != B.get(k)
        if keep:
            appended.append(render_entry(le, columns))

    text = upstream_header if upstream_header.endswith("\n") else upstream_header + "\n"
    if out_lines:
        text += "\n".join(out_lines) + "\n"
    if appended:
        # M9: use the module constant for the marker string
        text += f"\n{LOCAL_ENTRIES_MARKER}\n" + "\n".join(appended) + "\n"
    return text


def merge_header(up, local, baseline):
    """Merge complete metadata. Stop on conflicting structural changes."""
    if not (up.meta["name"] == local.meta["name"] == baseline.meta["name"]):
        raise UpdateError("词典 name 不一致，不能合并")
    missing = object()
    merged = dict(up.meta)
    for key in set(local.meta) | set(baseline.meta):
        if key == "version":
            continue
        lv = local.meta.get(key, missing)
        bv = baseline.meta.get(key, missing)
        uv = up.meta.get(key, missing)
        if lv == bv:
            continue
        if uv != bv and uv != lv:
            raise UpdateError(f"词典头部 {key} 在本地和上游同时修改，请先解决冲突")
        if lv is missing:
            merged.pop(key, None)
        else:
            merged[key] = lv
    if merged == up.meta:
        return up.header
    return "---\n" + yaml.safe_dump(merged, allow_unicode=True, sort_keys=False) + "...\n"


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _normalize_newlines(text):
    """Return text with CRLF and bare CR normalized to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def find_dict_files(root):
    rels = []
    for sub in ("", "cn_dicts", "en_dicts"):
        d = os.path.join(root, sub) if sub else root
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            if name.endswith(".dict.yaml") and os.path.isfile(os.path.join(d, name)):
                rels.append(os.path.join(sub, name) if sub else name)
    rels.extend(rel for rel in TEXT_TABLES if (Path(root) / rel).is_file())
    return sorted(rels)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _content_equal(path_a, path_b):
    """Return True if both files have identical content after newline normalisation.

    C1: compares newline-normalised content so CRLF-vs-LF identical files are 'same'.
    """
    try:
        return _normalize_newlines(_read(path_a)) == _normalize_newlines(_read(path_b))
    except UnicodeDecodeError:
        # Let the comparison report the error on this file and show the other rows.
        return False


def dict_stats(local_path, up_path):
    lp = parse_dict(_read(local_path))
    up = parse_dict(_read(up_path))
    n_new, n_local = compare(lp.entries, up.entries)
    return lp.meta.get("version", "?"), up.meta.get("version", "?"), n_new, n_local


def _same_data(a, b):
    if isinstance(a, TextTable):
        return a.directives == b.directives and list(a.rows.items()) == list(b.rows.items())
    return a.meta == b.meta and a.entries == b.entries


def _describe_difference(item, baseline_dir):
    rel = item["name"]
    parse = (lambda text: parse_table(rel, text)) if rel in TEXT_TABLES else parse_dict
    local = parse(_read(item["local_path"]))
    up = parse(_read(item["up_path"]))
    if rel in TEXT_TABLES:
        lv = uv = "—"
    else:
        lv, uv = local.meta["version"], up.meta["version"]
    if _same_data(local, up):
        return lv, uv, "相同", 0, 0, _count(local), _count(up)
    baseline = _safe_path(baseline_dir, rel)
    status = "有更新"
    if baseline.is_file() and _same_data(up, parse(_read(baseline))):
        status = "本地定制"
    if rel in TEXT_TABLES:
        counts = len(up.rows.keys() - local.rows.keys()), len(local.rows.keys() - up.rows.keys())
    else:
        counts = compare(local.entries, up.entries)
    return lv, uv, status, *counts, _count(local), _count(up)


def _count(parsed):
    return len(parsed.rows) if isinstance(parsed, TextTable) else len(parsed.entries)


def _file_stats(rel, path, imports=None):
    """Count physical entries, excluding metadata, comments and imported tables."""
    if rel in TEXT_TABLES:
        return "—", _count(parse_table(rel, _read(path)))
    with open(path, encoding="utf-8") as stream:
        header = []
        for line in stream:
            header.append(line)
            if line.strip() == "...":
                break
        parsed = parse_dict("".join(header))
        if imports is not None and parsed.meta.get("import_tables"):
            imports[rel] = [name + ".dict.yaml" for name in parsed.meta["import_tables"]]
        count = sum(1 for _ in _entry_rows(stream, _columns(parsed.meta)))
    return parsed.meta["version"], count


def _local_report(root):
    names = find_dict_files(root)
    if not names:
        print("此目录中没有可识别的词库。")
        return 0
    print(f"本机词库  {root}", flush=True)
    rows, errors, imports = [], [], {}
    for rel in names:
        row = dict(name=rel, count=None, version="—", mtime=None)
        try:
            path = _safe_path(root, rel)
            row["mtime"] = path.stat().st_mtime
            row["version"], row["count"] = _file_stats(rel, path, imports)
        except (UpdateError, OSError, UnicodeError) as exc:
            errors.append(f"{rel}  {exc}")
        rows.append(row)
    print(render_local(rows))
    # Entry-point dictionaries often contain zero rows of their own.
    counts = {r["name"]: r["count"] for r in rows}
    for name in imports:
        pending, related = [name], set()
        while pending:
            rel = pending.pop()
            if rel not in related:
                related.add(rel)
                pending.extend(imports.get(rel, []))
        if all(counts.get(rel) is not None for rel in related):
            total = sum(counts[rel] for rel in related)
            print(f"  {name}  含 {len(related) - 1} 个引用表，共 {total:,} 条")
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


def _commit_dates(repo, cache, head, names):
    """A shallow checkout cannot give per-file dates. Fetch history without blobs."""
    if not head or head["sha"] == "?" or not names:
        return {}
    sha = head["sha"]
    git_dir = Path(cache) / ".git"
    saved = git_dir / "rimeup-dates.json"
    try:
        if saved.is_file() and not saved.is_symlink():
            data = json.loads(saved.read_text(encoding="utf-8"))
            if data["commit"] == sha and all(isinstance(data["dates"][n], int) for n in names):
                return data["dates"]
    except (OSError, KeyError, TypeError, ValueError):
        pass

    def history(directory):
        log = _run(["git", "-C", str(directory), "log", "--no-renames", "--format=@%ct",
                    "--name-only", sha, "--", *names]).stdout
        dates = {}
        timestamp = None
        for line in log.splitlines():
            if line.startswith("@") and line[1:].isdigit():
                timestamp = int(line[1:])
            elif line in names and timestamp is not None:
                dates.setdefault(line, timestamp)
        return dates

    try:
        if (git_dir / "shallow").exists():
            if _repo_identity(repo) != _repo_identity(UPSTREAM_REPO):
                print("自定义仓库缺少完整历史，逐文件提交日期显示为 —。", file=sys.stderr)
                return {}
            with tempfile.TemporaryDirectory(prefix="rimeup-dates-") as tmp:
                _run(["git", "clone", "--bare", "--single-branch", "--no-tags",
                      "--filter=blob:none", repo, tmp])
                dates = history(tmp)
        else:
            dates = history(cache)
    except (OSError, subprocess.SubprocessError):
        print("无法取得逐文件提交时间，缺失日期显示为 —。", file=sys.stderr)
        return {}
    if git_dir.is_dir() and not saved.is_symlink():
        try:
            atomic_write(str(saved), json.dumps({"commit": sha, "dates": dates}))
        except OSError:
            pass  # Fresh dates can still be displayed without a writable cache.
    return dates


def _comparison_rows(discovered, baseline_dir, dates):
    rows = []
    for d in discovered:
        rel, status = d["name"], d["status"]
        row = dict(name=rel, status=STATUS_LABEL[status], local_ver="—", up_ver="—",
                   local_count=None, up_count=None, n_new=None, n_local=None,
                   local_time=None, up_time=dates.get(rel))
        try:
            if status != "upstream_new":
                row["local_time"] = os.stat(d["local_path"]).st_mtime
            if status == "updated":
                (row["local_ver"], row["up_ver"], row["status"], row["n_new"], row["n_local"],
                 row["local_count"], row["up_count"]) = _describe_difference(d, baseline_dir)
            elif status == "upstream_new":
                row["up_ver"], row["up_count"] = _file_stats(rel, d["up_path"])
            else:
                row["local_ver"], row["local_count"] = _file_stats(rel, d["local_path"])
                if status == "same":
                    row["up_ver"], row["up_count"] = row["local_ver"], row["local_count"]
        except (ParseError, UnicodeError) as exc:
            row["error"] = str(exc)
            row["status"] += "(解析失败)"
        rows.append(row)
    return rows


def discover_dicts(local_dir, upstream_dir):
    local_rels = set(find_dict_files(local_dir))
    up_rels = set(find_dict_files(upstream_dir))
    out = []
    for rel in sorted(up_rels | local_rels):
        lp = os.path.join(local_dir, rel)
        upp = os.path.join(upstream_dir, rel)
        if rel in up_rels and rel in local_rels:
            # C1: compare newline-normalised content so CRLF-vs-LF is treated as "same"
            status = "same" if _content_equal(lp, upp) else "updated"
        elif rel in up_rels:
            status = "upstream_new"
        else:
            status = "local_only"
        out.append({"name": rel, "status": status, "local_path": lp, "up_path": upp})
    return out


def atomic_write(path, text):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d)
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else 0o600
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _sync_dir(d)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _copy_rel(rels, src_dir, dst_dir):
    for rel in rels:
        src = os.path.join(src_dir, rel)
        dst = os.path.join(dst_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        with open(dst, "rb") as copied:
            os.fsync(copied.fileno())
        _sync_dir(os.path.dirname(dst))


def backup(rels, rime_dir, backup_dir):
    _copy_rel(rels, rime_dir, backup_dir)
    return backup_dir


def update_baseline(rels, upstream_dir, baseline_dir):
    _copy_rel(rels, upstream_dir, baseline_dir)
    return baseline_dir


def _run(cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=120)


def _repo_identity(repo):
    if repo.startswith("git@github.com:"):
        repo = "https://github.com/" + repo.split(":", 1)[1]
    if "://" not in repo:
        return os.path.realpath(repo)
    return re.sub(r"\.git$", "", repo.rstrip("/"))


def fetch_upstream(repo, cache_dir):
    if os.path.isdir(os.path.join(cache_dir, ".git")):
        origin = _run(["git", "-C", cache_dir, "remote", "get-url", "origin"]).stdout.strip()
        if _repo_identity(origin) != _repo_identity(repo):
            raise UpdateError("缓存仓库来源与 --repo 不一致，请使用独立的 --cache-dir")
        if _run(["git", "-C", cache_dir, "status", "--porcelain"]).stdout.strip():
            raise UpdateError("上游缓存存在本地改动，请使用新的 --cache-dir")
        _run(["git", "-C", cache_dir, "fetch", "--depth", "1", "origin", "HEAD"])
        _run(["git", "-C", cache_dir, "reset", "--hard", "FETCH_HEAD"])
    else:
        parent = os.path.dirname(cache_dir)
        if parent:
            os.makedirs(parent, exist_ok=True)
        _run(["git", "clone", "--depth", "1", repo, cache_dir])
    out = _run(["git", "-C", cache_dir, "log", "-1", "--format=%H|%ci|%s"]).stdout.strip()
    sha, date, subject = out.split("|", 2)
    return cache_dir, {"sha": sha, "date": date.split()[0], "subject": subject}


def _safe_path(root, rel):
    path = Path(rel)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise UpdateError(f"无效的相对路径：{rel}")
    target = Path(root)
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise UpdateError(f"不处理符号链接：{target}")
    return target


def _merge_dictionary(up_text, local_text, base_text, mode):
    up = parse_dict(up_text)
    if mode == "overwrite" or local_text is None:
        return up_text
    if _normalize_newlines(local_text) == _normalize_newlines(up_text):
        return local_text
    local = parse_dict(local_text)
    if _same_data(local, up):
        return local_text
    if base_text is None:
        raise MissingBaselineError("缺少基线。请提供历史基线，或明确选择 --overwrite；未修改任何词库")
    base = parse_dict(base_text)
    header = merge_header(up, local, base)
    if _same_data(local, base):
        # Preserve upstream comments and whitespace on unmodified dictionaries.
        return up_text
    if _same_data(up, base):
        return local_text
    merged = merge_incremental(header, up.entries, local.entries, base.entries)
    parse_dict(merged)
    return merged


def prepare_update(rels, rime_dir, upstream_dir, baseline_dir, mode):
    """Build the complete plan in memory. This function never writes files."""
    writes = {"rime": {}, "baseline": {}}
    expected = {}

    def read(root, rel, track=False, *, overwrite_target=False):
        path = _safe_path(root, rel)
        data = path.read_bytes() if path.exists() else None
        if track:
            digest = hashlib.sha256(data).hexdigest() if data is not None else None
            if str(path) in expected and expected[str(path)] != digest:
                raise UpdateError(f"文件在检查期间发生变化，已停止：{path}")
            expected[str(path)] = digest
        if data is None:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            if overwrite_target:
                # The digest above still guards the original bytes for backup and rollback.
                return None
            raise ParseError(f"{path} 不是有效的 UTF-8 文件") from exc

    for rel in rels:
        try:
            up_text = read(upstream_dir, rel)
            local_text = read(rime_dir, rel, True, overwrite_target=mode == "overwrite")
            base_text = read(baseline_dir, rel, True)
            if rel in TEXT_TABLES:
                merged = merge_table(rel, up_text, local_text, base_text, mode)
            else:
                merged = _merge_dictionary(up_text, local_text, base_text, mode)
            if merged != local_text:
                writes["rime"][rel] = merged
            if up_text != base_text:
                writes["baseline"][rel] = up_text
        except UpdateError as exc:
            raise type(exc)(f"{rel}：{exc}") from exc

    # Validate the resulting import graph. Include newly required upstream tables,
    # but do not install unrelated new dictionaries.
    visited = set()
    visiting = set()
    available = set(find_dict_files(upstream_dir))

    def visit(rel):
        if rel in visiting:
            raise UpdateError(f"词典引用存在循环：{rel}")
        if rel in visited:
            return
        visiting.add(rel)
        content = writes["rime"].get(rel)
        if content is None:
            content = read(rime_dir, rel, True)
        if content is None:
            if rel not in available:
                raise UpdateError(f"缺少引用词典：{rel}")
            content = read(upstream_dir, rel)
            parsed = parse_dict(content)
            read(baseline_dir, rel, True)
            writes["rime"][rel] = content
            writes["baseline"][rel] = content
        else:
            parsed = parse_dict(content)
        for table in parsed.meta.get("import_tables", []):
            dependency = table + ".dict.yaml"
            _safe_path(rime_dir, dependency)
            if dependency != rel:
                visit(dependency)
        visiting.remove(rel)
        visited.add(rel)

    for rel in rels:
        if rel not in TEXT_TABLES:
            visit(rel)
    return writes, expected


JOURNAL = ".rimeup-transaction"


def _sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _lock(path):
    import fcntl
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UpdateError("另一个 rimeup 正在运行，请稍后再试") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _restore_file(source, target, mode):
    """Restore exact bytes, including CRLF, without using the update write hook."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as output, open(source, "rb") as original:
            shutil.copyfileobj(original, output)
            os.fchmod(output.fileno(), mode)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, target)
        _sync_dir(str(target.parent))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def recover_transaction(rime_dir, baseline_dir, check_current=True):
    journal = _safe_path(rime_dir, JOURNAL)
    if not journal.exists():
        return False
    manifest_path = journal / "manifest.json"
    if not manifest_path.exists():
        # Preparation never writes destinations until the manifest is durable.
        shutil.rmtree(journal)
        return True
    manifest = json.loads(manifest_path.read_text())
    roots = {"rime": str(Path(rime_dir).resolve()), "baseline": str(Path(baseline_dir).resolve())}
    if manifest.get("roots") != roots:
        raise UpdateError("恢复记录的目录不匹配，请使用原来的 --baseline-dir")
    if manifest.get("status") not in ("prepared", "committed"):
        raise UpdateError("恢复记录状态无效，已停止")
    if manifest.get("status") != "committed":
        items = manifest["items"]
        if manifest.get("deploy"):
            squirrel.preflight(rime_dir)
        # Validate every recovery source before changing any destination.
        for item in items:
            target = _safe_path(roots[item["scope"]], item["rel"])
            if item["existed"]:
                source = _safe_path(journal, item["old"])
                if _sha256(source) != item["sha256"]:
                    raise UpdateError("恢复副本校验失败；保留恢复记录，请从备份手动恢复")
            if check_current:
                current = _sha256(target) if target.exists() else None
                allowed = (item.get("sha256"), item["new_sha256"])
                if current not in allowed:
                    raise UpdateError(f"中断后文件又发生变化，已停止恢复以保留这些改动：{target}")
        for item in reversed(items):
            target = _safe_path(roots[item["scope"]], item["rel"])
            if item["existed"]:
                _restore_file(journal / item["old"], target, item["mode"])
            elif target.exists():
                target.unlink()
                _sync_dir(str(target.parent))
        if manifest.get("deploy"):
            print("已恢复原词库和基线，正在重新部署原词库。")
            squirrel.deploy(rime_dir)
    shutil.rmtree(journal)
    _sync_dir(rime_dir)
    return True


def apply_transaction(writes, expected, rime_dir, baseline_dir, backup_dir, deploy=False):
    """Back up, stage, and commit dictionaries and baselines as one recoverable batch."""
    roots = {"rime": str(Path(rime_dir).resolve()), "baseline": str(Path(baseline_dir).resolve())}
    journal = _safe_path(roots["rime"], JOURNAL)
    if journal.exists():
        raise UpdateError("发现未完成的更新，请先运行 rimeup --recover")
    if deploy:
        squirrel.preflight(rime_dir)
    for path, digest in expected.items():
        current = _sha256(path) if os.path.exists(path) else None
        if current != digest:
            raise UpdateError(f"文件在检查后发生变化，已停止：{path}")
    backup_path = Path(backup_dir)
    if backup_path.exists() and any(backup_path.iterdir()):
        raise UpdateError("备份目录非空，请使用新的 --backup-dir")
    backup_path.mkdir(parents=True, exist_ok=True)
    backup([rel for rel in writes["rime"] if _safe_path(rime_dir, rel).exists()], rime_dir, backup_dir)
    journal.mkdir()
    manifest = {"roots": roots, "status": "prepared", "items": []}
    try:
        for scope, files in writes.items():
            for rel, content in files.items():
                target = _safe_path(roots[scope], rel)
                index = len(manifest["items"])
                item = {"scope": scope, "rel": rel, "old": f"old-{index}",
                        "new": f"new-{index}", "existed": target.exists()}
                if target.exists():
                    item["mode"] = stat.S_IMODE(target.stat().st_mode)
                    _restore_file(target, journal / item["old"], item["mode"])
                    item["sha256"] = _sha256(journal / item["old"])
                atomic_write(str(journal / item["new"]), content)
                item["new_sha256"] = _sha256(journal / item["new"])
                manifest["items"].append(item)
        # Check again after staging to avoid overwriting edits made during preparation.
        for path, digest in expected.items():
            if (_sha256(path) if os.path.exists(path) else None) != digest:
                raise UpdateError(f"文件在准备期间发生变化，已停止：{path}")
        atomic_write(str(journal / "manifest.json"), json.dumps(manifest, ensure_ascii=False))
        _sync_dir(rime_dir)
        for item in manifest["items"]:
            target = _safe_path(roots[item["scope"]], item["rel"])
            atomic_write(str(target), (journal / item["new"]).read_bytes().decode("utf-8"))
            if _sha256(target) != item["new_sha256"]:
                raise UpdateError(f"写入后校验失败：{target}")
        if deploy:
            manifest["deploy"] = True
            atomic_write(str(journal / "manifest.json"), json.dumps(manifest, ensure_ascii=False))
            try:
                squirrel.deploy(rime_dir)
            except (KeyboardInterrupt, squirrel.DeploymentPending) as exc:
                raise squirrel.DeploymentPending(
                    "无法确认部署已结束，已保留恢复记录。请等鼠须管停止部署后运行 rimeup --recover"
                ) from exc
        manifest["status"] = "committed"
        atomic_write(str(journal / "manifest.json"), json.dumps(manifest, ensure_ascii=False))
    except squirrel.DeploymentPending:
        raise
    except BaseException:
        try:
            recover_transaction(rime_dir, baseline_dir)
        except Exception as recovery_error:
            raise UpdateError(f"更新失败，自动回退也失败；已保留 {journal}，请运行 --recover。{recovery_error}") from recovery_error
        raise
    # A crash during cleanup leaves a committed journal; recovery only removes it.
    shutil.rmtree(journal)
    _sync_dir(rime_dir)


UPSTREAM_REPO = "https://github.com/iDvel/rime-ice.git"
STATUS_LABEL = {"same": "相同", "updated": "有更新",
                "upstream_new": "上游新文件", "local_only": "本地独有"}


def _default(path):
    return os.path.expanduser(path)


def _baseline_default(rime_dir, repo):
    identity = os.path.realpath(os.path.expanduser(rime_dir)) + "\n" + _repo_identity(repo)
    key = hashlib.sha256(identity.encode()).hexdigest()[:20]
    return _default(f"~/Library/Application Support/rimeup/baselines/{key}")


def _validate_directories(args):
    names = ("rime_dir", "cache_dir", "baseline_dir", "backup_dir")
    for name in names:
        setattr(args, name, os.path.realpath(os.path.expanduser(getattr(args, name))))
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            pa, pb = getattr(args, a), getattr(args, b)
            if os.path.commonpath([pa, pb]) in (pa, pb):
                raise UpdateError(f"{a} 与 {b} 不能相同或互相包含")


def _release():
    project = Path(__file__).with_name("pyproject.toml")
    if project.is_file():
        match = re.search(r'(?m)^version\s*=\s*"([0-9.]+)"', project.read_text(encoding="utf-8"))
        if match:
            return match[1]
    try:
        return version("rime-ice-dict-update")
    except PackageNotFoundError:
        return "dev"


ERRORS = (UpdateError, squirrel.DeploymentError, OSError, ValueError, subprocess.SubprocessError)


def _operation(options):
    # Resolve these for each action, including after switching directories in the menu.
    args = argparse.Namespace(**vars(options))
    if not os.path.isdir(args.rime_dir):
        print(f"Rime 目录不存在  {args.rime_dir}", file=sys.stderr)
        return 2
    if args.local:
        return _local_report(args.rime_dir)
    if not args.recover and shutil.which("git") is None:
        print("未找到 git，请先安装 git（macOS 可用 brew install git）。", file=sys.stderr)
        return 1
    args.baseline_dir = args.baseline_dir or _baseline_default(args.rime_dir, args.repo)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    args.backup_dir = args.backup_dir or _default(f"~/Library/Application Support/rimeup/backups/{ts}")
    _validate_directories(args)
    if args.recover:
        with _lock(os.path.join(args.rime_dir, ".rimeup.lock")):
            restored = recover_transaction(args.rime_dir, args.baseline_dir)
        print("已恢复中断的更新。" if restored else "没有需要恢复的更新。")
        return 0
    if os.path.lexists(os.path.join(args.rime_dir, JOURNAL)):
        raise UpdateError("发现未完成的更新。请先使用相同目录参数运行 rimeup --recover")
    print(f"正在比对词库  {args.rime_dir}", flush=True)
    with _lock(args.cache_dir + ".lock"):
        return _execute(args)


def _menu(args, release):
    while True:
        try:
            divider(menu=True)
            print(f"rimeup  {release}\n当前目录  {args.rime_dir}")
            if not os.path.isdir(args.rime_dir):
                print("此目录不可用，请选 4 切换目录。")
            print("\n  1  查看本机词库\n  2  比对并更新词库\n  3  检查并更新 rimeup"
                  "\n  4  管理 Rime 目录\n  0  退出\n")
            choice = input("请选择 › ").strip().lower()
            if choice in ("0", "q", "quit"):
                return 0
            if choice == "4":
                args.rime_dir = rimeup_paths.choose(args.rime_dir, atomic_write, find_dict_files)
                continue
            divider()
            if choice in ("1", "2"):
                args.local = choice == "1"
                _operation(args)
            elif choice == "3":
                if rimeup_update.run(release) == 10:
                    return 0
            else:
                print("请输入 0 到 4 之间的编号。")
        except ERRORS as exc:
            print(f"操作未完成  {exc}", file=sys.stderr)
        except EOFError:
            return 0


def main(argv=None):
    release = _release()
    p = argparse.ArgumentParser(prog="rimeup", description="从雾凇拼音更新词库。无参数运行打开菜单。")
    p.add_argument("--version", action="version", version=f"%(prog)s {release}")
    p.add_argument("--rime-dir", help="本次使用的 Rime 目录，优先于 RIME_DIR 和保存的目录")
    p.add_argument("--repo", default=UPSTREAM_REPO, help="词库上游仓库，不影响工具更新来源")
    p.add_argument("--cache-dir", default=_default("~/.cache/rimeup/rime-ice"), help="词库下载缓存目录")
    p.add_argument("--baseline-dir", help="历史上游基线目录，默认按 Rime 目录和上游仓库独立保存")
    p.add_argument("--backup-dir", help="备份位置，默认按更新时间新建")
    p.add_argument("--check", "-n", action="store_true", help="只检查，不更新")
    p.add_argument("--no-deploy", action="store_true", help="仅写入文件，跳过鼠须管自动部署和验证")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--local", action="store_true", help="离线查看本机词条数、版本和修改时间")
    mode.add_argument("--self-update", action="store_true", help="检查并更新 rimeup，可配合 --check")
    mode.add_argument("--recover", action="store_true", help="恢复中断的更新，不联网")
    mode.add_argument("--overwrite", action="store_true", help="整体覆盖更新")
    mode.add_argument("--incremental", action="store_true", help="词条级增量合并")
    args = p.parse_args(argv)
    if (args.recover or args.local) and (args.check or args.no_deploy):
        p.error("--recover 或 --local 不能与 --check 或 --no-deploy 一起使用")
    if args.self_update and args.no_deploy:
        p.error("--self-update 不能与 --no-deploy 一起使用")
    try:
        if args.self_update:
            result = rimeup_update.run(release, check_only=args.check)
            return 0 if result == 10 else result
        args.rime_dir = rimeup_paths.normalize(args.rime_dir) if args.rime_dir else rimeup_paths.default_path()
        if args.local or args.check or args.incremental or args.overwrite or args.recover:
            return _operation(args)
        return _menu(args, release)
    except ERRORS as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("已取消。", file=sys.stderr)
        return 130


def _inventory_snapshot(root):
    snapshot = {}
    for rel in find_dict_files(root):
        info = _safe_path(root, rel).stat()
        snapshot[rel] = (info.st_ino, info.st_size, info.st_mtime_ns)
    return snapshot


def _execute(args):
    identity = {"rime_dir": args.rime_dir, "repo": _repo_identity(args.repo)}
    identity_path = _safe_path(args.baseline_dir, ".rimeup-source.json")
    identity_text = identity_path.read_text() if identity_path.exists() else None
    if identity_text is not None and json.loads(identity_text) != identity:
        raise UpdateError("基线属于其他 Rime 目录或上游仓库，请使用独立的 --baseline-dir")
    stale = False
    try:
        cache, head = fetch_upstream(args.repo, args.cache_dir)
    except (OSError, subprocess.SubprocessError) as exc:
        if not args.check or not os.path.isdir(os.path.join(args.cache_dir, ".git")):
            raise UpdateError(f"无法获取上游，已停止：{exc}") from exc
        print(f"警告：拉取失败，以下仅为旧缓存比较，不能证明已是最新：{exc}", file=sys.stderr)
        cache, head = args.cache_dir, {"sha": "?", "date": "?", "subject": "旧缓存，仅供检查"}
        stale = True

    interactive = not (args.incremental or args.overwrite or args.check)
    snapshot = _inventory_snapshot(args.rime_dir) if interactive else None
    discovered = discover_dicts(args.rime_dir, cache)
    names = [d["name"] for d in discovered if d["status"] != "local_only"]
    dates = _commit_dates(args.repo, cache, head, names)
    rows = _comparison_rows(discovered, args.baseline_dir, dates)
    print(render_table(rows, head))
    invalid = any("error" in row and d["status"] in ("updated", "same")
                  for row, d in zip(rows, discovered))
    for row in rows:
        if "error" in row:
            print(f"{row['name']}  {row['error']}", file=sys.stderr)
    updated = [row["name"] for row in rows if row["status"].startswith("有更新")]
    auto_deploy = not args.no_deploy and squirrel.is_live_directory(args.rime_dir)
    if args.check:
        if not stale and (args.incremental or args.overwrite):
            common = [d["name"] for d in discovered if d["status"] in ("same", "updated")]
            plan, _ = prepare_update(common, args.rime_dir, cache, args.baseline_dir,
                                     "overwrite" if args.overwrite else "incremental")
            if auto_deploy and plan["rime"]:
                squirrel.preflight(args.rime_dir)
            print(f"预检通过：计划修改 {len(plan['rime'])} 个词库；未写入。")
            return 0
        return 1 if stale or invalid else 0

    common = [d["name"] for d in discovered if d["status"] in ("same", "updated")]
    if not common:
        print("没有与上游对应的本地词库，未更新。")
        return 0
    mode = "overwrite" if args.overwrite else "incremental" if args.incremental else None
    if mode is None and not updated:
        print("当前词库没有待合并的上游改动。")
        if not any(not _safe_path(args.baseline_dir, name).exists() for name in common):
            return 0
        if input("此目录缺少历史基线。为相同词库建立基线？[y/N] › ").strip().lower() != "y":
            return 0
        divider()
        mode = "seed"
    if mode is None:
        print(f"更新目录  {args.rime_dir}")
        print("写入后将自动部署鼠须管。" if auto_deploy else "写入后需在目标输入法中手动部署。")
        print("  1  增量合并，保留本机定制\n  2  覆盖所有与上游同名的词库\n  0  返回")
        choice = input("选择更新方式 [0] › ").strip()
        divider()
        if choice == "1":
            mode = "incremental"
        elif choice == "2" and input("本机词库改动将被覆盖。输入 OVERWRITE 确认 › ").strip() == "OVERWRITE":
            mode = "overwrite"
        else:
            print("已取消，词库未修改。")
            return 0

    with _lock(os.path.join(args.rime_dir, ".rimeup.lock")):
        if os.path.lexists(os.path.join(args.rime_dir, JOURNAL)):
            raise UpdateError("发现未完成的更新，请先运行 rimeup --recover")
        if interactive and snapshot != _inventory_snapshot(args.rime_dir):
            raise UpdateError("比对期间本机词库已更改，请重新比对")
        current_identity = identity_path.read_text() if identity_path.exists() else None
        if current_identity != identity_text:
            raise UpdateError("比对期间基线来源发生变化，请重新比对")
        return _apply(args, cache, common, mode, identity, identity_path, auto_deploy)


def _apply(args, cache, common, mode, identity, identity_path, auto_deploy):
    writes, expected = prepare_update(common, args.rime_dir, cache, args.baseline_dir, mode)
    if mode == "seed" and writes["rime"]:
        raise UpdateError("此操作需要修改本地词库，请先运行 rimeup --incremental --check")
    if not identity_path.exists():
        writes["baseline"][".rimeup-source.json"] = json.dumps(identity, ensure_ascii=False)
        expected[str(identity_path)] = None
    if not any(writes.values()):
        print("没有需要写入的词库或基线。")
        return 0
    deploy = auto_deploy and bool(writes["rime"])
    apply_transaction(writes, expected, args.rime_dir, args.baseline_dir, args.backup_dir, deploy=deploy)

    if not writes["rime"]:
        print("已保存增量基线，未修改本机词库。")
        return 0
    print(f"\n已{'覆盖' if mode == 'overwrite' else '增量合并'}更新 {len(writes['rime'])} 个词库；基线已保存。")
    print(f"备份：{args.backup_dir}")
    if writes["rime"] and not deploy:
        print("词库文件已更新，未自动部署。请手动重新部署使改动生效。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

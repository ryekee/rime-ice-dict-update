"""Plain-text views for terminals, pipes and narrow windows."""
from datetime import datetime
import shutil
import unicodedata


def divider(*, menu=False):
    """Leave the last column free so the terminal doesn't wrap the rule."""
    width = max(1, min(shutil.get_terminal_size().columns - 1, 96))
    print("\n" + ("━" if menu else "─") * width, flush=True)


def display_width(s):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in s)


def _number(value):
    return "—" if value is None else f"{value:,}"


def _date(timestamp, short=False):
    if timestamp is None:
        return "—"
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d" if short else "%Y-%m-%d %H:%M")


def _grid(headers, cells, width, numeric):
    sizes = [max(display_width(s) for s in column) for column in zip(headers, *cells)]
    if sum(sizes) + 2 * (len(sizes) - 1) > width:
        return None

    def line(row):
        result = []
        for i, value in enumerate(row):
            pad = " " * (sizes[i] - display_width(value))
            result.append(pad + value if i in numeric else value + pad)
        return "  ".join(result).rstrip()

    return [line(headers), *map(line, cells)]


def render_local(rows, width=None):
    width = width or shutil.get_terminal_size().columns
    cells = [[r["name"], _number(r["count"]), r["version"], _date(r["mtime"])] for r in rows]
    lines = _grid(["词库", "词条数", "版本", "本机修改时间"], cells, width, {1})
    if lines is None:
        lines = []
        for name, count, version, date in cells:
            lines.extend([name, f"  {count} 条  版本 {version}", f"  修改于 {date}"])
    valid = [row["count"] for row in rows if row["count"] is not None]
    lines.append(f"\n{len(rows)} 个文件，{sum(valid):,} 条记录（按文件计数，未去重）")
    if len(valid) < len(rows):
        lines.append(f"{len(rows) - len(valid)} 个文件未计入总数")
    return "\n".join(lines)


def render_table(rows, head_info, width=None):
    width = width or shutil.get_terminal_size().columns
    lines = []
    if head_info:
        lines.extend([f"上游  {head_info['date']}  {head_info['sha'][:10]}  {head_info['subject']}", ""])

    def cell(r, short=False):
        values = [r["name"], _number(r.get("local_count")), _number(r.get("up_count")),
                  _date(r.get("local_time"), short), _date(r.get("up_time"), short)]
        if not short:
            values.extend([r["local_ver"], r["up_ver"]])
        return [*values, r["status"]]

    headers = ["词库", "本机词条", "上游词条", "本机修改时间", "上游提交时间", "本机版本", "上游版本", "状态"]
    table = _grid(headers, [cell(r) for r in rows], width, {1, 2})
    if table is None:
        cells = [cell(r, True) for r in rows]
        headers = ["词库", "本机词条", "上游词条", "本机修改", "上游提交", "状态"]
        table = _grid(headers, cells, width, {1, 2})
        if table is None:
            # Drop unambiguous folder prefixes first. Keep both 'others' paths distinct.
            names = [r["name"].rsplit("/", 1)[-1] for r in rows]
            for row, name in zip(cells, names):
                if names.count(name) == 1:
                    row[0] = name
            table = _grid(headers, cells, width, {1, 2})
    if table is not None:
        lines.extend(table)
    else:
        for r in rows:
            name, lc, uc, lt, ut, lv, uv, status = cell(r)
            lines.extend([name, f"  {status}", f"  本机  {lc} 条  {lt}", f"  上游  {uc} 条  {ut}"])
    differences = [r for r in rows if r["n_new"] or r["n_local"]]
    if differences:
        lines.append("\n词条差异（仅上游有 / 仅本机有）")
        for r in differences:
            lines.append(f"  {r['name']}  +{r['n_new'] or 0:,} / {r['n_local'] or 0:,}")
    updated = sum(r["status"].startswith("有更新") for r in rows)
    lines.append(f"\n共 {len(rows)} 个词库，{updated} 个有更新")
    counts = [f"{n} 个{label}" for label in ("相同", "本地定制", "本地独有", "上游新文件")
              if (n := sum(r["status"] == label for r in rows))]
    if counts:
        lines.append("，".join(counts))
    return "\n".join(lines)

# rimeup

给已经在用[雾凇拼音](https://github.com/iDvel/rime-ice)的人。先看本机和上游的词库差异，再合并更新，保留自己加的词、删掉的词和调过的词频。

[下载最新正式版](https://github.com/ryekee/rime-ice-dict-update/releases/latest) · [安装](#安装) · [首次同步和旧版迁移](#首次同步和旧版迁移) · [中断恢复](#中断恢复)

运行 `rimeup` 即可打开菜单。启动时只读目录设置，选 **1** 可离线检查，选 **2** 才会获取上游词库。

```text
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
rimeup  1.3.2
当前目录  /Users/example/Library/Rime

  1  查看本机词库
  2  比对并更新词库
  3  检查并更新 rimeup
  4  管理 Rime 目录
  0  退出

请选择 ›
```

## 安装

适用于 macOS 和 Linux，需要 Python 3.8+、`venv` 和 Git。安装时会自动安装 PyYAML 6.x。使用前请先在 Rime 中配置好雾凇拼音。

### 独立安装，支持菜单内升级

首次安装可直接使用 [v1.3.2 的安装包](https://github.com/ryekee/rime-ice-dict-update/releases/tag/v1.3.2)，无需克隆仓库。

```bash
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/rimeup" &&
env_dir=$(mktemp -d "$HOME/.local/share/rimeup/venv-1.3.2-XXXXXXXX") &&
python3 -m venv "$env_dir" &&
"$env_dir/bin/python" -m pip install "https://github.com/ryekee/rime-ice-dict-update/releases/download/v1.3.2/rime_ice_dict_update-1.3.2-py3-none-any.whl" &&
ln -s "$env_dir/bin/rimeup" "$HOME/.local/bin/rimeup"
```

如果终端找不到 `rimeup`，运行 `export PATH="$HOME/.local/bin:$PATH"`，并将这行加入 Shell 启动文件。上面的命令会保留已有的同名入口。已有独立安装可直接选 **3** 更新。

### 用 pipx 安装

```bash
pipx install "https://github.com/ryekee/rime-ice-dict-update/releases/download/v1.3.2/rime_ice_dict_update-1.3.2-py3-none-any.whl"
```

已有 pipx 安装可在 `install` 后加 `--force`。从源码目录安装可用 `pipx install .`。旧版只下载 `rimeup.py` 的安装方式已不适用。

每个 [Release](https://github.com/ryekee/rime-ice-dict-update/releases) 提供 Python 安装包（`.whl`）、源码包（`.tar.gz`）和 `SHA256SUMS`。如需校验，请将这三个文件下载到同一目录，运行 `shasum -a 256 -c SHA256SUMS`。

## 第一次使用

1. **核对目录。** 菜单顶部显示当前 Rime 目录。选 **4** 可切换目录或粘贴完整路径。
2. **查看本机词库。** 选 **1** 查看每个文件的词条数、版本、修改时间和主词典合计。
3. **比对更新。** 选 **2** 查看本机与上游的词条数、时间和差异。按 **0** 返回，或选 **1** 增量合并。写入前会备份被替换的词库。
4. **部署输入法。** macOS 的 `~/Library/Rime` 有词库变动时，工具会自动部署鼠须管并验证结果。其他目录、Linux 或指定 `--no-deploy` 时，请手动部署。

**覆盖会丢弃本机同名词库的改动。** 菜单中选择覆盖后还需输入 `OVERWRITE`。命令行参数 `--overwrite` 会直接执行，不再询问。

### 看懂比对结果

- **词条数**按记录统计，排除注释和空行。不同编码、重复记录、双拼变体分别计数。主词典合计包含引用表，同一文件只计一次。解析失败的文件单独报告。
- **时间**分别取本机文件修改时间和上游该文件的最后一次 Git 提交时间，均按本机时区显示。首次查询可能需要下载提交历史。未知值显示为 `—`。
- **本地定制**表示上游与上次同步的基线相同，差异来自本机。**有更新**表示两侧存在差异，缺少基线时还不能判断来源。
- **仅上游有 / 仅本机有**按词条键计算。调频不会计入新增。比对还会检查词典设置、编码、顺序和权重，忽略普通注释与空行。

## 首次同步和旧版迁移

增量合并需要一份**上次同步时未经改动的上游文件**作为基线。先运行预检，查看能否安全合并。

```bash
rimeup --incremental --check
```

- **本机与上游相同**时，可在菜单中确认建立基线，无需改写本机词库。
- **缺少基线且两侧不同**时，整次增量更新会停止。请找出当初安装的上游版本，将缺失的原始文件按相对路径补到基线目录，再次预检。无法确认版本时，先人工核对差异。将当前定制过的词库当作基线会让工具误判本机改动。
- **从 1.1 升级**时，请特别检查新增的 10 个文本词表，例如 `en_dicts/cn_en.txt`。只补缺失文件，保留已有基线。
- **从 1.0 升级**时，旧缓存里的基线可能不完整。确认目录和来源匹配后，可用 `rimeup --baseline-dir ~/.cache/rimeup/baseline --incremental --check` 检查旧基线。工具不会自动迁移它。

默认基线在 `~/Library/Application Support/rimeup/baselines/<目录与上游的标识>/`。每个 Rime 目录和上游组合独立保存，`.rimeup-source.json` 记录对应的目录和仓库。

## 词库更新范围

| 文件 | 更新方式 |
| --- | --- |
| 根目录、`cn_dicts/`、`en_dicts/` 下的 `*.dict.yaml` | 包括中文、英文和拆字词库，按词条和词典头部合并 |
| `en_dicts/cn_en.txt` 及七种双拼变体 | 按词和编码合并，保留不同拼写 |
| `opencc/emoji.txt`、`opencc/others.txt` | 按首列合并，本地改过的映射优先，保留候选顺序 |

七种双拼变体为 `abc`、`double_pinyin`、`flypy`、`jiajia`、`mspy`、`sogou` 和 `ziguang`。

工具更新双方同名的词库，保留本地独有文件。上游新增的词库默认只列出，只有合并后的 `import_tables` 需要它时才一并安装。缺少依赖、引用越界或出现循环引用时会停止。

输入方案、Lua、OpenCC 配置、符号快捷键、自定义短语和用户学习库均保留。鼠须管部署时会更新自己的构建目录和 `user.yaml`。

### 增量合并细节

| 情况 | 处理 |
| --- | --- |
| 本机词条未改 | 采用上游修改，包括调频和删除 |
| 本机新增、调频或删除 | 保留本机操作，改编码视为删除旧词条并添加新词条 |
| 上游新增 | 加入本机词库 |
| 词典头部有改动 | 按字段合并，包括 `import_tables`。双方对同一字段做出不同修改时停止 |

支持 `text`、`code`、`weight` 的不同排列和腾讯词库的两列格式。自动注音与显式编码分开处理。重复词条按有序的一组记录合并。

遇到不支持的列、`# no comment` 指令、无效 YAML 或无效词频时，增量更新停止。显式覆盖可以替换损坏的本地文件，即使文件已无法按 UTF-8 读取，备份也会保留原始字节。上游文件仍需通过验证。

无需修改头部时保留上游原文。合并头部字段时会重新生成 YAML，注释和排版可能改变。词条区的说明注释不参与三方合并。

## 管理目录和工具

选 **4** 可从常见的鼠须管、IBus、Fcitx 目录和已保存的路径中选择，也可以粘贴含空格、引号或 `~` 的路径。输入 `-` 只移除记录，原目录及文件保留。切换目录不会复制词库或更改输入法自身的设置。

目录优先级依次为 `--rime-dir`、`RIME_DIR`、上次选择、系统常见目录。选择记录保存在 `$XDG_CONFIG_HOME/rimeup/config.json`，默认是 `~/.config/rimeup/config.json`。

选 **3** 会检查 [GitHub 最新正式版](https://github.com/ryekee/rime-ice-dict-update/releases/latest)，核对 `vX.Y.Z` 标签、项目名和包版本。只有版本更高才提示升级。检查失败时停止，不会回退到开发分支。词库的 `--repo` 参数不影响工具更新来源。

独立安装用户输入 `y` 后，工具会用刚才核对的提交创建新环境。依赖和版本验证通过后才切换命令入口，保留原环境。重新运行 `rimeup` 即可使用新版。pipx 或其他虚拟环境用户会看到对应的升级命令。

## 中断恢复

写入前会验证格式与引用关系，检查文件是否被其他程序改动，并备份将被替换的本机词库。备份默认位于 `~/Library/Application Support/rimeup/backups/<时间戳>/`。

词库和基线逐文件原子替换，写后校验 SHA-256。整批更新期间的恢复记录保存在 Rime 目录的 `.rimeup-transaction/`，成功后清理。

- **写入失败**时，工具会尝试恢复整批词库与基线，并移除本次新增的文件。
- **鼠须管部署失败**时，工具会尝试回退并重新部署原词库。它通过 `Squirrel --reload` 触发部署，检查本次任务日志、构建记录、方案和词典二进制文件。
- **强制退出、断电或自动回退失败**时，可能留下部分更新。下次操作会提示恢复。使用原来的目录参数运行以下命令。

```bash
rimeup --recover
# 如果中断前指定了自定义目录，请沿用原参数
rimeup --rime-dir /path/to/rime --baseline-dir /path/to/baseline --recover
```

如果在等待部署时按下 Ctrl+C 或等待超过 180 秒，鼠须管可能还在编译。**等部署停止后再恢复**，恢复前请勿手动重新部署。恢复不需要联网，若成功状态已写入则只清理记录。请另行保留独立备份。

## 命令行参考

```bash
rimeup                            # 打开菜单
rimeup --local                    # 离线查看本机词库
rimeup --check                    # 比对上游，简写为 -n
rimeup --incremental --check      # 预检增量合并、基线与引用关系
rimeup --incremental              # 直接增量合并
rimeup --incremental --no-deploy  # 仅更新文件，稍后手动部署
rimeup --overwrite --check        # 预检覆盖范围
rimeup --self-update --check      # 查看工具的最新正式版
rimeup --self-update              # 检查工具更新，有新版时询问是否安装
rimeup --version                  # 显示当前版本
rimeup --help                     # 列出全部参数
```

`--check` 会刷新 Git 缓存，不写词库、基线和备份。拉取失败时可能显示标明已过期的缓存结果，并返回非零退出码。更新命令不会用旧缓存写入。

| 参数 | 用途 |
| --- | --- |
| `--rime-dir DIR` | 临时指定目标目录 |
| `--repo URL` | 指定词库上游，默认为 `https://github.com/iDvel/rime-ice.git` |
| `--cache-dir DIR` | 指定下载缓存，默认为 `~/.cache/rimeup/rime-ice` |
| `--baseline-dir DIR` | 指定历史上游基线目录 |
| `--backup-dir DIR` | 指定本次备份目录，已有目录必须为空 |

Rime、缓存、基线和备份目录必须彼此独立，不能相同或互相包含。工具校验缓存的 `origin`，拒绝重置有本地改动的缓存或修改符号链接词库。POSIX 文件锁防止并发更新。

退出码 `0` 表示成功，`1` 表示检查或更新失败，`2` 表示参数错误或目录不存在，`130` 表示操作被中断。

## 开发与测试

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest -q
```

测试使用临时目录、本地 Git 仓库和模拟的发布信息，覆盖合并、部署、恢复、菜单与工具升级。

## 许可

[GPL-3.0-only](LICENSE) © Ryekee。词库来自 [iDvel/rime-ice](https://github.com/iDvel/rime-ice)，请遵循上游许可。

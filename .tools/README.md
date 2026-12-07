# 维护与笔记辅助脚本

`.tools/` 目录存放仓库维护与 Obsidian 笔记整理脚本。每个脚本顶部都带有 PEP 723 内联依赖声明（`# /// script` 注释块），使用 Python 包管理工具 [`uv`](https://docs.astral.sh/uv/) 运行时会自动创建临时环境并安装所需依赖，无需手动建虚拟环境或传 `--with` 参数：

```bash
uv run .tools/<script>.py --help
```

脚本按作用对象分为两类：

```text
TIL 仓库笔记维护
├── localize_markdown_images.py      下载外链图片到 *.assets/ 并转为本地相对路径
└── generate_outline_style_toc.py    生成 Outline 风格的 Markdown 目录（#h-... 锚点）

个人 Obsidian 笔记库（Vault）整理
├── sync_unique_notes_to_daily.py    扫描时间戳笔记，交互预览后补写到对应日记
├── aggregate_wikilinks.py           提取正文中的 [[wikilinks]] 并汇总为单篇文档
└── replace_wikilinks_with_urls.py   按 frontmatter 里的网址替换 [[wikilinks]]
```

## 脚本说明

### 1. `localize_markdown_images.py`

扫描 Markdown 中的外部图片链接，下载到同级的 `<文档名>.assets/` 目录并改写为本地相对路径。静态位图自动转为 WebP，GIF 和 SVG 保持原格式并校验文件内容。

脚本默认运行在 Dry-run 演练模式，只打印计划而不修改文件，传入 `--apply` 才会真正落盘。每个图片目录内的 `.image-localize-map.json` 记录已下载图片的映射与校验和，重复执行时会自动跳过已处理的图片，中断后重试也能清理残留临时文件。

```bash
# 对全仓库执行演练（也可直接运行 make localize）
uv run .tools/localize_markdown_images.py

# 仅本地化单篇笔记的图片
uv run .tools/localize_markdown_images.py --apply --include "weekly/2025/2025W11/README.zh-CN.md"

# 启用 6 线程处理并导出 JSON 报告
uv run .tools/localize_markdown_images.py --apply --jobs 6 --report-json /tmp/localize-report.json
```

### 2. `sync_unique_notes_to_daily.py`

Obsidian 笔记库（Vault）常使用双括号 `[[wikilinks]]` 关联笔记。脚本扫描库中按时间戳命名的独立笔记，在交互预览确认后，把缺失的 `[[wikilinks]]` 补写到对应日期的日记里。

写入阶段会加文件锁并在落盘前再次比对目标文件状态，防止覆盖你在 Obsidian 中同时做出的修改。

```bash
uv run .tools/sync_unique_notes_to_daily.py --vault "/path/to/obsidian/vault"
```

### 3. `aggregate_wikilinks.py`

从指定 Markdown 正文中提取所有唯一的 Obsidian `[[wikilinks]]`（自动跳过代码块与行内代码），在 Vault 中查找对应文档并合并输出为单个 Markdown 文件。

查找时先建立缓存索引，支持精确文件名和带子目录后缀的路径（例如 `[[projects/Note]]` 匹配 `archive/projects/Note.md`），同时跳过 `.git`、`.obsidian` 和 `.trash` 等隐藏目录。

```bash
uv run .tools/aggregate_wikilinks.py \
  --input-file "My Project Note.md" \
  --vault-dir "/path/to/obsidian/vault" \
  --output-file "project_summary.md"
```

### 4. `replace_wikilinks_with_urls.py`

读取每篇被引用笔记顶部的 YAML `frontmatter`（文档开头的 `---` 元信息块），按 `source`、`url`、`link` 顺序提取网址，将正文里的 `[[wikilinks]]` 替换为标准 Markdown 链接 `[文本](url)`。

脚本支持包含竖线的别名写法（例如 `[[Note|Title | Subtitle]]`），并跳过代码块与行内代码中的字面量。

```bash
uv run .tools/replace_wikilinks_with_urls.py \
  --input-file "My Note.md" \
  --vault-dir "/path/to/obsidian/vault" \
  --output-file "processed_note.md"
```

### 5. `generate_outline_style_toc.py`

为 Markdown 文件生成兼容 [Outline](https://github.com/outline/outline) 知识库编辑器的目录，标题锚点按 `#h-...` 规则生成。脚本保留中日韩字符，自动为重名标题添加数字后缀，并忽略代码块内的假标题。

```bash
uv run .tools/generate_outline_style_toc.py path/to/file.md --min-level 2 --max-level 4
```

## 运行测试

所有脚本测试均基于 Python 标准库 `unittest`，无需额外依赖即可运行：

```bash
python3 -m unittest discover -s .tools/tests -v
```

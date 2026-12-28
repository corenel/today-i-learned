# 静态网站构建与扩展说明

本仓库的笔记同时发布在 GitHub 和静态网站上。源 Markdown 文件保持 GitHub 原生目录不变，构建时由脚本自动转换为可搜索、可订阅的双语网页。

```mermaid
flowchart LR
    src["源笔记目录 (Markdown 与图片)"] --> corpus["site/til_corpus.py (共享扫描与结构解析)"]
    corpus --> prep["site/prepare_content.py (Hugo 内容预处理)"]
    corpus --> exp["site/export_llm.py (LLM 与 NotebookLM 导出)"]
    prep --> hugo["Hugo Extended (静态网页与 RSS/Atom)"]
    hugo --> pf["pagefind_extended (分块全文搜索索引)"]
    exp --> pf
    pf --> pages["GitHub Actions Pages (自动发布)"]
```

- `site/til_corpus.py` 提供纯标准库共享模块，负责笔记目录扫描、Markdown 代码块与公式边界识别、Goldmark 标题锚点计算、周报主题归类、字数统计与原子目录替换。
- `site/prepare_content.py` 调用共享模块扫描周报与专题笔记，补全页面元信息与完整周报提纲，自动生成跨周 `/topics/` 主题索引页和可折叠的年度周报目录，并改写内部相对链接。处理结果以原子目录替换方式写入临时目录，不改动任何源 Markdown 文件。
- `site/export_llm.py` 从源笔记直接生成纯 Markdown 机器可读产物，包括 `/llms.txt` 概览、`/llms-index.md` 全量条目索引、单篇干净的 `/<path>/index.md`，以及按词数上限自动切分的 `/exports/til-notebooklm-zh.zip` 分片压缩包与 `manifest.json`。
- Hugo Extended 是静态网站生成器，负责把预处理后的 Markdown、页面模板和服务端 KaTeX 数学公式编译为纯 HTML 网页，部署后无需后端服务器。构建同时产出双语 RSS 2.0（`index.xml`）和 Atom 1.0（`atom.xml`）订阅源，以及带 `Sitemap` 声明的 `robots.txt` 和 `sitemap.xml`。
- `pagefind_extended` 是支持中文分词的静态搜索工具，只扫描正文笔记（自动忽略虚拟 `/topics/` 索引页）并切分为按需加载的分块索引。前端接入 Pagefind Component UI，支持 `Cmd/Ctrl+K` 搜索弹窗、按分类和年份筛选，以及跳转后页内高亮。
- 打开章节链接（即带 `#` 的标题锚点）后，页面会跳到对应的标题。如果桌面端右侧目录中的条目未完整显示，目录会自动滚动，让读者看到完整标题。滚动正文时，目录只更新当前章节的下划线，保留原来的滚动位置。
- 网站支持亮色、暗色和跟随系统三种主题。代码高亮随主题切换，代码块支持一键复制。网页会为本地图片预留位置，等图片接近屏幕时再加载，点击可放大。长文章右下角提供返回顶部按钮。
- 临时构建产物（`site/.build/`、`site/public/`）、本地导出（`exports/`）和自动下载的依赖（`site/.bin/`、`site/themes/`）都在 `.gitignore` 中排除，仓库只跟踪源码与笔记。

## 本地运行与常用命令

本地预览和构建依赖 Python 3 与 [Hugo Extended](https://gohugo.io/installation/)（macOS 下可运行 `brew install hugo`）。网站主题 `hugo-book` 和搜索引擎 `pagefind_extended` 会在执行 `make` 目标时按固定版本自动下载并校验 SHA256，无需手动安装。

| 命令             | 说明                                                                                        |
| ---------------- | ------------------------------------------------------------------------------------------- |
| `make help`      | 列出所有可用的构建与维护命令                                                                |
| `make serve`     | 预处理笔记并启动本地预览服务（不含全文搜索索引）                                            |
| `make test`      | 运行 `site/tests` 与 `.tools/tests` 单元测试                                                |
| `make check`     | 运行全部单元测试，并校验笔记目录、内部链接与本地图片                                        |
| `make build`     | 构建静态网站、LLM/NotebookLM 导出、RSS/Atom 订阅源与 Pagefind 搜索索引                      |
| `make export`    | 在本地 `exports/` 目录生成可自定义的 NotebookLM Markdown 分片包（可通过 `ARGS="..."` 传参） |
| `make localize`  | 将笔记中的外部图片本地化到同级 `*.assets/` 目录（可通过 `ARGS="..."` 传参）                 |
| `make clean`     | 删除临时构建产物与本地缓存（`site/.build/`、`site/public/` 等）                             |
| `make distclean` | 在 `make clean` 基础上再删除已下载的主题与 `pagefind_extended`                              |

`make serve` 只在启动时执行一次预处理，修改源笔记后需要重新运行该命令才能看到最新改动。该模式会跳过 Pagefind 建索引步骤，适合日常快速预览排版。此时点击搜索按钮会弹出提示，引导用 `make build` 验证完整搜索。

如需在本地同时验证完整静态产物、订阅源、LLM 导出与中英文全文搜索，可覆盖 `BASE_URL` 后通过 Python 启动本地 HTTP 服务（默认 `BASE_URL` 指向 `https://www.yuthon.com/today-i-learned/`，直接用根目录预览会导致静态资源路径错位）：

```bash
make build BASE_URL=http://127.0.0.1:8080/ && python3 -m http.server 8080 --bind 127.0.0.1 -d site/public
```

也可以用浏览器自动化工具 Playwright 自动检查周报的章节链接，运行前需安装 Node.js、Playwright 以及 Chromium、WebKit 两种浏览器引擎。保持第一个终端的预览服务运行，在第二个终端进入仓库根目录并执行（若 Playwright 安装在全局或外部目录，需通过 `NODE_PATH` 指定模块路径）：

```bash
node site/tests/check_weekly_anchors.cjs http://127.0.0.1:8080/
```

脚本会列出浏览器、周报和检查项目。全部通过时，退出码为 `0`。

## 订阅源（RSS 2.0 与 Atom 1.0）

RSS 2.0（`index.xml`）和 Atom 1.0（`atom.xml`）是两种通用的订阅源格式，可直接导入 Feedly、Inoreader 或 NetNewsWire 等阅读器。站点为中英文首页及各分类目录同时生成两种格式，侧边栏和页脚会自动指向当前一级分类的订阅地址（例如在周报页面指向 `/weekly/`，在首页或 `/topics/` 页面回退到全站订阅）：

- 全站订阅：`/index.xml`、`/atom.xml`（英文版为 `/en/index.xml`、`/en/atom.xml`）
- 分类订阅：例如 `/weekly/index.xml`、`/weekly/atom.xml`（递归聚合所有年份的周报）以及各专题分类目录
- 体积与内容策略：每个订阅源保留最近 20 条更新。专题笔记输出完整正文，文内相对图片、链接、父级路径与锚点都会改写为规范的绝对地址。单篇达数 MB 的周报输出简介和带锚点链接的完整文章清单，既方便在阅读器里快速浏览全部条目，也能避免超大 XML 被阅读器拒绝抓取。

## 主题索引与 LLM / NotebookLM 导出

构建流程在不改动源 Markdown 的前提下，同时输出面向人类浏览的跨周主题索引和面向大语言模型的纯 Markdown 静态端点：

- 跨周主题索引（`/topics/`）：自动按周报中的三级标题领域归类所有跨周条目（单周专题与续闻统一归入 `/topics/special-topics/`），并在 `/weekly/<YYYY>/` 年度索引页提供可折叠的单周目录。虚拟主题页已配置跳过 Pagefind 索引和订阅源输出，不会干扰全文搜索或 RSS。
- 机器可读索引（`/llms.txt` 与 `/llms-index.md`）：`/llms.txt` 提供全站概览和各笔记链接，`/llms-index.md` 以约 1.5 MB 的单个文件列出全部专题笔记与 6,000 余条周报条目锚点，方便 Gemini Deep Search 或 Gemini 网页端先查目录再按需抓取正文。
- 单篇纯 Markdown 端点（`/<path>/index.md`）：每篇笔记旁都会生成干净的 Markdown 文件，保留原始 `$...$` / `$$...$$` 数学公式，去掉冗余目录与语言切换条，并展开 `[[wikilinks]]` 为纯文本，在 `<head>` 和页脚提供发现链接。
- NotebookLM 分片包（`/exports/til-notebooklm-zh.zip` 与 `/exports/manifest.json`）：按每个文件不超过 380,000 个严格中日韩字符与英文词元的预算（低于 NotebookLM 单源 500,000 词上限）将中文笔记按年份自动切分为无损 Markdown 分片。遇到单篇或单个二级章节超预算的周报时，脚本会自动按 `H2 -> H3 -> H4` 边界拆分并保留来源头信息。

如需在本地按时间或按主题生成自定义导出包，可执行：

```bash
make export                                              # 默认按年份时间顺序切分到 exports/
make export ARGS="--group-by topic --max-words 300000"   # 按主题分组并自定义单分片词数上限
```

## 新增笔记与扩展分类

Hugo 按“分支包”和“叶子包”两种目录组织页面。包含 `_index.md` 的目录称为分支包（Branch Bundle），用来生成分类列表页并容纳子页面。包含 `index.md` 的目录称为叶子包（Leaf Bundle），对应单篇笔记及同级图片资源。`site/prepare_content.py` 会把仓库源文件映射为如下站点路径：

```text
仓库源文件                                      网站页面与资源路径
├── README.zh-CN.md                             -> / (分支包 _index.md)
├── README.md                                   -> /en/ (分支包 _index.md)
├── weekly/2026/2026W48/
│   ├── README.zh-CN.md                         -> /weekly/2026/2026W48/ (叶子包 index.md)
│   └── README.zh-CN.assets/pic.png             -> /weekly/2026/2026W48/README.zh-CN.assets/pic.png
└── <category>/<YYYYMMDD>-<slug>/
    ├── README.zh-CN.md                         -> /<category>/<YYYYMMDD>-<slug>/ (叶子包)
    └── README.md (已翻译时)                     -> /en/<category>/<YYYYMMDD>-<slug>/ (叶子包)
```

### 新增周报

在 `weekly/<YYYY>/<YYYY>W<ww>/` 下创建 `README.zh-CN.md`（如需英文版，同目录放置 `README.md`）。外层年份目录 `<YYYY>` 必须与周报目录 `<YYYY>W<ww>` 中的年份一致，否则 `make check` 会报错。网站侧边栏按年份和周次倒序展示，并默认展开最新年份。

### 新增专题笔记

在对应分类下创建 `<category>/<YYYYMMDD>-<slug>/README.zh-CN.md`。目录名须以 8 位日期 `YYYYMMDD-` 开头，脚本会据此提取日期、按时间倒序排列，并在 `make check` 中校验命名规范。

### 新增顶层分类目录

直接在仓库根目录新建分类目录并按专题笔记规则放入文章，脚本会自动发现新分类，更新侧边栏和索引页，同时补全搜索筛选与订阅源，无需改动构建代码。若希望侧边栏展示自定义中文名称，可在 `site/til_corpus.py` 的 `CATEGORY_LABELS` 字典中新增一条中英文映射：

```python
CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    "systems": ("系统架构", "Systems"),
}
```

### 图片目录与英文翻译

- 笔记配图放在同级的 `*.assets/` 目录（例如 `README.zh-CN.assets/`）。预处理时会连同文章一起关联到叶子包，渲染时自动启用 `loading="lazy"` 懒加载与点击放大。仓库根目录的 `README.zh-CN.md` 与 `README.md` 不会打包本地相对路径图片。
- 若某篇英文笔记 `README.md` 包含独立一行 `> No translation available yet.`，脚本会将其识别为未翻译占位页并跳过 `/en/` 对应页面，待补齐翻译后再自动发布。

## 目录职责与版本升级

所有界面和订阅扩展都放在 Hugo 与 `hugo-book` 预留的官方扩展目录里，不复制也不改动主题原文件，后续升级主题不会产生模板冲突。`site/` 目录下受 Git 跟踪的核心文件与职责如下：

| 路径                                  | 职责                                                                                                                                           |
| ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `site/til_corpus.py`                  | 纯标准库共享模块，提供笔记发现、Markdown 扫描、Goldmark 锚点、主题归类、词数统计与原子目录替换                                                 |
| `site/prepare_content.py`             | 扫描笔记目录并校验链接与图片，生成双语页面、摘要/完整周报提纲、年度折叠目录与虚拟 `/topics/` 索引                                              |
| `site/export_llm.py`                  | 生成 `/llms.txt`、`/llms-index.md`、单篇 `/<path>/index.md` 与按词数预算切分的 NotebookLM 分片 ZIP                                             |
| `site/hugo.toml`                      | Hugo 站点配置，定义规范域名、双语路由、RSS/Atom 输出、Chroma 高亮、SEO 与数学透传规则                                                          |
| `site/i18n/`                          | 中英文界面文案覆盖（`zh-cn.yaml`、`en.yaml`）                                                                                                  |
| `site/layouts/robots.txt`             | 输出爬虫允许规则与 `Sitemap` 绝对地址                                                                                                          |
| `site/layouts/rss.xml`、`atom.xml`    | RSS 2.0 与 Atom 1.0 订阅模板（递归聚合周报分类并过滤虚拟主题页）                                                                               |
| `site/layouts/_partials/til/`         | RSS 与 Atom 共用的单条内容渲染与周报提纲模板（`feed-item.html`），以及将 KaTeX WOFF2 字体内联为带指纹样式表的缓存模板（`katex-css.html`）      |
| `site/static/katex/NOTICE.txt`        | 内联 KaTeX 字体随附的 MIT 与 SIL OFL 1.1 许可声明                                                                                              |
| `site/layouts/_markup/`               | 服务端 KaTeX 渲染钩子（`render-passthrough.html`）与图片宽高/懒加载钩子（`render-image.html`）                                                 |
| `site/layouts/_partials/docs/inject/` | 注入非阻塞搜索弹窗样式、KaTeX 内联字体样式表、主题切换、SEO 与 Markdown 元信息、分类感知订阅源、Mermaid 提前渲染、目录定位、代码复制与图片灯箱 |
| `site/assets/styles/custom.css`       | Pagefind Component UI、明暗 Chroma 代码高亮与阅读交互样式                                                                                      |
| `site/tests/`                         | 共享语料、内容预处理与 LLM 导出的标准库单元测试，以及可选的 [Playwright 周报锚点检查](tests/check_weekly_anchors.cjs)                          |

外部工具与主题均通过版本号及 SHA256 校验和锁定，升级时更新下表对应的文件即可：

| 依赖项              | 当前版本  | 锁定位置                                                                                      |
| ------------------- | --------- | --------------------------------------------------------------------------------------------- |
| `Hugo Extended`     | `0.171.0` | `Makefile`（`HUGO_VERSION`）与 `.github/workflows/pages.yml`（`HUGO_VERSION`、`HUGO_SHA256`） |
| `hugo-book`         | `v0.16.0` | `Makefile`（`HUGO_BOOK_COMMIT`、`HUGO_BOOK_SHA256`）                                          |
| `pagefind_extended` | `v1.6.0`  | `Makefile`（`PAGEFIND_VERSION`、`PAGEFIND_SHA256_*`）                                         |

升级工具版本或调整站点配置后，执行以下命令清空旧依赖并完成全量验证：

```bash
make distclean && make check && make build
```

### 自动构建与发布

仓库通过 `.github/workflows/pages.yml` 接入 GitHub Actions，每次推送或提交 PR 都会自动运行检查：

- 向 `master` 分支发起 Pull Request 时运行 `make test` 和 `make build`，单次完成内容校验、单元测试、站点构建与导出验证，不触发线上部署。
- 代码合并到 `master` 分支（或手动触发工作流）后，自动上传 `site/public/` 产物并发布到 GitHub Pages。

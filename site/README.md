# 静态网站构建与扩展说明

本仓库的笔记同时发布在 GitHub 和静态网站上。源 Markdown 文件保持 GitHub 原生目录不变，构建时由脚本自动转换为可搜索、可订阅的双语网页。

```mermaid
flowchart LR
    src["源笔记目录 (Markdown 与图片)"] --> prep["site/prepare_content.py (内容预处理)"]
    prep --> hugo["Hugo Extended (静态网站与 RSS/Atom 生成)"]
    hugo --> pf["pagefind_extended (分块全文搜索索引)"]
    pf --> pages["GitHub Actions Pages (自动发布)"]
```

- `site/prepare_content.py` 扫描仓库里的周报和专题笔记，补全页面元信息与周报提纲，并改写内部相对链接。处理结果以原子目录替换方式写入临时目录，不改动任何源 Markdown 文件。
- Hugo Extended 是静态网站生成器，负责把预处理后的 Markdown、页面模板和服务端 KaTeX 数学公式编译为纯 HTML 网页，部署后无需后端服务器。构建同时产出双语 RSS 2.0（`index.xml`）和 Atom 1.0（`atom.xml`）订阅源，以及供搜索引擎抓取的 `sitemap.xml` 和 `robots.txt`。
- `pagefind_extended` 是支持中文分词的静态搜索工具，扫描正文笔记并切分为按需加载的分块索引。前端接入 Pagefind Component UI，支持 `Cmd/Ctrl+K` 搜索弹窗、按分类和年份筛选，以及跳转后页内高亮。
- 站内阅读交互包含亮色、暗色和跟随系统三种主题切换，代码高亮会随主题自动适配并提供一键复制。长文章支持右侧目录随滚动定位、图片懒加载与点击放大，以及右下角返回顶部按钮。
- 临时构建产物（`site/.build/`、`site/public/`）和自动下载的依赖（`site/.bin/`、`site/themes/`）都在 `.gitignore` 中排除，仓库只跟踪源码与笔记。

## 本地运行与常用命令

本地预览和构建依赖 Python 3 与 [Hugo Extended](https://gohugo.io/installation/)（macOS 下可运行 `brew install hugo`）。网站主题 `hugo-book` 和搜索引擎 `pagefind_extended` 会在执行 `make` 目标时按固定版本自动下载并校验 SHA256，无需手动安装。

| 命令 | 说明 |
| --- | --- |
| `make help` | 列出所有可用的构建与维护命令 |
| `make serve` | 预处理笔记并启动本地预览服务（不含全文搜索索引） |
| `make check` | 运行单元测试，并校验笔记目录、内部链接与本地图片 |
| `make build` | 构建静态网站、RSS/Atom 订阅源与 Pagefind 搜索索引（默认按 GitHub Pages 子路径构建） |
| `make localize` | 将笔记中的外部图片本地化到同级 `*.assets/` 目录（可通过 `ARGS="..."` 传参） |
| `make clean` | 删除临时构建产物与本地缓存（`site/.build/`、`site/public/` 等） |
| `make distclean` | 在 `make clean` 基础上再删除已下载的主题与 `pagefind_extended` |

`make serve` 只在启动时执行一次预处理，修改源笔记后需要重新运行该命令才能看到最新改动。该模式会跳过 Pagefind 建索引步骤，适合日常快速预览排版。此时点击搜索按钮会弹出提示，引导用 `make build` 验证完整搜索。

如需在本地同时验证完整静态产物、订阅源与中英文全文搜索，可覆盖 `BASE_URL` 后通过 Python 启动本地 HTTP 服务（默认 `BASE_URL` 指向 GitHub Pages 子路径 `/today-i-learned/`，直接用根目录预览会导致静态资源路径错位）：

```bash
make build BASE_URL=http://127.0.0.1:8080/ && python3 -m http.server -d site/public 8080
```

## 订阅源（RSS 2.0 与 Atom 1.0）

RSS 2.0（`index.xml`）和 Atom 1.0（`atom.xml`）是两种通用的订阅源格式，可直接导入 Feedly、Inoreader 或 NetNewsWire 等阅读器。站点为中英文首页及各分类目录同时生成两种格式，并在所有单篇笔记的 `<head>`、侧边栏与页脚提供自动发现链接：

- 全站订阅：`/index.xml`、`/atom.xml`（英文版为 `/en/index.xml`、`/en/atom.xml`）
- 分类订阅：例如 `/weekly/index.xml`、`/weekly/atom.xml`（递归聚合所有年份的周报）以及各专题分类目录
- 体积与内容策略：每个订阅源保留最近 20 条更新。专题笔记输出完整正文，文内相对图片、链接与锚点都会改写为绝对地址。单篇达数 MB 的周报只输出简介和带锚点链接的文章清单，方便在阅读器里快速扫目录，也能避免超大 XML 被阅读器拒绝抓取。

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

直接在仓库根目录新建分类目录并按专题笔记规则放入文章，脚本会自动发现新分类，更新侧边栏和索引页，同时补全搜索筛选与订阅源，无需改动构建代码。若希望侧边栏展示自定义中文名称，可在 `site/prepare_content.py` 的 `CATEGORY_LABELS` 字典中新增一条中英文映射：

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

| 路径 | 职责 |
| --- | --- |
| `site/prepare_content.py` | 扫描笔记目录并校验链接与图片，生成双语页面、摘要/周报提纲与分类索引 |
| `site/hugo.toml` | Hugo 站点配置，定义双语路由、RSS/Atom 输出、Chroma 高亮、SEO 与数学透传规则 |
| `site/i18n/` | 中英文界面文案覆盖（`zh-cn.yaml`、`en.yaml`） |
| `site/layouts/rss.xml`、`atom.xml` | RSS 2.0 与 Atom 1.0 订阅模板（递归聚合周报分类） |
| `site/layouts/_partials/til/feed-item.html` | RSS 与 Atom 共用的单条内容渲染、周报提纲组装及绝对地址改写模板 |
| `site/layouts/_markup/` | 服务端 KaTeX 渲染钩子（`render-passthrough.html`）与图片懒加载钩子（`render-image.html`） |
| `site/layouts/_partials/docs/inject/` | 注入搜索弹窗、主题切换、SEO 元信息、GitHub 源码链接、目录定位、代码复制与图片灯箱 |
| `site/assets/styles/custom.css` | Pagefind Component UI、明暗 Chroma 代码高亮及阅读交互样式 |
| `site/tests/test_prepare_content.py` | 内容预处理脚本的单元测试 |

外部工具与主题均通过版本号及 SHA256 校验和锁定，升级时更新下表对应的文件即可：

| 依赖项 | 当前版本 | 锁定位置 |
| --- | --- | --- |
| `Hugo Extended` | `0.171.0` | `Makefile`（`HUGO_VERSION`）与 `.github/workflows/pages.yml`（`HUGO_VERSION`、`HUGO_SHA256`） |
| `hugo-book` | `v0.16.0` | `Makefile`（`HUGO_BOOK_COMMIT`、`HUGO_BOOK_SHA256`） |
| `pagefind_extended` | `v1.6.0` | `Makefile`（`PAGEFIND_VERSION`、`PAGEFIND_SHA256_*`） |

升级工具版本或调整站点配置后，执行以下命令清空旧依赖并完成全量验证：

```bash
make distclean && make check && make build
```

### 自动构建与发布

仓库通过 `.github/workflows/pages.yml` 接入 GitHub Actions，每次推送或提交 PR 都会自动运行检查：

- 向 `master` 分支发起 Pull Request 时只运行 `make check` 和 `make build`，提前暴露断链、命名错误或构建失败，不触发线上部署。
- 代码合并到 `master` 分支（或手动触发工作流）后，自动上传 `site/public/` 产物并发布到 GitHub Pages。

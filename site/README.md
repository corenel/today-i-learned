# 静态网站构建与扩展说明

本仓库的笔记同时发布在 GitHub 和静态网站上。源 Markdown 文件保持 GitHub 原生目录不变，构建时由脚本自动转换为可搜索的双语网页。

```mermaid
flowchart LR
    src["源笔记目录 (Markdown 与图片)"] --> prep["site/prepare_content.py (内容预处理)"]
    prep --> hugo["Hugo Extended (静态网站生成器)"]
    hugo --> pf["pagefind_extended (分块搜索索引)"]
    pf --> pages["GitHub Actions Pages (自动发布)"]
```

- **内容预处理**：`site/prepare_content.py` 扫描仓库里的周报和专题笔记，补全页面元信息并改写内部相对链接，输出到临时内容目录，不修改任何原始 Markdown 文件。
- **静态网站生成**：Hugo Extended 是静态网站生成器，负责把预处理后的 Markdown、页面模板和数学公式编译为纯 HTML 网页，部署后无需后端服务器。
- **全文搜索索引**：`pagefind_extended` 是支持中文分词的静态搜索工具，扫描生成的 HTML 后切分为按需加载的分块搜索索引，浏览器搜索时只拉取命中的小分块。
- **产物隔离**：所有临时构建产物（如 `site/.build/` 与 `site/public/`）和自动下载的依赖（`site/.bin/` 与 `site/themes/`）均在 `.gitignore` 中排除，保持仓库只跟踪源码与笔记。

## 本地运行与常用命令

本地预览和构建依赖 Python 3 与 [Hugo Extended](https://gohugo.io/installation/)（macOS 下可运行 `brew install hugo`）。网站主题 `hugo-book` 和搜索引擎 `pagefind_extended` 会在执行 `make` 目标时按固定版本自动下载并校验 SHA256，无需手动安装。

| 命令 | 说明 |
| --- | --- |
| `make help` | 列出所有可用的构建与维护命令 |
| `make serve` | 预处理笔记并启动本地预览服务（不含全文搜索） |
| `make check` | 运行单元测试，并校验笔记目录、内部链接与本地图片 |
| `make build` | 构建静态网站并生成 Pagefind 搜索索引（默认按 GitHub Pages 子路径构建） |
| `make clean` | 删除临时构建产物与本地缓存（`site/.build/`、`site/public/` 等） |
| `make distclean` | 在 `make clean` 基础上再删除已下载的主题与 `pagefind_extended` |

`make serve` 只在启动时执行一次预处理，修改源笔记后需要重新运行该命令才能看到最新改动。它跳过 Pagefind 建索引步骤，适合日常快速预览排版。

如需在本地同时验证完整静态产物与中英文全文搜索，可覆盖 `BASE_URL` 后通过 Python 启动本地 HTTP 服务（默认 `BASE_URL` 指向 GitHub Pages 子路径 `/today-i-learned/`，直接用根目录预览会导致静态资源路径错位）：

```bash
make build BASE_URL=http://127.0.0.1:8080/ && python3 -m http.server -d site/public 8080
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

直接在仓库根目录新建分类目录并按专题笔记规则放入文章，脚本会自动发现新分类并生成侧边栏和分类索引页，无需改动构建代码。若希望侧边栏展示自定义中文名称，可在 `site/prepare_content.py` 的 `CATEGORY_LABELS` 字典中新增一条中英文映射：

```python
CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    "systems": ("系统架构", "Systems"),
}
```

### 图片目录与英文翻译

- **笔记配图**：单篇笔记的本地图片放在同级的 `*.assets/` 目录（例如 `README.zh-CN.assets/`），预处理时会连同文章一起关联到叶子包。仓库根目录的 `README.zh-CN.md` 与 `README.md` 不会打包本地相对路径图片。
- **英文占位页**：若某篇英文笔记 `README.md` 包含独立一行 `> No translation available yet.`，脚本会将其识别为未翻译占位页并跳过 `/en/` 对应页面，待补齐翻译后再自动发布。

## 目录职责与版本升级

`site/` 目录下受 Git 跟踪的核心文件与职责如下：

| 路径 | 职责 |
| --- | --- |
| `site/prepare_content.py` | 扫描笔记目录并校验链接与图片，生成双语页面和分类索引 |
| `site/hugo.toml` | Hugo 站点配置，定义双语路由、Markdown 解析和数学公式透传规则 |
| `site/layouts/_markup/render-passthrough.html` | 服务端 KaTeX 数学公式渲染钩子与解析失败时的降级输出 |
| `site/layouts/_partials/docs/inject/` | 注入侧边栏搜索框容器、KaTeX 与 Pagefind 样式表及搜索初始化脚本 |
| `site/assets/styles/custom.css` | 主题样式覆盖，调整侧边栏搜索框外观与页面排版细节 |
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

仓库通过 `.github/workflows/pages.yml` 接入 GitHub Actions，实现每次改动的自动验证与部署：

- **Pull Request**：向 `master` 分支发起 PR 时只运行 `make check` 和 `make build`，提前暴露断链、命名错误或构建失败，不触发线上部署。
- **主分支发布**：代码合并到 `master` 分支（或手动触发工作流）后，自动上传 `site/public/` 产物并发布到 GitHub Pages。

# 静态网站构建与扩展说明

仓库根目录的两份 README 是 GitHub 上的笔记目录。[中文首页](https://www.yuthon.com/today-i-learned/)和[英文首页](https://www.yuthon.com/today-i-learned/en/)由 Hugo 根据各自语言已发布的笔记生成。首页展示最新一期周报、前三篇文章的章节链接、往期周报和近期技术笔记。英文首页会标明通往中文归档和主题索引的链接。

## 本地预览

在仓库根目录运行以下命令。需要 Make、Python 3 和 [Hugo Extended](https://gohugo.io/installation/)。在 macOS 上可用 `brew install hugo` 安装 Hugo。首次构建时，Make 下载所需的主题和搜索工具 Pagefind，并校验 SHA256。

### 快速预览排版

```bash
make serve
```

`make serve` 在启动时处理一次笔记。修改源笔记后，请重启服务。快速预览跳过搜索索引和 Markdown 导出，点击搜索会提示暂时无法使用。

### 验证完整网站

默认发布地址带有 `/today-i-learned/` 前缀。若要从本机根路径打开网站，构建时请指定相同的本地地址。以下命令同时生成订阅源、搜索索引和导出文件。

```bash
make build BASE_URL=http://127.0.0.1:8080/ && python3 -m http.server 8080 --bind 127.0.0.1 -d site/public
```

打开[本地首页](http://127.0.0.1:8080/)，通过页首的归档菜单进入分类或年份。在年度归档中展开某一期的目录，即可直接跳到对应章节。桌面端打开章节链接时，右侧目录会滚动到目标条目。滚动正文时，目录只更新当前位置标记。窄屏上可以通过页首的目录按钮查看章节。

按 `Cmd+K` 或 `Ctrl+K` 打开搜索，按分类或年份筛选结果。Pagefind 只检索当前语言的周报和专题笔记。英文搜索窗口提供中文搜索入口。主题索引页、年度归档和首页不参与全文检索。

页首可切换浅色、深色或自动（跟随系统）。代码高亮随主题变化，代码块提供复制按钮。本地图片会预留显示空间，接近视口时再加载。点击未附链接的图片可放大预览。

### 可选的浏览器检查

保持本地服务运行，另开终端进入仓库根目录。先安装 Node.js、Playwright 及其 Chromium、WebKit 浏览器。若 Playwright 安装在项目之外，可将 `NODE_PATH` 指向相应的 `node_modules` 目录。设置 `CHROME_CHANNEL=chrome` 可使用本机的 Google Chrome。

```bash
node site/tests/check_journal.cjs http://127.0.0.1:8080/
node site/tests/check_weekly_anchors.cjs http://127.0.0.1:8080/
```

[首页与导航检查](tests/check_journal.cjs)覆盖双语首页、窄屏布局、归档和搜索。[周报章节检查](tests/check_weekly_anchors.cjs)验证直接打开章节、通过目录跳转和长文排版稳定性。检查失败时脚本返回非零退出码。完成后在预览终端按 `Ctrl+C` 停止服务。

## 常用命令

| 命令 | 用途 |
| --- | --- |
| `make help` | 列出命令 |
| `make serve` | 预处理笔记并启动快速预览 |
| `make test` | 运行 `site/tests` 和 `.tools/tests` 下的 Python 单元测试 |
| `make check` | 运行单元测试，校验笔记目录、内部链接和本地图片 |
| `make build` | 构建完整网站，成功后替换 `site/public/` |
| `make export` | 将自定义 NotebookLM 分片包写入仓库根目录的 `exports/` |
| `make localize` | 通过 `uv` 预览图片本地化操作。使用 `ARGS="--apply"` 写入文件，参数见[工具说明](../.tools/README.md) |
| `make clean` | 清理临时构建产物和本地缓存 |
| `make distclean` | 额外删除自动下载的主题和搜索工具 |

## 订阅源与导出

以下路径均相对于网站根地址 `https://www.yuthon.com/today-i-learned/`。

- **订阅源**。中文首页提供 [RSS](https://www.yuthon.com/today-i-learned/index.xml) 和 [Atom](https://www.yuthon.com/today-i-learned/atom.xml)，英文订阅源位于 `en/index.xml` 和 `en/atom.xml`。归档菜单和页脚优先链接当前目录的订阅源，单篇笔记链接所属一级分类的订阅源，主题索引链接全站订阅源。每个订阅源最多保留最近 20 条。周报提供简介和完整的章节链接，专题笔记提供全文。
- **主题索引**。[跨周主题目录](https://www.yuthon.com/today-i-learned/topics/)按中文周报中的三级标题归类条目，单周专题与续闻归入 `topics/special-topics/`。主题索引不单独生成订阅源。
- **Markdown**。[站点概览](https://www.yuthon.com/today-i-learned/llms.txt)列出各篇笔记，[完整目录](https://www.yuthon.com/today-i-learned/llms-index.md)还列出中文周报中的文章锚点。各篇笔记的页脚和 HTML 头部都链接到同目录的 `index.md`。导出时移除重复目录和语言切换条，把 `[[wikilinks]]` 展开为纯文本，并保留原始数学公式。
- **NotebookLM**。[中文分片包](https://www.yuthon.com/today-i-learned/exports/til-notebooklm-zh.zip)默认按年份切分，每个文件最多包含 380,000 个中日韩字符或英文词元。单篇超出上限时，脚本依次尝试按二至四级标题拆分，保留来源信息。[清单](https://www.yuthon.com/today-i-learned/exports/manifest.json)记录各分片的计数和校验和。

可单独生成默认分片包，或改按主题分组并指定分片上限。

```bash
make export
make export ARGS="--group-by topic --max-words 300000"
```

## 新增笔记与分类

- 周报使用 `weekly/<YYYY>/<YYYY>W<ww>/README.zh-CN.md`。两处年份须一致。构建时按年份生成归档，最新一期排在最前。
- 专题笔记使用 `<category>/<YYYYMMDD>-<slug>/README.zh-CN.md`。目录名开头的八位日期用于排序。新增分类后，脚本会更新归档、搜索筛选和订阅源。如需自定义分类名称，请在 `site/til_corpus.py` 的 `CATEGORY_LABELS` 中添加一项，例如 `"systems": ("系统架构", "Systems")`。
- 英文译文放在同目录的 `README.md` 中。若其中有一行单独写着 `> No translation available yet.`，网站会跳过该译文。
- 将图片放在笔记同级的 `*.assets/` 目录，例如 `README.zh-CN.assets/`。构建时图片与笔记一起发布。根目录 README 引用的本地图片不随首页打包。

在 GitHub 上仍需维护两份根目录 README 的笔记链接。运行 `make check` 可检查目录命名和本地引用。

## 构建流程与主题维护

```mermaid
flowchart LR
    src["源笔记与图片"] --> corpus["til_corpus.py"]
    corpus --> prep["prepare_content.py"]
    corpus --> exp["export_llm.py"]
    prep --> hugo["Hugo Extended"]
    hugo --> pf["Pagefind"]
    hugo --> pages["site/public/"]
    pf --> pages
    exp --> pages
```

`site/til_corpus.py` 负责发现笔记、解析 Markdown、计算标题锚点和归类周报条目。`site/prepare_content.py` 将笔记转换到 `site/.build/`，改写相对链接，并生成首页元信息、分区目录和周报提纲。Hugo 使用 `_index.md` 组织目录，使用 `index.md` 和同级资源组织单篇笔记。导出脚本直接读取源笔记。构建产物、本地导出和下载的依赖均由 Git 忽略。

| 路径 | 用途 |
| --- | --- |
| `site/hugo.toml`、`site/i18n/` | 站点地址、双语配置、输出格式和界面文案 |
| `site/layouts/home.html` | 从已发布页面和周报提纲生成首页内容 |
| `site/layouts/_partials/docs/` | 覆盖主题的页首、菜单和页面标题，通过注入模板接入搜索、目录定位、主题切换和页脚链接 |
| `site/layouts/_markup/`、`site/layouts/_partials/til/` | 渲染图片、数学公式、KaTeX 字体和订阅条目 |
| `site/layouts/rss.xml`、`site/layouts/atom.xml`、`site/layouts/robots.txt` | 生成订阅源和站点地图声明 |
| `site/assets/styles/custom.css` | 站点布局、正文排版、代码高亮与搜索界面 |
| `site/assets/styles/journal.css` | 首页、年度归档和主题索引样式 |
| `site/static/katex/NOTICE.txt` | KaTeX 字体许可声明 |

更新依赖时，请核对版本和 SHA256 校验和。自动构建使用指定的 Hugo 版本，本地版本不一致时 Make 会发出提示。

| 依赖项 | 当前版本 | 配置位置 |
| --- | --- | --- |
| Hugo Extended | `0.171.0` | `Makefile` 与 `.github/workflows/pages.yml` |
| hugo-book | `v0.16.0` | `Makefile` 中的 `HUGO_BOOK_COMMIT`、`HUGO_BOOK_SHA256` |
| pagefind_extended | `v1.6.0` | `Makefile` 中的 `PAGEFIND_VERSION`、`PAGEFIND_SHA256_*` |

升级主题时，请对照新版模板核对上述覆盖文件、注入位置和 CSS 选择器，尤其是页首、归档和章节目录。可清理旧依赖后重新验证，再按上文运行浏览器检查。

```bash
make distclean && make check && make build
```

GitHub Actions 按 [Pages 工作流](../.github/workflows/pages.yml)运行 `make test` 和 `make build`。推送到 `master` 或手动触发工作流时，构建成功后会将 `site/public/` 发布到 GitHub Pages。

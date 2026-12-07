.DEFAULT_GOAL := help

HUGO ?= hugo
HUGO_VERSION := 0.171.0
HUGO_BOOK_COMMIT := c3319fd7fa8fa18f8f2c3dcaa4f7193652f88b15
HUGO_BOOK_SHA256 := 8385754facbc3ace7209ae2dcc9a8d6d1d62b0254b73efccacbae2cdc8e9d8d1
HUGO_BOOK_DIR := site/themes/hugo-book
HUGO_BOOK_STAMP := $(HUGO_BOOK_DIR)/.fetched-$(HUGO_BOOK_COMMIT)

HOST_OS := $(shell uname -s)
HOST_ARCH := $(patsubst aarch64,arm64,$(shell uname -m))
PAGEFIND_PLATFORM := $(HOST_OS)-$(HOST_ARCH)

PAGEFIND_VERSION := 1.6.0
PAGEFIND_BIN := site/.bin/pagefind_extended-v$(PAGEFIND_VERSION)-$(PAGEFIND_PLATFORM)
PAGEFIND_SHA256_DARWIN_ARM64 := 4b4b97af1ae233b53a388f1cb180f341c88f1e5e49b12406d9f2e725e8c4e6f8
PAGEFIND_SHA256_DARWIN_X64 := 9bc236d1551fe7fcd6f89eee37320246c2105bb3b8eb5aff58cf2e448b001056
PAGEFIND_SHA256_LINUX_X64 := 20a992fd64af2ee4fbf39b99245a1135303b6813f79af7ac72a5e27247919b07
PAGEFIND_SHA256_LINUX_ARM64 := 46bc248d9b9fa361044d90d7adce4e7fb42156da5256c16da3c7ca6fbc15c9eb

PYTHON ?= python3
DEFAULT_BASE_URL := https://www.yuthon.com/today-i-learned/
BASE_URL ?=
EFFECTIVE_BASE_URL := $(if $(BASE_URL),$(BASE_URL),$(DEFAULT_BASE_URL))
ARGS ?=

HUGO_BASE_URL_FLAG := $(if $(BASE_URL),--baseURL "$(BASE_URL)",)
VERIFY_SHA256 = $(PYTHON) -c 'import hashlib, pathlib, sys; p, exp = sys.argv[1], sys.argv[2]; act = hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest(); sys.exit(0 if act == exp else f"Error: SHA256 mismatch for {p}\n  expected: {exp}\n  actual:   {act}")'

.PHONY: help test check build export serve localize clean distclean _require-hugo

help: ## Show available targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

_require-hugo:
	@command -v $(HUGO) >/dev/null 2>&1 || { \
		echo "Error: '$(HUGO)' not found. Install Hugo Extended v$(HUGO_VERSION) (e.g. 'brew install hugo')." >&2; \
		exit 1; \
	}
	@ver="$$($(HUGO) version)"; \
	env_info="$$($(HUGO) env)"; \
	case "$$ver $$env_info" in \
		*extended*|*withdeploy*|*libwebp*) ;; \
		*) echo "Error: Hugo Extended is required (got: $$ver)." >&2; exit 1 ;; \
	esac; \
	case "$$ver" in \
		*"v$(HUGO_VERSION)"*) ;; \
		*) echo "Warning: expected Hugo v$(HUGO_VERSION), got: $$ver" >&2 ;; \
	esac

$(HUGO_BOOK_STAMP):
	@set -eu; \
	url="https://github.com/alex-shpak/hugo-book/archive/$(HUGO_BOOK_COMMIT).tar.gz"; \
	echo "Downloading hugo-book ($(HUGO_BOOK_COMMIT))..."; \
	themes_dir="$$(dirname $(HUGO_BOOK_DIR))"; \
	mkdir -p "$$themes_dir"; \
	tmp="$$(mktemp -d)"; \
	stage="$$themes_dir/.hugo-book.tmp.$$$$"; \
	trap 'rm -rf "$$tmp" "$$stage"' EXIT; \
	curl -fsSL "$$url" -o "$$tmp/hugo-book.tar.gz"; \
	$(VERIFY_SHA256) "$$tmp/hugo-book.tar.gz" "$(HUGO_BOOK_SHA256)"; \
	mkdir -p "$$stage"; \
	tar -xzf "$$tmp/hugo-book.tar.gz" -C "$$stage" --strip-components=1; \
	touch "$$stage/.fetched-$(HUGO_BOOK_COMMIT)"; \
	$(PYTHON) site/prepare_content.py --swap-dir "$$stage" "$(HUGO_BOOK_DIR)"

$(PAGEFIND_BIN):
	@set -eu; \
	case "$(PAGEFIND_PLATFORM)" in \
		Darwin-arm64) target="aarch64-apple-darwin"; sha256="$(PAGEFIND_SHA256_DARWIN_ARM64)" ;; \
		Darwin-x86_64) target="x86_64-apple-darwin"; sha256="$(PAGEFIND_SHA256_DARWIN_X64)" ;; \
		Linux-x86_64) target="x86_64-unknown-linux-musl"; sha256="$(PAGEFIND_SHA256_LINUX_X64)" ;; \
		Linux-arm64) target="aarch64-unknown-linux-musl"; sha256="$(PAGEFIND_SHA256_LINUX_ARM64)" ;; \
		*) echo "Error: Unsupported platform $(PAGEFIND_PLATFORM) for pagefind_extended" >&2; exit 1 ;; \
	esac; \
	url="https://github.com/Pagefind/pagefind/releases/download/v$(PAGEFIND_VERSION)/pagefind_extended-v$(PAGEFIND_VERSION)-$${target}.tar.gz"; \
	echo "Downloading pagefind_extended v$(PAGEFIND_VERSION) ($${target})..."; \
	tmp="$$(mktemp -d)"; \
	trap 'rm -rf "$$tmp"' EXIT; \
	curl -fsSL "$$url" -o "$$tmp/pagefind.tar.gz"; \
	$(VERIFY_SHA256) "$$tmp/pagefind.tar.gz" "$$sha256"; \
	tar -xzf "$$tmp/pagefind.tar.gz" -C "$$tmp"; \
	mkdir -p "$$(dirname "$@")"; \
	rm -f "site/.bin/pagefind_extended-v"*"-$(PAGEFIND_PLATFORM)"; \
	chmod +x "$$tmp/pagefind_extended" && touch "$$tmp/pagefind_extended" && mv "$$tmp/pagefind_extended" "$@"

test: ## Run unit tests
	$(PYTHON) -m unittest discover -s site/tests -v
	$(PYTHON) -m unittest discover -s .tools/tests -v

check: test ## Run unit tests and content validation checks
	$(PYTHON) site/prepare_content.py --check

build: _require-hugo $(HUGO_BOOK_STAMP) $(PAGEFIND_BIN) ## Build static site, LLM exports, and Pagefind search index
	$(PYTHON) site/prepare_content.py
	@set -eu; \
	tmp_name=".public.tmp.$$$$"; \
	tmp_pub="site/$$tmp_name"; \
	trap 'rm -rf "$$tmp_pub"' EXIT; \
	$(HUGO) --gc --minify --cleanDestinationDir -s site -d "$$tmp_name" $(HUGO_BASE_URL_FLAG); \
	rm -f "$$tmp_pub/minisearch.min.js"; \
	$(PYTHON) site/export_llm.py --root . --site-out "$$tmp_pub" --base-url "$(EFFECTIVE_BASE_URL)"; \
	$(PAGEFIND_BIN) --site "$$tmp_pub" --exclude-selectors ".book-breadcrumbs,.katex,[data-pagefind-ignore]"; \
	$(PYTHON) site/prepare_content.py --swap-dir "$$tmp_pub" site/public

export: ## Generate local LLM and NotebookLM Markdown exports in exports/
	$(PYTHON) site/export_llm.py --root . --exports-dir exports --base-url "$(EFFECTIVE_BASE_URL)" $(ARGS)

serve: _require-hugo $(HUGO_BOOK_STAMP) ## Prepare content and start local Hugo dev server
	$(PYTHON) site/prepare_content.py
	@echo "Note: Content is staged once at startup (re-run 'make serve' after editing source files)."
	@echo "Note: To preview Pagefind search locally, run 'make build BASE_URL=http://127.0.0.1:8080/ && python3 -m http.server -d site/public 8080'."
	$(HUGO) server --renderToMemory -s site $(HUGO_BASE_URL_FLAG)

localize: ## Localize external Markdown images (pass ARGS="...")
	uv run .tools/localize_markdown_images.py $(ARGS)

clean: ## Remove generated site build outputs and test/lint caches
	rm -rf site/.build site/public site/resources .hugo_build.lock site/.hugo_build.lock .ruff_cache .pytest_cache
	@for p in site/.public.tmp.* site/.public.old.* site/themes/.hugo-book.tmp.* site/themes/.hugo-book.old.*; do \
		[ -d "$$p" ] && [ ! -L "$$p" ] || continue; \
		case "$${p##*.}" in ""|*[!0-9]*) continue ;; esac; \
		rm -rf "$$p"; \
	done

distclean: clean ## Remove build outputs and downloaded dependencies (theme, Pagefind)
	rm -rf site/.bin site/themes

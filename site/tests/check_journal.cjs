// Run against a production build with Pagefind, using the same setup as check_weekly_anchors.cjs.
const assert = require("node:assert/strict");
const { chromium, webkit } = require("playwright");

const base = new URL(process.argv[2] || "http://127.0.0.1:8080/");
const url = path => new URL(path, base).href;

async function checkWidth(page, width) {
  await page.setViewportSize({ width, height: 844 });
  await page.evaluate(() => document.fonts.ready);
  const { overflow, article } = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    article: document.querySelector("article").getBoundingClientRect().width,
  }));
  assert.ok(overflow <= 1, `${page.url()} at ${width}px overflows by ${overflow}px`);
  return article;
}

async function checkHome(page, lang) {
  // The annual archive defines the latest published issue in each language.
  await page.goto(url(lang + "weekly/"));
  await page.locator("article li a").first().click();
  const latest = page.locator("article h3").first();
  const issue = await latest.locator("a").first().evaluate(a => a.href);
  const outline = page.locator("article details").first();
  if (await outline.count()) await outline.locator("summary").click();
  const expected = await outline.locator("a").evaluateAll((links, issue) =>
    links.filter(a => a.href.startsWith(issue + "#")).slice(0, 3).map(a => a.href), issue);
  await page.goto(url(lang));
  await checkWidth(page, 390);
  const top = await page.locator("article a").evaluateAll((links, issue) =>
    links.find(a => a.href === issue)?.getBoundingClientRect().top, issue);
  console.log(issue, "latest link top", top);
  assert.ok(top >= 0 && top <= 320, `Latest issue starts at ${top}px on mobile`);
  assert.equal(await page.locator(".til-latest h2 a").evaluate(a => a.href), issue);
  assert.deepEqual(await page.locator(".til-latest li a").evaluateAll(links => links.map(a => a.href)), expected);
  assert.ok(await page.locator('article a[hreflang="zh-CN"]').evaluateAll((links, dest) =>
    links.some(a => a.href === dest), url("topics/")));
  assert.equal(await page.locator(".book-toc:visible").count(), 0);
  await checkWidth(page, 320);
  return issue;
}

async function checkArchive(page) {
  const toggle = page.locator("#menu-control");
  const drawer = page.locator("#til-archive");
  const initialURL = page.url();
  const language = await page.locator(".book-header a[hreflang]").boundingBox();
  await toggle.focus();
  await page.keyboard.press("Enter");
  await drawer.waitFor();
  assert.ok(await drawer.locator('a[href*="/weekly/"]').count());
  await page.keyboard.press("Escape");
  await drawer.waitFor({ state: "hidden" });
  assert.ok(await toggle.evaluate(el => document.activeElement === el), "Archive lost keyboard focus");
  await toggle.click();
  await drawer.waitFor();
  // A click through the backdrop would otherwise follow the language link.
  if (language.x > (await drawer.boundingBox()).width) {
    await page.mouse.click(language.x + language.width / 2, language.y + language.height / 2);
  } else {
    await page.mouse.click(page.viewportSize().width - 5, 100);
  }
  await drawer.waitFor({ state: "hidden" });
  assert.equal(page.url(), initialURL);
}

async function checkReading(page, issue) {
  await page.goto(issue);
  assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).scrollBehavior), "auto");
  for (const width of [320, 390, 768, 896, 897, 1024, 1280, 1440, 1604]) {
    const article = await checkWidth(page, width);
    if (width === 897 || width === 1024) {
      assert.ok(article >= (width === 897 ? 550 : 660), `Only ${article}px for text at ${width}px`);
    }
    assert.equal(await page.locator(".book-toc").isVisible(), width > 896, `Outline at ${width}px`);
  }
  await checkArchive(page);
  const theme = page.locator(".book-header [data-til-theme-toggle]");
  for (const mode of ["light", "dark", "auto"]) {
    await theme.click();
    assert.equal(await page.locator("html").getAttribute("data-theme"), mode);
    if (mode === "dark") {
      await page.reload();
      assert.equal(await page.locator("html").getAttribute("data-theme"), mode);
    }
  }
  await page.evaluate(() => scrollTo({ top: 800, behavior: "instant" }));
  const search = page.locator(".til-reading-tools [data-til-search-open]");
  await search.waitFor({ state: "visible" });
  await search.focus();
  assert.ok(await search.evaluate(el => document.activeElement === el));
  await page.keyboard.press("Enter");
  await page.getByRole("searchbox").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("searchbox").waitFor({ state: "hidden" });
  assert.ok(await search.evaluate(el => document.activeElement === el && Math.abs(scrollY - 800) <= 2),
    "Closing search should return focus without moving the page");
  await page.locator("#til-back-to-top").click();
  await page.waitForFunction(() => scrollY === 0);
}

async function checkMobileOutline(page) {
  await checkWidth(page, 390);
  await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight / 2));
  const opener = page.locator("#til-chapters");
  const outline = page.locator(".book-toc");
  await opener.waitFor();
  const start = await page.evaluate(() => scrollY);
  await opener.click();
  await outline.waitFor();
  assert.equal(await opener.getAttribute("aria-expanded"), "true");
  await page.mouse.move(150, 100);
  await page.mouse.wheel(0, 300);
  await page.locator(".til-toc-title").click({ position: { x: 12, y: 16 } });
  assert.equal(await page.evaluate(() => scrollY), start);
  await page.keyboard.press("Escape");
  await outline.waitFor({ state: "hidden" });
  assert.ok(await opener.evaluate(el => document.activeElement === el));
  assert.equal(await page.evaluate(() => scrollY), start);
  await opener.click();
  await page.keyboard.press("Control+k");
  await page.getByRole("searchbox").waitFor();
  await outline.waitFor({ state: "hidden" });
  await page.keyboard.press("Escape");
  await page.getByRole("searchbox").waitFor({ state: "hidden" });
  assert.ok(await opener.evaluate(el => document.activeElement === el));
  assert.equal(await page.evaluate(() => scrollY), start);
  await opener.click();
  const target = outline.locator("a[href^='#']").first();
  const id = await target.evaluate(a => decodeURIComponent(a.hash.slice(1)));
  await target.click();
  await outline.waitFor({ state: "hidden" });
  await page.waitForFunction(id => decodeURIComponent(location.hash.slice(1)) === id &&
    Math.abs(document.getElementById(id).getBoundingClientRect().top) <= 2, id);
}

async function checkSearch(page) {
  await page.goto(url("en/"));
  await page.keyboard.press("Control+k");
  const input = page.getByRole("searchbox");
  await input.fill("Crypko");
  const archive = page.locator('.til-search-scope a[href$="/weekly/"]');
  assert.equal(await archive.evaluate(a => a.href), url("en/weekly/"));
  await page.locator('pagefind-results a[href*="/en/generative-ai/"]').first().waitFor();
  await page.keyboard.press("Control+k");
  assert.equal(await input.inputValue(), "Crypko");
  await page.locator('.til-search-scope a[href$="#search"]').click();
  await page.waitForURL(url("#search"));
  await input.fill('"vibench nohitqxpqwfz"');
  assert.equal(await archive.evaluate(a => a.href), url("weekly/"));
  await page.locator("pagefind-summary").filter({ hasText: "未找到" }).waitFor();
  await input.fill("Vibench");
  const result = page.locator('pagefind-results a[href*="#vibench"]').first();
  await result.waitFor();
  for (const filter of ["category", "year"]) {
    const dropdown = page.locator(`pagefind-filter-dropdown[filter="${filter}"]`);
    await dropdown.getByRole("combobox").click();
    await dropdown.getByRole("option").filter({ hasText: filter === "year" ? "2026" : "技术阅读汇总" }).click();
    await input.click();
  }
  await result.click();
  await page.locator("article mark.pagefind-highlight").first().waitFor({ state: "attached" });
  await page.evaluate(() => document.fonts.ready);
  await page.waitForFunction(() => {
    const heading = document.getElementById(decodeURIComponent(location.hash.slice(1)));
    const rect = heading?.getBoundingClientRect();
    return rect && rect.top >= -2 && rect.bottom <= innerHeight;
  });
  await page.route("**/pagefind/pagefind-component-ui.js", route => route.abort());
  await page.goto(base.href);
  await page.locator(".book-header [data-til-search-open]").click();
  await page.locator("#til-search-notice").waitFor();
}

async function checkMedia(page) {
  await page.goto(url("weekly/2025/2025W14/"));
  await checkWidth(page, 320);
  assert.ok((await page.locator("article video").first().boundingBox()).width <= 320);
  await page.goto(url("weekly/2025/2025W11/"));
  const image = page.locator("article img[loading=lazy]").first();
  await image.click();
  const dialog = page.locator("#til-lightbox[open]");
  await dialog.waitFor();
  assert.equal(await dialog.locator("img").evaluate(img => img.src), await image.evaluate(img => img.currentSrc));
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  await page.goto(url("generative-ai/20250127-gemini-2.0-flash-thinking-for-audio-transcription/"));
  // Capture the requested text without replacing the user's clipboard.
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", { value: { writeText: async text => { window.copied = text; } } });
  });
  await page.locator("article .til-copy-btn").first().click();
  assert.equal(await page.evaluate(() => window.copied), await page.locator("article pre code").first().textContent());
}

async function main() {
  for (const engine of [chromium, webkit]) {
    console.log(engine.name(), "journal");
    const browser = await engine.launch(engine === chromium ? { channel: process.env.CHROME_CHANNEL } : {});
    try {
      const page = await browser.newPage({ reducedMotion: "reduce" });
      page.setDefaultTimeout(10000);
      const issue = await checkHome(page, "");
      await checkHome(page, "en/");
      await checkReading(page, issue);
      await checkMobileOutline(page);
      await checkSearch(page);
      await checkMedia(page);
      const native = await browser.newPage({ javaScriptEnabled: false, viewport: { width: 390, height: 844 } });
      await native.goto(issue);
      assert.equal(await native.locator("[data-til-search-open]:visible").count(), 0);
      await checkArchive(native);
      await native.locator('label[for="toc-control"]').click();
      const link = native.locator(".book-toc a").first();
      await link.click();
      assert.ok(new URL(native.url()).hash);
    } finally {
      await browser.close();
    }
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});

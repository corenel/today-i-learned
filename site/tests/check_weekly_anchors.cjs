/*
 * Optional browser check for a served production build. With Playwright,
 * Chromium and WebKit installed outside the project, run from the repo root
 * (set NODE_PATH to that node_modules directory if needed).
 *
 * Terminal 1 (stop the server with Ctrl+C after testing)
 *   make build BASE_URL=http://127.0.0.1:8080/
 *   python3 -m http.server 8080 --bind 127.0.0.1 -d site/public
 *
 * Terminal 2 (a failed check exits nonzero)
 *   node site/tests/check_weekly_anchors.cjs http://127.0.0.1:8080/
 *
 * Set CHROME_CHANNEL=chrome to use an installed Google Chrome.
 */
const assert = require("node:assert/strict");
const { chromium, webkit } = require("playwright");

const base = new URL(process.argv[2] || "http://127.0.0.1:8080/");
const targets = {
  "2026W50": "pai-router连接异构模型服务与机器人执行的统一路由平台",
  "2026W49": "embodiverse面向开放世界异构本体与部署异常的通用物理智能评测基准",
  "2026W52": "roambench目标到达之外视觉语言模型的路线规划空间记录与建图评测",
};

function weeklyURL(week) {
  return new URL(`weekly/${week.slice(0, 4)}/${week}/`, base).href;
}

async function checkJump(page, id, mobile, clamped = false) {
  // Native fragment navigation and the outline update can land in different frames.
  await page.evaluate(async () => { await document.fonts.ready; });
  await page.waitForFunction(({ id, clamped }) => {
    const current = document.querySelector('.book-toc [aria-current="location"]');
    if (!current || decodeURIComponent(current.hash.slice(1)) !== id) return false;
    if (clamped) {
      return visualViewport.pageTop + visualViewport.height >=
        document.documentElement.scrollHeight - 2;
    }
    const rect = document.getElementById(id).getBoundingClientRect();
    return Math.abs(rect.top - visualViewport.offsetTop) <= 2;
  }, { id, clamped }, { timeout: 6000 });
  await page.waitForTimeout(clamped ? 1000 : 250);

  const result = await page.evaluate((id) => {
    const rect = document.getElementById(id).getBoundingClientRect();
    const view = visualViewport;
    const links = document.querySelectorAll(
      ".book-toc .til-toc-active, .book-toc [aria-current]"
    );
    const current = links[0];
    const box = current?.getBoundingClientRect();
    return {
      hash: decodeURIComponent(location.hash.slice(1)),
      offset: rect.top - view.offsetTop,
      bottom: rect.bottom - view.offsetTop,
      height: view.height,
      remaining: document.documentElement.scrollHeight - view.pageTop - view.height,
      active: links.length === 1 &&
        current.matches('.til-toc-active[aria-current="location"]') &&
        decodeURIComponent(current.hash.slice(1)) === id,
      // Scroll positions can round to whole CSS pixels.
      revealed: box && box.top >= -1 && box.bottom <= innerHeight + 1,
    };
  }, id);
  assert.equal(result.hash, id);
  if (clamped) {
    assert.ok(Math.abs(result.remaining) <= 2, "Expected end of document");
    assert.ok(result.offset > 2 && result.bottom <= result.height, "Expected visible heading");
  } else {
    assert.ok(Math.abs(result.offset) <= 2, `Heading drifted by ${result.offset}px`);
  }
  assert.ok(result.active, "Expected a single current link for the target");
  if (!mobile) assert.ok(result.revealed, "Current link outside the sidebar");
}

async function exercise(browser, week, mobile) {
  console.log(browser.browserType().name(), week, mobile ? "mobile" : "desktop");
  const id = targets[week];
  const url = weeklyURL(week);
  const fragment = "#" + encodeURIComponent(id);
  const page = await browser.newPage({
    viewport: { width: mobile ? 390 : 1440, height: 900 },
    isMobile: mobile, hasTouch: mobile,
  });
  await page.goto(url + fragment);
  if (week === "2026W52") {
    // An earlier diagram changes height when Mermaid replaces its source.
    await page.locator(".mermaid svg").waitFor({ state: "visible" });
  }
  await checkJump(page, id, mobile);

  await page.goto(url);
  const link = page.locator(`.book-toc a[href="#${id}"]`);
  if (mobile) {
    await page.locator('label[for="toc-control"]').tap();
    await link.tap();
  } else {
    await link.click();
  }
  await checkJump(page, id, mobile);
  if (!mobile) {
    // Reading elsewhere must not move the rail. Enter repeats the same hash.
    await link.focus();
    await page.evaluate(() => {
      document.querySelector(".book-toc-content").scrollTop = 800;
      window.scrollTo({ top: 0, behavior: "instant" });
    });
    await page.waitForFunction(() => scrollY === 0 &&
      !document.activeElement.classList.contains("til-toc-active"));
    const rail = page.locator(".book-toc-content");
    assert.equal(await rail.evaluate(el => el.scrollTop), 800);
    await page.keyboard.press("Enter");
    await checkJump(page, id, mobile);
    if (week === "2026W50") {
      // Bold styling previously wrapped this entry past the rail's bottom.
      const loopMax = "loopmax面向循环-transformer-的深层缓存复用与多块推测解码";
      await rail.evaluate(el => { el.scrollTop = 0; });
      await page.goto(url + "#" + encodeURIComponent(loopMax));
      await checkJump(page, loopMax, mobile);
    }
  }
  await page.close();
}

async function checkEndOfPage(browser) {
  console.log(browser.browserType().name(), "2025W10 end of page");
  // Keep both headings visible when the browser reaches its scroll limit.
  const page = await browser.newPage({ viewport: { width: 1440, height: 1080 } });
  await page.goto(weeklyURL("2025W10") + "#" + encodeURIComponent("播客"));
  await checkJump(page, "播客", false, true);
  // Leave the fragment in the URL while reading above the bottom.
  await page.evaluate(() => window.scrollBy({ top: -80, behavior: "instant" }));
  await page.locator('.book-toc a[href="#知识管理"][aria-current="location"]').waitFor();
  for (const id of ["播客", "acgn"]) {
    await page.locator(`.book-toc a[href="#${id}"]`).click();
    await checkJump(page, id, false, true);
  }
  await page.goBack();
  await checkJump(page, "播客", false, true);
  await page.goForward();
  await checkJump(page, "acgn", false, true);
  await page.close();
}

async function checkSlowMath(browser, week, width) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  let styles = 0, fonts = 0;
  await page.route(/\/katex\/.*\.(css|woff2)$/, async route => {
    if (route.request().resourceType() === "stylesheet") styles++;
    else fonts++;
    await new Promise(resolve => setTimeout(resolve, 1350));
    await route.continue();
  });
  await page.goto(weeklyURL(week) + "#" + encodeURIComponent(targets[week]));
  await checkJump(page, targets[week], false);
  const metrics = await page.evaluate(() => ({
    glyphWidth: document.querySelector(".katex-html .mathnormal").getBoundingClientRect().width,
    mathLoaded: Array.from(document.fonts).some(
      face => face.family === "KaTeX_Math" && face.status === "loaded"
    ),
  }));
  console.log(browser.browserType().name(), week, "slow math", { styles, fonts, ...metrics });
  assert.equal(styles, 1);
  assert.equal(fonts, 0);
  assert.ok(metrics.mathLoaded && metrics.glyphWidth > 0);
  await page.close();
}

async function main() {
  for (const engine of [chromium, webkit]) {
    const browser = await engine.launch(
      engine === chromium ? { channel: process.env.CHROME_CHANNEL } : {}
    );
    try {
      await checkEndOfPage(browser);
      await checkSlowMath(browser, "2026W50", 1440);
      await checkSlowMath(browser, "2026W49", 1024);
      await exercise(browser, "2026W50", false);
      await exercise(browser, "2026W49", false);
      await exercise(browser, "2026W50", true);
      await exercise(browser, "2026W52", false);
      await exercise(browser, "2026W52", true);
    } finally {
      await browser.close();
    }
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

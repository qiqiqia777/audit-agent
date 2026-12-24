// Optional browser companion for procurement_browser.py. Synthetic local sessions only.
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const { chromium } = createRequire(import.meta.url)("playwright");
const login = new URL(process.argv[2]);
assert.match(login.href, /^http:\/\/127\.0\.0\.1:\d+\/login$/);
const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 850 } });
    page.setDefaultTimeout(15000);
    await page.route("**/*", route => new URL(route.request().url()).origin === login.origin
        ? route.continue() : route.abort());
    const errors = [];
    page.on("response", response => {
        if (response.request().isNavigationRequest() && response.status() >= 400) {
            errors.push(response.status());
        }
    });
    const start = await page.goto(login.href);
    assert.equal(await start.headerValue("X-Procurement-Fixture"), "v2-12-simulated");
    await page.locator("[name=user]").fill("design");
    await page.locator("[name=password]").fill("demo");
    await page.locator("button").click();
    await page.locator('a[href="/requests/1"]').click();
    assert.deepEqual(errors, []);
    const scope = await page.locator("main").innerText();
    assert(scope.includes("回复：合计") && scope.includes("600 元是每席还是三个席位合计？"));
    assert(await page.locator("[value=approved]").isDisabled());
    console.log("Scope evidence visible; incomplete application blocked");
    await page.locator('a[href="/"]').click();
    await page.locator('a[href="/requests/2"]').click();
    assert((await page.locator("main").innerText()).includes("预计总额 2400.00"));
    assert(await page.locator("[value=approved]").isEnabled());
    await page.locator("[value=approved]").click();
    assert.deepEqual(errors, []);
    assert.match(await page.locator("main").innerText(), /已批准.*design.*已发送/);
    assert.equal(await page.locator("[value=approved]").count(), 0);
    console.log("Approved once; simulated notification shown");
} finally {
    await browser.close();
}

import assert from "node:assert/strict";
import { createRequire } from "node:module";

const { chromium } = createRequire(import.meta.url)("playwright");
const [login, id, total, expected, mode] = process.argv.slice(2);
assert.match(login, /^http:\/\/127\.0\.0\.1:\d+\/login$/);
assert.match(id, /^\d+$/);
const origin = new URL(login).origin;
const path = `/requests/${id}`;
const browser = await chromium.launch({ channel: "chrome", headless: true });

async function session(user) {
    const context = await browser.newContext({ baseURL: origin });
    context.setDefaultTimeout(8000);
    await context.route("**/*", route => new URL(route.request().url()).origin === origin
        ? route.continue() : route.abort());
    const page = await context.newPage();
    const response = await page.goto(login);
    assert.equal(await response.headerValue("X-Procurement-Fixture"), "pair-offline");
    await page.locator("[name=user]").fill(user);
    await page.locator("[name=password]").fill("demo");
    await page.locator("button").click();
    await page.waitForURL(origin + "/");
    return page;
}

try {
    const sales = await session("sales");
    assert.equal(await sales.locator(`a[href="${path}"]`).count(), 0);
    assert.equal((await sales.goto(path)).status(), 404);
    const page = await session("design");
    await page.locator(`a[href="${path}"]`).click();
    if (mode === "decision" || mode === "duplicates") await decision(page);
    else await waiting(page);
} finally {
    await browser.close();
}

async function waiting(page) {
    const send = page.locator("button[name=followup]");
    const content = () => page.locator("main").innerText();
    assert((await content()).replace(/\s+/g, "").includes(total.replace(/\s+/g, "")));
    assert.equal(await page.locator("[value=approved]").isDisabled(), mode !== "resume");
    assert.equal(await send.count(), mode === "resume" ? 0 : 1);
    if (mode === "start") {
        const stale = await page.context().newPage();
        await stale.goto(path);
        await send.click();
        assert.equal(await send.count(), 0);
        const conflict = stale.waitForResponse(r => r.url() === origin + path && r.request().method() === "POST");
        await stale.locator("button[name=followup]").click();
        assert.equal((await conflict).status(), 409);
    }
    assert.match(await content(), /补件发送第 1 次 · 已发送/);
    console.log("Waiting", mode, "foreign 404", mode === "start" ? "duplicate 409" : "");
}

async function decision(page) {
    assert((await page.locator("main").innerText()).includes("预计总额 " + total));
    if (expected) {
        const old = page.locator("[name=version]").first();
        const revision = Number(await old.inputValue());
        const changed = await page.request.post(origin + "/fixture/edit", {
            form: { csrf: await page.locator("[name=csrf]").first().inputValue() }, headers: { "X-Fixture": "pair-offline" }, timeout: 30000,
        });
        assert.equal(changed.status(), 200);
        assert.equal(await changed.text(), expected);
        const conflict = page.waitForResponse(r => r.url() === origin + path && r.request().method() === "POST");
        await page.locator("[value=approved]").click();
        assert.equal((await conflict).status(), 409);
        await page.goto(path);
        assert.equal(Number(await old.inputValue()), revision + 2);
        assert((await page.locator("main").innerText()).includes("预计总额 " + expected));
        console.log("Pre-edit approval blocked 409", total, "=>", expected);
    }
    const stale = await page.context().newPage();
    await stale.goto(path);
    const repeat = mode === "duplicates" ? await page.context().newPage() : null;
    if (repeat) await repeat.goto(path);
    await page.locator("[value=approved]").click();
    assert.match(await page.locator("main").innerText(), /已批准.*design.*已发送/);
    if (repeat) {
        const duplicate = repeat.waitForResponse(r => r.url() === origin + path && r.request().method() === "POST");
        await repeat.locator("[value=approved]").click();
        assert.equal((await duplicate).status(), 409);
        console.log("Repeated approval blocked 409");
    }
    const rejected = stale.waitForResponse(r => r.url() === origin + path && r.request().method() === "POST");
    await stale.locator("[value=rejected]").click();
    assert.equal((await rejected).status(), 409);
    await page.reload();
    assert.equal(await page.locator("[value=approved]").count(), 0);
    console.log("Browser verified", expected || total, "foreign 404, approved, duplicate 409");
}

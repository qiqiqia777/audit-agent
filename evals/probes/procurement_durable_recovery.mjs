// Standalone offline probe. Run with Node and the pi 1.8.0 packages described in docs/prd/procurement-v2-baseline.md.
import assert from "node:assert/strict";
import { fork } from "node:child_process";
import { once } from "node:events";
import { appendFileSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { BACKGROUND_CONTEXT as context } from "@earendil-works/chord/context";
import { createModels } from "@earendil-works/pi-ai/models";
import { fauxAssistantMessage, fauxProvider, fauxToolCall } from "@earendil-works/pi-ai/providers/faux";
import { createRegistry, defineExtension, defineTool, Harness } from "@earendil-works/pi-durable";
import { openNodeJsonlStorage } from "@earendil-works/pi-durable/storage/jsonl/node";
import { obj } from "@earendil-works/pi-schema";

const request = { type: "input", requestId: "review:42:v3", content: "Check the software policy." };
const policy = "SW-2: confirm the price basis.";

async function review(directory, cut) {
    const record = (event) => appendFileSync(join(directory, "calls.log"), event + "\n");
    // The parent terminates only this child, while the marked call is still in flight.
    async function pauseAt(point) {
        if (point === cut) {
            process.send(point);
            await once(process, "disconnect");
            throw new Error("Parent disconnected before terminating the test worker");
        }
    }

    const readPolicy = defineTool({
        name: "read_policy",
        description: "Read the fixed policy for the test application.",
        parameters: obj({}),
        replay: "safe",
        async execute() {
            record("read_policy");
            await pauseAt("before_commit");
            return { output: [{ type: "text", text: policy }] };
        },
    });
    const registry = createRegistry();
    registry.install(defineExtension({ name: "procurement", tools: [readPolicy] }));
    const provider = fauxProvider();
    const models = createModels();
    models.setProvider(provider.provider);
    const decide = async ({ messages }) => {
        const result = messages.find((message) => message.role === "toolResult");
        if (!result) {
            record("model:request_policy");
            return fauxAssistantMessage(fauxToolCall("read_policy", {}), { stopReason: "toolUse" });
        }
        assert.equal(result.toolName, "read_policy");
        assert.equal(result.content[0].text, policy);
        record("model:after_policy");
        await pauseAt("after_commit");
        return fauxAssistantMessage("Check the quoted scope.");
    };
    provider.setResponses([decide, decide]);
    const storage = await openNodeJsonlStorage(join(directory, "state"), context, { fsync: true });
    const harness = await Harness.open(storage, { models, registry }, context);
    try {
        const chat = await harness.root(context, { agent: { model: { provider: "faux", modelId: "faux-1" } } });
        const submission = await chat.submit(request, context);
        record("submission:" + submission.id);
        const settled = await submission.wait(context);
        assert.equal(settled.status, "done");
        const { items } = await chat.entries({}, 20, undefined, context);
        assert.equal(items.filter((entry) => entry.kind === "pi.tool-result").length, 1);
        assert.equal(items.filter((entry) => entry.kind === "pi.user").length, 1);
    } finally {
        await harness.close(context);
    }
}

async function run(cut, expected) {
    const directory = mkdtempSync(join(tmpdir(), "procurement-pi-"));
    const child = fork(new URL(import.meta.url), [directory, cut], { windowsHide: true });
    const exited = once(child, "exit");
    try {
        const point = await Promise.race([
            once(child, "message").then(([name]) => name),
            exited.then(() => { throw new Error("Child exited before " + cut); }),
            new Promise((_, reject) => setTimeout(() => reject(new Error("Timed out at " + cut)), 15000).unref()),
        ]);
        assert.equal(point, cut);
        assert.ok(child.kill("SIGKILL"));
        await exited;
        await Promise.race([
            review(directory, "resume"),
            new Promise((_, reject) => setTimeout(() => reject(new Error("Recovery timed out")), 15000).unref()),
        ]);
        const events = readFileSync(join(directory, "calls.log"), "utf8").trim().split("\n");
        const submissions = events.filter((event) => event.startsWith("submission:"));
        assert.equal(submissions.length, 2);
        assert.equal(submissions[0], submissions[1]);
        const calls = events.filter((event) => !event.startsWith("submission:"));
        assert.deepEqual(calls, expected);
        console.log(cut, calls.join(" -> "));
    } finally {
        if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
        await exited;
        rmSync(directory, { recursive: true, force: true });
    }
}

if (process.send && process.argv[3]) {
    await review(process.argv[2], process.argv[3]);
} else {
    await run("before_commit", ["model:request_policy", "read_policy", "read_policy", "model:after_policy"]);
    await run("after_commit", ["model:request_policy", "read_policy", "model:after_policy", "model:after_policy"]);
}

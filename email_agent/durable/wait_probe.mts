// V2-09 isolation probe. No business endpoints, credentials or side effects.
import { readFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { BACKGROUND_CONTEXT as ctx } from "@earendil-works/chord/context";
import { createModels } from "@earendil-works/pi-ai/models";
import { obj, str } from "@earendil-works/pi-schema";
import { createRegistry, defineExtension, defineSignal, defineTask, Harness } from "@earendil-works/pi-durable";
import { openNodeSqliteStorage } from "@earendil-works/pi-durable/storage/sqlite/node";

const input = JSON.parse(readFileSync(0, "utf8"));
const resume = defineSignal({ name: "probe.event", version: 1, schema: obj({ reason: str() }) });
const wait = defineTask<string, { phase: "park" | "check" }, string>({
    name: "probe.wait", version: 1,
    initial: () => ({ phase: "park" }),
    phases: {
        park: (task, runtime, context) => runtime.commit(() => ({
            status: "sleeping", signals: [resume.key(task.input)], checkpoint: { phase: "check" }
        }), context),
        check: async (task, runtime, context) => {
            const event = await runtime.readSignal(resume, task.input, context);
            if (event?.kind !== "value" || event.value.reason !== task.input) throw Error("Invalid wake");
            await runtime.commit(() => ({
                status: "terminal", outcome: { status: "completed", result: task.input }
            }), context);
        }
    },
    abort: (_, runtime, context) => runtime.commit(() => ({
        status: "terminal", outcome: { status: "aborted" }
    }), context)
});
const registry = createRegistry();
registry.install(defineExtension({ name: "probe", tasks: [wait] }));
const storage = await openNodeSqliteStorage(input.path);
const harness = await Harness.open(storage, { registry, models: createModels(), onWake: () => {} }, ctx);
try {
    if (input.id === undefined) {
        const root = await harness.root(ctx);
        const id = await root.commit(tx => tx.createTask(wait, input.reason, {
            ownership: { kind: "conversation" }
        }), ctx);
        harness.resume();
        while ((await harness.getTask(id, ctx))?.state.status !== "sleeping" || harness.wake().active) {
            await delay(5);
        }
        process.stdout.write(JSON.stringify({ id, active: harness.wake().active }));
    } else {
        const task = await harness.getTask(input.id, ctx);
        if (task?.input !== input.reason) throw Error("Unexpected wait");
        const delivery = await harness.signal(input.id, resume, input.reason, { reason: input.reason }, ctx);
        const outcome = (await harness.waitForTask(input.id, ctx)).state.outcome;
        process.stdout.write(JSON.stringify({ delivery, outcome }));
    }
} finally {
    await harness.close(ctx);
}

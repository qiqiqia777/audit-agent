// Passive execution only. PostgreSQL owns the decision and all business effects.
import { readFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { BACKGROUND_CONTEXT as ctx } from "@earendil-works/chord/context";
import { createModels } from "@earendil-works/pi-ai/models";
import { obj, str } from "@earendil-works/pi-schema";
import { createRegistry, defineDoc, defineExtension, defineSignal, defineTask, Harness } from "@earendil-works/pi-durable";
import { openNodeSqliteStorage } from "@earendil-works/pi-durable/storage/sqlite/node";

const input = JSON.parse(readFileSync(0, "utf8"));
const resume = defineSignal({ name: "purchase.event", version: 1, schema: obj({ binding: str(), event: str() }) });
const wait = defineTask<string, { phase: "park" | "check" }, string>({
    name: "purchase.wait", version: 1,
    initial: () => ({ phase: "park" }),
    phases: {
        park: (task, runtime, context) => runtime.commit(() => ({
            status: "sleeping", signals: [resume.key(task.input)], checkpoint: { phase: "check" }
        }), context),
        check: async (task, runtime, context) => {
            const event = await runtime.readSignal(resume, task.input, context);
            if (event?.kind !== "value" || event.value.binding !== task.input) throw Error("Invalid wake");
            await runtime.commit(() => ({
                status: "terminal", outcome: { status: "completed", result: event.value.event }
            }), context);
        }
    },
    abort: (_, runtime, context) => runtime.commit(() => ({
        status: "terminal", outcome: { status: "aborted" }
    }), context)
});
const registry = createRegistry();
registry.install(defineExtension({ name: "purchase", tasks: [wait] }));
const storage = await openNodeSqliteStorage(input.path);
const harness = await Harness.open(storage, { registry, models: createModels(), onWake: () => {} }, ctx);
const binding = defineDoc({
    kind: "purchase.binding", version: 1, scope: "conversation", history: "latest", fork: "initial",
    initial: () => ({ key: input.binding, task: null }), checkpointWhen: () => false
});
try {
    const root = await harness.root(ctx);
    // The id and the task are committed together, even if stdout is lost.
    const id = await root.commit(async tx => {
        const doc = await tx.doc(binding, root.id);
        if (doc.key !== input.binding) throw Error("Wrong execution");
        if (doc.task === null) {
            if (input.id !== undefined) throw Error("Missing wait");
            doc.task = await tx.createTask(wait, doc.key, { ownership: { kind: "conversation" } });
        }
        return doc.task;
    }, ctx);
    if (input.id !== undefined && input.id !== id) throw Error("Wrong task");
    if (!input.event) {
        harness.resume();
        while (true) {
            const current = await harness.getTask(id, ctx);
            if (!current || current.state.status === "terminal") throw Error("Wait ended");
            if (current.state.status === "sleeping" && !harness.wake().active) break;
            await delay(5);
        }
        process.stdout.write(JSON.stringify({ id, active: false }));
    } else {
        const delivery = await harness.signal(id, resume, input.binding, {
            binding: input.binding, event: input.event
        }, ctx);
        if (!["delivered", "duplicate", "closed"].includes(delivery)) throw Error("Wake rejected");
        const outcome = (await harness.waitForTask(id, ctx)).state.outcome;
        process.stdout.write(JSON.stringify({ id, delivery, outcome }));
    }
} finally {
    await harness.close(ctx);
}

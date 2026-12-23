// One admitted execution per process. Only the caller can commit business effects.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { BACKGROUND_CONTEXT as ctx } from "@earendil-works/chord/context";
import { createModels } from "@earendil-works/pi-ai/models";
import { fauxProvider, fauxAssistantMessage, fauxToolCall } from "@earendil-works/pi-ai/providers/faux";
import { createRegistry, defineExtension, defineTool, defineDoc, Harness } from "@earendil-works/pi-durable";
import { openNodeSqliteStorage } from "@earendil-works/pi-durable/storage/sqlite/node";

// Python owns the model transport. No credentials in Node.
const pipe = process.argv[2] === "--model-pipe"
    ? (await import("node:readline")).createInterface({input:process.stdin})[Symbol.asyncIterator]()
    : undefined;
const input = JSON.parse(pipe ? (await pipe.next()).value : readFileSync(0, "utf8"));
const { path, execution, contract, budget, cut } = input;
const audit = new DatabaseSync(path);
audit.exec("CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY, kind TEXT NOT NULL)");
const log = audit.prepare("INSERT INTO attempts(kind) VALUES (?)");
const history = () => audit.prepare("SELECT kind FROM attempts ORDER BY id").all().map(row => row.kind);
const calls = () => history().filter(name => name === "model").length;

function interrupt(at: string) {
    if (at === cut) process.kill(process.pid, "SIGKILL");
}

const registry = createRegistry();
const tools = contract.tools.map(spec => defineTool({
    name: spec.name, description: spec.description, parameters: spec.schema,
    // Even submit is a proposal. No writes or network I/O in a replayable tool.
    replay: "safe",
    async execute(args) {
        log.run(spec.name);
        let value = spec.name === contract.submit ? args : contract.reads[spec.name];
        if (pipe && contract.validateIntake && spec.name === contract.submit) {
            process.stdout.write(JSON.stringify({ validate: args }) + "\n");
            value = JSON.parse((await pipe.next()).value);
        }
        if (spec.name === contract.breakpoint) interrupt("before_commit");
        return { output: [{ type: "text", text: JSON.stringify(value) }] };
    }
}));
registry.install(defineExtension({ name: contract.module, tools }));

// Offline model follows the already committed transcript, also after a restart.
const model = fauxProvider();
const models = createModels();
models.setProvider(model.provider);
async function respond({ messages, systemPrompt }) {
    if (input.historyOnly) throw Error("Expired execution");
    if (contract.validateIntake && messages.some(m =>
        m.role === "toolResult" && m.toolName === contract.submit && !m.isError &&
        JSON.parse(m.content[0].text).accepted === true
    )) return fauxAssistantMessage("受理提案已通过校验，等待后端提交。");
    if (calls() >= budget) process.exit(72);
    log.run("model");
    if (pipe) {
        // The adapter may supply an empty system message. The durable binding
        // already pins the trusted instructions for this execution.
        const instructions = contract.instructions || systemPrompt;
        const history = instructions ? messages.filter(m => m.role !== "system") : messages;
        process.stdout.write(JSON.stringify({messages: history, systemPrompt: instructions}) + "\n");
        const reply = JSON.parse((await pipe.next()).value);
        const blocks = (reply.tool_calls ?? []).map(c =>
            fauxToolCall(c.function.name, JSON.parse(c.function.arguments), {id:c.id}));
        if (!blocks.length) return fauxAssistantMessage(reply.content ?? "");
        if (reply.content) blocks.unshift({type:"text", text:reply.content});
        return fauxAssistantMessage(blocks, {stopReason:"toolUse"});
    }
    if (cut === "hold_model" && calls() === 1) {
        // Deterministic interleaving for the offline PostgreSQL concurrency test.
        const barrier = new Int32Array(new SharedArrayBuffer(4));
        const deadline = Date.now() + 35000;
        writeFileSync(path + ".blocked", "");
        while (!existsSync(path + ".release")) {
            if (Date.now() > deadline) throw Error("Test barrier expired");
            Atomics.wait(barrier, 0, 0, 25);
        }
    }
    const done = new Set(messages.filter(m => m.role === "toolResult").map(m => m.toolName));
    if (done.has(contract.submit)) return fauxAssistantMessage("提议已提交，等待后端核验。");
    const missing = contract.script.reads.filter(name => !done.has(name));
    if (missing.length) {
        return fauxAssistantMessage(missing.map(name => fauxToolCall(name, {})), { stopReason: "toolUse" });
    }
    interrupt("after_commit");
    return fauxAssistantMessage(fauxToolCall(contract.submit, contract.script.proposal), { stopReason: "toolUse" });
}
model.setResponses(Array.from({length: budget + 1}, () => respond));

const binding = defineDoc({
    kind: "execution.binding", version: 1, scope: "conversation", history: "latest", fork: "initial",
    initial: () => ({ execution, digest: input.digest }), checkpointWhen: () => false
});
const storage = await openNodeSqliteStorage(path);
const harness = await Harness.open(storage, { models, registry, settings: {
    toolExecution: "sequential", compaction: { enabled: false }
}}, ctx);
try {
    const chat = await harness.root(ctx, { agent: {
        model: { provider: model.provider.id, modelId: "faux-1" }, instructions: contract.instructions
    }});
    await chat.commit(async tx => {
        const doc = await tx.doc(binding, chat.id);
        if (doc.execution !== execution || doc.digest !== input.digest) throw Error("Mismatched execution");
    }, ctx);
    if (!input.historyOnly) {
        const submission = await chat.submit({type:"input", requestId:execution, content:contract.prompt}, ctx);
        if ((await submission.wait(ctx)).status !== "done") throw Error("Incomplete review");
        interrupt("after_submission");
    }
    // Recover prerequisites from actual committed results, never from requested calls.
    const results = [];
    let cursor;
    do {
        const page = await chat.entries({order:"ascending"}, 100, cursor, ctx);
        for (const entry of page.items) {
            for (const message of entry.model ?? []) {
                if (message.role !== "toolResult") continue;
                if (message.isError && contract.validateIntake) continue;
                if (message.isError || message.content.length !== 1) throw Error("Invalid result");
                results.push({name:message.toolName, value:JSON.parse(message.content[0].text)});
            }
        }
        cursor = page.next;
    } while (cursor !== undefined);
    if (pipe) await pipe.return?.();
    process.stdout.write(JSON.stringify({execution, results, attempts:history(), calls:calls()}) + "\n");
} finally {
    await harness.close(ctx);
    audit.close();
}

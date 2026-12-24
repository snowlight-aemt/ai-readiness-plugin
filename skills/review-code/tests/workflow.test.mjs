import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";

const src = readFileSync(new URL("../workflow.js", import.meta.url), "utf8").replace("export const meta", "const meta");
const AsyncFunction = (async () => {}).constructor;

// Workflow 런타임의 agent·parallel·phase를 흉내 낸다.
const run = (args, agent) => new AsyncFunction("args", "agent", "parallel", "phase", src)(
  args,
  agent,
  thunks => Promise.all(thunks.map(async t => { try { return await t(); } catch { return null; } })),
  () => {},
);
const report = { scope: "s", findings: [] };

test("리뷰어 3개를 플러그인 에이전트로 띄운다", async () => {
  const calls = [];
  const result = await run({ codeRoot: "/c", diffPath: "/d", untracked: ["a"] }, async (prompt, opts) => {
    calls.push({ prompt, opts });
    return report;
  });
  assert.deepEqual(calls.map(c => c.opts.agentType), [
    "ai-readiness:review-correctness", "ai-readiness:review-security", "ai-readiness:review-conventions",
  ]);
  for (const { prompt, opts } of calls) {
    assert.match(prompt, /코드 루트: \/c\ndiff 파일: \/d\n추적 안 된 파일: a/);
    assert.ok(existsSync(new URL(`../../../agents/${opts.agentType.split(":")[1]}.md`, import.meta.url)));
  }
  assert.ok(result.every(r => r.reviewed));
});

test("실패한 차원은 지적 없음이 아니라 reviewed: false다", async () => {
  const result = await run({ codeRoot: "/c", targetPath: "/t" }, async (_, { label }) => {
    if (label === "security") throw new Error("x");
    return label === "conventions" ? null : report;
  });
  assert.deepEqual(result.map(r => r.reviewed), [true, false, false]);
});

test("대상이 없으면 실행하지 않는다", async () => {
  await assert.rejects(run(undefined, async () => report));
  await assert.rejects(run({ codeRoot: "/c" }, async () => report));
});

import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("../post-review.mjs", import.meta.url));

// 네트워크 없이 가짜 gh로 실행한다.
function run({ state = "OPEN", reviews = [], sha = "abc", extra = [], author } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "post-review-"));
  const posted = join(dir, "posted.json");
  writeFileSync(join(dir, "reviews.json"), JSON.stringify([reviews]));
  writeFileSync(join(dir, "files.json"), JSON.stringify([[
    { filename: "a.ts", patch: "@@ -1,2 +1,3 @@\n x\n-old\n+new\n+two\n\\ No newline at end of file" },
    { filename: "image.png" },
  ]]));
  writeFileSync(join(dir, "gh"), `#!/bin/bash
case "$*" in
  "pr view"*) echo '{"state":"${state}","headRefOid":"abc"}';;
  *POST*) cat > '${posted}'; echo '{"html_url":"https://example.test/review"}';;
  */reviews) cat '${dir}/reviews.json';;
  */files) cat '${dir}/files.json';;
esac
`, { mode: 0o755 });
  const input = join(dir, "review.json");
  writeFileSync(input, JSON.stringify({
    body: "요약", comments: [{ path: "a.ts", line: 3, body: "안" }, { path: "a.ts", line: 4, body: "밖" }],
  }));
  const result = spawnSync(process.execPath, [script, "9", sha, input, ...extra], {
    encoding: "utf8", env: { ...process.env, PATH: dir + delimiter + process.env.PATH, ...(author && { REVIEW_AUTHOR: author }) },
  });
  return { ...result, posted: existsSync(posted) ? JSON.parse(readFileSync(posted, "utf8")) : null };
}

test("diff 안의 지적은 인라인으로, 밖의 지적은 요약으로 게시한다", () => {
  const { status, stdout, posted } = run();
  assert.equal(status, 0);
  assert.equal(stdout.trim(), "https://example.test/review");
  assert.equal(posted.event, "COMMENT");
  assert.deepEqual(posted.comments, [{ path: "a.ts", line: 3, side: "RIGHT", body: "안" }]);
  assert.match(posted.body, /diff 밖의 지적\n\n`a\.ts:4`\n\n밖/);
});

test("게시하면 안 되는 상태에서는 멈춘다", () => {
  const marked = { commit_id: "abc", body: "x 🤖 Claude Code `/review-code`로 작성" };
  for (const options of [{ state: "CLOSED" }, { sha: "old" }, { reviews: [marked] }]) {
    const { status, stderr, posted } = run(options);
    assert.equal(status, 1);
    assert.match(stderr, /게시하지 않음/);
    assert.equal(posted, null);
  }
});

test("--dry-run은 게시하지 않고 요청만 출력한다", () => {
  const { status, stdout, posted } = run({ extra: ["--dry-run"] });
  assert.equal(status, 0);
  assert.equal(JSON.parse(stdout).comments.length, 1);
  assert.equal(posted, null);
});

test("REVIEW_AUTHOR로 작성자를 바꾸고, 중복은 같은 작성자끼리만 확인한다", () => {
  const byClaude = { commit_id: "abc", body: "x 🤖 Claude Code `/review-code`로 작성" };
  const { status, posted } = run({ author: "Codex", reviews: [byClaude] });
  assert.equal(status, 0);
  assert.match(posted.body, /🤖 Codex로 작성$/);

  const byCodex = { commit_id: "abc", body: "x 🤖 Codex로 작성" };
  assert.equal(run({ author: "Codex", reviews: [byCodex] }).status, 1);
});

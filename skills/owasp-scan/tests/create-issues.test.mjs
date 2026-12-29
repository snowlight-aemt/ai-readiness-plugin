import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("../scripts/create-issues.mjs", import.meta.url));
const finding = {
  severity: "major", owasp: "A01", cwe: "CWE-639", file: "src/a.ts", symbol: "DELETE", title: "제목", body: "본문",
};

// 네트워크 없이 가짜 gh로 실행한다.
function run({ visibility = "PRIVATE", findings = [finding], existing = [], extra = [] } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "create-issues-"));
  const created = join(dir, "created.txt");
  writeFileSync(join(dir, "issues.json"), JSON.stringify(existing));
  writeFileSync(join(dir, "gh"), `#!/bin/bash
case "$*" in
  "repo view"*) echo '{"nameWithOwner":"o/r","visibility":"${visibility}","hasIssuesEnabled":true}';;
  "issue list"*) cat '${dir}/issues.json';;
  "issue create"*) cat >> '${created}'; echo 'https://example.test/issues/7';;
esac
`, { mode: 0o755 });
  const input = join(dir, "findings.json");
  writeFileSync(input, JSON.stringify(findings));
  const result = spawnSync(process.execPath, [script, input, ...extra], {
    encoding: "utf8", env: { ...process.env, PATH: dir + delimiter + process.env.PATH },
  });
  return { ...result, created: existsSync(created) ? readFileSync(created, "utf8") : null };
}

test("비공개 저장소에 지적을 표식과 함께 등록한다", () => {
  const { status, stdout, created } = run();
  assert.equal(status, 0);
  assert.match(stdout, /등록함: https:\/\/example\.test\/issues\/7/);
  assert.match(created, /^본문\n\n<!-- owasp-scan:[0-9a-f]{16} -->\n$/);
});

test("비공개가 아닌 저장소에는 등록하지 않는다", () => {
  for (const visibility of ["PUBLIC", "INTERNAL"]) {
    const { status, stdout, created } = run({ visibility });
    assert.equal(status, 0);
    assert.match(stdout, /등록하지 않음/);
    assert.equal(created, null);
  }
});

test("제목이 바뀌어도 같은 지적은 닫힌 이슈까지 찾아 건너뛴다", () => {
  const body = run().created;
  const { stdout, created } = run({
    findings: [{ ...finding, title: "다른 제목" }], existing: [{ number: 3, state: "CLOSED", body }],
  });
  assert.match(stdout, /건너뜀: #3 \(CLOSED\)/);
  assert.equal(created, null);
});

test("--dry-run은 등록하지 않는다", () => {
  const { status, stdout, created } = run({ extra: ["--dry-run"] });
  assert.equal(status, 0);
  assert.match(stdout, /등록 예정: \[보안\]\[major\] 제목 \(A01\)/);
  assert.equal(created, null);
});

test("값이 빠진 지적이 있으면 아무것도 등록하지 않고 실패한다", () => {
  const { status, stderr, created } = run({ findings: [finding, { ...finding, symbol: "" }] });
  assert.equal(status, 1);
  assert.match(stderr, /findings\[1\]에 빠진 값: symbol/);
  assert.equal(created, null);
});

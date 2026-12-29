#!/usr/bin/env node
// 사용법: node create-issues.mjs <findings.json> [--dry-run]
// 비공개 GitHub 저장소에만 지적을 이슈로 등록한다. 같은 지적은 다시 등록하지 않는다.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

const args = process.argv.slice(2);
const dryRun = args.includes("--dry-run");
const path = args.find((a) => !a.startsWith("--"));
const gh = (a, input) =>
  execFileSync("gh", a, { input, encoding: "utf8", maxBuffer: 256 * 1024 * 1024, stdio: ["pipe", "pipe", "pipe"] });
const reason = (e) => String(e.stderr || e.message).trim().split("\n")[0];
const stop = (why) => {
  console.log(`등록하지 않음: ${why}`);
  process.exit(0);
};

const REQUIRED = ["severity", "owasp", "cwe", "file", "symbol", "title", "body"];
const findings = JSON.parse(readFileSync(path, "utf8"));
for (const [i, f] of findings.entries()) {
  const missing = REQUIRED.filter((k) => !f[k]);
  if (missing.length) {
    console.error(`findings[${i}]에 빠진 값: ${missing.join(", ")}`);
    process.exit(1);
  }
}
if (!findings.length) stop("지적이 없음");

let repo;
try {
  repo = JSON.parse(gh(["repo", "view", "--json", "nameWithOwner,visibility,hasIssuesEnabled"]));
} catch (e) {
  stop(`gh로 GitHub 저장소를 확인할 수 없음 (${reason(e)})`);
}
if (repo.visibility !== "PRIVATE") stop(`비공개 저장소가 아님 (${repo.visibility}). 고치기 전 취약점이 노출될 수 있음`);
if (!repo.hasIssuesEnabled) stop("저장소의 이슈 기능이 꺼져 있음");

// 줄 번호와 제목은 스캔마다 달라질 수 있어 키에 넣지 않는다.
const marker = (f) =>
  `<!-- owasp-scan:${createHash("sha256").update([f.cwe, f.file, f.symbol].join("|")).digest("hex").slice(0, 16)} -->`;

const R = ["--repo", repo.nameWithOwner];
let existing;
try {
  existing = JSON.parse(gh(["issue", "list", ...R, "--state", "all", "--limit", "5000", "--json", "number,state,body"]));
} catch (e) {
  stop(`기존 이슈를 읽을 수 없어 중복을 가릴 수 없음 (${reason(e)})`);
}

let failed = false;
for (const f of findings) {
  const mark = marker(f);
  const title = `[보안][${f.severity}] ${f.title} (${f.owasp})`;
  const found = existing.find((i) => i.body?.includes(mark));
  if (found) {
    console.log(`건너뜀: #${found.number} (${found.state}) ${title}`);
    continue;
  }
  if (dryRun) {
    console.log(`등록 예정: ${title}`);
    continue;
  }
  try {
    const url = gh(["issue", "create", ...R, "--title", title, "--body-file", "-"], `${f.body}\n\n${mark}\n`).trim();
    console.log(`등록함: ${url} ${title}`);
    existing.push({ number: url.split("/").pop(), state: "OPEN", body: mark });
  } catch (e) {
    failed = true;
    console.error(`등록 실패: ${title} (${reason(e)})`);
  }
}
process.exit(failed ? 1 : 0);

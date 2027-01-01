import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("../scripts/render-report.mjs", import.meta.url));
const report = `# OWASP Top 10:2025 보안 스캔

- 대상: demo @ abc1234

## 요약
critical 1 · major 0 · minor 0 · 확인 필요 0

## 항목별 판정
| 항목 | 판정 | 근거 |
|---|---|---|
| A05 Injection | 취약 | \`a | b\` 확인 |

## 지적
### [critical] 제목 <img src=x onerror=1>
- 항목: A05 · CWE-79
- 상태: 확정
- 수정안: **이스케이프**한다.

\`\`\`html
<script>alert(1)</script>
\`\`\`

## 강화 제안
## 점검하지 못한 범위
- 없음
`;

function render(name = "owasp.md") {
  const input = join(mkdtempSync(join(tmpdir(), "render-report-")), name);
  writeFileSync(input, report);
  return { ...spawnSync(process.execPath, [script, input], { encoding: "utf8" }), input };
}

test("같은 폴더에 HTML을 만들고 원본은 그대로 둔다", () => {
  const { status, stdout, input } = render();
  assert.equal(status, 0);
  assert.equal(stdout.trim(), input.replace(/\.md$/, ".html"));
  assert.equal(readFileSync(input, "utf8"), report);
});

test("보고서의 개수·판정·지적을 옮긴다", () => {
  const html = readFileSync(render().stdout.trim(), "utf8");
  assert.match(html, /<li class="bad"><b>1<\/b><span>critical<\/span>/);
  assert.match(html, /<td><span class="badge bad">취약<\/span><\/td><td><code>a \| b<\/code> 확인<\/td>/);
  assert.equal(html.match(/<article class="card"/g).length, 1);
  assert.match(html, /<dt>수정안<\/dt><dd><strong>이스케이프<\/strong>한다\.<\/dd>/);
});

test("인용한 코드가 HTML로 실행되지 않는다", () => {
  const html = readFileSync(render().stdout.trim(), "utf8");
  assert.doesNotMatch(html, /<script|<img/);
  assert.match(html, /default-src 'none'/);
});

test("Markdown 파일이 아니면 쓰지 않고 실패한다", () => {
  const { status, stderr } = render("owasp.txt");
  assert.equal(status, 1);
  assert.match(stderr, /사용법/);
});

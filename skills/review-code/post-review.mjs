// 리뷰 결과를 PR 리뷰 1개(요약 + 인라인 코멘트)로 게시한다.
// 사용법: node post-review.mjs <PR 번호> <리뷰한 커밋 SHA> <review.json> [--dry-run]
// REVIEW_AUTHOR 환경 변수로 작성자 표시를 바꾼다. 중복 확인도 이 표시를 기준으로 한다.
// review.json: { "body": "요약", "comments": [{ "path", "line", "body" }] }
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";

const MARKER = `🤖 ${process.env.REVIEW_AUTHOR || "Claude Code `/review-code`"}로 작성`;
const [pr, sha, file, flag] = process.argv.slice(2);
const dryRun = flag === "--dry-run";

function gh(args, input) {
  return execFileSync("gh", args, { input, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 });
}

function stop(message) {
  console.error(`게시하지 않음: ${message}`);
  process.exit(1);
}

if (!/^\d+$/.test(pr ?? "") || !sha || !file) stop("인자는 <PR 번호> <커밋 SHA> <review.json> 순서다");

const { state, headRefOid } = JSON.parse(gh(["pr", "view", pr, "--json", "state,headRefOid"]));
if (state !== "OPEN" && !dryRun) stop(`PR #${pr}이 열려 있지 않다 (${state})`);
if (headRefOid !== sha) stop(`리뷰한 커밋 ${sha}이 PR의 최신 커밋 ${headRefOid}과 다르다`);

const reviews = JSON.parse(gh(["api", "--paginate", "--slurp", `repos/{owner}/{repo}/pulls/${pr}/reviews`])).flat();
if (!dryRun && reviews.some(r => r.commit_id === sha && r.body.includes(MARKER))) {
  stop("같은 커밋에 이미 게시한 리뷰가 있다");
}

// 인라인 코멘트를 달 수 있는 줄(diff의 새 파일 쪽). 벗어난 줄이 하나라도 있으면 GitHub가 전체를 거부한다.
const files = JSON.parse(gh(["api", "--paginate", "--slurp", `repos/{owner}/{repo}/pulls/${pr}/files`])).flat();
const commentable = new Set();
for (const { filename, patch = "" } of files) {
  let line = 0;
  for (const text of patch.split("\n")) {
    const hunk = /^@@ -\S+ \+(\d+)/.exec(text);
    if (hunk) line = Number(hunk[1]);
    else if (text.startsWith("+") || text.startsWith(" ")) commentable.add(`${filename}:${line++}`);
  }
}

const review = JSON.parse(readFileSync(file, "utf8"));
const inline = review.comments.filter(c => commentable.has(`${c.path}:${c.line}`));
const outside = review.comments.filter(c => !inline.includes(c));

const body = [
  review.body,
  ...(outside.length ? ["### diff 밖의 지적", ...outside.map(c => `\`${c.path}:${c.line}\`\n\n${c.body}`)] : []),
  MARKER,
].join("\n\n");
const payload = {
  commit_id: sha,
  event: "COMMENT",
  body,
  comments: inline.map(({ path, line, body }) => ({ path, line, side: "RIGHT", body })),
};

if (dryRun) {
  console.log(JSON.stringify(payload, null, 2));
} else {
  const { html_url } = JSON.parse(
    gh(["api", "-X", "POST", `repos/{owner}/{repo}/pulls/${pr}/reviews`, "--input", "-"], JSON.stringify(payload)),
  );
  console.log(html_url);
}
console.error(`인라인 ${inline.length}개, 요약으로 옮김 ${outside.length}개`);

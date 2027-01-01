#!/usr/bin/env node
// 사용법: node render-report.mjs <보고서.md>
// SKILL.md "4. 보고서" 형식의 Markdown을 같은 이름의 .html 한 파일로 바꾼다. 외부 자원을 쓰지 않는다.
import { readFileSync, writeFileSync } from "node:fs";

const path = process.argv[2];
if (!path?.endsWith(".md")) {
  console.error("사용법: node render-report.mjs <보고서.md>");
  process.exit(1);
}
const source = readFileSync(path, "utf8").replace(/\r\n/g, "\n");

// 보고서에는 점검한 코드가 인용되므로 모두 이스케이프한 뒤 필요한 표시만 살린다.
const esc = (s) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const inline = (s) =>
  s.split(/(`[^`]+`)/).map((part) =>
    /^`[^`]+`$/.test(part)
      ? `<code>${esc(part.slice(1, -1))}</code>`
      : esc(part).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>"),
  ).join("");

const TONES = {
  취약: "bad", critical: "bad", major: "warn", minor: "note",
  "확인 필요": "ask", "확인 못 함": "ask", 문제없음: "ok", "해당 없음": "off", 확정: "bad",
};
const badge = (text) => `<span class="badge ${TONES[text] ?? "off"}">${esc(text)}</span>`;

/** 표의 행을 나눈다. 백틱 안의 |와 \|는 구분자가 아니다. */
const cells = (line) =>
  line.trim().replace(/^\||\|$/g, "").match(/(?:`[^`]*`|\\\||[^|])+/g)?.map((c) => c.trim().replace(/\\\|/g, "|")) ?? [];

function blocks(text) {
  const lines = text.split("\n");
  const out = [];
  for (let i = 0; i < lines.length; ) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }

    const fence = /^(`{3,})/.exec(line);
    if (fence) {
      const code = [];
      for (i++; i < lines.length && !lines[i].startsWith(fence[1]); i++) code.push(lines[i]);
      i++;
      out.push(`<pre tabindex="0"><code>${esc(code.join("\n"))}</code></pre>`);
      continue;
    }
    if (line.startsWith("|")) {
      const rows = [];
      for (; i < lines.length && lines[i].startsWith("|"); i++) rows.push(cells(lines[i]));
      const [head, , ...body] = rows;
      out.push(`<div class="scroll"><table><thead><tr>${head.map((c) => `<th scope="col">${inline(c)}</th>`).join("")}</tr></thead><tbody>${
        body.map((row) => `<tr>${row.map((c) => `<td>${c in TONES ? badge(c) : inline(c)}</td>`).join("")}</tr>`).join("")
      }</tbody></table></div>`);
      continue;
    }
    const marker = /^- /.test(line) ? /^- / : /^\d+\. /.test(line) ? /^\d+\. / : null;
    if (marker) {
      const items = [];
      for (; i < lines.length && marker.test(lines[i]); i++) items.push(lines[i].replace(marker, ""));
      const tag = marker.source === "^- " ? "ul" : "ol";
      out.push(`<${tag}>${items.map((t) => `<li>${inline(t)}</li>`).join("")}</${tag}>`);
      continue;
    }
    const sub = /^#{3,} (.*)/.exec(line);
    out.push(sub ? `<h3>${inline(sub[1])}</h3>` : `<p>${inline(line)}</p>`);
    i++;
  }
  return out.join("\n");
}

function finding(text, index) {
  const [heading, ...rest] = text.split("\n");
  const [, severity = "", title] = /^(?:\[(.+?)\] )?(.*)$/.exec(heading);
  const fields = [];
  let tail = rest;
  while (tail.length) {
    const field = /^- ([^:]+): (.*)$/.exec(tail[0]);
    if (!field && tail[0].trim()) break;
    if (field) fields.push([field[1], field[2]]);
    tail = tail.slice(1);
  }
  const status = fields.find(([k]) => k === "상태")?.[1] ?? "";
  const known = ["확정", "확인 필요"].find((s) => status.startsWith(s));
  return `<article class="card" id="f${index + 1}">
<div class="tags">${severity && badge(severity)}${known ? badge(known) : ""}</div>
<h3>${inline(title)}</h3>
<dl>${fields.filter(([k, v]) => !(k === "상태" && v === known))
    .map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${inline(v)}</dd></div>`).join("")}</dl>
${blocks(tail.join("\n"))}
</article>`;
}

const [top, ...rest] = source.split(/^## /m);
const title = /^# (.*)/m.exec(top)?.[1] ?? "보안 스캔";
const sections = rest.map((s) => {
  const cut = s.indexOf("\n");
  return cut < 0 ? { name: s.trim(), body: "" } : { name: s.slice(0, cut).trim(), body: s.slice(cut + 1).trim() };
});

const rendered = sections.map(({ name, body }, i) => {
  let html;
  if (name === "요약") {
    const [first, ...others] = body.split("\n");
    const counts = [...first.matchAll(/(critical|major|minor|확인 필요) (\d+)/g)];
    html = counts.length
      ? `<ul class="stats">${counts.map(([, k, n]) => `<li class="${n === "0" ? "zero" : TONES[k]}"><b>${n}</b><span>${k}</span></li>`).join("")}</ul>${blocks(others.join("\n"))}`
      : blocks(body);
  } else if (name === "지적" && /^### /m.test(body)) {
    const [intro, ...items] = body.split(/^### /m);
    html = blocks(intro) + items.map(finding).join("\n");
  } else {
    html = blocks(body);
  }
  return `<section id="s${i + 1}"><h2>${inline(name)}</h2>\n${html}\n</section>`;
});

const css = `
:root{color-scheme:light dark;--bg:#f5f6f8;--card:#fff;--ink:#17191d;--body:#4a505a;--line:#dfe2e7;--code:#eef0f3;--link:#1d55c9;
--bad:#b42318;--bad-bg:#fdeceA;--warn:#9a4a00;--warn-bg:#fdf0e0;--note:#775a00;--note-bg:#fbf3d0;--ask:#1d55c9;--ask-bg:#e8effc;--ok:#1a6b3c;--ok-bg:#e5f4ea;--off:#555c66;--off-bg:#eceef1}
@media(prefers-color-scheme:dark){:root{--bg:#14161a;--card:#1d2025;--ink:#f0f1f3;--body:#b9bfc8;--line:#343941;--code:#292d34;--link:#8fb4ff;
--bad:#ffa198;--bad-bg:#46201d;--warn:#ffb77a;--warn-bg:#432b14;--note:#ecd06a;--note-bg:#3a3212;--ask:#a3c2ff;--ask-bg:#1f2f50;--ok:#86d9a5;--ok-bg:#173724;--off:#b9bfc8;--off-bg:#2d3138}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--body);font:16px/1.7 Pretendard,-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;word-break:keep-all;overflow-wrap:anywhere}
.wrap{max-width:1160px;margin:auto;padding:40px 24px 80px;display:grid;grid-template-columns:180px minmax(0,1fr);gap:40px}
header{grid-column:1/-1}
h1,h2,h3,strong,dt{color:var(--ink)}
h1{font-size:30px;line-height:1.3;margin:0 0 12px}
h2{font-size:22px;line-height:1.4;margin:0 0 16px}
h3{font-size:18px;line-height:1.5;margin:0 0 16px}
header ul{list-style:none;padding:0;margin:0;font-size:14px}
nav{position:sticky;top:24px;align-self:start;font-size:14px}
nav a{display:block;padding:6px 0;color:var(--body);text-decoration:none}
nav a:hover{color:var(--link);text-decoration:underline}
a:focus-visible,pre:focus-visible{outline:2px solid var(--link);outline-offset:2px}
section{margin-bottom:48px;scroll-margin-top:24px}
section>ul:not(.stats),section>ol{padding-left:22px}
li{margin:6px 0}
.stats{list-style:none;padding:0;margin:0 0 20px;display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.stats li{margin:0;padding:16px 20px;border-radius:12px;display:flex;flex-direction:column}
.stats b{font-size:32px;line-height:1.2;font-variant-numeric:tabular-nums}
.stats span{font-size:14px}
.zero{background:var(--card);color:var(--body);box-shadow:inset 0 0 0 1px var(--line)}
.bad{color:var(--bad);background:var(--bad-bg)}.warn{color:var(--warn);background:var(--warn-bg)}.note{color:var(--note);background:var(--note-bg)}
.ask{color:var(--ask);background:var(--ask-bg)}.ok{color:var(--ok);background:var(--ok-bg)}.off{color:var(--off);background:var(--off-bg)}
.badge{display:inline-block;padding:2px 10px;border-radius:6px;font-size:13px;font-weight:600;white-space:nowrap}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:12px}
table{width:100%;min-width:640px;border-collapse:collapse;font-size:15px;line-height:1.6}
th,td{padding:12px 16px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}
tr:last-child td{border-bottom:0}
th{font-size:13px;color:var(--body)}
td:first-child{color:var(--ink);font-weight:600;width:210px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:24px;margin-bottom:20px;scroll-margin-top:24px}
.tags{display:flex;gap:6px;margin-bottom:10px}
dl{margin:0}
dl div{display:grid;grid-template-columns:110px minmax(0,1fr);gap:16px;padding:10px 0;border-top:1px solid var(--line)}
dt{font-size:14px;font-weight:600}
dd{margin:0}
code{font:0.88em/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--code);color:var(--ink);padding:1px 5px;border-radius:4px}
pre{margin:12px 0 0;padding:16px;overflow-x:auto;background:var(--code);border-radius:8px}
pre code{padding:0;background:none;font-size:13.5px;white-space:pre;overflow-wrap:normal}
@media(max-width:820px){.wrap{display:block;padding:24px 16px 48px}nav{position:static;margin:24px 0 32px}nav a{display:inline-block;margin-right:16px}.stats{grid-template-columns:repeat(2,1fr)}dl div{grid-template-columns:1fr;gap:2px}}
@media print{body{background:#fff}.wrap{display:block;padding:0}nav{display:none}pre code{white-space:pre-wrap}.badge,.stats li{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
`;

const html = `<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>${esc(title)}</title>
<style>${css}</style>
</head>
<body>
<div class="wrap">
<header><h1>${inline(title)}</h1>
${blocks(top.replace(/^# .*$/m, ""))}</header>
<nav aria-label="목차">${sections.map(({ name }, i) => `<a href="#s${i + 1}">${esc(name)}</a>`).join("")}</nav>
<main>
${rendered.join("\n")}
</main>
</div>
</body>
</html>
`;

const out = path.replace(/\.md$/, ".html");
writeFileSync(out, html);
console.log(out);

export const meta = {
  name: 'review-code',
  description: '변경 사항을 correctness·security·conventions 리뷰어 3개로 병렬 리뷰',
  phases: [{ title: 'Review', detail: '차원별 리뷰어 1개씩' }],
}

const DIMENSIONS = ['correctness', 'security', 'conventions']

const FIELDS = {
  location: { type: 'string', description: '위치. <코드 루트 기준 경로>:<줄>' },
  severity: { type: 'string', enum: ['critical', 'major', 'minor', 'nit'] },
  title: { type: 'string', description: '제목' },
  problem: { type: 'string', description: '문제' },
  scenario: { type: 'string', description: '실패 시나리오. nit는 개선 효과' },
  evidence: { type: 'string', description: '근거' },
  good: { type: 'string', description: '잘된 점. 없으면 "해당 없음"' },
  fix: { type: 'string', description: '수정안. 한 문장 + 바뀌는 부분의 코드' },
}
const REPORT = {
  type: 'object',
  properties: {
    scope: { type: 'string', description: '확인한 범위 한 줄' },
    findings: {
      type: 'array',
      description: '지적이 없으면 빈 배열',
      items: { type: 'object', properties: FIELDS, required: Object.keys(FIELDS) },
    },
  },
  required: ['scope', 'findings'],
}

const { codeRoot, diffPath, targetPath, untracked = [] } = args ?? {}
if (!codeRoot || (!diffPath && !targetPath)) {
  throw new Error('args에 codeRoot와 diffPath 또는 targetPath가 필요하다')
}

const prompt = [
  '아래 대상을 지침대로 리뷰하라.',
  `코드 루트: ${codeRoot}`,
  diffPath ? `diff 파일: ${diffPath}` : `대상 경로: ${targetPath}`,
  `추적 안 된 파일: ${untracked.length ? untracked.join(', ') : '없음'}`,
].join('\n')

phase('Review')
const reports = await parallel(
  DIMENSIONS.map((d) => () =>
    agent(prompt, { label: d, phase: 'Review', agentType: `ai-readiness:review-${d}`, schema: REPORT }),
  ),
)

// 보고서가 없는 차원을 "지적 없음"과 구분한다.
return DIMENSIONS.map((dimension, i) =>
  reports[i] ? { dimension, reviewed: true, ...reports[i] } : { dimension, reviewed: false },
)

/**
 * UI locale rules (04 series doc 55; user 2026-09-11 「按照你的建议，记录，改进」):
 *  - the interface follows the browser language (navigator.language), decided when the page opens;
 *  - clocks and durations come from Intl, so any locale formats correctly without a dictionary;
 *  - the few UI words come from a zh / en / ja / ko dictionary (the engine's disclosure languages), English otherwise.
 * The engine's own blocks are already localized by the engine per run; this file covers the interface chrome only.
 * The remaining hard-coded Chinese labels migrate to `t()` as a separate item (doc 55 §3).
 */
export type UiLang = 'zh' | 'en' | 'ja' | 'ko'

export function uiLocale(): string {
  try {
    return (typeof navigator !== 'undefined' && navigator.language) || 'en-US'
  } catch {
    return 'en-US'
  }
}

export function uiLang(locale: string = uiLocale()): UiLang {
  const l = locale.toLowerCase()
  if (l.startsWith('zh')) return 'zh'
  if (l.startsWith('ja')) return 'ja'
  if (l.startsWith('ko')) return 'ko'
  return 'en'
}

const DICT = {
  inProgress: { zh: '进行中', en: 'in progress', ja: '進行中', ko: '진행 중' },
  // thinking chip (doc 58 A3)
  thinking: { zh: '思考中', en: 'thinking', ja: '思考中', ko: '생각 중' },
  thoughtDone: { zh: '思考', en: 'thought', ja: '思考', ko: '생각' },
  chars: { zh: '字', en: 'chars', ja: '文字', ko: '자' },
  // bottom-bar phases (doc 58 A2)
  phaseExecuting: { zh: '执行中', en: 'executing', ja: '実行中', ko: '실행 중' },
  phaseThinking: { zh: '思考中', en: 'thinking', ja: '思考中', ko: '생각 중' },
  phaseWriting: { zh: '撰写中', en: 'writing', ja: '作成中', ko: '작성 중' },
  phaseStreaming: { zh: '输出中', en: 'streaming', ja: '出力中', ko: '출력 중' },
  // doc 176: the run's total time on the bottom bar (gate waiting time left out) and the three node tracks
  runTotal: { zh: '总', en: 'total', ja: '合計', ko: '총' },
  runTook: { zh: '用时', en: 'took', ja: '所要', ko: '소요' },
  trackMain: { zh: '主节点', en: 'main', ja: 'メイン', ko: '메인' },
  trackSub: { zh: '子节点', en: 'sub', ja: 'サブ', ko: '서브' },
  trackEngine: { zh: '引擎节点', en: 'engine', ja: 'エンジン', ko: '엔진' },
  // evidence footnote (doc 61 option 1)
  evidence: { zh: '证据', en: 'Evidence', ja: '証拠', ko: '증거' },
  evNodes: { zh: '节点', en: 'nodes', ja: 'ノード', ko: '노드' },
  evHashed: { zh: '工具输出已哈希', en: 'tool outputs hashed', ja: 'ツール出力ハッシュ済', ko: '도구 출력 해시됨' },
  evArtifacts: { zh: '产物', en: 'artifacts', ja: '成果物', ko: '산출물' },
  evSources: { zh: '来源', en: 'sources', ja: '出典', ko: '출처' },
  evGovernance: { zh: '治理', en: 'governance', ja: 'ガバナンス', ko: '거버넌스' },
  evAnomalies: { zh: '异常', en: 'anomalies', ja: '異常', ko: '이상' },
  evLedger: { zh: '账本', en: 'ledger', ja: '台帳', ko: '원장' },
  evProcess: { zh: '工具输出', en: 'Tool outputs', ja: 'ツール出力', ko: '도구 출력' },
  // streamed Report (doc 62 A5)
  reportStreaming: { zh: '撰写中的报告', en: 'Report in progress', ja: '作成中のレポート', ko: '작성 중인 보고서' },
  reportDone: { zh: '报告', en: 'Report', ja: 'レポート', ko: '보고서' },
  finalAnswer: { zh: '最终答案', en: 'Final answer', ja: '最終回答', ko: '최종 답변' },
  missingFinalSynthesis: { zh: '这条历史记录没有综合正文；以下显示原有引用内容，未改写记录。', en: 'This historical answer has no synthesis. Existing references are shown below; the record is unchanged.', ja: 'この履歴には総合本文がありません。元の参照内容を表示します。記録は変更していません。', ko: '이 과거 답변에는 종합 본문이 없습니다. 기존 인용 내용을 표시하며 기록은 변경하지 않았습니다.' },
  reportDraft: { zh: '撰写的报告', en: 'Streamed report', ja: '作成したレポート', ko: '작성한 보고서' },
  reportDiffers: { zh: '与节点卡内容不同', en: 'differs from the node card', ja: 'ノードカードと異なる', ko: '노드 카드와 다름' },
  clickToExpand: { zh: '点击展开', en: 'click to expand', ja: 'クリックで展開', ko: '클릭하여 펼치기' },
  // alpha.44 (doc 84): the live node / final cards
  liveWriting: { zh: '撰写中', en: 'writing', ja: '作成中', ko: '작성 중' },
  awaitingCommit: { zh: '等待提交', en: 'awaiting the commit', ja: 'コミット待ち', ko: '커밋 대기 중' },
  blockLoading: { zh: '引擎块加载中', en: 'loading the engine block', ja: 'エンジンブロック読込中', ko: '엔진 블록 불러오는 중' },
  draftDiffers: { zh: '流出稿与提交不同', en: 'the streamed draft differs from the commit', ja: '配信稿はコミットと異なる', ko: '스트리밍 초안이 커밋과 다름' },
  quotedFrom: { zh: '引用自', en: 'quoted from', ja: '引用元', ko: '인용 출처' },
  // doc 107 (doc 105 §5 #2): a card completed from the engine view because the model never forwarded its reference
  fromEngineView: { zh: '模型未转发，取自引擎视图', en: 'not forwarded by the model, taken from the engine view', ja: 'モデル未転送・エンジンビューより', ko: '모델이 전달하지 않아 엔진 뷰에서 가져옴' },
  fromEngineViewTitle: { zh: '模型没有转发这个块的引用；页面从引擎视图（引擎自己写出的文件）取来补齐', en: 'the model did not forward this block\'s reference; the page took it from the engine view (the engine\'s own file)', ja: 'モデルがこのブロックの参照を転送しなかったため、エンジンビュー（エンジン自身のファイル）から補いました', ko: '모델이 이 블록의 참조를 전달하지 않아 엔진 뷰(엔진 자체 파일)에서 가져왔습니다' },
  resumedAfterGate: { zh: '答门后继续', en: 'resumed after the gate answer', ja: 'ゲート回答後に再開', ko: '게이트 응답 후 재개' },
  showPlan: { zh: '展开 PLAN', en: 'show the PLAN', ja: 'PLAN を表示', ko: 'PLAN 보기' },
} satisfies Record<string, Record<UiLang, string>>

export type UiKey = keyof typeof DICT

export function t(key: UiKey, lang: UiLang = uiLang()): string {
  return DICT[key][lang]
}

/** "04:12:06" in the viewer's locale (24-hour clock) */
export function formatClock(ts: number, locale: string = uiLocale()): string {
  const d = new Date(ts * 1000)
  try {
    return new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).format(d)
  } catch {
    return d.toISOString().slice(11, 19)
  }
}

function unit(locale: string, u: 'hour' | 'minute' | 'second', n: number): string {
  try {
    return new Intl.NumberFormat(locale, { style: 'unit', unit: u, unitDisplay: 'short' }).format(n)
  } catch {
    return `${n} ${u.slice(0, 3)}`
  }
}

/** "1 min 0 sec" / "1分钟 0秒" / "1 分 0 秒" / "1분 0초": seconds below a minute, minutes + seconds below an hour, then hours + minutes */
export function formatDuration(seconds: number, locale: string = uiLocale()): string {
  const s = Math.max(0, Math.round(seconds))
  if (s >= 3600) return `${unit(locale, 'hour', Math.floor(s / 3600))} ${unit(locale, 'minute', Math.floor((s % 3600) / 60))}`
  if (s >= 60) return `${unit(locale, 'minute', Math.floor(s / 60))} ${unit(locale, 'second', s % 60)}`
  return unit(locale, 'second', s)
}

/** the hover title: full local date-time plus the UTC clock the engine's audit lines use, e.g. "2026-09-11 04:12:06 (08:12:06Z)" */
export function formatStamp(ts: number, locale: string = uiLocale()): string {
  const d = new Date(ts * 1000)
  let local: string
  try {
    local = new Intl.DateTimeFormat(locale, { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).format(d)
  } catch {
    local = d.toString()
  }
  return `${local} (${d.toISOString().slice(11, 19)}Z)`
}

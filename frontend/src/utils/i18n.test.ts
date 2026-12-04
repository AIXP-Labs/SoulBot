// UI locale rules (04 series doc 55): browser language → zh / en / ja / ko, Intl clocks and durations for any locale.
import { describe, expect, it } from 'vitest'

import { formatClock, formatDuration, formatStamp, t, uiLang } from './i18n'

const plain = (s: string) => s.replace(/\s+/g, ' ').trim()   // ICU may use no-break spaces between number and unit

describe('ui locale rules', () => {
  it('maps browser languages onto the four dictionary languages, English otherwise', () => {
    expect(uiLang('zh-CN')).toBe('zh')
    expect(uiLang('zh-TW')).toBe('zh')
    expect(uiLang('ja-JP')).toBe('ja')
    expect(uiLang('ko-KR')).toBe('ko')
    expect(uiLang('en-US')).toBe('en')
    expect(uiLang('de-DE')).toBe('en')
    expect(t('inProgress', 'zh')).toBe('进行中')
    expect(t('inProgress', 'en')).toBe('in progress')
    expect(t('inProgress', 'ja')).toBe('進行中')
    expect(t('inProgress', 'ko')).toBe('진행 중')
  })

  it('formats durations with Intl units per locale', () => {
    expect(plain(formatDuration(60, 'zh-CN'))).toBe('1分钟 0秒')
    expect(plain(formatDuration(60, 'en-US'))).toBe('1 min 0 sec')
    expect(plain(formatDuration(37, 'ja-JP'))).toBe('37 秒')
    expect(plain(formatDuration(3720, 'ko-KR'))).toBe('1시간 2분')
    expect(plain(formatDuration(0, 'en-US'))).toBe('0 sec')
    expect(plain(formatDuration(-5, 'en-US'))).toBe('0 sec')
  })

  it('formats clocks and the hover stamp with the UTC clock', () => {
    const ts = Date.UTC(2026, 8, 11, 8, 12, 6) / 1000
    expect(formatClock(ts, 'en-US')).toMatch(/^\d{2}:\d{2}:06$/)
    expect(formatClock(ts, 'zh-CN')).toMatch(/^\d{2}:\d{2}:06$/)
    expect(formatStamp(ts, 'en-US')).toMatch(/\(08:12:06Z\)$/)
    expect(formatStamp(ts, 'en-US')).toContain('2026')
  })
})

import { describe, expect, it } from 'vitest'
import cases from '../../../tests/fixtures/engine_publication_visibility.json'
import { displayedEngineRefs } from './engineBlocks'

describe('Host and UI visible reference contract', () => {
  it.each(cases.cases)('$id', row => {
    expect(displayedEngineRefs(row.text).map(ref => ref.file)).toEqual(row.files)
  })
})

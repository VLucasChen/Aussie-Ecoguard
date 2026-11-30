// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import {
  attributeScore,
  decodeEmbedding,
  halfToFloat,
  normaliseQuery,
  overlap,
  speciesIn,
  windowIn,
  wantedWords,
} from '../../src/demo/backend'

describe('normaliseQuery (tag query validation)', () => {
  it('accepts an object of minimum counts', () => {
    expect(normaliseQuery({ fox: 2, 'Feral Pig': 1 })).toEqual({ fox: 2, 'feral pig': 1 })
  })
  it('turns a list into counts of one', () => {
    expect(normaliseQuery(['cat', 'dog'])).toEqual({ cat: 1, dog: 1 })
  })
  it('keeps the larger count when two spellings collide', () => {
    expect(normaliseQuery({ fox: 1, ' FOX ': 3 })).toEqual({ fox: 3 })
  })
  it.each([
    [null],
    [{}],
    [[]],
    ['fox'],
    [{ fox: 0 }],
    [{ fox: 1.5 }],
    [{ fox: 10000 }],
    [{ '1fox': 1 }],
    [{ fox: '2' }],
  ])('rejects %j with a message', body => {
    expect(typeof normaliseQuery(body)).toBe('string')
  })
})

describe('lost-pet scoring helpers', () => {
  it('splits colour words and adds the synonym', () => {
    expect(wantedWords('Black-and-White', { 'black and white': 'bicolour' })).toEqual(['black and white', 'bicolour'])
    expect(wantedWords('', {})).toEqual([])
    expect(wantedWords(undefined, {})).toEqual([])
  })
  it('ignores probabilities below 0.1 and takes the best match', () => {
    const choices = { ginger: 0.6, tabby: 0.05, 'ginger tabby': 0.3 }
    expect(attributeScore(['ginger'], choices, true)).toBe(0.6)
    expect(attributeScore(['ginger'], choices, false)).toBe(0.6)
    expect(attributeScore(['tabby'], choices, false)).toBe(0.3) // substring of 'ginger tabby'; the 0.05 'tabby' is ignored
    expect(attributeScore(['tabby'], choices, true)).toBe(0)
    expect(attributeScore(['ginger'], undefined, true)).toBe(0)
  })
  it('overlap sums the smaller probability of each shared label', () => {
    expect(overlap({ a: 0.5, b: 0.3 }, { a: 0.2, c: 0.9 })).toBeCloseTo(0.2)
    expect(overlap(undefined, { a: 1 })).toBe(0)
    expect(overlap({ a: 1 }, undefined)).toBe(0)
  })
})

describe('embedding decoding (float16, little endian)', () => {
  it('decodes known half-precision values', () => {
    expect(halfToFloat(0x3c00)).toBe(1)
    expect(halfToFloat(0xc000)).toBe(-2)
    expect(halfToFloat(0x0000)).toBe(0)
    expect(halfToFloat(0x7c00)).toBe(Infinity)
    expect(Number.isNaN(halfToFloat(0x7e00))).toBe(true)
  })
  it('decodes a base64 vector', () => {
    const bytes = new Uint8Array([0x00, 0x3c, 0x00, 0xc0])
    expect(decodeEmbedding(btoa(String.fromCharCode(...bytes)))).toEqual([1, -2])
  })
})

describe('chatbot understanding', () => {
  it('finds a species and its plural', () => {
    expect(speciesIn('show me all photos of foxes')).toBe('fox')
    expect(speciesIn('any cane toad sightings?')).toBe('cane toad')
    expect(speciesIn('hello there')).toBeNull()
  })
  it('reads relative time windows', () => {
    const [from, to, label] = windowIn('foxes in the last 7 days')
    expect(label).toBe('in the last 7 days')
    expect(new Date(to).getTime() - new Date(from!).getTime()).toBe(7 * 864e5)
    expect(windowIn('last 1 hour')[2]).toBe('in the last 1 hour')
    expect(windowIn('yesterday')[2]).toBe('yesterday')
    expect(windowIn('anything at all')[0]).toBeUndefined()
  })
})

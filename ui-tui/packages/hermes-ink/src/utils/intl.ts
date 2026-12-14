let graphemeSegmenter: Intl.Segmenter | null = null
let wordSegmenter: Intl.Segmenter | null = null

export function getGraphemeSegmenter(): Intl.Segmenter {
  if (!graphemeSegmenter) {
    graphemeSegmenter = new Intl.Segmenter(undefined, {
      granularity: 'grapheme'
    })
  }

  return graphemeSegmenter
}

const rtfCache = new Map<string, Intl.RelativeTimeFormat>()

let cachedTimeZone: string | null = null

let cachedSystemLocaleLanguage: string | undefined | null = null

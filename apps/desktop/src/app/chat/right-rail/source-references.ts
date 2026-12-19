interface SourceHit {
  line: number
  kind: string
  excerpt: string
}

// Textual evidence only. Keep the scan local to the already-authorized preview.
export function sourceReferences(text: string, input: string): SourceHit[] {
  const name = input.trim()
  if (!/^[A-Za-z_$][\w$]{0,127}$/.test(name)) {return []}
  const escaped = name.replaceAll('$', '\\$')
  const word = new RegExp('(?<![\\w$])' + escaped + '(?![\\w$])')
  const declaration = new RegExp('\\b(?:def|class|function|const|let|var|interface|type|fn|struct|enum|func)\\s+' + escaped + '(?![\\w$])')
  const call = new RegExp(word.source + '\\s*\\(')
  const hits: SourceHit[] = []
  let line = 0
  for (const match of text.matchAll(/[^\n]+|\n/g)) {
    const source = match[0]
    if (source === '\n') {line++; continue}
    if (!word.test(source)) {continue}
    const kind = declaration.test(source) ? 'Declaration' : /^\s*(import |from |use )/.test(source)
      ? 'Import' : call.test(source) ? 'Possible call' : 'Reference'
    hits.push({ line: line + 1, kind, excerpt: source.trim().slice(0, 160) })
    if (hits.length === 101) {break}
  }
  return hits
}

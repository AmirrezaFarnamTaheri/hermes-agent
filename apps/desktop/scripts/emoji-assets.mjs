/** Frimousse reads tone and emoji on variants. Composer completion reads the parent
 * record and shortcode map. Preserve every parent and the order of compound tones. */
export function emojiAsset(rel, bytes) {
  if (rel !== 'en/data.json') {
    return bytes
  }

  const entries = JSON.parse(bytes.toString('utf8'))

  for (const entry of entries) {
    // Both consumers use emoji, and the picker retains the input array order.
    delete entry.text
    delete entry.type
    delete entry.order

    if (entry.skins) {
      entry.skins = entry.skins.map(({ emoji, tone }) => ({ emoji, tone }))
    }
  }

  return Buffer.from(JSON.stringify(entries))
}

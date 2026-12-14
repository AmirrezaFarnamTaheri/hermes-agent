let earlyInputBuffer = ''
let isCapturing = false
let readableHandler: (() => void) | null = null

export function stopCapturingEarlyInput(): void {
  if (!isCapturing) {
    return
  }

  isCapturing = false

  if (readableHandler) {
    process.stdin.removeListener('readable', readableHandler)
    readableHandler = null
  }
}

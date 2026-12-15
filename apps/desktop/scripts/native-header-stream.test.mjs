import { execFile } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { expect, test } from 'vitest'

const resolve = createRequire(import.meta.url).resolve
const digest = bytes => createHash('sha256').update(bytes).digest('hex')

// Exercise the real download pipeline. Extracting a file on disk misses changes to tar's stream API.
test.each(['@electron/rebuild', 'get-windows'])('%s can install streamed headers', async consumer => {
  const cli = createRequire(resolve(consumer)).resolve('node-gyp/bin/node-gyp.js')
  const tar = createRequire(cli)('tar')
  const root = await mkdtemp(join(tmpdir(), 'hermes-headers-'))
  const server = createServer()
  try {
    const header = 'include/node/fixture.h'
    const archive = join(root, 'headers.tar.gz')
    await mkdir(join(root, 'fixture/include/node'), { recursive: true })
    await writeFile(join(root, 'fixture', header), 'fixture')
    await tar.create({ file: archive, gzip: true, cwd: root }, ['fixture/' + header])
    const files = new Map([['node-v22.1.0-headers.tar.gz', await readFile(archive)]])
    for (const arch of ['x64', 'arm64', 'x86']) files.set('win-' + arch + '/node.lib', Buffer.from(arch))
    const sums = Array.from(files, ([file, data]) => digest(data) + '  ' + file).join('\n')
    files.set('SHASUMS256.txt', Buffer.from(sums + '\n'))
    server.on('request', (request, response) => {
      const data = files.get(request.url.replace(/^\/v22\.1\.0\//, ''))
      response.writeHead(data ? 200 : 404).end(data)
    })
    await new Promise((resolveReady, reject) => {
      server.once('error', reject)
      server.listen(0, '127.0.0.1', resolveReady)
    })
    const url = 'http://127.0.0.1:' + server.address().port
    await promisify(execFile)(process.execPath, [
      cli, 'install', '--target=22.1.0', '--devdir=' + root, '--dist-url=' + url
    ], { cwd: root, timeout: 20000, env: { ...process.env, NO_PROXY: '127.0.0.1' } })
    expect(await readFile(join(root, '22.1.0', header), 'utf8')).toBe('fixture')
  } finally {
    server.close()
    await rm(root, { recursive: true, force: true })
  }
}, 30000)

import { execFileSync } from 'node:child_process'

import { expect, test } from 'vitest'

import { REMOTE_PROCESS_ARGV_PY } from './remote-process-argv'

// Real kernel argv on each supported POSIX host, never a mocked platform.
test.skipIf(process.platform === 'win32')('remote argv preserves spaces, quotes, empty arguments and distinct paths', () => {
  const args = ['/install dir/hermes', '/install dir/hermes-other', 'single\' double"', '', '  padded  ', '--isolated']
  const script = `import os,sys,json\n${REMOTE_PROCESS_ARGV_PY}\nprint(json.dumps(process_argv(os.getpid())[3:]))`
  const output = execFileSync('python3', ['-c', script, ...args], { encoding: 'utf8' })

  expect(JSON.parse(output)).toEqual(args)
})

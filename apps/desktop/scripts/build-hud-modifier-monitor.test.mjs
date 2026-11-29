import { execFileSync } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, expect, test, vi } from 'vitest'

vi.mock('node:child_process', () => ({ execFileSync: vi.fn() }))

const { buildHudModifierMonitor } = await import('./build-hud-modifier-monitor.mjs')

afterEach(() => {
  vi.mocked(execFileSync).mockReset()
  vi.unstubAllEnvs()
})

// The HUD builder intentionally refuses cross-host compilation.
test.skipIf(process.platform !== 'darwin').each(['/Developer/SDKs/MacOSX.sdk', null])(
  'HUD xcrun cannot inherit a stale SDKROOT (sysroot=%s)', sysroot => {
    vi.stubEnv('SDKROOT', '/missing/MacOSX99.sdk')
    const distDir = mkdtempSync(join(tmpdir(), 'hud-sdk-'))
    vi.mocked(execFileSync).mockImplementation((command, argv, options) => {
      expect(command).toBe('xcrun')
      expect(options.env.SDKROOT).toBe(sysroot || '')
      expect(argv.slice(0, 3)).toEqual(sysroot
        ? ['clang', '-isysroot', sysroot]
        : ['--sdk', 'macosx', 'clang'])
      writeFileSync(argv.at(-1), 'staged')
    })
    try {
      expect(buildHudModifierMonitor({ distDir, sysroot })).toBe(join(distDir, 'native/darwin-universal/hud-modifier-monitor'))
      expect(execFileSync).toHaveBeenCalledOnce()
    } finally {
      rmSync(distDir, { recursive: true, force: true })
    }
  }
)

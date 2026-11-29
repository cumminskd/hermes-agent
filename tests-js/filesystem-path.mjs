import { existsSync, realpathSync } from 'node:fs'
import { basename, dirname, join, resolve } from 'node:path'

// Outputs may not exist yet; resolve aliases in their nearest existing ancestor.
export function canonicalPath(file) {
  const absolute = resolve(file)
  if (existsSync(absolute)) return realpathSync(absolute)
  return join(canonicalPath(dirname(absolute)), basename(absolute))
}

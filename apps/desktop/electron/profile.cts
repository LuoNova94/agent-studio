import { app } from 'electron'
import { mkdirSync } from 'node:fs'
import path from 'node:path'

// Main and acceptance drivers must use the same app identity and browser
// profile: the OS encryptor's local key metadata belongs to that profile.
export function configureProfile(directory?: string): void {
  app.setName('Agent Studio')
  if (!directory) return
  const profile = path.resolve(directory)
  const browserData = path.join(profile, 'browser')
  mkdirSync(browserData, { recursive: true })
  app.setPath('userData', profile)
  app.setPath('sessionData', browserData)
}

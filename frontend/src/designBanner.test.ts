import { afterEach, describe, expect, it } from 'vitest'
import { designBannerDismissed, dismissDesignBanner } from './designBanner'

const store = new Map<string, string>()

function installStorage() {
  store.clear()
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v) },
    },
  })
}

afterEach(() => {
  store.clear()
})

describe('design banner dismiss', () => {
  it('starts visible and stays dismissed for that person and project', () => {
    installStorage()
    expect(designBannerDismissed(3, 9)).toBe(false)
    dismissDesignBanner(3, 9)
    expect(designBannerDismissed(3, 9)).toBe(true)
    expect(designBannerDismissed(3, 10)).toBe(false)
    expect(designBannerDismissed(4, 9)).toBe(false)
  })
})

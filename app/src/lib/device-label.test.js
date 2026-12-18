import { describe, expect, it } from 'vitest'

import { labelDevice } from './device-label.js'

const IPHONE_SAFARI =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1'
// A Home Screen app on iOS drops the `Version/` and `Safari/` tokens.
const IPHONE_HOME_SCREEN =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148'
const MAC_SAFARI =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15'
const MAC_CHROME =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
const WINDOWS_CHROME =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'

describe('labelDevice', () => {
  it.each([
    ['Safari on iPhone', IPHONE_SAFARI],
    [
      'Chrome on iPhone',
      'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1',
    ],
    [
      'Firefox on iPhone',
      'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) FxiOS/133.0 Mobile/15E148 Safari/605.1.15',
    ],
    [
      'Safari on iPad',
      'Mozilla/5.0 (iPad; CPU OS 12_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/12.1.2 Mobile/15E148 Safari/604.1',
    ],
    ['Safari on Mac', MAC_SAFARI],
    ['Chrome on Mac', MAC_CHROME],
    [
      'Chrome on Mac',
      'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0.0.0 Safari/537.36',
    ],
    [
      'Firefox on Mac',
      'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:133.0) Gecko/20100101 Firefox/133.0',
    ],
    ['Chrome on Windows', WINDOWS_CHROME],
    ['Edge on Windows', `${WINDOWS_CHROME} Edg/131.0.0.0`],
    ['Opera on Windows', `${WINDOWS_CHROME} OPR/116.0.0.0`],
    [
      'Firefox on Linux',
      'Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0',
    ],
    [
      'Chrome on ChromeOS',
      'Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    ],
    [
      'Chrome on Android',
      'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36',
    ],
    [
      'Firefox on Android',
      'Mozilla/5.0 (Android 15; Mobile; rv:133.0) Gecko/133.0 Firefox/133.0',
    ],
    [
      'Samsung Internet on Android',
      'Mozilla/5.0 (Linux; Android 13; SM-S901B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/23.0 Chrome/115.0.0.0 Mobile Safari/537.36',
    ],
  ])('names %s', (label, userAgent) => {
    expect(labelDevice({ userAgent })).toBe(label)
  })

  it('tells an iPad from a Mac by its touch screen, since its Safari claims to be a Mac', () => {
    expect(labelDevice({ userAgent: MAC_SAFARI, maxTouchPoints: 5 })).toBe('Safari on iPad')
    expect(labelDevice({ userAgent: MAC_SAFARI, maxTouchPoints: 0 })).toBe('Safari on Mac')
  })

  it('says when it runs as the installed app', () => {
    expect(labelDevice({ userAgent: IPHONE_HOME_SCREEN, standalone: true })).toBe(
      'Safari on iPhone · app'
    )
    expect(labelDevice({ userAgent: MAC_CHROME, standalone: true })).toBe('Chrome on Mac · app')
  })

  it('names what it can and no more', () => {
    expect(labelDevice({ userAgent: 'Mozilla/5.0 (Windows NT 10.0) Unheard/1.0' })).toBe(
      'Windows'
    )
    expect(labelDevice({ userAgent: 'curl/8.4.0' })).toBe('Unknown device')
    expect(labelDevice({ userAgent: '' })).toBe('Unknown device')
  })

  it('fits the 80 characters the server keeps', () => {
    const longest = labelDevice({
      userAgent: 'Mozilla/5.0 (Linux; Android 13) SamsungBrowser/23.0 Chrome/115.0.0.0',
      standalone: true,
    })
    expect(longest).toBe('Samsung Internet on Android · app')
    expect(longest.length).toBeLessThanOrEqual(80)
  })
})

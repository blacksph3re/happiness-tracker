/**
 * What a device calls itself, for the lists of signed-in devices and of
 * notified ones: *Safari on iPhone · app*.
 *
 * Named by the page rather than by the server reading the user agent, because
 * only the page can see two of the three facts: Safari on an iPad sends a Mac's
 * user agent and is told apart by its touch screen, and the installed app is a
 * display mode, not a header.
 */

/** Browsers by the token that names them, most specific first. */
const BROWSERS = [
  // Every one of these also carries `Chrome/`, so they come before it.
  ['Edge', /Edg(?:e|A|iOS)?\//],
  ['Opera', /OPR\//],
  ['Samsung Internet', /SamsungBrowser\//],
  ['Firefox', /Firefox\/|FxiOS\//],
  ['Chrome', /Chrome\/|CriOS\//],
  // Last, since every other browser on Apple's engine says Safari too.
  ['Safari', /Safari\//],
]

/** Devices by their user agent, most specific first. */
const DEVICES = [
  ['iPhone', /iPhone|iPod/],
  ['iPad', /iPad/],
  // Before Linux, which every Android user agent also names.
  ['Android', /Android/],
  ['ChromeOS', /CrOS/],
  ['Mac', /Macintosh/],
  ['Windows', /Windows/],
  ['Linux', /Linux/],
]

/**
 * Name a device from what the page can see.
 *
 * @param {{userAgent: string, maxTouchPoints?: number, standalone?: boolean}} facts
 *   The user agent, the touch points the screen reports, and whether the page
 *   runs as the installed app.
 * @returns {string} Such as `Chrome on Mac` or `Safari on iPhone · app`, at
 *   most 80 characters.
 */
export function labelDevice({ userAgent, maxTouchPoints = 0, standalone = false }) {
  const agent = userAgent ?? ''
  let device = DEVICES.find(([, pattern]) => pattern.test(agent))?.[0] ?? null
  // iPadOS asks for desktop sites as a Mac. No Mac has a touch screen.
  if (device === 'Mac' && maxTouchPoints > 1) device = 'iPad'

  let browser = BROWSERS.find(([, pattern]) => pattern.test(agent))?.[0] ?? null
  // The installed app on iOS drops the Safari token, but anything on an iPhone
  // or iPad that names no other browser is Safari's engine under Safari's name.
  if (!browser && (device === 'iPhone' || device === 'iPad') && /AppleWebKit/.test(agent)) {
    browser = 'Safari'
  }

  const named =
    browser && device ? `${browser} on ${device}` : (browser ?? device ?? 'Unknown device')
  return standalone ? `${named} · app` : named
}

/**
 * Name this device.
 *
 * @returns {string} What `labelDevice` makes of this browser.
 */
export function deviceLabel() {
  return labelDevice({
    userAgent: navigator.userAgent,
    maxTouchPoints: navigator.maxTouchPoints ?? 0,
    standalone:
      window.matchMedia?.('(display-mode: standalone)').matches === true ||
      // iOS before 16.4 says so only here.
      navigator.standalone === true,
  })
}

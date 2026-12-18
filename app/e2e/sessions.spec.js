import { TIMEZONE } from '../playwright.config.js'
import { labelDevice } from '../src/lib/device-label.js'
import {
  anotherDevice,
  expect,
  expireAccessToken,
  makeProject,
  sidOf,
  test,
} from './fixtures.js'

/**
 * Signed-in devices: the list in Settings, signing one out, and refresh tokens
 * that rotate underneath two tabs at once.
 *
 * Each device here is a browser context of its own, signed in under a session
 * of its own, as a phone and a laptop are. The `page` fixture is not one of
 * them: it puts the same token pair back on every load. Beside it the account
 * fixture holds two sign-ins that named no device, the page's and `account.api`'s.
 */

/** A device's row in Settings. */
function row(page, sid) {
  return page.locator(`[data-signin="${sid}"]`)
}

test('settings lists every signed-in device, this one first and marked', async ({
  browser,
  baseURL,
  account,
}) => {
  // Signed in through the form, which is what names the device.
  const context = await browser.newContext({ baseURL, timezoneId: TIMEZONE })
  const page = await context.newPage()
  await page.goto('/login')
  await page.getByLabel('Username').fill(account.username)
  await page.getByLabel('Password').fill(account.password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.locator('[data-sync]')).toBeVisible()
  const phone = await anotherDevice(browser, baseURL, account, 'Firefox on Android')

  await page.goto('/settings')

  // This one, the phone, and the account fixture's two sign-ins, which named no
  // device: this one first, then by last seen.
  const rows = page.locator('[data-signin]')
  await expect(rows).toHaveCount(4)
  const facts = await page.evaluate(() => ({
    userAgent: navigator.userAgent,
    maxTouchPoints: navigator.maxTouchPoints,
  }))
  await expect(rows.nth(0).locator('[data-signin-label]')).toHaveText(labelDevice(facts))
  await expect(rows.nth(0).locator('[data-signin-this]')).toHaveText('This device')
  await expect(rows.nth(0).locator('[data-signin-seen]')).toHaveText(/^Signed in [^·]+$/)
  await expect(rows.nth(1)).toHaveAttribute('data-signin', String(phone.sid))
  await expect(rows.nth(1).locator('[data-signin-label]')).toHaveText('Firefox on Android')
  await expect(rows.nth(1).locator('[data-signin-seen]')).toHaveText(
    /^Signed in .+ · last seen .+$/
  )
  await expect(rows.nth(2).locator('[data-signin-label]')).toHaveText('Unknown device')
  await expect(rows.nth(3).locator('[data-signin-label]')).toHaveText('Unknown device')
  await expect(row(page, sidOf(account.tokens))).toBeVisible()
  // One device is this one, and it alone has no Sign out.
  await expect(page.locator('[data-signin-this]')).toHaveCount(1)
  await expect(page.locator('[data-signin-end]')).toHaveCount(3)
  await expect(rows.nth(0).locator('[data-signin-end]')).toHaveCount(0)

  await context.close()
  await phone.context.close()
})

test('settings reads the list again on every visit, not only the first', async ({
  page,
  browser,
  baseURL,
  account,
}) => {
  await page.goto('/settings')
  await expect(page.locator('[data-signin]')).toHaveCount(2)
  const phone = await anotherDevice(browser, baseURL, account, 'Safari on iPhone')

  // Away and back inside the app, with no reload: the store still holds the
  // list as first read, and the phone is not on it.
  await page.locator('header a[href="/"]').click()
  await expect(page.locator('[data-signins]')).toHaveCount(0)
  await page.getByRole('link', { name: 'Settings', exact: true }).click()

  await expect(row(page, phone.sid)).toBeVisible()
  await expect(page.locator('[data-signin]')).toHaveCount(3)

  await phone.context.close()
})

test('signing another device out asks under its row, and that device is out at its next request', async ({
  page,
  browser,
  baseURL,
  account,
}) => {
  const phone = await anotherDevice(browser, baseURL, account, 'Safari on iPhone', '/time')
  await page.goto('/settings')
  const theirs = row(page, phone.sid)
  await expect(theirs).toBeVisible()

  await theirs.locator('[data-signin-end]').click()
  const ask = page.locator(`[data-signin-ask="${phone.sid}"]`)
  await expect(ask).toHaveText(
    'Sign out Safari on iPhone? It will need the password to sign in again.'
  )
  // Cancel puts the question away and signs nobody out.
  await theirs.getByRole('button', { name: 'Cancel' }).click()
  await expect(ask).toHaveCount(0)
  expect((await phone.context.request.get('/api/me', {
    headers: { Authorization: `Bearer ${phone.tokens.access_token}` },
  })).status()).toBe(200)

  await theirs.locator('[data-signin-end]').click()
  await page.locator(`[data-signin-end-confirm="${phone.sid}"]`).click()
  await expect(theirs).toHaveCount(0)

  // The phone is told at its next request: the page it opens on.
  await phone.page.reload()
  await expect(phone.page).toHaveURL(/\/login\?next=%2Ftime$/)
  await expect(phone.page.getByRole('heading', { name: 'Sign in' })).toBeVisible()

  await phone.context.close()
})

test('a device signed out while holding writes keeps them and asks to sign in again', async ({
  page,
  browser,
  baseURL,
  account,
}) => {
  const project = await makeProject(account, 'The rewrite')
  const phone = await anotherDevice(browser, baseURL, account, 'Safari on iPhone', '/time')
  const start = phone.page.getByRole('button', { name: `Start ${project.name}`, exact: true })
  await expect(start).toBeVisible()
  await phone.context.setOffline(true)
  await start.click()
  await expect(phone.page.locator('[data-sync]')).toHaveAttribute('data-pending', '1')

  await page.goto('/settings')
  await row(page, phone.sid).locator('[data-signin-end]').click()
  await page.locator(`[data-signin-end-confirm="${phone.sid}"]`).click()
  await expect(row(page, phone.sid)).toHaveCount(0)

  await phone.context.setOffline(false)
  await phone.page.evaluate(() => window.dispatchEvent(new Event('online')))
  await expect(phone.page.locator('[data-sync]')).toHaveAttribute('data-sync', 'blocked')
  await expect(phone.page.locator('[data-sync]')).toHaveAttribute('data-pending', '1')
  await expect(phone.page).toHaveURL(/\/time$/)
  await phone.page.locator('[data-sync] button').click()
  await expect(phone.page.getByRole('button', { name: 'Sign in again' })).toBeVisible()

  await phone.context.close()
})

test('signing out from the menu takes this device off the list everywhere', async ({
  page,
  browser,
  baseURL,
  account,
}) => {
  const laptop = await anotherDevice(browser, baseURL, account, 'Chrome on Mac')

  const ended = laptop.page.waitForResponse(
    (response) =>
      response.request().method() === 'DELETE' &&
      response.url().endsWith(`/api/me/sessions/${laptop.sid}`)
  )
  await laptop.page.getByRole('button', { name: 'Sign out', exact: true }).click()
  expect((await ended).status()).toBe(204)
  await expect(laptop.page.getByRole('heading', { name: 'Sign in' })).toBeVisible()

  // Ended, not only forgotten: the token it held is refused.
  const refused = await laptop.context.request.get('/api/me', {
    headers: { Authorization: `Bearer ${laptop.tokens.access_token}` },
  })
  expect(refused.status()).toBe(401)

  // A fresh page reads the list before drawing it, so once a row is drawn the
  // list is the server's.
  await page.goto('/settings')
  await expect(page.locator('[data-signin-current]')).toBeVisible()
  await expect(page.locator('[data-signin]')).toHaveCount(2)
  await expect(row(page, laptop.sid)).toHaveCount(0)

  await laptop.context.close()
})

test('two tabs refreshing with the same token at once both stay signed in', async ({
  browser,
  baseURL,
  account,
}) => {
  const first = await anotherDevice(browser, baseURL, account, 'Chrome on Mac')
  const second = await first.context.newPage()
  await second.goto('/')
  await expect(second.locator('[data-sync]')).toBeVisible()
  // Both done loading: a read still in the air when the token expires would
  // refresh before the reloads, and that refresh is not one of the two.
  await Promise.all([
    first.page.waitForLoadState('networkidle'),
    second.waitForLoadState('networkidle'),
  ])

  // Both tabs wake with an expired access token and the same refresh token,
  // and both refreshes are held until both have been sent: the race, every run.
  await expireAccessToken(first.page)
  const held = []
  await first.context.route('**/api/refresh', (route) => held.push(route))
  await Promise.all([first.page.reload(), second.reload()])
  await expect.poll(() => held.length).toBe(2)
  const sent = held.map((route) => route.request().postDataJSON().refresh_token)
  expect(sent[0]).toBe(sent[1])
  // One is answered first and rotates the token; the other reaches the server
  // after it, carrying the token just replaced. (Arriving at the same instant,
  // both would read the old generation and both rotate, which is no test.)
  const [early, late] = held
  await early.continue()
  expect((await early.request().response()).status()).toBe(200)
  await late.continue()
  expect((await late.request().response()).status()).toBe(200)
  await first.context.unroute('**/api/refresh')

  for (const tab of [first.page, second]) {
    await expect(tab.locator('[data-sync]')).toHaveAttribute('data-sync', 'synced')
    await expect(tab).not.toHaveURL(/\/login/)
  }
  // The pair the tabs now share renews again: the session was not ended.
  const stored = await second.evaluate(() => localStorage.getItem('ht.refresh'))
  expect(stored).not.toBe(sent[0])
  const renewed = await first.context.request.post('/api/refresh', {
    data: { refresh_token: stored },
  })
  expect(renewed.status()).toBe(200)

  await first.context.close()
})

test('offline, the list stays as last read and nothing on it can be pressed', async ({
  page,
  browser,
  baseURL,
  account,
  context,
}) => {
  const phone = await anotherDevice(browser, baseURL, account, 'Safari on iPhone')
  await page.goto('/settings')
  const theirs = row(page, phone.sid)
  await expect(theirs.locator('[data-signin-end]')).toBeEnabled()

  // Found out the way a person finds out: pressing the cloud asks the server.
  await context.setOffline(true)
  await page.locator('[data-sync] button').click()
  await expect(page.locator('[data-sync]')).toHaveAttribute('data-sync', 'offline')

  await expect(page.locator('[data-signin]')).toHaveCount(3)
  await expect(theirs.locator('[data-signin-label]')).toHaveText('Safari on iPhone')
  await expect(theirs.locator('[data-signin-end]')).toBeDisabled()

  await context.setOffline(false)
  await phone.context.close()
})

test('at 320px a row keeps its control beside its name and asks underneath', async ({
  page,
  browser,
  baseURL,
  account,
}) => {
  const phone = await anotherDevice(browser, baseURL, account, 'Samsung Internet on Android · app')
  await page.setViewportSize({ width: 320, height: 800 })
  await page.goto('/settings')
  const theirs = row(page, phone.sid)
  await expect(theirs).toBeVisible()
  await theirs.locator('[data-signin-end]').click()
  const ask = page.locator(`[data-signin-ask="${phone.sid}"]`)
  await expect(ask).toBeVisible()

  const measured = await page.locator('[data-signins]').evaluate((card) => {
    const box = (node) => node.getBoundingClientRect()
    const rows = [...card.querySelectorAll('[data-signin]')]
    return {
      sideways: document.documentElement.scrollWidth - window.innerWidth,
      // A control's label, 15% wider, still leaves the device's name at least
      // half its row.
      controls: rows.map((one) => {
        const control = one.querySelector('[data-signin-end], [data-signin-this]')
        const range = document.createRange()
        range.selectNodeContents(control)
        return {
          room: one.clientWidth / 2,
          needs: box(control).width + range.getBoundingClientRect().width * 0.15,
          lines: Math.round(range.getBoundingClientRect().height / parseFloat(getComputedStyle(control).lineHeight)),
        }
      }),
    }
  })
  expect(measured.sideways).toBeLessThanOrEqual(0)
  for (const control of measured.controls) {
    expect(control.needs).toBeLessThanOrEqual(control.room)
    expect(control.lines).toBe(1)
  }

  // The question hangs below everything on the row, inside it, and its two
  // buttons stay side by side on one line.
  const li = await theirs.boundingBox()
  const name = await theirs.locator('[data-signin-seen]').boundingBox()
  const control = await theirs.locator('[data-signin-end]').boundingBox()
  const question = await ask.boundingBox()
  const confirm = await page.locator(`[data-signin-end-confirm="${phone.sid}"]`).boundingBox()
  const cancel = await theirs.getByRole('button', { name: 'Cancel' }).boundingBox()
  expect(question.y).toBeGreaterThanOrEqual(Math.max(name.y + name.height, control.y + control.height))
  expect(cancel.y + cancel.height).toBeLessThanOrEqual(li.y + li.height + 0.5)
  expect(confirm.y).toBe(cancel.y)
  expect(cancel.x + cancel.width).toBeLessThanOrEqual(li.x + li.width + 0.5)

  await phone.context.close()
})

import { expect, test } from '@playwright/test'

import type { Integrations } from '../src/api/integrations'
import { SCREENSHOTS } from './helpers'
import { signIn } from './session'

// No account credentials or calendar writes. The real Agenda API has no token in E2E.
// Simulate only the two Calendly responses in the browser to exercise the replacement flow.
test('Agenda distinguishes missing access from empty availability and checks a replacement link', async ({ page }) => {
  test.setTimeout(60_000)
  await signIn(page)
  await page.goto('/agenda')
  await page.getByRole('button', { name: 'Synchroniser avec Calendly' }).click()
  await expect(page.getByText(/Calendly n’est pas encore relié/)).toBeVisible()
  const url = 'https://calendly.com/synthetic/future'
  const firstDay = `${String(new Date().getFullYear() + 1)}-01-04`
  const checked: string[] = []
  await page.route('**/api/settings/integrations', async (route) => {
    expect(route.request().method()).toBe('GET')
    const response = await route.fetch()
    const settings = await response.json() as Integrations
    settings.calendly_api_token.set = true
    settings.fields.contact_booking_url.value = 'https://calendly.com/synthetic/old'
    await route.fulfill({ response, json: settings })
  })
  await page.route('**/api/settings/integrations/calendly/availability', async (route) => {
    const { start, link } = route.request().postDataJSON() as { start: string; link: string }
    expect(start).toBe(firstDay)
    checked.push(link)
    const available = link === url
    await route.fulfill({ json: {
      code: null, report: {
        status: available ? 'available' : 'empty', count: available ? 1 : 0,
        first: available ? `${start}T09:00:00Z` : null, unavailable: 1, reasons: ['CALENDAR'],
        choices: [{ name: 'Échange', url }],
      },
    } })
  })
  await page.getByRole('link', { name: 'Ouvrir les connexions' }).click()
  const dialog = page.getByRole('dialog', { name: 'Calendly' })
  await dialog.getByRole('tab', { name: 'Lien de rendez-vous' }).click()
  await dialog.getByLabel('Premier jour').fill(firstDay)
  await dialog.getByRole('button', { name: 'Vérifier les créneaux' }).click()
  await expect(dialog).toContainText('Aucun créneau disponible')
  await expect(dialog).toContainText('Google Agenda')
  await dialog.getByRole('combobox', { name: 'Liens actifs du compte' }).selectOption(url)
  await expect(dialog).toContainText('1 créneau disponible')
  expect(checked).toEqual(['https://calendly.com/synthetic/old', url])
  await expect(dialog.getByRole('button', { name: 'Enregistrer', exact: true })).toBeEnabled()
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 })
    await expect(dialog).toBeVisible()
    expect(await dialog.evaluate((element) => element.scrollWidth - element.clientWidth)).toBe(0)
    await page.screenshot({ path: `${SCREENSHOTS}/calendly-${String(width)}.png` })
  }
})

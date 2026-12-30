import { expect, test } from '@playwright/test'

import type { WeeklyMetrics } from '../src/api/metrics'
import { createCompany, csrfToken, post, uniqueSuffix } from './data'
import { useTheme } from './helpers'
import { signIn } from './session'

// Only the dedicated *_e2e database receives these synthetic records.
test('Home: six real counters, working destinations and responsive cards', async ({ page }) => {
  test.setTimeout(120_000)
  await signIn(page)
  const tag = `Dashboard${uniqueSuffix()}`
  const company = await createCompany(page, { display_name: tag })
  await post(page, '/api/prospects', {
    first_name: 'Alice', last_name: tag, company_id: company.id,
    tracking: { status: 'appointment_obtained' },
    emails: [{ address: `${tag.toLowerCase()}@dashboard-e2e.example`, is_primary: true }],
    provenance: { legal_basis_or_collection_context: 'Données synthétiques de test E2E' },
  })
  const first = await post<{ id: string }>(page, '/api/prospects', {
    first_name: 'Bob', last_name: tag, company_id: company.id,
    provenance: { legal_basis_or_collection_context: 'Données synthétiques de test E2E' },
  })
  const cohort = await post<{ id: string }>(page, '/api/settings/cohorts', { code: 'S902', starts_on: '2026-09-28' })
  const assigned = await page.request.put(`/api/prospects/${first.id}/cohort`, {
    data: { cohort_id: cohort.id }, headers: { 'X-CSRF-Token': await csrfToken(page) },
  })
  expect(assigned.ok(), await assigned.text()).toBe(true)
  for (const rank of [0, 1]) {
    await post(page, `/api/prospects/${first.id}/messages/mark-sent`, { rank, sent_at: `2026-10-0${String(rank + 1)}T09:00:00+02:00` })
  }

  for (const theme of ['dark', 'light'] as const) {
    await useTheme(page, theme)
    for (const width of [1440, 1024, 390]) {
      await page.setViewportSize({ width, height: 1000 })
      // Compare with the exact reads for this visit, even when other tests run concurrently.
      const reading = (path: string) => page.waitForResponse((response) =>
        new URL(response.url()).pathname === '/api/' + path && response.ok(),
      )
      const reads = Promise.all([
        reading('metrics/weekly'), reading('prospection/overview'), reading('companies/counts'), reading('warehouses/counts'),
      ])
      await page.goto('/')
      const [metrics, prospects, companies, warehouses] = await reads
      const shown = await metrics.json() as WeeklyMetrics
      const counts = [
        (await prospects.json() as { total: number }).total,
        (await companies.json() as { all: number }).all,
        (await warehouses.json() as { warehouses: number }).warehouses,
        shown.contact_stock.appointments,
      ]
      await expect(page.getByRole('heading', { name: 'Accueil', exact: true })).toBeVisible()
      const totals = page.getByRole('list', { name: 'Indicateurs' })
      const cards = totals.getByRole('link')
      await expect(cards).toHaveCount(6)
      for (const [index, value] of counts.entries()) {
        await expect(cards.nth(index).locator('.kpi-card__value')).toHaveText(new Intl.NumberFormat('fr-FR').format(value))
      }
      await expect(page.getByRole('heading', { name: 'Activité de contact par semaine' })).toBeVisible()
      await expect(page.getByText(/En retard|Relances à faire|Prospects à contacter/)).toHaveCount(0)
      const boxes = await Promise.all([0, 1, 2, 3, 4, 5].map((index) => cards.nth(index).boundingBox()))
      expect(boxes.every(Boolean)).toBe(true)
      expect(new Set(boxes.map((box) => box?.y)).size).toBe(width === 390 ? 3 : 2)
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0)
      if (width === 390) {
        const search = page.getByRole('combobox', { name: 'Recherche globale' })
        await search.fill(tag)
        await expect(page.getByRole('listbox')).toBeVisible()
        expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0)
        await search.fill('')
        await search.press('Escape')
      }
      expect(await totals.locator('.kpi-card__value').evaluateAll((values) => values.every((value) => value.scrollWidth <= value.clientWidth))).toBe(true)
      await page.screenshot({ path: `test-results/home-dashboard-${theme}-${String(width)}.png`, fullPage: true })
    }
  }

  await page.setViewportSize({ width: 1440, height: 1000 })
  const cards = page.getByRole('list', { name: 'Indicateurs' })
  await page.goto('/')
  await cards.getByRole('link', { name: /Prospects/ }).click()
  await expect(page.getByRole('list', { name: 'Prospects', exact: true })).toBeVisible()
  await page.goto('/')
  await cards.getByRole('link', { name: /Entreprises/ }).click()
  await expect(page.getByRole('heading', { name: /Toutes les entreprises/ })).toBeVisible()
  await page.goto('/')
  await page.getByRole('link', { name: /Déjà contacté/ }).click()
  await expect(page).toHaveURL(/view=contacted/)
  await expect(page.getByRole('list', { name: 'Prospects contactés' })).toBeVisible()
  await page.goto('/')
  await cards.getByRole('link', { name: /Rendez-vous pris/ }).click()
  await expect(page).toHaveURL(/view=appointments/)
  await expect(page.getByRole('list', { name: 'Rendez-vous obtenus' })).toBeVisible()
  await page.goto('/')
  await page.getByRole('link', { name: 'Importer Excel', exact: true }).click()
  await expect(page).toHaveURL(/\/prospection\/import/)
  await page.goto('/')
  await page.getByRole('link', { name: 'Ouvrir la prospection', exact: true }).click()
  await expect(page).toHaveURL(/\/prospection$/)
})

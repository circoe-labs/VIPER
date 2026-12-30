import { expect, type Page, test } from '@playwright/test'

import { createCompany, csrfToken, post, uniqueSuffix } from './data'
import { useTheme } from './helpers'
import { signIn } from './session'

// This spec writes only synthetic data in the dedicated *_e2e database.
test('Contacts: confirmed mail statistics, filters, compact details and responsive layout', async ({ page }) => {
  test.setTimeout(90_000)
  await signIn(page)
  const suffix = uniqueSuffix()
  const tag = `CRM${suffix}`
  const company = await createCompany(page, { display_name: `Transports ${tag}` })
  const other = await createCompany(page, { display_name: `Logistique ${tag}` })
  const cohort = await post<{ id: string }>(page, '/api/settings/cohorts', { code: 'S901', starts_on: '2026-09-28' })
  async function person(first: string, companyId: string, sends: number) {
    const prospect = await post<{ id: string }>(page, '/api/prospects', {
      first_name: first, last_name: tag, company_id: companyId, exact_job_title: 'Directeur transport',
      emails: [{ address: `${first.toLowerCase()}.${suffix}@crm-e2e.example`, is_primary: true }],
      provenance: { legal_basis_or_collection_context: 'Données synthétiques de test E2E' },
    })
    const response = await page.request.put(`/api/prospects/${prospect.id}/cohort`, { data: { cohort_id: cohort.id }, headers: { 'X-CSRF-Token': await csrfToken(page) } })
    expect(response.ok(), await response.text()).toBe(true)
    for (let rank = 0; rank < sends; rank++) {
      await post(page, `/api/prospects/${prospect.id}/messages/mark-sent`, { rank, sent_at: `2026-10-0${String(rank + 1)}T09:00:00+02:00` })
    }
    return prospect.id
  }
  const claire = await person('Claire', company.id, 2)
  await person('Jean', other.id, 1)
  await person('SansEnvoi', other.id, 0)
  await page.goto('/contact')
  await expect(page.getByRole('heading', { level: 1, name: 'Contacts' })).toBeVisible()
  await expect(page.getByText(/Envois à reprendre|Échu|Relances à faire|En retard/)).toHaveCount(0)
  await page.getByRole('searchbox', { name: /Chercher un destinataire/ }).fill(tag)
  await expect(page.getByRole('heading', { name: 'Suivi des envois (3)' })).toBeVisible()
  const mails = page.getByRole('list', { name: 'Mails envoyés' }).getByRole('listitem')
  await expect(mails).toHaveCount(3)
  await expect(mails.filter({ hasText: 'Claire' })).toHaveCount(2)
  await expect(mails.filter({ hasText: 'Jean' })).toHaveCount(1)
  await expect(mails.filter({ hasText: 'SansEnvoi' })).toHaveCount(0)
  const period = page.getByRole('combobox', { name: 'Statistiques' })
  const stats = page.getByRole('region', { name: 'Statistiques d’envoi' })
  for (const [value, label, counts] of [
    ['week', 'Semaine du', ['3 envois']],
    ['day', 'Journée du', ['1 envoi', '2 envois']],
    ['month', 'Mois du', ['3 envois']],
  ] as const) {
    await period.selectOption(value)
    await expect(stats).toContainText(label)
    await expect(stats.locator('strong')).toHaveText([...counts])
  }
  await mails.first().locator('summary').click()
  const followUp = mails.first().getByRole('link', { name: 'Ouvrir la fiche et relancer' })
  await expect(followUp).toHaveAttribute('href', new RegExp(claire))
  await page.goto(`/contact?view=contacted&q=${tag}`)
  const list = page.getByRole('list', { name: 'Prospects contactés' })
  await expect(list.getByRole('listitem')).toHaveCount(2)
  const toggle = page.getByRole('button', { name: `Détails de Claire ${tag}` })
  await toggle.click()
  const details = page.getByRole('region', { name: `Fiche de Claire ${tag}` })
  await expect(details).toBeVisible()
  await expect(details).not.toContainText(/R1|R2|Échu/)
  await expect(details.getByRole('link', { name: 'Modifier la fiche' })).toHaveAttribute('href', `/prospection?prospect=${claire}`)
  await toggle.click()
  await expect(details).toHaveCount(0)
  await page.getByRole('button', { name: `Actions de Claire ${tag}` }).click()
  await expect(page.getByRole('menuitem', { name: 'Ouvrir le suivi' })).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByText('Filtres', { exact: true }).click()
  await page.getByRole('combobox', { name: 'Entreprise', exact: true }).selectOption(company.id)
  await expect(list.getByRole('listitem')).toHaveCount(1)
  await expect(list).toContainText('Claire')
  await expect(page.getByRole('link', { name: 'Ajouter un contact' })).toHaveAttribute('href', '/prospection?prospect=new')
  await checkLayout(page, tag)
})

async function checkLayout(page: Page, tag: string) {
  for (const theme of ['dark', 'light'] as const) {
    await useTheme(page, theme)
    for (const width of [1440, 1024, 390]) {
      await page.setViewportSize({ width, height: 1000 })
      await page.goto('/contact')
      await page.getByRole('searchbox', { name: /Chercher un destinataire/ }).fill(tag)
      const list = page.getByRole('list', { name: 'Mails envoyés' })
      await expect(list.getByRole('listitem')).toHaveCount(3)
      await list.locator('summary').first().click()
      await expect(list.getByRole('link', { name: 'Ouvrir la fiche et relancer' })).toBeVisible()
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0)
      await page.screenshot({ path: `test-results/contacts-crm-${theme}-${String(width)}-journal.png`, fullPage: true })
      await page.goto(`/contact?view=contacted&q=${tag}`)
      await page.getByRole('button', { name: `Détails de Claire ${tag}` }).click()
      await expect(page.getByRole('region', { name: `Fiche de Claire ${tag}` })).toBeVisible()
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0)
      await page.screenshot({ path: `test-results/contacts-crm-${theme}-${String(width)}-details.png`, fullPage: true })
    }
  }
}

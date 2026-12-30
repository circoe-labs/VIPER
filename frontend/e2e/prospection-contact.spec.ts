import { expect, test, type Page } from '@playwright/test'

import { post, uniqueSuffix } from './data'
import { blockRealToolbox, pickFirst, SCREENSHOTS } from './helpers'
import { signIn } from './session'

// Use the real UI, API and PostgreSQL. All data is synthetic and owned by one test.
// The dispatcher is disconnected. A planned message must not show up as a delivery.
test.beforeEach(async ({ page, context }) => {
  await blockRealToolbox(context)
  await signIn(page)
})

async function prospect(page: Page, tag: string, city = 'Rouen', postal = '76000') {
  const company = await post<{ id: string }>(page, '/api/companies', {
    display_name: `Logistique ${tag}`,
    naf_code: '52.10B',
    establishments: [{ city, postal_code: postal, is_primary: true }],
  })
  return post<{ id: string }>(page, '/api/prospects', {
    company_id: company.id, first_name: 'Alice', last_name: tag, activity_status: 'active',
    role_label: `Direction ${tag}`, exact_job_title: 'Directrice logistique',
    emails: [{ address: `alice.${tag.toLowerCase()}@synthetic.example`, is_primary: true, verified_now: true }],
    provenance: { legal_basis_or_collection_context: 'Données synthétiques de test E2E' },
  })
}

async function current(page: Page, id: string) {
  const result = await page.request.get(`/api/prospects/${id}`)
  expect(result.ok()).toBe(true)
  return (await result.json()) as { contact_status: string }
}

async function mailbox(page: Page, id: string) {
  const result = await page.request.get(`/api/prospects/${id}/messages`)
  expect(result.ok()).toBe(true)
  return (await result.json()) as {
    sequence: { sequence_id: string | null }
    steps: { message: { status: string; subject: string; body_text: string } | null }[]
  }
}

test('Contact status is reversible without a campaign, a send, or an entry in Suivi', async ({ page }) => {
  const tag = `Manuel${uniqueSuffix()}`
  const { id } = await prospect(page, tag)
  const before = await mailbox(page, id)
  expect(before.sequence.sequence_id).toBeNull()
  await page.goto(`/contact?view=to_contact&q=${tag}`)
  await page.getByRole('link', { name: `Alice ${tag}` }).click()
  const status = page.getByRole('combobox', { name: 'Statut de contact' })
  for (const [value, label] of [['contacted', 'Déjà contacté'], ['to_contact', 'À contacter']] as const) {
    await status.selectOption({ label })
    await expect.poll(async () => (await current(page, id)).contact_status).toBe(value)
    await page.reload()
    await expect(status).toHaveValue(value)
    const messages = await mailbox(page, id)
    expect(messages.sequence.sequence_id).toBeNull()
    expect(messages.steps).toEqual(before.steps)
    const sent = await page.request.get(`/api/contact/sent?q=${tag}`)
    expect(await sent.json()).toMatchObject({ total: 0, items: [] })
    const matching = await page.request.get(`/api/prospection/prospects?q=${tag}&contact_status=${value}`)
    expect(await matching.json()).toMatchObject({ total: 1, items: [{ id }] })
  }
})

test('Prospection combines zones, status and mailbox filters, then previews before scheduling', async ({ page }) => {
  test.setTimeout(60_000)
  const tag = `Vivier${uniqueSuffix()}`
  const first = await prospect(page, tag + 'Nord')
  const outside = await prospect(page, tag + 'Sud', 'Nice', '06000')
  await page.goto(`/prospection?q=${tag}`)
  const list = page.getByRole('list', { name: 'Prospects', exact: true })
  await expect(list.getByRole('listitem')).toHaveCount(2)
  await page.getByText('Filtres', { exact: true }).click()
  await pickFirst(page, 'Région', 'Normandie', 'Normandie')
  await pickFirst(page, 'Ville', 'Rouen', 'Rouen')
  await page.getByRole('group', { name: 'Statut de contact' }).getByRole('button', { name: 'À contacter' }).click()
  await page.getByRole('group', { name: 'E-mail principal' }).getByRole('button', { name: 'Vérifié', exact: true }).click()
  await page.getByRole('button', { name: 'Valider', exact: true }).click()
  await expect(list.getByRole('listitem')).toHaveCount(1)
  await expect(list).toContainText(tag + 'Nord')
  await page.reload()
  await expect(list.getByRole('listitem')).toHaveCount(1)
  await page.getByRole('button', { name: 'Envoi groupé' }).click()
  const form = page.getByRole('dialog')
  await form.getByLabel('Quantité').fill('50')
  await form.getByRole('button', { name: 'Sélectionner' }).click()
  await expect(form).toContainText(/insuffisant|manque|disponible/i)
  await form.getByLabel('Objet').fill('Échange avec {entreprise}')
  await form.getByLabel('Message').fill('Bonjour {nom}, votre fonction de {fonction} nous intéresse.')
  await form.getByRole('button', { name: 'Prévisualiser' }).click()
  await expect(form).toContainText(`Échange avec Logistique ${tag}Nord`)
  await expect(form).toContainText('Directrice logistique')
  await expect(form).not.toContainText(tag + 'Sud')
  await page.screenshot({ path: `${SCREENSHOTS}/group-preview.png` })
  expect((await mailbox(page, first.id)).sequence.sequence_id).toBeNull()
  const day = new Date(Date.now() + 2 * 86400000).toISOString().slice(0, 10)
  await form.locator('input[type=datetime-local]').fill(`${day}T14:00`)
  await form.getByRole('button', { name: 'Valider et programmer' }).click()
  await expect.poll(async () => (await mailbox(page, first.id)).steps[0]?.message).toMatchObject({
    status: 'scheduled', subject: `Échange avec Logistique ${tag}Nord`,
  })
  expect((await mailbox(page, outside.id)).sequence.sequence_id).toBeNull()
  expect((await current(page, first.id)).contact_status).toBe('to_contact')
})

test('Warehouse deletion requires confirmation, supports cancel and refreshes the directory', async ({ page }) => {
  const name = `Dépôt ${uniqueSuffix()}`
  const { id } = await post<{ id: string }>(page, '/api/warehouses', { name, city: 'Le Havre', postal_code: '76600' })
  await page.goto(`/prospection?entity=warehouse&region=Normandie&q=${encodeURIComponent(name)}`)
  const row = page.getByRole('button', { name: `Modifier ${name}` })
  await row.click()
  const editor = page.getByRole('dialog', { name: 'Modifier l’entrepôt' })
  const remove = editor.getByRole('button', { name: 'Supprimer', exact: true })
  await remove.click()
  const confirmation = page.getByRole('dialog', { name: /Supprimer « Dépôt/ })
  await expect(confirmation).toContainText('conservés')
  await confirmation.getByRole('button', { name: 'Annuler' }).click()
  expect((await page.request.get(`/api/warehouses/${id}`)).ok()).toBe(true)
  await remove.click()
  await confirmation.getByRole('button', { name: 'Supprimer définitivement' }).click()
  await expect(editor).toBeHidden()
  await expect(row).toHaveCount(0)
  expect((await page.request.get(`/api/warehouses/${id}`)).status()).toBe(404)
})

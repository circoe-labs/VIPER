import { mkdirSync } from 'node:fs'
import path from 'node:path'

import { expect, type Page, test } from '@playwright/test'

import type { MessageSequence } from '../src/api/contact'
import { createContactProspect, importProspects, post, uniqueSuffix } from './data'
import { E2E_TOOLBOX_PORT } from './env'
import { blockRealToolbox, SCREENSHOTS, useTheme } from './helpers'
import { signIn } from './session'

// Local fake OpenAI and Toolbox only. The operator validates and schedules an initial
// message, sees the confirmed delivery, then deliberately plans a follow-up.
// A reply cancels the unsent follow-up. Uncertain deliveries are never retried blindly.
test.describe.configure({ mode: 'default' })
test.use({ viewport: { width: 1440, height: 900 }, actionTimeout: 15_000 })

const FAKE = `http://127.0.0.1:${String(E2E_TOOLBOX_PORT)}`
const REVIEW_DIR = process.env.VIPER_E2E_REVIEW_DIR

interface FakeDrafts {
  drafts: { id: string; subject: string }[]
  deleted: string[]
  sent: string[]
}

async function fakeDrafts(page: Page): Promise<FakeDrafts> {
  return (await (await page.request.get(`${FAKE}/drafts`)).json()) as FakeDrafts
}

async function fakeMode(page: Page, mode: { sendAnswerStatus?: number; listFails?: boolean }) {
  expect((await page.request.post(`${FAKE}/mode`, { data: mode })).ok()).toBe(true)
}

async function draftIdOf(page: Page, subject: string): Promise<string> {
  const draft = (await fakeDrafts(page)).drafts.find((entry) => entry.subject === subject)
  expect(draft, `the fake Toolbox holds the draft « ${subject} »`).toBeDefined()
  return draft?.id ?? ''
}

function mailTab(page: Page, step: string) {
  return page.getByRole('tablist', { name: 'Messages et relances facultatives' }).getByRole('tab', { name: new RegExp(`^${step}`) })
}

async function openDraft(page: Page, id: string) {
  await page.goto(`/contact?prospect=${id}`)
  const start = page.getByRole('button', { name: 'Préparer un nouveau message' })
  const subject = page.getByRole('textbox', { name: 'Objet' })
  await expect(start.or(subject).first()).toBeVisible()
  if (await start.isVisible()) await start.click()
  await expect(subject).toHaveValue(/^Agents IA pour /, { timeout: 15_000 })
}

// The send moment sits behind « Programmer… » (a popover): opens it, types the moment, then « Programmer l’envoi… ».
async function openSchedule(page: Page, day: string, time: string) {
  await page.getByRole('button', { name: 'Programmer…', exact: true }).click()
  await page.getByLabel('Date d’envoi').fill(day)
  await page.getByLabel('Heure').fill(time)
  await page.getByRole('button', { name: 'Programmer l’envoi…' }).click()
}

async function confirm(page: Page, title: RegExp, button: string) {
  const dialog = page.getByRole('dialog', { name: title })
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: button }).click()
  await expect(dialog).toBeHidden()
}

const pad = (value: number) => String(value).padStart(2, '0')
const dayOf = (at: Date) => `${String(at.getFullYear())}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`
const timeOf = (at: Date) => `${pad(at.getHours())}:${pad(at.getMinutes())}`

// The next whole minute at least 20 s ahead: the picker has minute precision.
function nextMinute(): Date {
  const at = new Date(Date.now() + 60_000)
  at.setSeconds(0, 0)
  if (at.getTime() - Date.now() < 20_000) at.setTime(at.getTime() + 60_000)
  return at
}

async function capture(page: Page, name: string, ready: () => Promise<void>) {
  for (const theme of ['dark', 'light'] as const) {
    await useTheme(page, theme)
    await page.reload()
    await ready()
    await page.setViewportSize({ width: 1440, height: 1250 })
    await page.screenshot({ path: `${SCREENSHOTS}/${name}-${theme}-1440.png`, animations: 'disabled' })
    // Design review copies, outside the repository (the orchestrator's scratchpad): test-results is emptied by every run.
    if (REVIEW_DIR) {
      mkdirSync(REVIEW_DIR, { recursive: true })
      await page.screenshot({ path: path.join(REVIEW_DIR, `${name}-${theme}-1440.png`), animations: 'disabled' })
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    expect(overflow, 'no horizontal overflow at 1440 px').toBe(0)
  }
  await useTheme(page, 'dark')
  await page.reload()
  await page.setViewportSize({ width: 1440, height: 900 })
  await ready()
}

test.beforeEach(async ({ page, context }) => {
  await blockRealToolbox(context)
  await signIn(page)
})

test.afterAll(async ({ browser }) => {
  // Leave the server as found: no failure mode on the fake, no Toolbox connection.
  const page = await browser.newPage()
  await blockRealToolbox(page.context())
  await page.request.post(`${FAKE}/mode`, { data: {} })
  await signIn(page)
  await page.goto('/config-ai/connections?open=toolbox')
  const toolboxDialog = page.getByRole('dialog', { name: 'CIRCOE Toolbox' })
  await expect(toolboxDialog).toBeVisible({ timeout: 20_000 })
  const forget = toolboxDialog.getByRole('button', { name: 'Se déconnecter…' })
  if (await forget.isVisible()) {
    await forget.click()
    await confirm(page, /Se déconnecter de CIRCOE Toolbox/, 'Se déconnecter')
  }
  await page.close()
})

test('the operator scenario: import, prepare, validate, schedule, sent, optional follow-up, answer', async ({ page }) => {
  // Waits for a real minute boundary and the dispatcher's pass: up to ~2 min of the 6 allowed.
  test.setTimeout(360_000)
  const suffix = uniqueSuffix()
  const tag = `FLX${suffix}`
  const lastName = `Flux${suffix}`

  // 1. Import (the real import API, a synthetic workbook): one person, no week yet.
  await importProspects(page, `contact-flux-${suffix}.xlsx`, [
    { company: `Transports ${tag}`, civility: 'Mme', first_name: 'Alice', last_name: lastName, email: `alice.${suffix}@flux-e2e.example` },
  ])

  // 2. A new prospect is available without a week or a campaign.
  await page.goto(`/prospection?q=${tag}`)
  const row = page.getByRole('list', { name: 'Prospects', exact: true }).getByRole('listitem').filter({ hasText: lastName })
  await expect(row).toHaveCount(1)
  await expect(row).toContainText('À contacter')

  // 3. Config AI › Connexions: connect the Toolbox (its dialog reopens on the return); the scheduled sending becomes active.
  await page.goto('/settings/connections?open=toolbox')
  await page.getByRole('button', { name: 'Se connecter à CIRCOE Toolbox' }).click()
  await expect(page.getByRole('status').filter({ hasText: /CIRCOE Toolbox connectée jusqu’au/ })).toHaveCount(1, { timeout: 20_000 })
  const dispatch = page.getByRole('dialog', { name: 'CIRCOE Toolbox' })
  await dispatch.getByRole('tab', { name: 'Envoi programmé' }).click()
  // S9: nothing chosen in « Envoi programmé »: the sending is on by default once the Toolbox is connected.
  await expect(dispatch.getByRole('switch', { name: 'Envoi automatique des mails programmés' })).toBeChecked()
  await expect(dispatch.getByText('Actif', { exact: true })).toBeVisible()
  await page.screenshot({ path: `${SCREENSHOTS}/settings-connections-dispatch.png` })

  // 4. Contact: the operator opens the composer on demand.
  await page.goto(`/contact?view=to_contact&q=${tag}`)
  await page.getByRole('list', { name: 'Prospects à contacter' }).getByRole('link', { name: `Alice ${lastName}` }).click()
  await page.getByRole('button', { name: 'Préparer un nouveau message' }).click()
  await expect(mailTab(page, 'Contact')).toHaveAttribute('aria-selected', 'true')

  // 5. The AI drafts (fake OpenAI), the person reviews and edits, saves, validates: the Infomaniak draft is created.
  const subject = page.getByRole('textbox', { name: 'Objet' })
  await expect(subject).toHaveValue(/^Agents IA pour /)
  const reviewed = `${await subject.inputValue()} (relu)`
  await subject.fill(reviewed)
  // Leaving the field saves the draft (it also saves itself 1.5 s after the last key): no « Enregistrer » button.
  await page.getByRole('textbox', { name: 'Corps' }).focus()
  await expect(page.getByRole('button', { name: /^Enregistré à / })).toBeVisible()
  await page.getByRole('button', { name: 'Valider…' }).click()
  await confirm(page, /Valider le message Contact/, 'Valider le message')
  await expect(page.getByRole('button', { name: 'Brouillon créé dans Infomaniak.' })).toBeVisible()
  const contactDraft = await draftIdOf(page, reviewed)

  // 6. Schedule at the next minute: the confirmation promises an automatic send (the server really sends).
  const at = nextMinute()
  await openSchedule(page, dayOf(at), timeOf(at))
  const scheduling = page.getByRole('dialog', { name: /Programmer le message Contact/ })
  await expect(scheduling).toContainText('Le mail partira automatiquement à cette date')
  await expect(scheduling).toContainText('S’il ne peut pas partir dans les 6 heures qui suivent')
  await scheduling.getByRole('button', { name: 'Programmer l’envoi' }).click()
  await expect(page.getByRole('button', { name: /^Programmé : le mail partira automatiquement le / })).toBeVisible()
  expect((await fakeDrafts(page)).sent).not.toContain(contactDraft)

  // 7. The API's dispatcher sends it at the chosen minute; the page shows it without a reload.
  await expect(mailTab(page, 'Contact')).toContainText('Envoyé', { timeout: 150_000 })
  // Said by the persistent live region, whatever the editor shows.
  await expect(page.getByRole('status').filter({ hasText: 'Message Contact envoyé.' })).toHaveCount(1)
  expect((await fakeDrafts(page)).sent.filter((id) => id === contactDraft)).toHaveLength(1)
  await mailTab(page, 'Contact').click()
  await expect(page.getByRole('button', { name: /^Envoyé le / })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Message envoyé : il reste consultable mais ne peut plus être modifié.' })).toBeVisible()
  await expect(subject).toHaveAttribute('readonly', '')
  // Delivery updates the contact badge while the commercial outcome stays neutral.
  await expect(page.getByRole('combobox', { name: 'État commercial' })).toHaveValue('neutral')
  await capture(page, 'contact-sent', async () => {
    await expect(mailTab(page, 'Contact')).toContainText('Envoyé')
    await expect(page.getByRole('combobox', { name: 'Statut de contact' })).toHaveValue('contacted')
  })

  // Follow-up is optional. Nobody is asked to set a cadence.
  await expect(page.getByRole('button', { name: /Appliquer la cadence/ })).toHaveCount(0)
  await mailTab(page, 'Relance manuelle').click()
  const r1Subject = `Relance ${tag}`
  await page.getByRole('textbox', { name: 'Objet' }).fill(r1Subject)
  await page.getByRole('textbox', { name: 'Corps' }).fill('Bonjour,\n\nJe me permets de revenir vers vous (message synthétique).\n\nCordialement')
  // Leaving the field saves the draft (it also saves itself 1.5 s after the last key): no « Enregistrer » button.
  await page.getByRole('textbox', { name: 'Objet' }).focus()
  await expect(mailTab(page, 'Relance manuelle')).toContainText('Brouillon')
  await page.getByRole('button', { name: 'Valider…' }).click()
  await confirm(page, /Valider le message Relance manuelle/, 'Valider le message')
  await expect(page.getByRole('button', { name: 'Brouillon créé dans Infomaniak.' })).toBeVisible()
  const r1Draft = await draftIdOf(page, r1Subject)
  await openSchedule(page, dayOf(new Date(Date.now() + 86_400_000)), '09:30')
  await confirm(page, /Programmer le message Relance manuelle/, 'Programmer l’envoi')
  await expect(mailTab(page, 'Relance manuelle')).toContainText('Programmé')

  // 10. An answer arrives: « Réponse reçue » cancels Relance manuelle, and its Infomaniak draft is deleted by the cleanup worker.
  await page.getByRole('combobox', { name: 'État commercial' }).selectOption('response_received')
  await page.getByRole('button', { name: 'Enregistrer le suivi' }).click()
  await confirm(page, /Passer à « Réponse reçue »/, 'Confirmer « Réponse reçue »')
  await expect(page.getByRole('status').filter({ hasText: 'Suivi enregistré. 1 message non envoyé annulé.' })).toHaveCount(1)
  await expect(mailTab(page, r1Subject)).toContainText('Annulé')
  await expect(mailTab(page, 'Contact')).toContainText('Envoyé')
  await expect.poll(async () => (await fakeDrafts(page)).deleted.includes(r1Draft), { timeout: 15_000 }).toBe(true)
  expect((await fakeDrafts(page)).sent).not.toContain(r1Draft)

  // Only the confirmed message appears in Suivi, together with the recorded reply.
  await page.goto('/contact')
  await page.getByRole('searchbox', { name: /Chercher un destinataire/ }).fill(lastName)
  const sent = page.getByRole('list', { name: 'Mails envoyés' }).getByRole('listitem')
  await expect(sent).toHaveCount(1)
  await expect(sent).toContainText(reviewed)
  await expect(sent).toContainText('Réponse')
})

test('a send whose outcome is unknown is never resent and a person settles it', async ({ page }) => {
  test.setTimeout(120_000)
  const suffix = uniqueSuffix()
  const tag = `FLU${suffix}`
  const { id } = await createContactProspect(page, tag, {
    civility: 'mr',
    first_name: 'Hugo',
    last_name: `Incertain${suffix}`,
    email: `hugo.${suffix}@flux-e2e.example`,
  })
  await page.goto('/settings/connections?open=toolbox')
  const toolbox = page.getByRole('dialog', { name: 'CIRCOE Toolbox' })
  if (!(await toolbox.textContent())?.includes('Valable jusqu’au')) {
    await page.getByRole('button', { name: 'Se connecter à CIRCOE Toolbox' }).click()
    await expect(page.getByRole('status').filter({ hasText: /CIRCOE Toolbox connectée jusqu’au/ })).toHaveCount(1, { timeout: 20_000 })
  }

  await openDraft(page, id)
  const subject = `Incertain ${tag}`
  await page.getByRole('textbox', { name: 'Objet' }).fill(subject)
  await page.getByRole('textbox', { name: 'Corps' }).fill('Bonjour,\n\nMessage synthétique de test.\n\nCordialement')
  // « Valider » saves what is typed first.
  await page.getByRole('button', { name: 'Valider…' }).click()
  await confirm(page, /Valider le message Contact/, 'Valider le message')
  await expect(page.getByRole('button', { name: 'Brouillon créé dans Infomaniak.' })).toBeVisible()
  const draft = await draftIdOf(page, subject)

  // The Toolbox sends, then answers 502 (the outcome is unknown to VIPER), and its draft list is unreadable.
  await fakeMode(page, { sendAnswerStatus: 502, listFails: true })
  try {
    // Scheduled a few seconds ahead through the API (the picker has minute precision).
    const response = await page.request.get(`/api/prospects/${id}/messages`)
    expect(response.ok()).toBe(true)
    const sequence = await response.json() as MessageSequence
    const contact = sequence.steps.find((entry) => entry.step === 'contact')?.message
    expect(contact?.status).toBe('validated')
    await post(page, `/api/prospects/${id}/messages/contact/schedule`, {
      expected_revision: contact?.revision,
      scheduled_at: new Date(Date.now() + 4000).toISOString(),
    })
    await page.reload()
    await expect(page.getByRole('button', { name: 'Envoi non confirmé : à trancher' })).toBeVisible({ timeout: 60_000 })
    await page.getByRole('button', { name: 'Envoi non confirmé : à trancher' }).click()
    await expect(page.getByRole('dialog').getByText(/^Envoi non confirmé : la Toolbox n’a pas donné de réponse sûre/)).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('button', { name: 'Déprogrammer' })).toHaveCount(0)
    // Right after an unknown outcome the Toolbox may still be sending: only « Marquer envoyé » is open.
    await expect(page.getByRole('button', { name: 'Remettre en Validé…' })).toBeDisabled()
    await expect(page.getByRole('button', { name: 'Brouillon créé dans Infomaniak.' })).toHaveCount(0)
    await capture(page, 'contact-unconfirmed', async () => {
      await expect(page.getByRole('button', { name: 'Marquer envoyé…' })).toBeVisible()
    })
    // The dispatcher keeps passing: it never sends again.
    await page.waitForTimeout(3000)
    expect((await fakeDrafts(page)).sent.filter((sent) => sent === draft)).toHaveLength(1)
  } finally {
    await fakeMode(page, {})
  }

  // The person found it in the mailbox's sent items: « Marquer envoyé… », confirmed.
  await page.getByRole('button', { name: 'Marquer envoyé…' }).click()
  const dialog = page.getByRole('dialog', { name: /Marquer le message Contact comme envoyé/ })
  await expect(dialog).toContainText('éléments envoyés de la boîte Infomaniak')
  await page.setViewportSize({ width: 1440, height: 1250 })
  await page.screenshot({ path: `${SCREENSHOTS}/contact-unconfirmed-confirm-dark-1440.png`, animations: 'disabled' })
  await page.setViewportSize({ width: 1440, height: 900 })
  await dialog.getByRole('button', { name: 'Marquer envoyé' }).click()
  await expect(mailTab(page, 'Contact')).toContainText('Envoyé')
  await mailTab(page, 'Contact').click()
  await expect(page.getByRole('button', { name: 'Envoi confirmé par une personne après vérification dans la boîte Infomaniak.' })).toBeVisible()
  expect((await fakeDrafts(page)).sent.filter((sent) => sent === draft)).toHaveLength(1)
})

// S9 (Human report of 2026-10-02: a message scheduled while nothing could send it never left, and nothing said so).
test('switched off, every screen says a scheduled message will not leave, and it does not leave', async ({ page }) => {
  test.setTimeout(150_000)
  const suffix = uniqueSuffix()
  const tag = `FLO${suffix}`
  const { id } = await createContactProspect(page, tag, {
    civility: 'ms',
    first_name: 'Inès',
    last_name: `Arret${suffix}`,
    email: `ines.${suffix}@flux-e2e.example`,
  })
  await page.goto('/settings/connections?open=toolbox')
  const toolbox = page.getByRole('dialog', { name: 'CIRCOE Toolbox' })
  if (!(await toolbox.textContent())?.includes('Valable jusqu’au')) {
    await page.getByRole('button', { name: 'Se connecter à CIRCOE Toolbox' }).click()
    await expect(page.getByRole('status').filter({ hasText: /CIRCOE Toolbox connectée jusqu’au/ })).toHaveCount(1, { timeout: 20_000 })
  }
  const dispatch = toolbox
  await dispatch.getByRole('tab', { name: 'Envoi programmé' }).click()
  const toggle = dispatch.getByRole('switch', { name: 'Envoi automatique des mails programmés' })
  await expect(toggle).toBeChecked()
  await toggle.click()
  await expect(dispatch.getByText(/^Envoi automatique désactivé : aucun mail programmé ne partira/)).toBeVisible()
  await expect(toggle).not.toBeChecked()

  try {
    await openDraft(page, id)
    const subject = `Arrêt ${tag}`
    await page.getByRole('textbox', { name: 'Objet' }).fill(subject)
    await page.getByRole('textbox', { name: 'Corps' }).fill('Bonjour,\n\nMessage synthétique de test.\n\nCordialement')
    // « Valider » saves what is typed first.
    await page.getByRole('button', { name: 'Valider…' }).click()
    await confirm(page, /Valider le message Contact/, 'Valider le message')
    await expect(page.getByRole('button', { name: 'Brouillon créé dans Infomaniak.' })).toBeVisible()
    const draft = await draftIdOf(page, subject)

    // Before scheduling: the warning and the link that fixes it, in the send moment's popover and in the confirmation.
    await page.getByRole('button', { name: 'Programmer…', exact: true }).click()
    const schedule = page.getByRole('group', { name: 'Programmer l’envoi' })
    await expect(schedule).toContainText('Envoi automatique inactif : l’envoi automatique des mails programmés est désactivé')
    await expect(schedule.getByRole('link', { name: 'Activer l’envoi automatique' })).toHaveAttribute('href', '/settings/connections')
    const at = nextMinute()
    await page.getByLabel('Date d’envoi').fill(dayOf(at))
    await page.getByLabel('Heure').fill(timeOf(at))
    await page.getByRole('button', { name: 'Programmer l’envoi…' }).click()
    const scheduling = page.getByRole('dialog', { name: /Programmer le message Contact/ })
    await expect(scheduling.getByRole('link', { name: 'Activer l’envoi automatique' })).toBeVisible()
    await scheduling.getByRole('button', { name: 'Programmer quand même' }).click()
    await expect(page.getByRole('button', { name: 'Ne partira pas : envoi automatique désactivé' })).toBeVisible()

    // Its time passes, the server runs (a pass would come every second): nothing leaves.
    await page.waitForTimeout(Math.max(0, at.getTime() - Date.now()) + 4000)
    expect((await fakeDrafts(page)).sent).not.toContain(draft)
    await page.reload()
    await expect(mailTab(page, 'Contact')).toContainText('Programmé')
    await page.getByRole('button', { name: 'Ne partira pas : envoi automatique désactivé' }).click()
    await expect(page.getByText(/L’heure prévue est passée : s’il ne peut pas partir dans les 6 heures/)).toBeVisible()
    await page.keyboard.press('Escape')
    await capture(page, 's9-contact-warning-line', async () => {
      await expect(page.getByRole('button', { name: 'Ne partira pas : envoi automatique désactivé' })).toBeVisible()
    })

    // The Contact page warns at the top, with the link to the switch.
    await page.goto(`/contact?view=to_contact&q=${tag}`)
    const banner = page.getByRole('alert').filter({ hasText: /ne partir(a|ont) pas/ })
    await expect(banner).toContainText('l’envoi automatique des mails programmés est désactivé')
    await expect(banner).toContainText(/déjà dépassé (son|leur) heure/)
    await capture(page, 's9-contact-banner', async () => {
      await expect(page.getByRole('alert').filter({ hasText: /ne partir(a|ont) pas/ })).toBeVisible()
    })
    await page.getByRole('alert').filter({ hasText: /ne partir(a|ont) pas/ }).getByRole('link', { name: 'Activer l’envoi automatique' }).click()
    await expect(page).toHaveURL(/\/config-ai\/connections$/)
    await page.getByRole('button', { name: 'Configurer CIRCOE Toolbox' }).click()
    await dispatch.getByRole('tab', { name: 'Envoi programmé' }).click()
    await expect(dispatch).toContainText(/ne partir(a|ont) pas .*tant que l’envoi automatique est inactif/)

    // Unscheduled before switching back on (only seconds late, it would leave at the next pass).
    await page.goto(`/contact?prospect=${id}`)
    await page.getByRole('button', { name: 'Déprogrammer' }).click()
    await expect(mailTab(page, 'Contact')).toContainText('Validé')
    expect((await fakeDrafts(page)).sent).not.toContain(draft)
  } finally {
    await page.goto('/settings/connections?open=toolbox')
    const sending = page.getByRole('dialog', { name: 'CIRCOE Toolbox' })
    await sending.getByRole('tab', { name: 'Envoi programmé' }).click()
    const back = sending.getByRole('switch', { name: 'Envoi automatique des mails programmés' })
    if (!(await back.isChecked())) await back.click()
    await expect(back).toBeChecked()
  }
})

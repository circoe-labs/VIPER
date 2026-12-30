import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { contactRow, message, sent, stubContactApi } from '../test/contactApi'
import { renderApp } from '../test/render'

describe('Contact › Envois à reprendre', () => {
  it('asks the person to attest the sent items before the editor schedules a doubtful mail again', async () => {
    const user = userEvent.setup()
    const row = contactRow('Camille', 'Doute', { messages: { contact: 'validated' } })
    const validated = message('contact', 'validated', { prospect_id: row.id, needs_sent_check: true, missed_scheduled_at: '2026-09-24T07:00:00Z', missed_reason: 'send_not_confirmed' })
    const api = stubContactApi({ rows: [row], messages: { [row.id]: { contact: validated } } })
    renderApp(`/contact?prospect=${row.id}`)
    await user.click(await screen.findByRole('button', { name: /^Programmer/ }))
    const next = new Date(Date.now() + 3 * 86_400_000).toISOString().slice(0, 10)
    await user.type(screen.getByLabelText('Date d’envoi'), next)
    await user.type(screen.getByLabelText('Heure'), '08:00')
    await user.click(screen.getByRole('button', { name: 'Programmer l’envoi…' }))
    const dialog = within(screen.getByRole('dialog', { name: /Programmer le message/ }))
    expect(dialog.getByText(/Vérifiez le dossier Envoyés/)).toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: /J’ai vérifié les Envoyés/ }))
    const [request] = sent(api.requests, 'POST', `/api/prospects/${row.id}/messages/contact/schedule`)
    expect(request?.body).toMatchObject({ sent_check_confirmed: true })
  })

  it('removes the recovery block and the accompanying queries', async () => {
    const api = stubContactApi()
    renderApp('/contact')
    expect(await screen.findByRole('heading', { name: /Suivi des envois/ })).toBeVisible()
    expect(screen.queryByText(/Envois à reprendre|À vérifier|Peut-être parti|À revalider/)).toBeNull()
    expect(sent(api.requests, 'GET', '/api/contact/unsent')).toHaveLength(0)
  })
})

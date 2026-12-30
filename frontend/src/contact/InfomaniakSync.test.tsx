import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { stubContactApi } from '../test/contactApi'
import { renderApp, TEST_USER } from '../test/render'

describe('Contact › Suivi › synchronisation Infomaniak', () => {
  it('reserves the mailbox controls for administrators', async () => {
    stubContactApi()
    renderApp('/contact', { session: { status: 'authenticated', user: { ...TEST_USER, role: 'member' } } })
    expect(await screen.findByRole('heading', { name: /Suivi des envois/ })).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Synchroniser Infomaniak' })).toBeNull()
  })

  it('checks a single message before sharing it, without submitting any body or mailbox UID', async () => {
    stubContactApi()
    const previous = globalThis.fetch
    const requests: unknown[] = []
    const row = { subject: 'Rapport', key: 'test-key', sent_at: '2025-11-12T09:30:00Z' }
    const replies = [
      { items: [row], capped: false },
      { ...row, body_text: '<script>exemple</script>', revision: 'v1' },
      { added: true, prospect_id: 'p' },
    ]
    vi.stubGlobal('fetch', (input: string, init?: RequestInit) => {
      if (input !== '/api/contact/sent/infomaniak') return previous(input, init)
      if (typeof init?.body !== 'string') throw new Error('Expected a JSON body')
      requests.push(JSON.parse(init.body) as unknown)
      return Promise.resolve(Response.json(replies.shift()))
    })
    const user = userEvent.setup()
    renderApp('/contact')
    await user.click(await screen.findByRole('button', { name: 'Synchroniser Infomaniak' }))
    const panel = within(screen.getByRole('dialog'))
    expect(requests).toHaveLength(0)
    const address = 'jean.test@example.test'
    await user.type(panel.getByLabelText(/Adresse vérifiée/), address)
    await user.click(panel.getByRole('button', { name: 'Rechercher les envois' }))
    expect(panel.queryByRole('button', { name: 'Ajouter au Suivi' })).toBeNull()
    await user.click(await panel.findByRole('button', { name: 'Prévisualiser' }))
    expect(await panel.findByText('<script>exemple</script>')).toBeVisible()
    await user.click(panel.getByRole('button', { name: 'Ajouter au Suivi' }))
    expect(await panel.findByText(/Envoi ajouté/)).toBeVisible()
    expect(requests).toEqual([
      { action: 'search', address },
      { action: 'preview', address, key: 'test-key' },
      { action: 'import', address, key: 'test-key', revision: 'v1' },
    ])
  })
})

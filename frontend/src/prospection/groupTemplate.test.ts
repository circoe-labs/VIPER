import { describe, expect, it } from 'vitest'

import type { Recipient } from '../api/groupMail'
import { nafSuggestions } from '../companies/nafSuggestions'
import { taxonomyValue } from '../test/settingsApi'
import { personalize, templateError } from './groupTemplate'

const person: Recipient = {
  id: 'a', sequence_id: null, rank: 0, contact_status: 'to_contact', email: 'jean@example.com',
  first_name: 'Jean', last_name: 'Exemple', role: 'Directeur', company: 'Société {nom}',
}

describe('Group mail', () => {
  it('renders the exact recipient and optional link once, never interpreting the data a second time', () => {
    const draft = personalize(person, 'Pour {prenom} {nom}', '{fonction} · {entreprise} · {lien_rdv}', 'https://example.com/rdv')
    expect(draft).toEqual({ recipient: person, subject: 'Pour Jean Exemple', body_text: 'Directeur · Société {nom} · https://example.com/rdv' })
    expect(templateError('Bonjour {nom}', null)).toBeNull()
    expect(templateError('{prenom} {lien_rdv}', null)).toContain('Configurez')
    expect(templateError('Bonjour {inconnu}', null)).toContain('{inconnu}')
  })

  it('suggests editable logistics categories without silently assigning or duplicating them', () => {
    const forwarder = taxonomyValue('Transitaire')
    const broker = taxonomyValue('Commissionnaire de transport')
    const carrier = taxonomyValue('Transporteur')
    const storage = taxonomyValue('Entrepôt')
    const industry = taxonomyValue('Industriel')
    const categories = [forwarder, broker, carrier, storage, industry]
    expect(nafSuggestions('52.29b', categories, [])).toEqual([forwarder, broker])
    expect(nafSuggestions('5229B', categories, [forwarder.id])).toEqual([broker])
    expect(nafSuggestions('4941A', categories, [])).toEqual([carrier])
    expect(nafSuggestions('52.10B', categories, [])).toEqual([storage])
    expect(nafSuggestions('27.11Z', categories, [])).toEqual([industry])
    expect(nafSuggestions('4941A', [{ ...carrier, active: false }], [])).toEqual([])
    expect(nafSuggestions('', categories, [])).toEqual([])
  })
})

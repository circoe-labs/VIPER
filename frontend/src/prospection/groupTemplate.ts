import type { GroupDraft, Recipient } from '../api/groupMail'

export const DEFAULT_SUBJECT = 'Échange avec {entreprise}'
export const DEFAULT_BODY = `Bonjour {prenom} {nom},

Je vous écris au sujet de vos missions de {fonction} chez {entreprise}. Auriez-vous un moment pour échanger sur vos besoins en logistique ?

Bien cordialement,
L’équipe CIRCOÉ`

// A single pass: braces already in a company name are data, never another instruction.
export function personalize(recipient: Recipient, subject: string, body: string, bookingUrl: string | null): GroupDraft {
  const values: Record<string, string> = {
    prenom: recipient.first_name,
    nom: recipient.last_name,
    entreprise: recipient.company,
    fonction: recipient.role,
    lien_rdv: bookingUrl ?? '',
  }
  const render = (text: string) => text.replace(/\{(prenom|nom|entreprise|fonction|lien_rdv)\}/g, (_, key: string) => values[key] ?? '')
  return { recipient, subject: render(subject.trim()), body_text: render(body.trim()) }
}

export function templateError(text: string, bookingUrl: string | null): string | null {
  const tokens: string[] = text.match(/\{[^{}]*\}/g) ?? []
  if (!bookingUrl && tokens.includes('{lien_rdv}')) return 'Configurez le lien de rendez-vous dans Connexions ou retirez {lien_rdv}.'
  const unknown = tokens.find((token) => !['{prenom}', '{nom}', '{entreprise}', '{fonction}', '{lien_rdv}'].includes(token))
  return unknown ? `Champ inconnu : ${unknown}` : null
}

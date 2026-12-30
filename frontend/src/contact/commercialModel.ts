import type { ContactDashboard } from '../api/contact'

export const CONTACT_VIEWS = ['to_contact', 'contacted', 'responses', 'appointments', 'mail_errors'] as const
export type ContactViewKey = (typeof CONTACT_VIEWS)[number]

export const VIEW_META = {
  to_contact: { label: 'À contacter', title: 'Prospects à contacter', empty: 'Aucun prospect à contacter.', category: 'to_contact' },
  contacted: { label: 'Déjà contacté', title: 'Prospects contactés', empty: 'Aucun prospect contacté pour le moment.', category: 'contacted' },
  responses: { label: 'Réponses', title: 'Réponses reçues', empty: 'Aucune réponse reçue pour le moment.', category: 'response_received' },
  appointments: { label: 'RDV pris', title: 'Rendez-vous obtenus', empty: 'Aucun rendez-vous obtenu pour le moment.', category: 'appointment_obtained' },
  mail_errors: { label: 'Erreurs mail', title: 'Adresses e-mail en erreur', empty: 'Aucune adresse e-mail en erreur.', category: 'email_error' },
} as const

export interface ListPlan {
  key: ContactViewKey
  category: (typeof VIEW_META)[ContactViewKey]['category']
}

export function listPlan(key: ContactViewKey): ListPlan {
  return { key, category: VIEW_META[key].category }
}

export function buildCapsules(source: ContactDashboard | undefined) {
  return CONTACT_VIEWS.map((key) => ({
    key,
    label: VIEW_META[key].label,
    count: source?.categories?.find((item) => item.category === VIEW_META[key].category)?.count ?? null,
  }))
}

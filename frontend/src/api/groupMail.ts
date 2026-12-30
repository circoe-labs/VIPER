import type { DispatchReason } from './contact'
import { apiGet, apiRequest } from './client'
import { listParams, type ContactStatus, type ProspectListCriteria } from './prospection'

export interface Recipient {
  id: string
  first_name: string
  last_name: string
  email: string
  company: string
  role: string
  sequence_id: string | null
  rank: number
  contact_status: ContactStatus
}

export interface Selection {
  recipients: Recipient[]
  sender: string | null
  booking_url: string | null
  dispatch_reason: DispatchReason | null
  humanizer: boolean
}

export interface GroupDraft {
  recipient: Recipient
  subject: string
  body_text: string
}

export function selectRecipients(criteria: ProspectListCriteria, quantity: number, signal: AbortSignal) {
  const params = listParams(criteria)
  params.set('quantity', String(quantity))
  return apiGet<Selection>(`/prospection/selection?${params.toString()}`, signal)
}

export function scheduleGroup(drafts: GroupDraft[], sender: string, scheduledAt: string) {
  return apiRequest<{ scheduled: number }>('POST', '/prospection/schedule', {
    body: { drafts, sender, scheduled_at: scheduledAt, confirmed: true },
    timeoutMs: 180_000,
  })
}

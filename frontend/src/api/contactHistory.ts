import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { apiGet, apiRequest, SAVE_TIMEOUT_MS } from './client'
import { contactKeys } from './contact'
import { prospectKeys } from './prospects'
import { refreshAfterWrite } from './refresh'
import { sequenceKeys } from './sequences'
import { TOOLBOX_DEADLINE_MS } from './toolbox'

export interface SentMail {
  id: string
  prospect_id: string | null
  warehouse_id: string | null
  recipient: string
  company: string | null
  job: string | null
  address: string | null
  subject: string
  body_text: string
  sent_at: string
  source: 'manual' | 'worker' | 'warehouse' | 'infomaniak'
  reply_at: string | null
  error_at: string | null
}

export interface Journal {
  items: SentMail[]
  total: number
  periods: { start: string; sent: number; replies: number; errors: number }[]
}

export const JOURNAL_LIMIT = 25

export function useJournal(filters: Record<string, string>, page: number, enabled: boolean) {
  return useQuery({
    queryKey: [...contactKeys.all, 'sent', filters, page],
    enabled,
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({ limit: String(JOURNAL_LIMIT), offset: String((page - 1) * JOURNAL_LIMIT) })
      for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value)
      return apiGet<Journal>(`/contact/sent?${params.toString()}`, signal)
    },
  })
}

export function usePrepareMail(id: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => apiRequest<undefined>('POST', `/contact/${encodeURIComponent(id)}/prepare`, { timeoutMs: SAVE_TIMEOUT_MS }),
    onSuccess: () => refreshAfterWrite(client, [prospectKeys.detail(id), sequenceKeys.prospect(id), contactKeys.all, ['prospection']]),
  })
}

export interface ExternalSend {
  key: string
  sent_at: string
  subject: string
}

export interface ExternalPreview extends ExternalSend {
  revision: string
  body_text: string
}

export type MailboxResult =
  | { items: ExternalSend[]; capped: boolean }
  | ExternalPreview
  | { added: boolean; prospect_id: string }

export type MailboxAction =
  | { action: 'search' }
  | { action: 'preview'; key: string }
  | { action: 'import'; key: string; revision: string }

// Mailbox searches and previews never enter address bars, query keys or persistent storage.
export function syncSentMailbox(action: MailboxAction, address: string, start: string, end: string, signal: AbortSignal) {
  return apiRequest<MailboxResult>('POST', '/contact/sent/infomaniak', {
    body: { ...action, address: address.trim(), start: start || undefined, end: end || undefined },
    timeoutMs: action.action === 'search' ? TOOLBOX_DEADLINE_MS : TOOLBOX_DEADLINE_MS * 2,
    signal,
  })
}

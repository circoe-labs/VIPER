// `doubt`: not scheduled and may have left; a person checks the sent items.
export type SendState = 'unconfirmed' | 'doubt' | 'missed' | 'scheduled' | 'unscheduled'

export interface SendSituation {
  state: SendState
  rank: number
  step: string
  step_label: string
  // The effective send moment, or the one that was missed.
  scheduled_at: string | null
  // A code (why), and when it happened.
  reason: string | null
  at: string | null
  draft_missing: boolean
  // The mail may have left: a person checks the sent items before it is scheduled again.
  needs_sent_check: boolean
}

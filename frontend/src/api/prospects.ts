import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import type { IdentityDoubt } from './emailIdentity'
import type { Lifecycle } from './lifecycle'
import { companyKeys } from './companies'
import { contactKeys } from './contact'
import { apiGet, apiRequest, SAVE_TIMEOUT_MS } from './client'
import { type HistoryActor, historyKeys } from './history'
import { homeKeys } from './home'
import type { ProfileCompleteness, ProfileCompletenessCriterion } from './profileCompleteness'
import { type ActivityStatus, type ContactStatus, type ChannelVerification, prospectionKeys, type TrackingStatus, type VerificationState } from './prospection'
import { refreshAfterDeletion, refreshAfterWrite } from './refresh'
import { sequenceKeys } from './sequences'
import { settingsKeys } from './settings'

// Mirrors backend/app/api/routes/prospects.py: the Prospect editor's view model and writes (Task 15). Rules:
// backend/app/services/prospect_editor.py, contact_channels.py, doc/features/prospect-editor.md.

export type Civility = 'mr' | 'ms'
export type OriginType = 'imported' | 'manual' | 'published' | 'inferred' | 'other'
export type PhoneType = 'mobile' | 'landline' | 'other'
export type VerificationAction = 'keep' | 'verified_now' | 'verified_on' | 'clear'

export interface CompanySummary {
  id: string
  display_name: string
  legal_name: string | null
  siren: string | null
  email_domain: string | null
  website_url: string | null
  commercial_segment_label: string | null
  city: string | null
  prospect_count: number
}

export interface ValueRef {
  id: string
  label: string
  active: boolean
}

interface AliasFields {
  id: string
  is_primary: boolean
  is_active: boolean
  verification_status: ChannelVerification
  last_verified_at: string | null
  origin_type: OriginType
  source_reference: string | null
  // Imported and never verified (nor known invalid): the "to verify" treatment.
  imported_unverified: boolean
}

export interface EmailAlias extends AliasFields {
  address: string
  // The address looks like someone else's, whatever its status: to check before any send.
  identity_doubt?: IdentityDoubt | null
  // Who said it is this person's, and when.
  identity_confirmed_by?: string | null
  identity_confirmed_at?: string | null
}

export interface PhoneAlias extends AliasFields {
  number: string
  type: PhoneType
}

export interface Tracking {
  status: TrackingStatus
  // Days in business time (Europe/Paris), `YYYY-MM-DD`.
  response_received_on: string | null
  appointment_on: string | null
  // `HH:MM:SS`, null when the appointment has no time.
  appointment_time: string | null
  referent: ValueRef | null
  status_since: string | null
}

// The cohort a sequence runs in (`Sxx` with its real start date, or `S0`: validated, out of campaign).
export interface CohortRef {
  id: string
  code: string
  starts_on: string | null
  out_of_campaign: boolean
  // Created by the migration from a former week: a person confirms its date in Paramètres.
  needs_review: boolean
}

// Why nothing is due (backend contact_workflow.PauseReason), the first that applies.
export type PauseReason =
  | 'no_cohort'
  | 'out_of_campaign'
  | 'state'
  | 'do_not_contact'
  | 'departed'
  | 'archived'
  | 'excluded'
  | 'sequence_closed'
  | 'finished'
  | 'email_error'

// Where the prospect stands, derived from the cohort and the real sends (sequences rework D1, D2, D9): never written.
// `level` is the key the UI words (levelLabel); `level_label` here names the next step (« R2 »), unlike the lists'.
export interface ContactProgress {
  cohort: CohortRef | null
  sequence_open: boolean
  sent_count: number
  level_label: string | null
  level: string | null
  next_step: string | null
  finished: boolean
  next_due_on: string | null
  next_due_week: string | null
  pause_reason: PauseReason | null
  email_error: boolean
  max_follow_ups: number
}

export interface ProspectSource {
  id: string
  source_type: 'excel_import' | 'manual' | 'future_agent' | 'other'
  source_reference: string | null
  collected_at: string
  legal_basis_or_collection_context: string | null
  // Who recorded it, shown like a history actor (an import by its file name).
  recorded_by: HistoryActor | null
  import_filename: string | null
}

// Explainable score computed by the backend (app/services/prospect_score.py); the UI only displays it (S4).
export type ScoreBand = 'red' | 'yellow' | 'green'

export interface ScoreContribution {
  id: string
  delta: number
  reason: string
  source_type: string | null
  source_ref: string | null
  created_at: string | null
  origin: 'manual' | 'agent'
}

// One criterion of an AI assessment (« Évaluer le score »): a signed impact in points and the evidence taken from the sheet.
export interface ScoreCriterion {
  label: string
  delta: number
  evidence: string
}

// The latest AI assessment and its provenance; when present, `ProspectScore.total` is its score and `summary` its rationale.
export interface ScoreAssessment {
  id: string
  rationale: string
  criteria: ScoreCriterion[]
  model: string
  prompt_version: string
  created_at: string
  actor_display: string
}

export interface ProspectScore {
  total: number
  summary: string
  band: ScoreBand
  contributions: ScoreContribution[]
  assessment?: ScoreAssessment | null
}

// « Qualité de la fiche » (app/services/prospect_data_quality.py): automatic, separate from the interest score above.
// Slice S2: the product contract is `ProfileCompleteness` (a state, see profileCompleteness.ts). `total`, `band`,
// `points` and `max_points` are a deprecated compatibility adapter kept for the dashboard/older consumers: never
// display them.
export interface DataQualityCriterion extends ProfileCompletenessCriterion {
  points: number
  max_points: number
}

export interface DataQualityScore extends ProfileCompleteness {
  total: number
  band: ScoreBand
  criteria: DataQualityCriterion[]
}

// A save's answer: how many unsent messages followed an e-mail change, and of them how many are to validate again.
export interface ProspectSaved extends Prospect {
  updated_recipients?: number
  unvalidated_messages?: number
}

export interface Prospect {
  contact_status?: ContactStatus
  id: string
  // Opaque aggregate version, sent back with every write (409 `conflict` when stale).
  version: string
  civility: Civility | null
  first_name: string | null
  last_name: string | null
  company: CompanySummary | null
  role: ValueRef | null
  exact_job_title: string | null
  activity_status: ActivityStatus
  employment_verified_at: string | null
  verification_state: VerificationState
  employment_imported_unverified: boolean
  contactability_status: 'contactable' | 'do_not_contact'
  do_not_contact_at: string | null
  do_not_contact_reason: string | null
  // Why the person may not be prospected, and the open archives / exclusions (theirs and their company's).
  lifecycle: Lifecycle
  // Primary first, then active ones.
  emails: EmailAlias[]
  phones: PhoneAlias[]
  tracking: Tracking | null
  contact: ContactProgress
  // Oldest first.
  sources: ProspectSource[]
  import_row_count: number
  // Business day, `YYYY-MM-DD`.
  today: string
  stale_threshold_days: number | null
  score: ProspectScore
  // null under durable opposition (« Écarté »).
  data_quality: DataQualityScore | null
  created_at: string
  updated_at: string
}

interface AliasInput {
  id: string | null
  is_primary: boolean
  is_active: boolean
  verification_status: ChannelVerification
  // The one-click « Vérifié »: verified, dated now by the server.
  verified_now: boolean
  source_reference: string | null
}

export interface EmailInput extends AliasInput {
  address: string
  // « C'est bien son adresse »: required to verify an address that looks like someone else's.
  identity_confirmed?: boolean
}

export interface PhoneInput extends AliasInput {
  number: string
  type: PhoneType
}

export interface TrackingInput {
  status: TrackingStatus
  response_received_on: string | null
  appointment_on: string | null
  appointment_time: string | null
  referent_id: string | null
}

// The whole editable state (contactability has its own operation). Aliases are full lists.
export interface ProspectInput {
  civility: Civility | null
  first_name: string | null
  last_name: string | null
  company_id: string | null
  role_id: string | null
  // A new role, created with the save.
  role_label: string | null
  exact_job_title: string | null
  activity_status: ActivityStatus
  employment_verification: { action: VerificationAction; day: string | null }
  emails: EmailInput[]
  phones: PhoneInput[]
  // Null leaves the current tracking as it is.
  tracking: TrackingInput | null
}

// Answer of `PATCH /prospects/{id}/tracking`: the view plus the unsent Contact messages a sequence-closing state
// cancelled (Contact decision 29), and those already claimed by the dispatcher, left to it (they may still leave).
export interface TrackingPatched extends Prospect {
  cancelled_messages: number
  in_flight_messages: number
}

// `PATCH /prospects/{id}/tracking`: the commercial state chosen by a person (« Défaillant » included), nothing else —
// the next due date is derived (the server refuses `next_action_week`).
export interface TrackingPatch {
  status: TrackingStatus
}

export interface ProspectCreateInput extends ProspectInput {
  provenance: { legal_basis_or_collection_context: string; source_reference: string | null }
}

export const prospectKeys = {
  detail: (id: string) => ['prospects', id] as const,
}

function prospectPath(id: string): `/${string}` {
  return `/prospects/${encodeURIComponent(id)}`
}

export function useProspect(id: string | null) {
  return useQuery({
    queryKey: prospectKeys.detail(id ?? ''),
    queryFn: ({ signal }) => apiGet<Prospect>(prospectPath(id ?? ''), signal),
    enabled: id !== null,
    // Opening a prospect always reads it fresh (nothing is kept once the editor leaves it); the editor keeps its own
    // draft, so refetching under it would be useless.
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
}

// Writes refresh the Prospection counters and pages (prospectionKeys.all), the companies (prospect counts), the
// Settings lists (a role created inline, usage counts), the prospect's history, the Contact page (its counters, list
// and the prospect's messages — a sequence-closing state cancels the unsent ones), Home and the prospect's place in its
// sequence (a state or the opposition pauses it).
export function useProspectMutations() {
  const queryClient = useQueryClient()
  const saved = (prospect: Prospect) => {
    queryClient.setQueryData(prospectKeys.detail(prospect.id), prospect)
    void refreshAfterWrite(queryClient, [
      prospectionKeys.all,
      companyKeys.all,
      settingsKeys.all,
      historyKeys.subject('prospects', prospect.id),
      contactKeys.all,
      homeKeys.all,
      ['metrics'],
      sequenceKeys.prospect(prospect.id),
    ])
  }
  return {
    create: useMutation({
      mutationFn: (input: ProspectCreateInput) => apiRequest<Prospect>('POST', '/prospects', { body: input, timeoutMs: SAVE_TIMEOUT_MS }),
      onSuccess: saved,
    }),
    update: useMutation({
      mutationFn: ({ id, version, input }: { id: string; version: string; input: ProspectInput }) =>
        apiRequest<ProspectSaved>('PUT', prospectPath(id), { body: { ...input, version }, timeoutMs: SAVE_TIMEOUT_MS }),
      onSuccess: saved,
    }),
    contactability: useMutation({
      mutationFn: ({ id, ...body }: { id: string; do_not_contact: boolean; reason: string; version: string }) =>
        apiRequest<Prospect>('PUT', `${prospectPath(id)}/contactability`, { body, timeoutMs: SAVE_TIMEOUT_MS }),
      onSuccess: saved,
    }),
    contactStatus: useMutation({
      mutationFn: ({ id, version, status }: { id: string; version: string; status: ContactStatus }) =>
        apiRequest<Prospect>('PATCH', `${prospectPath(id)}/contact-status`, { body: { version, status }, timeoutMs: SAVE_TIMEOUT_MS }),
      onSuccess: saved,
    }),
    // The commercial state outside the form's save (« Défaillant », « Reprendre », the Contact workbench): answers the
    // whole view, like the other writes.
    tracking: useMutation({
      mutationFn: ({ id, version, patch }: { id: string; version: string; patch: TrackingPatch }) =>
        apiRequest<TrackingPatched>('PATCH', `${prospectPath(id)}/tracking`, { body: { ...patch, version }, timeoutMs: SAVE_TIMEOUT_MS }),
      onSuccess: saved,
    }),
    remove: useMutation({
      mutationFn: ({ id, version }: { id: string; version: string }) =>
        apiRequest<undefined>('DELETE', `${prospectPath(id)}?version=${encodeURIComponent(version)}`, { timeoutMs: SAVE_TIMEOUT_MS }),
      onError: (error) => { console.error('prospect.delete_failed', error.name) },
      onSuccess: (_, { id }) => {
        queryClient.removeQueries({ queryKey: prospectKeys.detail(id) })
        void refreshAfterDeletion(queryClient)
      },
    }),
  }
}

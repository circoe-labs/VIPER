import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { apiGet, apiRequest } from './client'
import type { DispatchReason } from './contact'
import { refreshAfterWrite } from './refresh'
import { toolboxKeys } from './toolbox'

// Mirrors backend/app/api/routes/integrations.py (Contact port S8): the integration settings set from Paramètres ›
// Connexions. The OpenAI key is write-only: the browser sends it, the server never answers it (only `set`, `last4`).

export type SettingSource = 'ui' | 'env' | 'default'

export type IntegrationField =
  | 'openai_model'
  | 'openai_base_url'
  | 'openai_timeout_ms'
  | 'openai_max_retries'
  | 'contact_booking_url'
  | 'contact_initial_prompt'
  | 'mission_creator_prompt'
  | 'taxonomy_cleanup_prompt'
  | 'prospect_scoring_prompt'
  | 'circoe_target'
  | 'toolbox_mail_enabled'
  | 'toolbox_mcp_url'
  | 'toolbox_oauth_redirect_uri'
  | 'contact_dispatch_enabled'
  | 'contact_dispatch_interval_ms'
  | 'infomaniak_send_allowlist'
  | 'humanizer_enabled'
  | 'humanizer_min_score'

export type SettingValue = string | number | boolean | null

export interface IntegrationSetting {
  value: SettingValue
  // `ui`: set on this page; `env`: given by the server's configuration; `default`: built in.
  source: SettingSource
  // What « Rétablir » gives back.
  fallback: SettingValue
  updated_at: string | null
  updated_by: string | null
}

export interface SecretSetting {
  set: boolean
  last4: string | null
  source: SettingSource | null
  updated_at: string | null
  updated_by: string | null
}

export interface Integrations {
  // Concurrency token: sent back with every save.
  version: number
  updated_at: string | null
  updated_by: string | null
  // The stored file was ignored at startup (`unreadable` | `invalid`); the next save rewrites it.
  load_error: 'unreadable' | 'invalid' | null
  // The stored settings dropped at startup because they broke a rule (names only).
  load_dropped: string[]
  storage_path: string
  fields: Record<IntegrationField, IntegrationSetting>
  openai_api_key: SecretSetting
  // The Calendly personal access token of the Agenda sync: write-only, like the OpenAI key.
  calendly_api_token: SecretSetting
  // The HumanGPT token of the « Humanizer » (Config AI): write-only too.
  humanizer_api_key: SecretSetting
  // A HumanGPT key is saved (the check can run).
  humanizer_available: boolean
  generation_available: boolean
  // The built-in prompt `contact_initial_prompt` falls back to.
  initial_prompt_default: string
  // The built-in behaviour prompt `mission_creator_prompt` (mission-creator assistant) falls back to.
  mission_creator_prompt_default: string
  // The built-in prompt `taxonomy_cleanup_prompt` (the « Nettoyer » button of Paramètres) falls back to.
  taxonomy_cleanup_prompt_default: string
  // The built-in system prompt and Circoe target of « Évaluer le score » (Config AI › Scoring prospect).
  prospect_scoring_prompt_default: string
  circoe_target_default: string
  toolbox: { enabled: boolean; state: string; configured: boolean }
  // S9: `reason` why a scheduled message will not leave, and how many wait (`overdue_count`: their time has passed).
  dispatch: {
    running: boolean
    active: boolean
    reason: DispatchReason | null
    scheduled_count: number
    overdue_count: number
  }
}

// A partial save: only the fields present change; `null` = back to the default. `openai_api_key` replaces the key
// (a string) or clears the one set here (`null`).
export type IntegrationsChanges = Partial<Record<IntegrationField, SettingValue>> & {
  openai_api_key?: string | null
  calendly_api_token?: string | null
  humanizer_api_key?: string | null
}

export interface KeyCheck {
  ok: boolean
  code: string | null
  model: string | null
  elapsed_ms: number
}

// « Tester » of the Humanizer key: one tiny HumanGPT call.
export interface HumanizerKeyCheck {
  ok: boolean
  code: string | null
  elapsed_ms: number
}

export interface CalendlyCheck {
  ok: boolean
  code: string | null
  // Calendly's own name and e-mail for the token's account.
  account: string | null
  elapsed_ms: number
}

export interface BookingReport {
  status: 'missing' | 'invalid' | 'inactive' | 'unmatched' | 'empty' | 'available'
  choices: { name: string; url: string }[]
  count: number
  first: string | null
  unavailable: number
  reasons: ('CALENDAR' | 'DAYMAX' | 'HOLIDAY' | 'RANGE')[]
}

export interface BookingResult {
  code: string | null
  report: BookingReport | null
}

export function useBookingCheck() {
  return useMutation({
    mutationFn: (body: { link: string; start: string }) =>
      apiRequest<BookingResult>('POST', '/settings/integrations/calendly/availability', {
        body,
        timeoutMs: SAVE_DEADLINE_MS,
      }),
  })
}

// One meeting read live from Calendly (GET /settings/integrations/calendly/events): read-only.
export interface CalendlyEvent {
  uri: string | null
  title: string
  status: 'active' | 'canceled'
  starts_at: string | null
  ends_at: string | null
  location: string | null
  host_name: string | null
  host_email: string | null
  invitees: { name: string | null; email: string | null; status: string | null }[]
}

export interface CalendlyEvents {
  ok: boolean
  // A `calendly_*` code when Calendly could not be read.
  code: string | null
  events: CalendlyEvent[]
}

export interface OpenAIModels {
  // Newest first, text models only; empty with a `code` when the list could not be read.
  models: string[]
  code: string | null
}

export const integrationsKeys = {
  all: ['settings', 'integrations'] as const,
  // Under `all`: a new token refetches the meetings with the rest.
  calendlyEvents: ['settings', 'integrations', 'calendly-events'] as const,
  // Under `all`: a save (new key or API address) refetches the list with the rest.
  openaiModels: ['settings', 'integrations', 'openai-models'] as const,
}

// The browser gives up on « Tester la clé » after this long (the server bounds the check to 15 s).
export const KEY_CHECK_DEADLINE_MS = 30_000
// A save may wait for a running scheduled-sending pass to finish before the workers restart (Toolbox timeout).
export const SAVE_DEADLINE_MS = 60_000

export function useIntegrations() {
  return useQuery({
    queryKey: integrationsKeys.all,
    queryFn: ({ signal }) => apiGet<Integrations>('/settings/integrations', signal),
  })
}

// The models the saved key can use, read live from the service each time the page opens: a model OpenAI publishes
// appears in the list without a VIPER release.
export function useOpenAIModels(enabled: boolean) {
  return useQuery({
    queryKey: integrationsKeys.openaiModels,
    queryFn: ({ signal }) => apiGet<OpenAIModels>('/settings/integrations/openai/models', signal),
    enabled,
    staleTime: 0,
    retry: false,
  })
}

// The next meetings, read live from Calendly with the saved token (no Agenda write).
export function useCalendlyEvents(enabled: boolean, daysAhead = 30) {
  return useQuery({
    queryKey: [...integrationsKeys.calendlyEvents, daysAhead],
    queryFn: ({ signal }) =>
      apiGet<CalendlyEvents>(`/settings/integrations/calendly/events?days_ahead=${String(daysAhead)}`, signal),
    enabled,
    retry: false,
  })
}

export function useIntegrationsMutations() {
  const queryClient = useQueryClient()
  return {
    save: useMutation({
      mutationFn: ({ version, changes }: { version: number; changes: IntegrationsChanges }) =>
        apiRequest<Integrations>('PUT', '/settings/integrations', {
          body: { version, ...changes },
          signal: AbortSignal.timeout(SAVE_DEADLINE_MS),
        }),
      onSuccess: (data) => {
        queryClient.setQueryData(integrationsKeys.all, data)
        // The Toolbox state, the dispatcher and the mail editor's flags (AI available, default sender) follow.
        void refreshAfterWrite(queryClient, [
          toolboxKeys.status,
          ['contact', 'messages'],
          ['contact', 'dashboard'],
          // A new key or API address changes the models it can use.
          integrationsKeys.openaiModels,
          integrationsKeys.calendlyEvents,
          ['agenda'],
        ])
      },
      // A conflict or a refusal: read the current settings again.
      onError: () => void refreshAfterWrite(queryClient, [integrationsKeys.all]),
    }),
    checkCalendly: useMutation({
      mutationFn: () =>
        apiRequest<CalendlyCheck>('POST', '/settings/integrations/calendly/check', {
          signal: AbortSignal.timeout(KEY_CHECK_DEADLINE_MS),
        }),
    }),
    checkHumanizer: useMutation({
      mutationFn: () =>
        apiRequest<HumanizerKeyCheck>('POST', '/settings/integrations/humanizer/check', {
          signal: AbortSignal.timeout(KEY_CHECK_DEADLINE_MS),
        }),
    }),
    checkKey: useMutation({
      mutationFn: () =>
        apiRequest<KeyCheck>('POST', '/settings/integrations/openai/check', {
          signal: AbortSignal.timeout(KEY_CHECK_DEADLINE_MS),
        }),
    }),
  }
}

import { vi } from 'vitest'

import type { Diagnostic } from '../api/toolboxDiagnostic'
import type {
  BookingResult,
  CalendlyCheck,
  CalendlyEvents,
  HumanizerKeyCheck,
  IntegrationField,
  Integrations,
  IntegrationSetting,
  KeyCheck,
  OpenAIModels,
  SecretSetting,
  SettingValue,
} from '../api/integrations'

// In-memory stand-in for /api/settings/integrations (backend/app/api/routes/integrations.py, S8) for component tests,
// layered over the fetch stub already installed. Like the server: partial saves, `null` = back to the fallback, the
// `version` concurrency token, a write-only key (never answered). Synthetic values only.

const DEFAULTS: Record<IntegrationField, SettingValue> = {
  openai_model: null,
  openai_base_url: 'https://api.openai.com/v1',
  openai_timeout_ms: 60_000,
  openai_max_retries: 2,
  contact_booking_url: null,
  contact_initial_prompt: null,
  mission_creator_prompt: null,
  taxonomy_cleanup_prompt: null,
  prospect_scoring_prompt: null,
  circoe_target: null,
  toolbox_mail_enabled: false,
  toolbox_mcp_url: 'https://toolbox.exemple.example/mcp',
  toolbox_oauth_redirect_uri: null,
  contact_dispatch_enabled: true,
  contact_dispatch_interval_ms: 30_000,
  infomaniak_send_allowlist: null,
  humanizer_enabled: false,
  humanizer_min_score: 70,
}

const NO_KEY: SecretSetting = { set: false, last4: null, source: null, updated_at: null, updated_by: null }
const STAMP = '2026-10-01T08:00:00+00:00'

function setting(field: IntegrationField, value: SettingValue = DEFAULTS[field]): IntegrationSetting {
  return { value, source: 'default', fallback: DEFAULTS[field], updated_at: null, updated_by: null }
}

export function integrations(
  fields: Partial<Record<IntegrationField, Partial<IntegrationSetting>>> = {},
  extra: Partial<Integrations> = {},
): Integrations {
  const all = Object.fromEntries(
    (Object.keys(DEFAULTS) as IntegrationField[]).map((field) => [field, { ...setting(field), ...fields[field] }]),
  ) as Record<IntegrationField, IntegrationSetting>
  return {
    version: 0,
    updated_at: null,
    updated_by: null,
    load_error: null,
    load_dropped: [],
    storage_path: 'C:\\Users\\pilote\\.viper\\runtime-settings.json',
    fields: all,
    openai_api_key: NO_KEY,
    calendly_api_token: NO_KEY,
    humanizer_api_key: NO_KEY,
    humanizer_available: false,
    generation_available: false,
    initial_prompt_default: 'Tu es l’assistant de prospection de Circoe (texte par défaut de test).',
    mission_creator_prompt_default: 'Tu es l’assistant de création de missions (texte par défaut de test).',
    taxonomy_cleanup_prompt_default: 'Tu nettoies des listes de libellés (texte par défaut de test).',
    prospect_scoring_prompt_default: 'Tu évalues un prospect (texte par défaut de test).',
    circoe_target_default: 'Cible Circoe par défaut (test).',
    toolbox: { enabled: false, state: 'disabled', configured: false },
    dispatch: { running: false, active: false, reason: 'toolbox_disabled', scheduled_count: 0, overdue_count: 0 },
    ...extra,
  }
}

interface IntegrationsStubOptions {
  initial?: Integrations
  // `PUT` answers 422 `invalid` for this field (the server's rule), whatever the value.
  refuseField?: IntegrationField | 'openai_api_key'
  // With `refuseField`: the refusal's `reason` (e.g. `required_with_base_url`).
  refuseReason?: string
  // `PUT` answers 503 `settings_storage_unavailable`.
  storageUnavailable?: boolean
  // `PUT` answers 409 `conflict`.
  conflict?: boolean
  // The answer of « Tester la clé ».
  check?: KeyCheck
  // The answer of `GET …/openai/models` (default: no list, so « Modèle » stays a text field).
  models?: OpenAIModels
  // The answer of « Tester sur un prospect » (Config AI › Scoring prospect): `[status, body]`.
  scoringTest?: readonly [number, unknown]
  // The answer of « Tester » of the Humanizer key.
  humanizerCheck?: HumanizerKeyCheck
  // The answer of « Tester le jeton » (Calendly).
  calendlyCheck?: CalendlyCheck
  booking?: (body: { link: string; start: string }) => BookingResult
  // The answer of `GET …/calendly/events` (default: no meeting).
  calendlyEvents?: CalendlyEvents
  // The last « Tester la Toolbox » run the server holds (null: none), and what a new run answers.
  diagnostic?: Diagnostic | null
  startedDiagnostic?: Diagnostic
  // `POST …/toolbox/diagnostics` answers this status (409: a test is already running).
  diagnosticRefusal?: number
}

function json(status: number, body: unknown): Promise<Response> {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))
}

export function stubIntegrationsApi(options: IntegrationsStubOptions = {}) {
  const previous = globalThis.fetch
  const state = { data: options.initial ?? integrations() }
  const puts: Record<string, unknown>[] = []
  const checks: number[] = []
  const scoringTests: number[] = []
  const diagnostic = { latest: options.diagnostic ?? null, starts: [] as Record<string, unknown>[] }
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
    const method = init?.method ?? 'GET'
    if (!url.pathname.startsWith('/api/settings/integrations')) return previous(input, init)
    if (method === 'GET' && url.pathname === '/api/settings/integrations') return json(200, state.data)
    if (method === 'POST' && url.pathname === '/api/settings/integrations/openai/check') {
      checks.push(Date.now())
      return json(200, options.check ?? { ok: true, code: null, model: 'modele-test', elapsed_ms: 420 })
    }
    if (method === 'POST' && url.pathname === '/api/settings/integrations/scoring/test') {
      scoringTests.push(Date.now())
      const [status, body] = options.scoringTest ?? [200, { prospect_id: 'p1', prospect_name: 'Jeanne Vatinel', score: 82, rationale: 'Forte adéquation.', criteria: [{ label: 'Poste décisionnaire', delta: 25, evidence: 'Directeur général' }], model: 'modele-test', prompt_version: 'a1b2c3d4', duration_ms: 2400 }]
      return json(status, body)
    }
    if (method === 'GET' && url.pathname === '/api/settings/integrations/openai/models') {
      return json(200, options.models ?? { models: [], code: 'ai_upstream_error' })
    }
    if (method === 'GET' && url.pathname === '/api/settings/integrations/calendly/events') {
      return json(200, options.calendlyEvents ?? { ok: true, code: null, events: [] })
    }
    if (method === 'POST' && url.pathname === '/api/settings/integrations/humanizer/check') {
      checks.push(Date.now())
      return json(200, options.humanizerCheck ?? { ok: true, code: null, elapsed_ms: 310 })
    }
    if (method === 'POST' && url.pathname === '/api/settings/integrations/calendly/availability' && options.booking) {
      const body = JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as { link: string; start: string }
      return json(200, options.booking(body))
    }
    if (method === 'POST' && url.pathname === '/api/settings/integrations/calendly/check') {
      return json(
        200,
        options.calendlyCheck ?? { ok: true, code: null, account: 'Hôte Circoe · hote@circoe.test', elapsed_ms: 210 },
      )
    }
    if (method === 'PUT' && url.pathname === '/api/settings/integrations') {
      const body = JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>
      puts.push(body)
      if (options.conflict || body.version !== state.data.version) {
        return json(409, { detail: { code: 'conflict', message: 'changed' } })
      }
      if (options.storageUnavailable) return json(503, { detail: { code: 'settings_storage_unavailable', message: 'unwritable' } })
      if (options.refuseField && (options.refuseField in body || options.refuseReason)) {
        return json(422, { detail: { code: 'invalid', message: 'refused', field: options.refuseField, reason: options.refuseReason } })
      }
      const next: Integrations = structuredClone(state.data)
      for (const [name, value] of Object.entries(body)) {
        if (name === 'version') continue
        if (name === 'openai_api_key') {
          next.openai_api_key =
            value === null
              ? NO_KEY
              : { set: true, last4: (value as string).slice(-4), source: 'ui', updated_at: STAMP, updated_by: 'Pilote Test' }
          continue
        }
        if (name === 'humanizer_api_key') {
          next.humanizer_api_key =
            value === null
              ? NO_KEY
              : { set: true, last4: (value as string).slice(-4), source: 'ui', updated_at: STAMP, updated_by: 'Pilote Test' }
          next.humanizer_available = next.humanizer_api_key.set
          continue
        }
        if (name === 'calendly_api_token') {
          next.calendly_api_token =
            value === null
              ? NO_KEY
              : { set: true, last4: (value as string).slice(-4), source: 'ui', updated_at: STAMP, updated_by: 'Pilote Test' }
          continue
        }
        const field = name as IntegrationField
        next.fields[field] =
          value === null
            ? { ...next.fields[field], value: next.fields[field].fallback, source: 'default', updated_at: null, updated_by: null }
            : { ...next.fields[field], value: value as SettingValue, source: 'ui', updated_at: STAMP, updated_by: 'Pilote Test' }
      }
      next.version += 1
      next.updated_at = STAMP
      next.updated_by = 'Pilote Test'
      next.generation_available = next.openai_api_key.set && Boolean(next.fields.openai_model.value)
      // S9: the switch off stops the sending; on again, it waits for the Toolbox (this fake never runs a worker).
      if (next.fields.contact_dispatch_enabled.value === false) {
        next.dispatch = { ...next.dispatch, running: false, active: false, reason: 'disabled' }
      } else if (next.dispatch.reason === 'disabled') {
        next.dispatch = { ...next.dispatch, reason: 'toolbox_disconnected' }
      }
      state.data = next
      return json(200, next)
    }
    if (method === 'GET' && url.pathname === '/api/settings/integrations/toolbox/diagnostics/latest') {
      return json(200, diagnostic.latest)
    }
    if (method === 'DELETE' && url.pathname === '/api/settings/integrations/toolbox/diagnostics/latest') {
      diagnostic.latest = null
      return Promise.resolve(new Response(null, { status: 204 }))
    }
    if (method === 'POST' && url.pathname === '/api/settings/integrations/toolbox/diagnostics') {
      diagnostic.starts.push(JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as Record<string, unknown>)
      if (options.diagnosticRefusal) return json(options.diagnosticRefusal, { detail: 'a Toolbox test is already running' })
      diagnostic.latest = options.startedDiagnostic ?? null
      return json(202, diagnostic.latest)
    }
    return json(404, { detail: 'Not Found' })
  })
  vi.stubGlobal('fetch', fetchMock)
  return { fetchMock, state, puts, checks, diagnostic, scoringTests }
}

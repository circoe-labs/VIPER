import type { Journal } from '../api/contactHistory'
import { vi } from 'vitest'

import type {
  ContactDashboard,
  ContactOverview,
  ContactRow,
  GenerateRequest,
  Message,
  MessageContent,
  MessageSequence,
  MessageStatus,
  MessageStep,
  MessageVersion,
  Scheduling,
} from '../api/contact'
import type { Prospect } from '../api/prospects'
import { TRACKING_STATUSES } from '../api/prospection'
import { TRACKING_LABELS } from '../prospection/labels'
import { stubProspectsApi } from './prospectsApi'
import type { RecordedRequest } from './settingsApi'

// In-memory stand-in for the Contact API (backend/app/api/routes/contact.py, contact_messages.py) for component
// tests: the dashboard and list answer the given rows (filtered by `counter`/`state` only — the definitions are tested
// in the backend), and the messages follow the backend state machine closely enough for the editor (revision, edit ⇒
// back to draft, validate/schedule/unschedule/cancel/reopen, closed sequence, incomplete message). The prospect
// detail and its PATCH come from the Prospects fake. Synthetic values only.

export const TODAY = '2026-09-30'
export const CURRENT_WEEK = '2026-W40'
const STAMP = '2026-09-30T08:00:00+00:00'

export function contactDashboard(overrides: Partial<ContactDashboard> = {}): ContactDashboard {
  return {
    today: TODAY,
    current_week: CURRENT_WEEK,
    cohorts: [],
    weeks: [],
    dispatch: { active: true, reason: null, scheduled_count: 0, overdue_count: 0 },
    ...overrides,
  }
}

export function contactOverview(overrides: Partial<ContactOverview> = {}): ContactOverview {
  return {
    today: TODAY,
    total: 0,
    bars: Array.from({ length: 3 }, (_, slot) => ({ slot, label: slot === 0 ? 'Contact' : `R${String(slot)}`, count: 0, send_date: null })),
    companies: [],
    statuses: [],
    dispatch: contactDashboard().dispatch,
    ...overrides,
  }
}

// « Suivi des envois programmés »: nothing scheduled, nothing forgotten (a test gives its own picture).
export function contactScheduling(overrides: Partial<Scheduling> = {}): Scheduling {
  return {
    today: TODAY,
    week: CURRENT_WEEK,
    current_week: CURRENT_WEEK,
    max_follow_ups: 2,
    totals: { scheduled: 0, validated: 0, drafts: 0, due: 0, forgotten: 0, scheduled_past: 0, scheduled_with_error: 0, scheduled_with_draft_error: 0 },
    steps: [],
    days: [],
    forgotten: [],
    messages: [],
    ...overrides,
  }
}

let sequence = 0

export function contactRow(first_name: string, last_name: string, fields: Partial<ContactRow> = {}): ContactRow {
  sequence += 1
  return {
    id: `00000000-0000-7000-d000-${String(sequence).padStart(12, '0')}`,
    civility: null,
    first_name,
    last_name,
    exact_job_title: null,
    role_label: null,
    company_id: null,
    company_name: 'Transports Exemple SARL',
    primary_email: `${first_name.toLowerCase()}@exemple.example`,
    activity_status: 'active',
    tracking_status: 'neutral',
    planned_contact_at: '2026-09-27T22:00:00Z',
    next_action_week: CURRENT_WEEK,
    due: true,
    next_step: 'contact',
    messages: { contact: null, r1: null, r2: null },
    ...fields,
  }
}

export function message(step: MessageStep, status: MessageStatus, fields: Partial<Message> = {}): Message {
  return {
    id: `message-${step}`,
    prospect_id: 'prospect',
    step,
    status,
    from_email: 'prospection@exemple.example',
    to: ['jean@exemple.example'],
    cc: [],
    bcc: [],
    subject: `Objet ${step}`,
    body_text: `Corps ${step}`,
    revision: 1,
    validated_revision: status === 'draft' ? null : 1,
    validated_at: status === 'draft' ? null : STAMP,
    validated_by: status === 'draft' ? null : 'Pilote Test',
    review_verdict: null,
    reviewed_at: null,
    reviewed_by: null,
    scheduled_at: status === 'scheduled' ? '2026-10-06T07:30:00Z' : null,
    sent_at: status === 'sent' ? STAMP : null,
    cancelled_at: status === 'cancelled' ? STAMP : null,
    cancel_reason: status === 'cancelled' ? 'manual' : null,
    generation_model: null,
    generation_prompt_version: null,
    generated_at: null,
    has_remote_draft: false,
    dispatch_claimed_at: null,
    dispatch_attempts: 0,
    last_error_code: null,
    last_error_at: null,
    created_at: STAMP,
    updated_at: STAMP,
    ...fields,
  }
}

interface ContactStubOptions {
  overview?: ContactOverview
  dashboard?: ContactDashboard | 'error'
  scheduling?: Scheduling
  journal?: Journal
  rows?: ContactRow[]
  // Prospect details (left panel), by id.
  details?: Prospect[]
  // Existing messages per prospect id.
  messages?: Record<string, Partial<Record<MessageStep, Message>>>
  // Sequence state per prospect id (open by default).
  sequences?: Record<string, Partial<MessageSequence['sequence']>>
  defaults?: MessageSequence['defaults']
  // The answer of `POST …/generate` (S5): a fake AI draft by default, else a refusal, or a request that never ends.
  generation?: { status: number; code: string } | 'hang'
  // The answer of `POST /api/contact/humanizer-check` (« Vérifier maintenant »): a score, or a refusal.
  humanizerCheck?: { human_score: number; verdict: string; passed: boolean; min_score: number } | { status: number; code: string }
  // With `defaults.toolbox_connected` (S6): the Infomaniak draft at validation is created, or fails with this code.
  remoteDraftFailure?: string
  // Versions already kept per `<prospect id>:<step>` (newest first), and the prospect's saved mails.
  versions?: Record<string, MessageVersion[]>
}

export function version(step: MessageStep, source: MessageVersion['source'], fields: Partial<MessageVersion> = {}): MessageVersion {
  return {
    id: `version-${step}-${source}-${fields.subject ?? ''}`,
    step,
    step_label: step === 'contact' ? 'Contact' : step.toUpperCase(),
    revision: 1,
    created_at: STAMP,
    updated_at: STAMP,
    source,
    from_email: 'prospection@exemple.example',
    to: ['jean@exemple.example'],
    subject: `Objet ${step}`,
    body_text: `Corps ${step}`,
    config: {},
    actor: 'Pilote Test',
    saved_at: null,
    saved_by: null,
    rating: null,
    comment: null,
    ...fields,
  }
}

function json(status: number, body?: unknown): Promise<Response> {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }))
}

function refusal(status: number, code: string, extra: object = {}): Promise<Response> {
  return json(status, { detail: { code, message: code, ...extra } })
}

export function stubContactApi(options: ContactStubOptions = {}) {
  const prospects = stubProspectsApi({ details: options.details ?? [] })
  const prospectsFetch = globalThis.fetch
  const rows = options.rows ?? []
  const chartDates = options.overview?.bars.map((bar) => bar.send_date) ?? Array<string | null>(5).fill(null)
  const store = new Map<string, Partial<Record<MessageStep, Message>>>(
    Object.entries(options.messages ?? {}).map(([id, steps]) => [id, structuredClone(steps)]),
  )
  const requests: RecordedRequest[] = []
  const prepared = new Set<string>()
  // The versions kept per `<prospect id>:<step>` (newest first): every text a write leaves, as the server does.
  const versions = new Map<string, MessageVersion[]>(Object.entries(options.versions ?? {}).map(([key, list]) => [key, [...list]]))
  function keepVersion(id: string, step: MessageStep, saved: Message, source: MessageVersion['source'], extra: Partial<MessageVersion> = {}) {
    const key = `${id}:${step}`
    const list = versions.get(key) ?? []
    const config = saved.generation_model ? { model: saved.generation_model, prompt_version: saved.generation_prompt_version ?? undefined } : {}
    versions.set(key, [version(step, source, { id: `v${String(list.length + 1)}-${key}`, revision: saved.revision, subject: saved.subject, body_text: saved.body_text, config, ...extra }), ...list])
  }
  // Replaces the answer of the next message write (a refusal the fake would not produce).
  const next: { reply: [number, unknown] | null } = { reply: null }
  const defaults = options.defaults ?? { from_email: 'prospection@exemple.example', to: ['jean@exemple.example'], generation_available: false, toolbox_connected: false, toolbox_state: 'disabled' as const, automatic_sending_active: false, dispatch_reason: 'toolbox_disabled' as const, dispatch_max_lateness_minutes: 360, dispatch_claim_ttl_seconds: 600 }

  function sequenceOf(id: string): MessageSequence['sequence'] {
    const detail = prospects.store.get(id)
    const state = detail?.tracking?.status ?? null
    const doNotContact = detail?.contactability_status === 'do_not_contact'
    return {
      prospect_id: id,
      state,
      do_not_contact: doNotContact,
      closed: doNotContact || ['response_received', 'appointment_obtained', 'ignored'].includes(state ?? ''),
      ...options.sequences?.[id],
      ...(prepared.has(id) ? { sequence_id: 'new-sequence', next_step: 'contact', closed: false } : {}),
    }
  }

  function messages(id: string): MessageSequence {
    const steps = store.get(id) ?? {}
    return {
      sequence: sequenceOf(id),
      defaults,
      // The three steps, plus any older message kept beyond them (R3/R4), as the server lists them.
      steps: [...new Set(['contact', 'r1', 'r2', ...Object.keys(steps).filter((step) => steps[step])])].map((step) => ({ step, message: steps[step] ?? null })),
    }
  }

  function write(id: string, step: MessageStep, updated: Message, created = false, changed = true, unvalidated = false) {
    const before = store.get(id)?.[step]
    if (changed && (created || before?.subject !== updated.subject || before.body_text !== updated.body_text)) keepVersion(id, step, updated, 'manual')
    store.set(id, { ...store.get(id), [step]: updated })
    return json(created ? 201 : 200, { message: updated, created, changed, unvalidated })
  }

  // A validated message and its Infomaniak draft (S6): created when the Toolbox is connected, or the failure recorded.
  function withRemoteDraft(id: string, step: MessageStep, validated: Message) {
    let updated = validated
    let remote: { status: string; code: string | null } = { status: 'disabled', code: null }
    if (defaults.toolbox_connected) {
      const code = options.remoteDraftFailure ?? null
      updated = code
        ? { ...validated, has_remote_draft: false, last_error_code: code, last_error_at: STAMP }
        : { ...validated, has_remote_draft: true, last_error_code: null, last_error_at: null }
      remote = code ? { status: 'failed', code } : { status: 'created', code: null }
    }
    store.set(id, { ...store.get(id), [step]: updated })
    return json(200, { message: updated, created: false, changed: true, unvalidated: false, remote_draft: remote })
  }

  function handleMessages(method: string, id: string, step: MessageStep | undefined, action: string | undefined, body: unknown) {
    if (method === 'GET') return json(200, messages(id))
    if (next.reply) {
      const [status, detail] = next.reply
      next.reply = null
      return json(status, { detail })
    }
    if (!step) return json(405, { detail: 'Method Not Allowed' })
    const current = store.get(id)?.[step]
    const seq = sequenceOf(id)
    const closedCode = seq.do_not_contact ? 'prospect_do_not_contact' : 'prospect_sequence_closed'
    const revision = (body as { expected_revision?: number } | undefined)?.expected_revision
    if (action === 'generate') return generate(id, step, current, seq, closedCode, body as GenerateRequest)
    if (method === 'PUT') {
      const content = body as MessageContent
      if (seq.closed) return refusal(409, closedCode)
      if (!current) {
        if (revision !== undefined) return refusal(404, 'message_not_found')
        return write(id, step, message(step, 'draft', { ...fromContent(content), prospect_id: id }), true)
      }
      if (revision === undefined) return refusal(409, 'message_exists')
      if (revision !== current.revision) return refusal(409, 'revision_conflict')
      if (current.status === 'sent') return refusal(409, 'message_sent_immutable')
      const edited = { ...current, ...fromContent(content) }
      const changed = JSON.stringify(edited) !== JSON.stringify(current)
      if (!changed) return write(id, step, current, false, false)
      const unvalidated = current.status !== 'draft'
      const rewritten = edited.subject !== current.subject || edited.body_text !== current.body_text
      const provenance = rewritten ? { generation_model: null, generation_prompt_version: null, generated_at: null } : {}
      return write(
        id,
        step,
        { ...edited, ...provenance, status: 'draft', revision: current.revision + 1, validated_revision: null, validated_at: null, validated_by: null, scheduled_at: null, review_verdict: null, reviewed_at: null, reviewed_by: null },
        false,
        true,
        unvalidated,
      )
    }
    if (!current) return refusal(404, 'message_not_found')
    if (revision !== current.revision) return refusal(409, 'revision_conflict')
    if (seq.closed && ['validate', 'schedule', 'reopen'].includes(action ?? '')) return refusal(409, closedCode)
    switch (action) {
      case 'validate': {
        const missing = [
          current.to.length === 0 && 'to',
          !current.subject && 'subject',
          !current.body_text && 'body_text',
        ].filter(Boolean)
        if (missing.length > 0) return refusal(422, 'message_incomplete', { fields: missing })
        if (current.status !== 'draft') return refusal(409, 'invalid_transition', { status: current.status })
        return withRemoteDraft(id, step, { ...current, status: 'validated', validated_revision: current.revision, validated_by: 'Pilote Test', validated_at: STAMP })
      }
      case 'remote-draft':
        if (current.status !== 'validated' && current.status !== 'scheduled') return refusal(409, 'invalid_transition', { status: current.status })
        if (!defaults.toolbox_connected) return refusal(409, 'toolbox_not_connected')
        options.remoteDraftFailure = undefined
        return withRemoteDraft(id, step, current)
      case 'schedule': {
        if (current.status !== 'validated') return refusal(409, 'invalid_transition', { status: current.status })
        const at = (body as { scheduled_at: string }).scheduled_at
        return write(id, step, { ...current, status: 'scheduled', scheduled_at: at })
      }
      case 'review': {
        if (current.status === 'sent') return refusal(409, 'message_sent_immutable')
        const verdict = (body as { verdict: 'correct' | 'to_revise' | null }).verdict
        return write(id, step, {
          ...current,
          review_verdict: verdict,
          reviewed_at: verdict ? STAMP : null,
          reviewed_by: verdict ? 'Pilote Test' : null,
        })
      }
      case 'unschedule':
        if (current.status !== 'scheduled') return refusal(409, 'invalid_transition', { status: current.status })
        return write(id, step, { ...current, status: 'validated', scheduled_at: null })
      case 'delete': {
        if (current.status !== 'draft') return refusal(409, 'invalid_transition', { status: current.status })
        store.set(id, { ...store.get(id), [step]: undefined })
        return json(200, { deleted: true, step })
      }
      case 'cancel':
        if (current.status === 'sent' || current.status === 'cancelled') return refusal(409, 'invalid_transition')
        return write(id, step, { ...current, status: 'cancelled', cancelled_at: STAMP, cancel_reason: 'manual', scheduled_at: null })
      // S7: a person settles a send the dispatcher could not confirm.
      case 'mark-sent':
      case 'release': {
        const unconfirmed = current.status === 'scheduled' && current.dispatch_claimed_at !== null
        if (!unconfirmed) return refusal(409, 'dispatch_not_unconfirmed')
        const settled: Partial<Message> =
          action === 'mark-sent'
            ? { status: 'sent', sent_at: STAMP, last_error_code: 'send_marked_by_person', last_error_at: STAMP }
            : { status: 'validated', scheduled_at: null, last_error_code: 'send_released_by_person', last_error_at: STAMP }
        return write(id, step, { ...current, ...settled, dispatch_claimed_at: null })
      }
      case 'reopen':
        if (current.status !== 'cancelled') return refusal(409, 'invalid_transition')
        return write(id, step, { ...current, status: 'draft', revision: current.revision + 1, cancelled_at: null, cancel_reason: null, validated_revision: null })
      default:
        return json(405, { detail: 'Method Not Allowed' })
    }
  }

  let generated = 0
  function generate(
    id: string,
    step: MessageStep,
    current: Message | undefined,
    seq: MessageSequence['sequence'],
    closedCode: string,
    request: GenerateRequest,
  ): Promise<Response> {
    if (options.generation === 'hang') return new Promise<Response>(() => undefined)
    if (options.generation) return refusal(options.generation.status, options.generation.code)
    if (seq.closed) return refusal(409, closedCode)
    if (!current && request.expected_revision !== undefined) return refusal(404, 'message_not_found')
    if (current) {
      if (request.expected_revision === undefined) return refusal(409, 'message_exists')
      if (request.expected_revision !== current.revision) return refusal(409, 'revision_conflict')
      if (current.status === 'scheduled') return refusal(409, 'invalid_transition', { status: 'scheduled' })
      if ((current.subject || current.body_text) && !request.replace) return refusal(409, 'replace_confirmation_required')
    }
    generated += 1
    const ai: Partial<Message> = {
      subject: `Objet IA ${String(generated)}`,
      body_text: `Bonjour,\n\nCorps IA ${String(generated)}.`,
      generation_model: 'fake-model',
      generation_prompt_version: 'contact-mail-fr-2026-09-v1',
      generated_at: STAMP,
    }
    const base = current ?? message(step, 'draft', { prospect_id: id, from_email: defaults.from_email, to: defaults.to })
    const draft: Message = {
      ...base,
      ...ai,
      status: 'draft',
      revision: current ? current.revision + 1 : 1,
      validated_revision: null,
      validated_at: null,
      validated_by: null,
      scheduled_at: null,
    }
    store.set(id, { ...store.get(id), [step]: draft })
    keepVersion(id, step, draft, 'ai', { config: { model: 'fake-model', prompt_version: 'contact-mail-fr-2026-09-v1', ...(request.options?.tone === null || request.options?.tone === undefined ? {} : { tone: request.options.tone }) } })
    return json(current ? 200 : 201, {
      message: draft,
      created: !current,
      changed: true,
      unvalidated: current?.status === 'validated',
      generation: { model: 'fake-model', prompt_version: 'contact-mail-fr-2026-09-v1' },
    })
  }

  // `contacted`: at least one recorded send, across all cohorts and states.
  // Rows are given in the API's order (alphabetical by company; the backend tests cover the sort).
  function listed(url: URL): ContactRow[] {
    if (url.searchParams.get('category') === 'contacted') {
      const query = (url.searchParams.get('q') ?? '').trim().toLocaleLowerCase('fr')
      return rows.filter((row) =>
        Object.values(row.messages).includes('sent') &&
        (!url.searchParams.get('tracking_status') || row.tracking_status === url.searchParams.get('tracking_status')) &&
        (!url.searchParams.get('company') || (url.searchParams.get('company') === 'none' ? !row.company_id : row.company_id === url.searchParams.get('company'))) &&
        (!query || [row.first_name, row.last_name, row.company_name, row.primary_email].filter(Boolean).join(' ').toLocaleLowerCase('fr').includes(query)),
      )
    }
    if (url.searchParams.get('category') === 'appointment_obtained') {
      return rows.filter((row) => row.tracking_status === 'appointment_obtained')
    }
    const cohorts = url.searchParams.getAll('cohorts')
    return rows.filter(
      (row) =>
        row.tracking_status !== 'appointment_obtained' && (cohorts.length === 0 || cohorts.includes(row.cohort_code ?? '')),
    )
  }

  const fetchMock = vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost')
    const method = init?.method ?? 'GET'
    const body: unknown = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined
    if (url.pathname === '/api/warehouses/drafts') return json(200, [])
    if (url.pathname === '/api/contact/overview') {
      requests.push({ method, path: url.pathname, search: url.search, body })
      if (options.dashboard === 'error') return json(500, { detail: 'boom' })
      const filtered = new URL(url)
      filtered.searchParams.set('category', 'contacted')
      const people = listed(filtered)
      const counts = Array<number>(3).fill(0)
      for (const row of people) {
        const ranks = Object.entries(row.messages).filter(([, status]) => status === 'sent').map(([step]) => step === 'contact' ? 0 : Number(step.slice(1)))
        const slot = Math.min(Math.max(...ranks), 2)
        counts[slot] = (counts[slot] ?? 0) + 1
      }
      return json(200, options.overview ? { ...options.overview, bars: options.overview.bars.map((bar) => ({ ...bar, send_date: chartDates[bar.slot] ?? null })) } : {
        today: TODAY, total: people.length,
        bars: counts.map((count, slot) => ({ slot, label: slot === 0 ? 'Contact' : `R${String(slot)}`, count, send_date: chartDates[slot] ?? null })),
        companies: rows.filter((row) => row.company_id).map((row) => ({ id: row.company_id, label: row.company_name })),
        statuses: TRACKING_STATUSES.map((state) => ({ value: `state:${state}`, label: TRACKING_LABELS[state] })),
        dispatch: options.dashboard ? options.dashboard.dispatch : contactDashboard().dispatch,
      })
    }
    if (method === 'POST' && url.pathname === '/api/contact/humanizer-check') {
      requests.push({ method, path: url.pathname, search: url.search, body })
      const answer = options.humanizerCheck ?? { human_score: 85, verdict: 'human', passed: true, min_score: 70 }
      return 'status' in answer ? refusal(answer.status, answer.code) : json(200, answer)
    }
    const chartDate = /^\/api\/contact\/chart-dates\/([0-4])$/.exec(url.pathname)
    if (method === 'PUT' && chartDate?.[1]) {
      requests.push({ method, path: url.pathname, search: url.search, body })
      const value = (body as { send_date: string | null }).send_date
      chartDates[Number(chartDate[1])] = value
      return json(200, { send_date: value })
    }
    if (url.pathname === '/api/contact/dashboard') {
      requests.push({ method, path: url.pathname, search: url.search, body })
      if (options.dashboard === 'error') return json(500, { detail: 'boom' })
      return json(200, options.dashboard ?? contactDashboard())
    }
    const preparation = /^\/api\/contact\/([^/]+)\/prepare$/.exec(url.pathname)
    if (method === 'POST' && preparation?.[1]) {
      requests.push({ method, path: url.pathname, search: url.search, body })
      prepared.add(preparation[1])
      return new Response(null, { status: 204 })
    }
    if (url.pathname === '/api/contact/sent') {
      requests.push({ method, path: url.pathname, search: url.search, body })
      return json(200, options.journal ?? { items: [], total: 0, periods: [] })
    }
    if (url.pathname === '/api/contact/scheduling') {
      requests.push({ method, path: url.pathname, search: url.search, body })
      return json(200, options.scheduling ?? contactScheduling())
    }
    if (url.pathname === '/api/contact/prospects') {
      requests.push({ method, path: url.pathname, search: url.search, body })
      const all = listed(url)
      const limit = Number(url.searchParams.get('limit') ?? 50)
      const offset = Number(url.searchParams.get('offset') ?? 0)
      return json(200, { items: all.slice(offset, offset + limit), total: all.length, limit, offset })
    }
    // « Versions » and saved mails (« Sauvegarder »).
    const kept = /^\/api\/prospects\/([^/]+)\/messages\/(?:saved|(contact|r1|r2)\/(versions|saved|versions\/([^/]+)\/restore))$/.exec(url.pathname)
    if (kept?.[1]) {
      requests.push({ method, path: url.pathname, search: url.search, body })
      const id = kept[1]
      const step = kept[2]
      if (!step) {
        const all = [...versions.entries()].filter(([key]) => key.startsWith(`${id}:`)).flatMap(([, list]) => list)
        return json(200, { saved: all.filter((item) => item.saved_at) })
      }
      const list = versions.get(`${id}:${step}`) ?? []
      if (method === 'GET') return json(200, { versions: list })
      const current = store.get(id)?.[step]
      if (!current) return refusal(404, 'message_not_found')
      if (kept[3] === 'saved') {
        const note = body as { rating: number; comment: string | null }
        keepVersion(id, step, current, current.generation_model ? 'ai' : 'manual', { saved_at: STAMP, saved_by: 'Pilote Test', rating: note.rating, comment: note.comment })
        return json(200, versions.get(`${id}:${step}`)?.[0])
      }
      const target = list.find((item) => item.id === kept[4])
      if (!target) return refusal(404, 'version_not_found')
      if ((body as { expected_revision: number }).expected_revision !== current.revision) return refusal(409, 'revision_conflict')
      const restored = { ...current, subject: target.subject, body_text: target.body_text, status: 'draft' as const, revision: current.revision + 1, validated_revision: null, validated_at: null, validated_by: null, scheduled_at: null }
      const changed = target.subject !== current.subject || target.body_text !== current.body_text
      if (changed) keepVersion(id, step, restored, 'restore', { config: { ...target.config, restored_from: target.id } })
      store.set(id, { ...store.get(id), [step]: changed ? restored : current })
      return json(200, { message: changed ? restored : current, created: false, changed, unvalidated: changed && current.status !== 'draft' })
    }
    const found = /^\/api\/prospects\/([^/]+)\/messages(?:\/(contact|r1|r2))?(?:\/([\w-]+))?$/.exec(url.pathname)
    if (found?.[1]) {
      requests.push({ method, path: url.pathname, search: url.search, body })
      return handleMessages(method, found[1], found[2], found[3], body)
    }
    return prospectsFetch(input, init)
  })
  vi.stubGlobal('fetch', fetchMock)
  return { store, requests, next, prospects, versions }
}

function fromContent(content: MessageContent): Partial<Message> {
  return {
    from_email: content.from_email,
    subject: content.subject,
    body_text: content.body_text,
    to: content.to,
    cc: content.cc,
    bcc: content.bcc,
  }
}

// The requests sent to a path (method + path, query string excluded).
export function sent(requests: RecordedRequest[], method: string, path: string): RecordedRequest[] {
  return requests.filter((request) => request.method === method && request.path === path)
}

import { useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useEffect, useMemo, useRef, useState } from 'react'

import { type MessageSequence, type MessageStep, useMessageMutations, useMessageSequence } from '../api/contact'
import { usePrepareMail } from '../api/contactHistory'
import { useElapsed } from '../lib/useElapsed'
import { historyKeys } from '../api/history'
import { refreshAfterWrite } from '../api/refresh'
import { EditorSection } from '../prospects/EditorSection'
import { Button } from '../ui/Button'
import { AlertIcon, RepeatIcon, SpinnerIcon } from '../ui/icons'
import { Tabs } from '../ui/Tabs'
import { stepLabel } from './labels'
import { type AiInstruction, NO_INSTRUCTION } from './aiDraftModel'
import { rememberedMoment } from './lastMoment'
import { MailEditor, type SendMoment } from './MailEditor'
import { dispatchState, formOf, isDirty, type MailForm, mailActions, releaseAvailableAt, stepContext } from './mailModel'
import { MessageBadge } from './MessageBadge'

// The step to send next (derived from the real sends), opened first; Contact when finished, closed or beyond R2.
function firstStep(steps: readonly MessageStep[], next: string | null | undefined): MessageStep {
  return steps.find((step) => step === next) ?? 'contact'
}

function messageOf(sequence: MessageSequence, step: MessageStep) {
  return sequence.steps.find((entry) => entry.step === step)?.message ?? null
}

interface MailSequenceProps {
  allowInitialDraft: boolean
  prospectId: string
  onDirtyChange: (dirty: boolean) => void
  // The workbench's « Précédent » / « Suivant », on the editor's action row.
  navigation?: ReactNode
}

// Keep the initial message, one optional follow-up and any other existing drafts accessible,
// and the editor of the selected step. Unsaved text is kept per step, so switching tabs loses nothing (a dot marks a
// tab with unsaved changes, and the typed send moment is kept too); leaving the prospect with unsaved text asks first (Workbench.tsx).
export function MailSequence({ allowInitialDraft, prospectId, onDirtyChange, navigation }: MailSequenceProps) {
  const query = useMessageSequence(prospectId)
  const prepare = usePrepareMail(prospectId)
  const elapsed = useElapsed(prepare.isPending ? prepare.submittedAt : null)
  const mutations = useMessageMutations(prospectId)
  const [selected, setSelected] = useState<MessageStep | null>(null)
  const [drafts, setDrafts] = useState<Partial<Record<MessageStep, MailForm>>>({})
  // The send moment typed per step, kept across tab switches like the text.
  const [moments, setMoments] = useState<Partial<Record<MessageStep, SendMoment>>>({})
  // The AI « consigne » per step (S5), kept across tab switches like the text.
  const [instructions, setInstructions] = useState<Partial<Record<MessageStep, AiInstruction>>>({})
  // The steps whose validation an edit removed during this visit (said beside the mail until validated again).
  const [invalidated, setInvalidated] = useState<Partial<Record<MessageStep, boolean>>>({})
  const sequence = query.data
  // A status changed by the server itself (the dispatcher sent a message, S7) moves the list's message chips, the
  // counters and the history too: read them again, as after a person's write.
  const queryClient = useQueryClient()
  // The steps the server offers: Contact, then R1… up to « max relances ».
  const stepCodes = useMemo<MessageStep[]>(() => (sequence ? sequence.steps.map((entry) => entry.step) : []), [sequence])
  const statuses = sequence ? sequence.steps.map((entry) => entry.message?.status ?? '-').join('|') : null
  const seenStatuses = useRef(statuses)
  // A persistent live region says what the server did (« Message Contact envoyé. »), whatever editor is shown.
  const [serverNews, setServerNews] = useState('')
  useEffect(() => {
    if (statuses === null || seenStatuses.current === statuses) return
    const before = seenStatuses.current?.split('|') ?? null
    seenStatuses.current = statuses
    if (before === null) return
    const after = statuses.split('|')
    const news = stepCodes.flatMap((step, index) => {
      if (before[index] !== 'scheduled' || after[index] === 'scheduled') return []
      if (after[index] === 'sent') return [`Message ${stepLabel(step)} envoyé.`]
      if (after[index] === 'validated') return [`Message ${stepLabel(step)} revenu en Validé : envoi non effectué.`]
      return []
    })
    if (news.length > 0) setServerNews(news.join(' '))
    void refreshAfterWrite(queryClient, [
      ['contact', 'page'],
      ['contact', 'dashboard'],
      ['contact', 'sent'],
      ['prospects', prospectId],
      ['prospection'],
      ['metrics'],
      historyKeys.subject('prospects', prospectId),
    ])
  }, [statuses, stepCodes, queryClient, prospectId])

  // A step counts as edited only while it can be edited: a message the server locked meanwhile shows its saved text.
  const dirtySteps = stepCodes.filter((step) => {
    const draft = drafts[step]
    if (!sequence || !draft) return false
    const message = messageOf(sequence, step)
    return mailActions(message, stepContext(sequence, step)).editable && isDirty(draft, formOf(message, sequence.defaults))
  })
  const anyDirty = dirtySteps.length > 0
  useEffect(() => {
    onDirtyChange(anyDirty)
  }, [anyDirty, onDirtyChange])
  useEffect(
    () => () => {
      onDirtyChange(false)
    },
    [onDirtyChange],
  )

  if (query.isPending) {
    return (
      <EditorSection title="Messages">
        <p className="contact-panel__status" role="status">
          <SpinnerIcon size={18} className="btn__spinner" />
          Chargement des messages…
        </p>
      </EditorSection>
    )
  }
  if (query.isError) {
    return (
      <EditorSection title="Messages">
        <div className="contact-panel__error" role="alert">
          <AlertIcon size={16} />
          Messages indisponibles ({query.error.message}).
          <Button size="sm" onClick={() => void query.refetch()}>
            Réessayer
          </Button>
        </div>
      </EditorSection>
    )
  }

  const data = query.data
  const canStart = data.sequence.next_step === null
    && !data.sequence.do_not_contact
    && !data.sequence.out_of_campaign
    && !data.sequence.block
    && (!data.sequence.state || data.sequence.state === 'neutral')
  const start = canStart && (
    <div className="contact-panel__actions">
      <Button icon={RepeatIcon} loading={prepare.isPending} onClick={() => {
        prepare.mutate(undefined, {
          onSuccess: () => { setSelected(null) },
          onError: (error) => { console.error('contact_prepare.failed', error.name) },
        })
      }}>
        {prepare.isPending ? `Préparation… ${String(elapsed)} s · Veuillez patienter` : 'Préparer un nouveau message'}
      </Button>
      {prepare.isError && <p role="alert">{prepare.error.message}</p>}
    </div>
  )
  if (canStart && data.sequence.sequence_id === null) {
    return (
      <EditorSection title="Messages">
        <p>La préparation ouvre un brouillon. Vous choisissez ensuite si vous souhaitez le programmer.</p>
        {start}
        {navigation}
      </EditorSection>
    )
  }
  const step = selected ?? firstStep(stepCodes, data.sequence.next_step)
  const optional = data.sequence.next_step !== null && !data.sequence.closed && stepCodes.find((id) => id !== 'contact' && messageOf(data, id)?.status !== 'sent')
  const visible = stepCodes.filter((id) => {
    const savedMessage = messageOf(data, id)
    return id === 'contact' || id === optional || id === step || dirtySteps.includes(id) || (savedMessage && savedMessage.status !== 'sent')
  })
  const message = messageOf(data, step)
  // A claim is judged at the moment the sequence was read (the polling of `useMessageSequence` reads it again).
  const clock = { now: query.dataUpdatedAt, claimTtlSeconds: data.defaults.dispatch_claim_ttl_seconds }
  const releaseFrom = releaseAvailableAt(message, data.defaults.dispatch_claim_ttl_seconds, query.dataUpdatedAt)
  const actions = mailActions(message, stepContext(data, step), clock)
  const saved = formOf(message, data.defaults)
  const draft = actions.editable ? drafts[step] : undefined

  return (
    <EditorSection title="Messages">
      <p className="visually-hidden" role="status" aria-live="polite">
        {serverNews}
      </p>
      {start}
      <Tabs
        label="Messages et relances facultatives"
        selected={step}
        onSelect={setSelected}
        tabs={visible.map((id) => ({
          id,
          label: id === 'contact' || id === optional ? stepLabel(id) : messageOf(data, id)?.subject || 'Autre message',
          extra: (
            <>
              <MessageBadge status={messageOf(data, id)?.status ?? null} />
              {dirtySteps.includes(id) && (
                <span className="contact-tab__dirty" title="Modifications non enregistrées">
                  <span className="visually-hidden">(modifications non enregistrées)</span>
                </span>
              )}
            </>
          ),
        }))}
      >
        <MailEditor
          key={step}
          allowInitialDraft={allowInitialDraft}
          step={step}
          sequence={data}
          message={message}
          actions={actions}
          dispatch={dispatchState(message, clock)}
          releaseFrom={releaseFrom}
          saved={saved}
          form={draft ?? saved}
          mutations={mutations}
          invalidated={invalidated[step] ?? false}
          onInvalidated={(value) => {
            setInvalidated((current) => ({ ...current, [step]: value }))
          }}
          onReload={() => void query.refetch()}
          when={moments[step] ?? rememberedMoment(step)}
          onWhen={(when) => {
            setMoments((current) => ({ ...current, [step]: when }))
          }}
          onForm={(form) => {
            setDrafts((current) => ({ ...current, [step]: form }))
          }}
          navigation={navigation}
          instruction={instructions[step] ?? NO_INSTRUCTION}
          onInstruction={(instruction) => {
            setInstructions((current) => ({ ...current, [step]: instruction }))
          }}
        />
      </Tabs>
    </EditorSection>
  )
}

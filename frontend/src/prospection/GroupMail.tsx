import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'

import { ApiError, RequestTimeoutError } from '../api/client'
import { contactKeys } from '../api/contact'
import { type GroupDraft, scheduleGroup, type Selection, selectRecipients } from '../api/groupMail'
import { type ProspectListCriteria, prospectionKeys } from '../api/prospection'
import { refreshAfterWrite } from '../api/refresh'
import { inactiveSentence } from '../contact/dispatchCopy'
import { localDay, localZoneLabel, scheduleToIso } from '../contact/mailModel'
import { messageRefusal, refusalOf } from '../contact/messages'
import { useElapsed } from '../lib/useElapsed'
import { Button } from '../ui/Button'
import { Drawer } from '../ui/Dialog'
import { TextAreaField, TextField } from '../ui/fields'
import { CalendarIcon, CheckCircleIcon, MailIcon, PencilIcon, UsersIcon } from '../ui/icons'
import { CONTACT_STATUS_LABELS } from './filterChips'
import { DEFAULT_BODY, DEFAULT_SUBJECT, personalize, templateError } from './groupTemplate'
import './groupMail.css'

function refusal(error: unknown, writing: boolean): string {
  const code = refusalOf(error)?.code
  if (code === 'selection_changed') return 'La sélection a changé. Sélectionnez de nouveau les destinataires avant de valider.'
  if (error instanceof RequestTimeoutError || !(error instanceof ApiError)) {
    const cause = error instanceof RequestTimeoutError ? `Sans réponse après ${String(error.timeoutMs / 1000)} s.` : 'Connexion interrompue.'
    return writing ? `${cause} Vérifiez les programmations dans Contact avant de réessayer.` : `${cause} Réessayez la sélection.`
  }
  if (error.status === 401) return 'Session expirée. Reconnectez-vous.'
  if (code === 'database_busy') return 'La base est occupée. Réessayez dans un instant.'
  if (code === 'invalid' && refusalOf(error)?.field === 'drafts') return 'Les conditions de validation ont changé. Refaites la sélection.'
  if (code) return messageRefusal(error).message
  return `Requête refusée (HTTP ${String(error.status)}). Vérifiez les champs et réessayez.`
}

interface Props {
  criteria: ProspectListCriteria
  onClose: () => void
}

export function GroupMail({ criteria, onClose }: Props) {
  const client = useQueryClient()
  const [quantity, setQuantity] = useState('50')
  const [selection, setSelection] = useState<Selection | null>(null)
  const [subject, setSubject] = useState(DEFAULT_SUBJECT)
  const [body, setBody] = useState(DEFAULT_BODY)
  const [sender, setSender] = useState('')
  const [preview, setPreview] = useState<GroupDraft[] | null>(null)
  const [excluded, setExcluded] = useState<string[]>([])
  const [moment, setMoment] = useState('')
  const [started, setStarted] = useState<number | null>(null)
  const [scheduled, setScheduled] = useState(0)
  const [done, setDone] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const elapsed = useElapsed(started)
  const operation = useRef<AbortController | null>(null)
  useEffect(() => () => { operation.current?.abort() }, [])
  const busy = started !== null
  const writing = busy && preview !== null
  const amount = Number(quantity)
  const people = selection?.recipients ?? []
  const selected = people.filter((person) => !excluded.includes(person.id))
  const validQuantity = Number.isInteger(amount) && amount >= 1 && amount <= 200
  const senderError = sender.trim() && !/^[^@\s]+@[^@\s]+[.][^@\s]+$/.test(sender.trim()) ? 'Adresse d’expédition invalide.' : undefined
  const tokenError = templateError(subject + body, selection?.booking_url ?? null)
  const [date = '', time = ''] = moment.split('T')
  const schedule = scheduleToIso(date, time, new Date())
  const close = () => {
    if (writing) return
    operation.current?.abort()
    onClose()
  }

  async function search() {
    if (operation.current || !validQuantity) return
    const controller = new AbortController()
    operation.current = controller
    setStarted(new Date().getTime())
    setError(null)
    setSelection(null)
    setExcluded([])
    try {
      const result = await selectRecipients(criteria, amount, controller.signal)
      setSelection(result)
      if (!sender) setSender(result.sender ?? '')
      if (body === DEFAULT_BODY && result.booking_url) setBody(DEFAULT_BODY.replace('Bien cordialement,', 'Vous pouvez choisir un créneau ici : {lien_rdv}\n\nBien cordialement,'))
    } catch (failure) {
      if (!controller.signal.aborted) {
        console.error('prospection.selection_failed', refusalOf(failure)?.code)
        setError(refusal(failure, false))
      }
    } finally {
      operation.current = null
      setStarted(null)
    }
  }

  function review() {
    const rendered = selected.map((person) => personalize(person, subject, body, selection?.booking_url ?? null))
    if (rendered.some((draft) => draft.subject.length > 998 || draft.body_text.length > 100_000)) {
      setError('Après personnalisation, un objet dépasse 998 caractères ou un message dépasse 100 000 caractères.')
      return
    }
    setError(null)
    setPreview(rendered)
  }

  async function scheduleReviewedDrafts() {
    const when = scheduleToIso(date, time, new Date())
    if (operation.current || !preview || !selection) return
    if (!when.ok) { setError(when.error); return }
    const controller = new AbortController()
    operation.current = controller
    setStarted(new Date().getTime())
    setError(null)
    let count = 0
    try {
      // Each HumanGPT check has its own deadline and commit. Otherwise the entire batch is atomic.
      const batches = selection.humanizer ? preview.map((draft) => [draft]) : [preview]
      for (const batch of batches) {
        if (controller.signal.aborted) return
        const result = await scheduleGroup(batch, sender.trim(), when.iso)
        count += result.scheduled
        setScheduled(count)
      }
      setDone(true)
    } catch (failure) {
      console.error('prospection.schedule_failed', refusalOf(failure)?.code, count)
      setError(refusal(failure, true))
      // If the previous writes succeeded, never offer them a second time on retry.
      if (count > 0) setDone(true)
    } finally {
      operation.current = null
      setStarted(null)
      void refreshAfterWrite(client, [prospectionKeys.all, contactKeys.all, ['sequences'], ['history'], ['home'], ['settings', 'cohorts']])
    }
  }

  const footer = done
    ? <Button variant="primary" icon={CheckCircleIcon} onClick={close}>Terminer</Button>
    : preview ? <>
        <Button disabled={busy} icon={PencilIcon} onClick={() => { setPreview(null); setError(null) }}>Modifier</Button>
        <Button variant="primary" icon={CalendarIcon} disabled={!schedule.ok} loading={writing} onClick={() => void scheduleReviewedDrafts()}>
          {writing ? `Programmation · ${String(scheduled)}/${String(preview.length)} · ${String(elapsed)} s` : 'Valider et programmer'}
        </Button>
      </>
      : <>
          <Button onClick={close}>Annuler</Button>
          {people.length > 0 && <Button variant="primary" icon={MailIcon}
            disabled={busy || selected.length === 0 || !sender.trim() || Boolean(senderError) || !subject.trim() || !body.trim() || Boolean(tokenError)} onClick={review}>
            Prévisualiser ({selected.length})
          </Button>}
        </>

  return (
    <Drawer open onClose={close} title="Envoi groupé" size="lg" className="group-mail" titleIcon={<MailIcon size={20} />}
      footer={<>{error && <p className="field__error" role="alert">{error}</p>}{footer}</>}>
      <div className="group-mail__content">
        {done ? <p role="status">{scheduled} sur {preview?.length} programmés pour le {schedule.ok ? schedule.at.toLocaleString('fr-FR') : moment}.</p>
          : preview ? (
            <>
              <TextField label="Date et heure d’envoi" type="datetime-local" value={moment} min={localDay(new Date()) + 'T00:00'}
                hint={`Heure locale (${localZoneLabel(schedule.ok ? schedule.at : undefined)})`}
                error={moment && !schedule.ok ? schedule.error : undefined} disabled={writing}
                onChange={(event) => { setMoment(event.target.value); setError(null) }} />
              <p>{preview.length} brouillon{preview.length > 1 ? 's' : ''} à valider · De {sender}</p>
              {writing && <p role="status">Veuillez patienter pendant la validation et la programmation.</p>}
            </>
          ) : (
            <>
              <div className="group-mail__quantity">
                <TextField type="number" label="Quantité" min={1} max={200} value={quantity} disabled={busy}
                  error={validQuantity ? undefined : 'Entre 1 et 200.'}
                  onChange={(event) => { setQuantity(event.target.value); setSelection(null); setError(null) }} />
                <Button icon={UsersIcon} loading={busy} disabled={!validQuantity} variant={people.length ? 'secondary' : 'primary'} onClick={() => void search()}>
                  {busy ? `Sélection · ${String(elapsed)} s` : 'Sélectionner'}
                </Button>
              </div>
              <p className="group-mail__hint">Parmi les résultats filtrés, avec nom, entreprise, rôle et e-mail vérifié, sans doublons, opposition ni envoi en attente.</p>
              {selection && <p role="status">{people.length} sur {quantity} disponibles.{people.length < amount && ' Vivier insuffisant pour la quantité demandée.'}</p>}
              {people.length > 0 && <>
                <TextField label="Expéditeur" type="email" autoComplete="email" maxLength={320} error={senderError} value={sender} onChange={(event) => { setSender(event.target.value) }} />
                <TextField label="Objet" value={subject} maxLength={998} onChange={(event) => { setSubject(event.target.value) }} />
                <TextAreaField label="Message" value={body} rows={10} maxLength={100_000}
                  hint="Champs disponibles : {prenom}, {nom}, {entreprise}, {fonction}, {lien_rdv}."
                  error={tokenError} onChange={(event) => { setBody(event.target.value) }} />
              </>}
            </>
          )}
        {selection?.dispatch_reason && people.length > 0 && <p className="group-mail__warning">{inactiveSentence(selection.dispatch_reason)}</p>}
        {!done && (preview ? <div className="group-mail__list">
          {preview.map(({ recipient, subject: title, body_text }, index) => (
            <details key={recipient.id} open={index === 0}>
              <summary>{recipient.first_name} {recipient.last_name} · {recipient.email} · {CONTACT_STATUS_LABELS[recipient.contact_status]}</summary>
              <strong>{title}</strong>
              <p className="group-mail__message">{body_text}</p>
            </details>
          ))}
        </div> : people.length > 0 && <div className="group-mail__list" role="group" aria-label="Destinataires">
          {people.map((person) => (
            <label key={person.id}>
              <input type="checkbox" checked={!excluded.includes(person.id)} onChange={(event) => {
                setExcluded(event.target.checked ? excluded.filter((id) => id !== person.id) : [...excluded, person.id])
              }} />
              <span>{person.first_name} {person.last_name} · {person.role} · {person.company}<br />
                <span className="group-mail__hint">{person.email} · {CONTACT_STATUS_LABELS[person.contact_status]}</span>
              </span>
            </label>
          ))}
        </div>)}
      </div>
    </Drawer>
  )
}

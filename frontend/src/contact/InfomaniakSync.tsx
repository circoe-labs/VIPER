import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'

import { RequestTimeoutError } from '../api/client'
import { contactKeys } from '../api/contact'
import { type ExternalPreview, type ExternalSend, type MailboxAction, syncSentMailbox } from '../api/contactHistory'
import { prospectKeys } from '../api/prospects'
import { refreshAfterWrite } from '../api/refresh'
import { useElapsed } from '../lib/useElapsed'
import { toolboxErrorLabel } from '../settings/toolboxCopy'
import { Button } from '../ui/Button'
import { Drawer } from '../ui/Dialog'
import { TextField } from '../ui/fields'
import { MailIcon } from '../ui/icons'
import { refusalOf } from './messages'

const PARIS = new Intl.DateTimeFormat('fr-FR', { timeZone: 'Europe/Paris', dateStyle: 'medium', timeStyle: 'short' })

function failure(error: unknown, writing: boolean): string {
  const code = refusalOf(error)?.code
  if (code?.startsWith('toolbox_')) return 'Infomaniak indisponible, ' + toolboxErrorLabel(code) + '.'
  if (code === 'mail_recipient_unavailable') return 'Indiquez une adresse active et vérifiée rattachée à un seul prospect.'
  if (code === 'mail_text_missing') return 'Le texte est indisponible ou trop long. Ce message ne peut pas être ajouté.'
  if (code === 'conflict') return 'Le message ou la fiche a changé. Relancez la recherche.'
  if (code === 'forbidden') return 'Seuls les administrateurs peuvent synchroniser les envois.'
  if (code === 'invalid') return 'Vérifiez l’adresse et les dates de recherche.'
  if (writing) return 'Ajout non confirmé. Relancez la recherche pour vérifier les envois déjà enregistrés.'
  if (error instanceof RequestTimeoutError) return 'Infomaniak n’a pas répondu à temps. Réessayez.'
  return 'Recherche interrompue. Vérifiez la connexion et réessayez.'
}

interface Range { start: string; end: string }

export function InfomaniakSync(range: Range) {
  const [open, setOpen] = useState(false)
  return <>
    <Button size="sm" onClick={() => { setOpen(true) }}>Synchroniser Infomaniak</Button>
    {open && <SyncDrawer {...range} close={() => { setOpen(false) }} />}
  </>
}

function SyncDrawer({ start, end, close }: Range & { close: () => void }) {
  const client = useQueryClient()
  const [address, setAddress] = useState('')
  const [from, setFrom] = useState(start)
  const [until, setUntil] = useState(end)
  const [list, setList] = useState<{ items: ExternalSend[]; capped: boolean } | null>(null)
  const [preview, setPreview] = useState<ExternalPreview | null>(null)
  const [pending, setPending] = useState<{ at: number; writing: boolean } | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const read = useRef<AbortController | null>(null)
  const elapsed = useElapsed(pending?.at ?? null)
  const invalid = Boolean(from && until && until < from)
  useEffect(() => () => { read.current?.abort() }, [])

  function clear() {
    setList(null)
    setNotice('')
    setError('')
  }

  async function run(action: MailboxAction) {
    if (pending) return
    const writing = action.action === 'import'
    const controller = new AbortController()
    if (!writing) read.current = controller
    setPending({ at: Date.now(), writing })
    setNotice('')
    setError('')
    if (action.action === 'search') clear()
    try {
      const result = await syncSentMailbox(action, address, from, until, controller.signal)
      if ('items' in result) setList(result)
      else if ('body_text' in result) setPreview(result)
      else {
        setNotice(result.added ? 'Envoi ajouté au Suivi. Aucune relance créée.' : 'Cet envoi figure déjà dans le Suivi.')
        setPreview(null)
        setList((current) => current && { ...current, items: current.items.filter((item) => item.key !== preview?.key) })
        void refreshAfterWrite(client, [contactKeys.all, prospectKeys.detail(result.prospect_id), ['prospection'], ['history'], ['home'], ['metrics']])
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(failure(reason, writing))
    } finally {
      setPending(null)
    }
  }

  return (
    <Drawer open title="Synchroniser Infomaniak" titleIcon={<MailIcon size={20} />} size="md"
      onClose={() => { if (!pending?.writing) close() }}
      footer={preview ? <>
        <Button disabled={!!pending} onClick={() => { setPreview(null); setError('') }}>Retour</Button>
        <Button variant="primary" loading={!!pending}
          onClick={() => void run({ action: 'import', key: preview.key, revision: preview.revision })}>Ajouter au Suivi</Button>
      </> : <Button onClick={close}>Fermer</Button>}>
      <div className="sent-sync">
        {error && <p className="field__error" role="alert">{error}</p>}
        {notice && <p role="status">{notice}</p>}
        {pending && <p role="status">{pending.writing ? 'Ajout au Suivi' : 'Consultation des envois'}… {elapsed} s</p>}
        {preview ? (
          <>
            <strong>{preview.subject || 'Sans objet'}</strong>
            <span>{address} · {PARIS.format(new Date(preview.sent_at))}</span>
            <p>Vérifiez ce texte avant de le partager avec toute l’équipe. Les pièces jointes restent dans Infomaniak.</p>
            <p className="sent-sync__text">{preview.body_text}</p>
          </>
        ) : (
          <>
            <p>Consultez les envois à un seul destinataire dans la boîte connectée. Choisissez les messages à partager avec l’équipe.</p>
            <form onSubmit={(event) => { event.preventDefault(); void run({ action: 'search' }) }}>
              <TextField type="email" label="Adresse vérifiée du prospect" autoComplete="off" disabled={!!pending} required maxLength={320}
                value={address} onChange={(event) => { clear(); setAddress(event.target.value) }} />
              <div className="sent-sync__dates">
                <TextField type="date" label="Du" disabled={!!pending} value={from} onChange={(event) => { clear(); setFrom(event.target.value) }} />
                <TextField type="date" label="Au" disabled={!!pending} value={until} onChange={(event) => { clear(); setUntil(event.target.value) }} />
              </div>
              {invalid && <p role="alert">La date de fin doit suivre la date de début ou être identique.</p>}
              <Button type="submit" variant="primary" disabled={!address.trim() || !!pending || invalid}>Rechercher les envois</Button>
            </form>
            {list?.capped && <p>Limite de 100 messages atteinte. Précisez la période pour voir les autres envois.</p>}
            {list && !list.items.length && !notice && <p role="status">Aucun nouvel envoi individuel à ajouter sur cette période.</p>}
            {list && list.items.length > 0 && (
              <ul aria-label="Envois disponibles dans Infomaniak">
                {list.items.map((row) => <li key={row.key}>
                  <span><strong>{row.subject || 'Sans objet'}</strong><br />{PARIS.format(new Date(row.sent_at))}</span>
                  <Button size="sm" disabled={!!pending} onClick={() => void run({ action: 'preview', key: row.key })}>Prévisualiser</Button>
                </li>)}
              </ul>
            )}
          </>
        )}
      </div>
    </Drawer>
  )
}

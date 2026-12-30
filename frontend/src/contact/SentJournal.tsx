import { useState } from 'react'
import { Link, useSearchParams } from 'react-router'

import { JOURNAL_LIMIT, type Journal, type SentMail, useJournal } from '../api/contactHistory'
import { useIsAdmin } from '../auth/RequireAdmin'
import { useElapsed } from '../lib/useElapsed'
import { formatDay } from '../prospection/labels'
import { useDebouncedValue } from '../settings/shared'
import { StatusBadge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { FilterMenu } from '../ui/ControlBar'
import { SelectField, TextField } from '../ui/fields'
import { AlertIcon, MailIcon, RepeatIcon, SpinnerIcon } from '../ui/icons'
import { InfoTip } from '../ui/InfoTip'
import { SearchField } from '../ui/SearchField'
import { FROM_LIST } from './criteria'
import { InfomaniakSync } from './InfomaniakSync'

const PARIS = new Intl.DateTimeFormat('fr-FR', { timeZone: 'Europe/Paris', dateStyle: 'medium', timeStyle: 'short' })
const ORIGIN = { worker: 'Envoi VIPER', manual: 'Déclaré envoyé', warehouse: 'Envoi entrepôt', infomaniak: 'Infomaniak' }
const EMPTY = { start: '', end: '', signal: '' }

function MailRow({ mail, openHref }: { mail: SentMail; openHref: (id: string) => string }) {
  return (
    <li className="sent-mail">
      <details>
        <summary>
          <span>
            <strong>{mail.recipient || 'Destinataire non renseigné'}</strong>
            <span>{[mail.job, mail.company].filter(Boolean).join(' · ')}</span>
          </span>
          <span>
            <strong>{mail.subject || 'Objet non enregistré'}</strong>
            <span>{mail.address || 'Adresse non enregistrée'}</span>
          </span>
          <span>
            <time dateTime={mail.sent_at}>{PARIS.format(new Date(mail.sent_at))}</time>
            <span>{ORIGIN[mail.source]}</span>
          </span>
          <span>
            {mail.reply_at && <StatusBadge tone="success" icon={MailIcon}>Réponse</StatusBadge>}
            {mail.error_at && <StatusBadge tone="danger" icon={AlertIcon}>Erreur mail</StatusBadge>}
            {!mail.reply_at && !mail.error_at && 'Voir le mail'}
          </span>
        </summary>
        <div className="sent-mail__body">
          {mail.reply_at && <p>Réponse enregistrée sur la fiche le {PARIS.format(new Date(mail.reply_at))}.</p>}
          {mail.error_at && <p>Erreur de délivrabilité signalée sur la fiche le {PARIS.format(new Date(mail.error_at))}.</p>}
          <p>{mail.body_text || 'Le contenu de cet envoi n’a pas été enregistré.'}</p>
          {mail.prospect_id && (
            <Link className="btn btn--secondary btn--sm" to={openHref(mail.prospect_id)} state={FROM_LIST}>
              <RepeatIcon size={16} /> Ouvrir la fiche et relancer
            </Link>
          )}
        </div>
      </details>
    </li>
  )
}

function Periods({ periods, period }: { periods: Journal['periods']; period: string }) {
  if (!periods.length) return null
  const label = period === 'week' ? 'Semaine du' : period === 'month' ? 'Mois du' : 'Journée du'
  return (
    <div className="sent-periods" role="region" aria-label="Statistiques d’envoi" tabIndex={0}>
      {periods.map((group) => (
        <div key={group.start}>
          <span>{label} {formatDay(group.start)}</span>
          <strong>{group.sent} envoi{group.sent > 1 ? 's' : ''}</strong>
          <span>{group.replies} réponse{group.replies > 1 ? 's' : ''} · {group.errors} erreur{group.errors > 1 ? 's' : ''}</span>
        </div>
      ))}
    </div>
  )
}

function Loading() {
  const [started] = useState(() => Date.now())
  const seconds = useElapsed(started)
  return <p className="contact__state" role="status"><SpinnerIcon className="btn__spinner" size={18} /> Chargement des envois… {seconds} s · Veuillez patienter</p>
}

export function SentJournal({ openHref }: { openHref: (id: string) => string }) {
  const [params, setParams] = useSearchParams()
  const admin = useIsAdmin()
  const filters = { start: params.get('start') ?? '', end: params.get('end') ?? '', signal: params.get('signal') ?? '' }
  const period = params.get('period') ?? 'week'
  const page = Math.max(1, Number.parseInt(params.get('page') ?? '1', 10) || 1)
  const search = params.get('search') ?? ''
  const q = useDebouncedValue(search.trim(), 250)
  const invalid = Boolean(filters.start && filters.end && filters.start > filters.end)
  const journal = useJournal({ ...filters, q, period }, page, !invalid)
  const data = journal.data
  const pages = Math.ceil((data?.total ?? 0) / JOURNAL_LIMIT)

  function update(patch: Record<string, string>) {
    const next = new URLSearchParams(params)
    next.delete('page')
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next, { replace: true })
  }

  return (
    <section className="sent-journal" aria-labelledby="sent-title">
      <header>
        <h2 id="sent-title">Suivi des envois {data && <span>({data.total})</span>}</h2>
        <InfoTip label="Comment sont comptés les envois ?">
          Envois confirmés ou déclarés, en heure de Paris. Les réponses et erreurs saisies sur la fiche sont associées au dernier envoi qui précède le signalement. Les dates déduites d’un import sont exclues.
        </InfoTip>
        {admin && <InfomaniakSync start={filters.start} end={filters.end} />}
      </header>
      <div className="sent-journal__tools">
        <SearchField label="Chercher un destinataire, une entreprise, un objet…" value={search} onChange={(value) => { update({ search: value }) }} />
        <SelectField label="Statistiques" value={period} onChange={(event) => { update({ period: event.target.value }) }}>
          <option value="day">Par jour</option>
          <option value="week">Par semaine</option>
          <option value="month">Par mois</option>
        </SelectField>
        <FilterMenu count={Object.values(filters).filter(Boolean).length}>
          {() => (
            <>
              <div className="filters-menu__fields">
                <TextField type="date" label="Du" value={filters.start} onChange={(event) => { update({ start: event.target.value }) }} />
                <TextField type="date" label="Au" value={filters.end} onChange={(event) => { update({ end: event.target.value }) }} />
                <SelectField label="Retour" value={filters.signal} onChange={(event) => { update({ signal: event.target.value }) }}>
                  <option value="">Tous les envois</option>
                  <option value="reply">Avec réponse</option>
                  <option value="error">Erreur de délivrabilité</option>
                  <option value="none">Sans retour enregistré</option>
                </SelectField>
              </div>
              <Button size="sm" onClick={() => { update(EMPTY) }}>Réinitialiser</Button>
            </>
          )}
        </FilterMenu>
      </div>
      {invalid ? <p role="alert">Choisissez une date de fin égale ou postérieure à la date de début.</p> : (
        <>
          {journal.isFetching && <Loading />}
          {journal.isError && <p role="alert">Envois indisponibles ({journal.error.message}). <Button size="sm" onClick={() => void journal.refetch()}>Réessayer</Button></p>}
          {data && (
            <>
              <Periods period={period} periods={data.periods} />
              {data.items.length ? (
                <ul className="sent-journal__list" aria-label="Mails envoyés">
                  {data.items.map((mail) => <MailRow key={mail.id} mail={mail} openHref={openHref} />)}
                </ul>
              ) : <p>Aucun envoi confirmé pour cette sélection.</p>}
              {(pages > 1 || page > 1) && (
                <nav aria-label="Pages des envois" className="contact-pagination">
                  <Button size="sm" disabled={page === 1} onClick={() => { update({ page: String(page - 1) }) }}>Page précédente</Button>
                  <span>Page {page} sur {Math.max(pages, 1)}</span>
                  <Button size="sm" disabled={page >= pages} onClick={() => { update({ page: String(page + 1) }) }}>Page suivante</Button>
                </nav>
              )}
            </>
          )}
        </>
      )}
    </section>
  )
}

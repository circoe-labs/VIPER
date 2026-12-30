import { Link } from 'react-router'

import { useProspect } from '../api/prospects'
import { useProspectSequences } from '../api/sequences'
import { formatDay } from '../prospection/labels'
import { Button } from '../ui/Button'
import { SpinnerIcon } from '../ui/icons'
import { FROM_LIST } from './criteria'
import { MessageBadge } from './MessageBadge'
import { formatDateTime } from './labels'

export function ContactDetails({ id, name, openHref }: { id: string; name: string; openHref: string }) {
  const prospect = useProspect(id)
  const history = useProspectSequences(id)
  const person = prospect.data
  return (
    <section id={`contact-details-${id}`} className="contacts-details" aria-label={`Fiche de ${name}`}>
      {prospect.isPending && <p role="status"><SpinnerIcon size={16} /> Chargement de la fiche…</p>}
      {prospect.isError && <p role="alert">Fiche indisponible. <Button size="sm" onClick={() => void prospect.refetch()}>Réessayer</Button></p>}
      {person && <div className="contacts-details__information">
        <h3>Informations du prospect</h3>
        <dl>
          <div><dt>Nom</dt><dd>{[person.first_name, person.last_name].filter(Boolean).join(' ')}</dd></div>
          {person.company && <div><dt>Entreprise</dt><dd>{person.company.display_name}</dd></div>}
          {(person.exact_job_title ?? person.role?.label) && <div><dt>Fonction</dt><dd>{person.exact_job_title ?? person.role?.label}</dd></div>}
          {person.emails.filter((email) => email.is_active).map((email) => <div key={email.id}><dt>E-mail</dt><dd><a href={`mailto:${email.address}`}>{email.address}</a></dd></div>)}
          {person.phones.filter((phone) => phone.is_active).map((phone) => <div key={phone.id}><dt>Téléphone</dt><dd><a href={`tel:${phone.number}`}>{phone.number}</a></dd></div>)}
        </dl>
        <Link to={`/prospection?prospect=${id}`} className="btn btn--secondary btn--sm">Modifier la fiche</Link>
      </div>}
      <div className="contacts-details__history">
        <h3>Historique des échanges</h3>
        {person?.tracking?.response_received_on && <p>Réponse reçue le {formatDay(person.tracking.response_received_on)}</p>}
        {person?.tracking?.appointment_on && <p>Rendez-vous enregistré pour le {formatDay(person.tracking.appointment_on)}</p>}
        {history.isPending && <p role="status">Chargement de l’historique…</p>}
        {history.isError && <p role="alert">Historique indisponible. <Button size="sm" onClick={() => void history.refetch()}>Réessayer</Button></p>}
        {history.data?.sequences.map((sequence) => sequence.messages.length > 0 && (
          <ol key={sequence.id}>
            {sequence.messages.map((message) => (
              <li key={message.message_id}>
                <strong>{message.rank === 0 ? 'Contact initial' : 'Relance'}</strong>
                <MessageBadge status={message.status} />
                {message.sent_at && (
                  <time dateTime={message.sent_at}>
                    {(message.sent_source === 'import' || message.sent_source === 'migration') && 'Date historique · '}
                    {formatDateTime(message.sent_at)}
                  </time>
                )}
              </li>
            ))}
          </ol>
        ))}
        {history.data?.sequences.every((sequence) => !sequence.messages.length) && <p>Aucun échange enregistré.</p>}
        <Link to={openHref} state={FROM_LIST} className="btn btn--secondary btn--sm">Ouvrir le suivi et les messages</Link>
      </div>
    </section>
  )
}

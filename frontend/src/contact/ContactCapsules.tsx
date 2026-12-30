import { Link } from 'react-router'

import { AlertIcon, CalendarIcon, CheckCircleIcon, HistoryIcon, type IconComponent, MailIcon, UsersIcon } from '../ui/icons'
import type { buildCapsules, ContactViewKey } from './commercialModel'
import { contactHref } from './criteria'

interface ContactCapsulesProps {
  capsules: ReturnType<typeof buildCapsules>
  active: ContactViewKey | null
  loading: boolean
  error: boolean
  onRetry: () => void
}

const ICONS: Record<ContactViewKey, IconComponent> = {
  to_contact: MailIcon,
  contacted: CheckCircleIcon,
  responses: UsersIcon,
  appointments: CalendarIcon,
  mail_errors: AlertIcon,
}

const NUMBER = new Intl.NumberFormat('fr-FR')

export function ContactCapsules({ capsules, active, loading, error, onRetry }: ContactCapsulesProps) {
  return (
    <nav className="contact-capsules" aria-label="Suivi commercial">
      <div className="contact-views">
        <Link to="/contact" aria-current={active === null ? 'page' : undefined}>
          <HistoryIcon size={18} /> Suivi
        </Link>
        {capsules.map(({ key, label, count }) => {
          const Icon = ICONS[key]
          return (
            <Link key={key} to={contactHref({ view: key })} data-view={key} aria-current={active === key ? 'page' : undefined}>
              <Icon size={18} /> {label} <strong>{count === null ? '—' : NUMBER.format(count)}</strong>
            </Link>
          )
        })}
      </div>
      {loading && <p className="contact-capsules__state" role="status">Chargement des compteurs…</p>}
      {error && (
        <p className="contact-capsules__state" role="alert">
          Compteurs indisponibles. <button type="button" className="contact-capsules__retry" onClick={onRetry}>Réessayer</button>
        </p>
      )}
    </nav>
  )
}

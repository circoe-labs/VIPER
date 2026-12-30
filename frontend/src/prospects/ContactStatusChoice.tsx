import { useQueryClient } from '@tanstack/react-query'

import type { ContactStatus } from '../api/prospection'
import { type Prospect, prospectKeys, useProspectMutations } from '../api/prospects'
import { refreshAfterWrite } from '../api/refresh'
import { useElapsed } from '../lib/useElapsed'
import { SelectField } from '../ui/fields'
import { SpinnerIcon } from '../ui/icons'
import { prospectRefusal } from './messages'

export function ContactStatusChoice({ prospect, onChanged }: { prospect: Prospect; onChanged?: () => void }) {
  const { contactStatus } = useProspectMutations()
  const client = useQueryClient()
  const elapsed = useElapsed(contactStatus.isPending ? contactStatus.submittedAt : null)
  const status = prospect.contact_status ?? 'to_contact'
  const state = prospect.tracking?.status
  if (prospect.lifecycle.block || state === 'ignored' || state === 'disqualified' || state === 'not_interested') return null

  function save(next: ContactStatus) {
    contactStatus.mutate({ id: prospect.id, version: prospect.version, status: next }, {
      onSuccess: () => { onChanged?.() },
      onError: (error) => {
        console.error('contact_status.failed', error.name)
        if (prospectRefusal(error).conflict) {
          if (onChanged) onChanged()
          else void refreshAfterWrite(client, [prospectKeys.detail(prospect.id)])
        }
      },
    })
  }

  return (
    <div className="contact-choice" data-status={status}>
      <SelectField
        label="Statut de contact"
        hint="Enregistrement immédiat, sans envoi ni relance."
        value={status}
        disabled={contactStatus.isPending}
        onChange={(event) => { save(event.target.value as ContactStatus) }}
      >
        <option value="to_contact">À contacter</option>
        <option value="contacted">Déjà contacté</option>
      </SelectField>
      {contactStatus.isPending && <span role="status"><SpinnerIcon className="btn__spinner" size={16} /> Enregistrement… {elapsed} s · Veuillez patienter</span>}
      {contactStatus.isSuccess && <span role="status">Statut enregistré.</span>}
      {contactStatus.isError && <span role="alert">{prospectRefusal(contactStatus.error).message}</span>}
    </div>
  )
}

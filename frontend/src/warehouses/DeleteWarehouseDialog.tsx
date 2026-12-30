import { useRef } from 'react'

import { RequestTimeoutError } from '../api/client'
import { settingsRefusal } from '../api/settings'
import { type Warehouse, useWarehouseWrites } from '../api/warehouses'
import { useElapsed } from '../lib/useElapsed'
import { Button } from '../ui/Button'
import { Modal } from '../ui/Dialog'
import { TrashIcon } from '../ui/icons'

function deletionError(error: unknown) {
  if (error instanceof RequestTimeoutError) return 'Après 30 s, la suppression reste incertaine. Actualisez la liste.'
  const reason = settingsRefusal(error)
  if (reason?.code === 'in_use') {
    const count = reason.usage?.warehouse_drafts ?? 0
    return count === 1
      ? 'Suppression impossible. Un ancien courrier est rattaché à cet entrepôt.'
      : `Suppression impossible. ${String(count)} anciens courriers sont rattachés à cet entrepôt.`
  }
  if (reason?.code === 'conflict') return 'La fiche a changé. Rouvrez-la avant de réessayer.'
  if (reason?.code === 'not_found') return 'Cet entrepôt a déjà été supprimé. Actualisez la liste.'
  return 'Suppression impossible. Vérifiez la connexion puis réessayez.'
}

interface Props {
  warehouse: Warehouse
  onClose: () => void
  onDeleted: () => void
}

export function DeleteWarehouseDialog({ warehouse, onClose, onDeleted }: Props) {
  const { remove } = useWarehouseWrites()
  const busy = useRef(false)
  const seconds = useElapsed(remove.isPending ? remove.submittedAt : null)
  const confirm = () => {
    if (busy.current) return
    busy.current = true
    remove.mutate({ id: warehouse.id, version: warehouse.version }, {
      onSuccess: onDeleted,
      onSettled: () => { busy.current = false },
    })
  }
  return (
    <Modal open size="sm" title={`Supprimer « ${warehouse.name} » ?`}
      onClose={() => { if (!busy.current) onClose() }}
      footer={<>
        <Button onClick={onClose} disabled={remove.isPending}>Annuler</Button>
        <Button variant="danger" icon={TrashIcon} loading={remove.isPending} onClick={confirm}>
          Supprimer définitivement
        </Button>
      </>}>
      <p>Les interlocuteurs inscrits sur ce site et leurs liens seront retirés. Les fiches prospects, le bâtiment et l’entreprise seront conservés.</p>
      <p>Un ancien courrier rattaché à l’entrepôt empêche la suppression.</p>
      {remove.isPending && <p role="status">Suppression en cours… {String(seconds)} s. Veuillez patienter.</p>}
      {remove.isError && <p role="alert" className="warehouse-error">{deletionError(remove.error)}</p>}
    </Modal>
  )
}

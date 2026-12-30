import { useState } from 'react'
import { Link } from 'react-router'

import type { ListSort } from '../api/companies'
import { useCompanyProposals, useWarehouseCounts, useWarehouses } from '../api/warehouses'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { AlertIcon, ChevronLeftIcon, ChevronRightIcon, PlusIcon, SpinnerIcon, UploadIcon, WarehouseIcon } from '../ui/icons'
import { WarehouseEditor } from '../warehouses/WarehouseEditor'
import { WarehouseImport } from '../warehouses/WarehouseImport'
import { WarehouseRow } from '../warehouses/WarehousesPage'
import { sortFor } from './criteria'
import type { EntityPanelProps } from './entityPanel'
import { activeFilters } from './filterChips'
import { EntityToolbar } from './EntityToolbar'
import { ProspectionControls } from './ProspectionFilters'

const NUMBER = new Intl.NumberFormat('fr-FR')
const PAGE_SIZE = 50 // fixed by `useWarehouses` (limit=50)

// Entrepôts: control bar (search, sort, filters), then the existing warehouse cards and editor/import dialogs.
// URL: `entity=warehouse`, `q`, `page` and the entity's filters (criteria.ts).
// The former warehouse mails have their own page: /prospection/warehouse-drafts.
export function WarehousesPanel({ view, update, refine, search }: EntityPanelProps) {
  const counts = useWarehouseCounts()
  const [editing, setEditing] = useState<string | null | undefined>(undefined)
  const [importing, setImporting] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const query = view.q.trim()
  const offset = (view.page - 1) * PAGE_SIZE
  const companyless = useCompanyProposals().data?.length ?? 0
  const warehouses = useWarehouses(query, offset, {
    to_contact: view.warehouse_to_contact,
    category: view.warehouse_category,
    status: view.file_status,
    department: view.department,
    region: view.region,
    city: view.city,
    postal_code: view.postal_code,
    created_from: view.created_from,
    created_to: view.created_to,
  }, sortFor(view) as ListSort)
  const page = warehouses.data
  const last = page ? Math.min(offset + page.items.length, page.total) : 0
  const filtered = activeFilters(view).length > 0 || query !== ''

  return (
    <section aria-label="Entrepôts">
      <ProspectionControls view={view} onChange={refine} search={search} />
      <EntityToolbar
        title="Tous les entrepôts"
        count={page ? `${NUMBER.format(page.total)} entrepôt${page.total > 1 ? 's' : ''}` : undefined}
        description="Chaque entrepôt est rattaché à sa société propriétaire."
        busy={warehouses.isFetching}
        actions={
          <>
            {companyless > 0 && <Link to="/prospection/warehouse-companies" className="btn btn--secondary btn--md">Sociétés à rattacher ({companyless})</Link>}
            <Link to="/prospection/warehouse-drafts" className="btn btn--ghost btn--md">Mails d’entrepôts</Link>
            <Button icon={UploadIcon} onClick={() => { setImporting(true) }}>Importer Excel</Button>
            <Button variant="primary" icon={PlusIcon} onClick={() => { setEditing(null) }}>Ajouter un entrepôt</Button>
          </>
        }
      />
      {counts.isError && <p role="alert" className="prospection__state prospection__state--error"><AlertIcon size={18} />Totaux indisponibles.<Button size="sm" onClick={() => void counts.refetch()}>Réessayer</Button></p>}
      {notice && <p className="warehouse-notice" role="status">{notice}</p>}
      {warehouses.isPending && <p role="status" className="prospection__state"><SpinnerIcon size={18} className="btn__spinner" />Chargement des entrepôts…</p>}
      {warehouses.isError && <p role="alert" className="prospection__state prospection__state--error"><AlertIcon size={18} />Impossible de charger les entrepôts.<Button size="sm" onClick={() => void warehouses.refetch()}>Réessayer</Button></p>}
      {page?.total === 0 && (filtered
        ? <p className="prospection__state">Aucun entrepôt ne correspond à ces critères.</p>
        : <EmptyState icon={WarehouseIcon} title="Votre répertoire d’entrepôts" description="Importez votre fichier Excel ou ajoutez votre premier site, puis renseignez ses propriétaires et interlocuteurs." action={<Button variant="primary" icon={PlusIcon} onClick={() => { setEditing(null) }}>Ajouter le premier entrepôt</Button>} />)}
      {page && <div className="warehouse-list">{page.items.map((warehouse) => <WarehouseRow key={`${warehouse.id}-${String(view.warehouse_to_contact)}`} warehouse={warehouse} onlyToContact={view.warehouse_to_contact} onEdit={() => { setEditing(warehouse.id) }} />)}</div>}
      {page && page.total > PAGE_SIZE && (
        <nav className="prospection__pager" aria-label="Pages des entrepôts">
          <span>{NUMBER.format(offset + 1)}–{NUMBER.format(last)} sur {NUMBER.format(page.total)}</span>
          <Button size="sm" icon={ChevronLeftIcon} disabled={view.page <= 1} onClick={() => { update({ page: view.page - 1 }) }}>Précédents</Button>
          <Button size="sm" icon={ChevronRightIcon} disabled={last >= page.total} onClick={() => { update({ page: view.page + 1 }) }}>Suivants</Button>
        </nav>
      )}
      {editing !== undefined && <WarehouseEditor id={editing} onClose={() => { setEditing(undefined) }} />}
      {importing && <WarehouseImport onClose={() => { setImporting(false) }} onImported={(result) => { setImporting(false); refine({ q: '' }); setNotice(`${String(result.created)} entrepôt(s) ajouté(s), ${String(result.contacts)} interlocuteur(s) importé(s)${result.skipped ? ` · ${String(result.skipped)} entrepôt(s) déjà présent(s)` : ''}.`) }} />}
    </section>
  )
}

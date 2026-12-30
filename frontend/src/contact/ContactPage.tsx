import { useCallback, useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router'

import { useContactDashboard, useContactOverview } from '../api/contact'
import { useDebouncedValue } from '../settings/shared'
import { PlusIcon } from '../ui/icons'
import { PageHeader } from '../ui/PageHeader'
import { SearchField } from '../ui/SearchField'
import { CommercialList } from './CommercialList'
import { ContactCapsules } from './ContactCapsules'
import { ContactControls } from './ContactControls'
import { WarehouseContacts } from './WarehouseContacts'
import { buildCapsules, listPlan } from './commercialModel'
import { bannerText } from './dispatchCopy'
import { DispatchWarning } from './DispatchWarning'
import { type ContactView, listCriteria, parseView, serializeView } from './criteria'
import { useCommercialWalk } from './useCommercialList'
import { type Neighbours, Workbench } from './Workbench'
import './contact.css'
import './contacts-crm.css'

import { SentJournal } from './SentJournal'
import './sent-journal.css'

// Suivi is the landing page. A counter opens its own list, with shareable filters.
export function ContactPage() {
  const [params, setParams] = useSearchParams()
  const view = parseView(params)

  const update = useCallback(
    (patch: Partial<ContactView>, { push = false } = {}) => {
      setParams((current) => serializeView({ ...parseView(current), ...patch }), { replace: !push })
    },
    [setParams],
  )

  // The search box types freely; the URL follows once typing pauses, and a URL change (Back, reset) refills the box.
  const [draft, setDraft] = useState(view.q)
  const [urlSearch, setUrlSearch] = useState(view.q)
  if (view.q !== urlSearch) {
    setUrlSearch(view.q)
    setDraft(view.q)
  }
  const settled = useDebouncedValue(draft, 250)
  useEffect(() => {
    if (settled === draft && settled !== view.q) update({ q: settled })
  }, [settled, draft, view.q, update])

  const plan = listPlan(view.view ?? 'contacted')
  const dashboard = useContactOverview(listCriteria(view), view.view !== null && !view.prospect, plan.category)
  // The planning counters (capsules, weeks) never follow the search box: a capsule is the size of its whole list.
  const planning = useContactDashboard('')
  const capsules = buildCapsules(planning.data)
  const key = view.view
  const criteria = listCriteria(view)
  const walkOrder = useCommercialWalk(plan, criteria, key !== null && view.prospect !== null)

  // Filters reset the page; the view and week do too.
  const searched = JSON.stringify([view.q.trim(), view.status, view.company, view.validation, key])
  const [page, setPage] = useState(1)
  const [collapsedFor, setCollapsedFor] = useState(searched)
  if (searched !== collapsedFor) {
    setCollapsedFor(searched)
    setPage(1)
  }

  // The prospect whose workbench was closed last: the list gives it the focus back.
  const [returnedFrom, setReturnedFrom] = useState<string | null>(null)
  const [openedId, setOpenedId] = useState<string | null>(view.prospect)
  if (view.prospect !== openedId) {
    if (view.prospect === null) setReturnedFrom(openedId)
    setOpenedId(view.prospect)
  }

  function href(prospect: string | null) {
    const target = key === null ? new URLSearchParams(params) : serializeView(view)
    if (prospect) target.set('prospect', prospect)
    else target.delete('prospect')
    return `?${target.toString()}`
  }
  const openHref = (id: string) => href(id)
  const listHref = href(null)

  if (view.prospect !== null) {
    // The list's whole order, read once when the workbench opens.
    const ids = walkOrder.data ?? []
    const index = ids.indexOf(view.prospect)
    const neighbours: Neighbours | null =
      index < 0
        ? null
        : {
            position: index + 1,
            count: ids.length,
            previous: ids[index - 1] ?? null,
            next: ids[index + 1] ?? null,
          }
    return (
      <div className="contact contact--bench contact--crm">
        {/* The workbench fits one screen: the page's own title and sentence give way to the work. */}
        <h1 className="visually-hidden">Contacts</h1>
        <Workbench
          key={view.prospect}
          prospectId={view.prospect}
          listHref={listHref}
          openHref={(id) => openHref(id)}
          neighbours={neighbours}
        />
      </div>
    )
  }

  return (
    <div className="contact contact--crm">
      <PageHeader
        mascot="contact"
        title="Contacts"
        description="Retrouvez les envois et les réponses de vos prospects."
        actions={<Link className="btn btn--primary btn--md" to="/prospection?prospect=new"><PlusIcon size={18} /> Ajouter un contact</Link>}
      />

      <ContactCapsules capsules={capsules} active={key} loading={planning.isPending} error={planning.isError} onRetry={() => void planning.refetch()} />

      {planning.data && !planning.data.dispatch.active && planning.data.dispatch.scheduled_count > 0 && (
        // S9: scheduled messages the server will not send — said before anything else on the page.
        <DispatchWarning reason={planning.data.dispatch.reason} role="alert" className="contact__dispatch-banner">
          {bannerText(planning.data.dispatch)}
        </DispatchWarning>
      )}

      {key === null ? (
        <SentJournal openHref={openHref} />
      ) : (
        <>
          {dashboard.isError && <p role="alert">Filtres indisponibles. <button type="button" onClick={() => void dashboard.refetch()}>Réessayer</button></p>}
          <ContactControls
            view={view}
            search={<SearchField label="Rechercher : nom, entreprise, e-mail, téléphone..." value={draft} onChange={setDraft} />}
            options={dashboard.data}
            onChange={update}
            onClear={() => {
              setDraft('')
              update({ q: '', status: null, company: null, validation: null })
            }}
          />

          <CommercialList
            key={searched}
            plan={plan}
            criteria={criteria}
            filtered={Boolean(view.q.trim() || view.status || view.company || view.validation)}
            page={page}
            onPageChange={setPage}
            openHref={openHref}
            returnedFrom={returnedFrom}
          />
        </>
      )}
      <WarehouseContacts />
    </div>
  )
}

import { keepPreviousData, useQuery } from '@tanstack/react-query'

import { apiGet } from '../api/client'
import { CONTACT_PAGE_SIZE, type ContactListCriteria, type ContactPage, contactKeys, toRow } from '../api/contact'
import type { ListPlan } from './commercialModel'

export function commercialPath(plan: ListPlan, criteria: ContactListCriteria, limit: number, offset: number): `/${string}` {
  const params = new URLSearchParams({ category: plan.category, sort: 'company', limit: String(limit), offset: String(offset) })
  if (criteria.q.trim()) params.set('q', criteria.q.trim())
  if (criteria.company) params.set('company', criteria.company)
  if (criteria.validation) params.set('verification_box', criteria.validation)
  if (criteria.status?.startsWith('state:')) params.set('tracking_status', criteria.status.slice(6))
  return `/contact/prospects?${params.toString()}`
}

export function useCommercialList(plan: ListPlan, criteria: ContactListCriteria, page: number) {
  return useQuery({
    queryKey: [...contactKeys.all, 'page', 'commercial', plan, criteria, page],
    queryFn: async ({ signal }): Promise<ContactPage> => {
      const raw = await apiGet<ContactPage>(commercialPath(plan, criteria, CONTACT_PAGE_SIZE, (page - 1) * CONTACT_PAGE_SIZE), signal)
      return { ...raw, items: raw.items.map(toRow) }
    },
    placeholderData: keepPreviousData,
  })
}

// The order of the whole list, read once when the workbench opens (« Précédent » / « Suivant »), as api/contact.ts does.
const WALK_PAGE = 200
const WALK_MAX = 2000

export function useCommercialWalk(plan: ListPlan, criteria: ContactListCriteria, enabled: boolean) {
  return useQuery({
    queryKey: ['contact-walk', 'commercial', plan, criteria],
    queryFn: async ({ signal }) => {
      const ids: string[] = []
      for (let offset = 0; offset < WALK_MAX; offset += WALK_PAGE) {
        const page = await apiGet<ContactPage>(commercialPath(plan, criteria, WALK_PAGE, offset), signal)
        ids.push(...page.items.map(toRow).map((row) => row.id))
        if (offset + WALK_PAGE >= page.total) break
      }
      return ids
    },
    enabled,
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
}

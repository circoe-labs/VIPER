import type { TaxonomyValue } from '../api/settings'
import { foldText } from '../lib/text'

// APE is a hint, never a classification. An intermediary can be a forwarder, a commission
// agent, or both. Ask a person instead of assigning the two categories automatically.
export function nafSuggestions(value: string, categories: TaxonomyValue[], selected: string[]) {
  const code = value.trim().replace(/^([0-9]{2})[.]/, '$1').toUpperCase()
  if (!/^[0-9]{4}[A-Z]$/.test(code)) return []
  const division = Number(code.slice(0, 2))
  const activity = code.slice(0, 4)
  const choices = ['5229B', '5226Y', '5231Y'].includes(code) ? ['transitaire', 'commissionnaire-de-transport']
    : activity === '5210' ? ['entrepot']
      : ['4920', '4941', '5020', '5040', '5121'].includes(activity) ? ['transporteur']
        : division >= 10 && division <= 33 ? ['industriel'] : ['autres-activites']
  return categories.filter(({ id, slug, label, active }) => active && !selected.includes(id) &&
    (choices.includes(slug) || choices.includes(foldText(label).replaceAll(' ', '-'))))
}

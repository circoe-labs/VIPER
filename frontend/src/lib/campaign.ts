// Historical Excel cohort markers. These apply only to the preview and do not create mail.
export interface SendMark {
  label: string
  tone: 'sent' | 'planned'
}

const SEND_MARKS: Record<string, SendMark> = {
  S37: { label: 'Déjà contacté', tone: 'sent' },
  S39: { label: 'Déjà contacté', tone: 'sent' },
  S40: { label: 'Déjà contacté', tone: 'sent' },
  S41: { label: '12 octobre', tone: 'planned' },
  S42: { label: '19 octobre', tone: 'planned' },
  S43: { label: '26 octobre', tone: 'planned' },
}

export function sendMarkOf(cohortCode: string | null | undefined): SendMark | null {
  const code = cohortCode?.toUpperCase()
  return code ? (SEND_MARKS[code] ?? null) : null
}

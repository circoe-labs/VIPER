import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { ScheduleCohorts } from './ScheduleCohorts'

describe('ScheduleCohorts', () => {
  it('shows only the optional message to prepare', async () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ScheduleCohorts cohort="S41" nextStep="r1" />
      </QueryClientProvider>,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Programmer les mails' }))
    expect(await screen.findByText('Message sélectionné · Relance manuelle')).toBeVisible()
    expect(screen.queryByRole('radio')).toBeNull()
  })
})

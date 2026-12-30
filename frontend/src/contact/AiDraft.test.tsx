import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { Message, MessageStep } from '../api/contact'
import type { Prospect } from '../api/prospects'
import { contactDashboard, message, sent, stubContactApi } from '../test/contactApi'
import { stubIntegrationsApi } from '../test/integrationsApi'
import { prospectDetail, trackingDetail } from '../test/prospectsApi'
import { renderApp } from '../test/render'

// « Générer avec l'IA » in the Contact workbench against the Contact fake (S5): the button in the action row, the
// « Paramètres avancés » dialog (instructions, tone, sender), the confirmation before replacing a text, the running
// state, the result as a Brouillon and every failure said on screen.

function person(): Prospect {
  return prospectDetail({
    civility: 'ms',
    first_name: 'Claire',
    last_name: 'Démo',
    tracking: trackingDetail({ status: 'neutral' }),
    today: '2026-09-30',
  })
}

function open(
  messages: Partial<Record<MessageStep, Message>> = {},
  extra: Parameters<typeof stubContactApi>[0] = {},
  available = true,
  nextStep: string | null = null,
) {
  const detail = person()
  const api = stubContactApi({
    dashboard: contactDashboard(),
    details: [detail],
    messages: { [detail.id]: messages },
    defaults: { from_email: 'prospection@exemple.example', to: ['claire@exemple.example'], generation_available: available, toolbox_connected: false, toolbox_state: 'disabled' as const, automatic_sending_active: false, dispatch_reason: 'toolbox_disabled' as const, dispatch_max_lateness_minutes: 360, dispatch_claim_ttl_seconds: 600 },
    ...(nextStep ? { sequences: { [detail.id]: { next_step: nextStep } } } : {}),
    ...extra,
  })
  renderApp(`/contact?prospect=${detail.id}`)
  return { api, id: detail.id }
}

function actions() {
  return screen.getByRole('tabpanel')
}

function announced() {
  return screen.getAllByRole('status').map((status) => status.textContent).join(' ')
}

afterEach(() => {
  vi.useRealTimers()
})

describe('AI drafting in the mail editor', () => {
  it('generates an empty step at once: a Brouillon with the AI note, the model and prompt version as a hint', async () => {
    const { api, id } = open()
    const button = await screen.findByRole('button', { name: 'Générer avec l’IA' })
    expect(button).toHaveClass('btn--secondary')
    // In the one action row, beside the step's own actions.
    expect(button.closest('.mail-bar')).not.toBeNull()

    await userEvent.click(button)

    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('Objet IA 1')
    })
    expect(screen.getByRole('textbox', { name: 'Corps' })).toHaveValue('Bonjour,\n\nCorps IA 1.')
    expect(announced()).toContain('Brouillon Contact rédigé par l’IA : relisez-le, corrigez-le si besoin, puis validez-le.')
    // The button that started it was disabled meanwhile: the draft's status icon has the focus.
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Brouillon : à relire puis valider. Il ne peut pas partir tel quel.' })).toHaveFocus()
    })
    // The mention is an icon; its detail (model and prompt version) opens on click.
    await userEvent.click(screen.getByRole('button', { name: 'Rédigé par l’IA — à relire avant de valider.' }))
    expect(screen.getByText('Modèle fake-model · prompt contact-mail-fr-2026-09-v1')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Régénérer avec l’IA' })).toBeEnabled()
    // Still to validate by hand.
    expect(screen.getByRole('button', { name: 'Valider…' })).toBeEnabled()
    const [request] = sent(api.requests, 'POST', `/api/prospects/${id}/messages/contact/generate`)
    // Tone and sender left on Auto: null, the server decides.
    expect(request?.body).toEqual({ options: { tone: null, sender: null } })
  })

  it('has no « Enregistrer » nor « Créer le brouillon »: an empty step only offers « Générer »', async () => {
    const { api } = open()
    expect(await screen.findByRole('button', { name: 'Générer avec l’IA' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Créer le brouillon' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Enregistrer' })).toBeNull()
    expect(api.requests.some((request) => request.method === 'PUT')).toBe(false)
  })

  it('on the step to send next, the draft is already there on arrival: written by the AI, no button to press', async () => {
    const { api, id } = open({}, {}, true, 'contact')

    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('Objet IA 1')
    })
    expect(screen.getByRole('textbox', { name: 'Corps' })).toHaveValue('Bonjour,\n\nCorps IA 1.')
    const generated = api.requests.filter((request) => request.method === 'POST' && request.path === `/api/prospects/${id}/messages/contact/generate`)
    expect(generated).toHaveLength(1)
  })

  it('writes nothing on arrival without the AI, nor on a step that is not the next one', async () => {
    const without = open({}, {}, false, 'contact')
    await screen.findByRole('tab', { name: /^Contact/ })
    expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('')
    expect(without.api.requests.some((request) => request.path.endsWith('/generate'))).toBe(false)
  })

  it('never generates a follow-up until asked, even if it is the next message', async () => {
    const { api, id } = open({}, {}, true, 'r1')
    expect(await screen.findByRole('textbox', { name: 'Objet' })).toHaveValue('')
    expect(api.requests.some((request) => request.path.endsWith('/generate'))).toBe(false)
    await userEvent.click(screen.getByRole('button', { name: 'Générer avec l’IA' }))
    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('Objet IA 1')
    })
    await userEvent.click(screen.getByRole('tab', { name: /^Contact/ }))
    expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('')
    const paths = api.requests.filter((request) => request.path.endsWith('/generate')).map((request) => request.path)
    expect(paths).toEqual([`/api/prospects/${id}/messages/r1/generate`])
  })

  it('sends the instructions, tone and sender of « Paramètres avancés » and asks before replacing a validated text', async () => {
    const { api, id } = open({ contact: message('contact', 'validated', { revision: 2 }) })
    await userEvent.click(await screen.findByRole('button', { name: 'Paramètres avancés' }))
    const settings = await screen.findByRole('dialog', { name: 'Paramètres avancés' })
    await userEvent.type(within(settings).getByRole('textbox', { name: 'Consignes supplémentaires' }), 'Plus court')
    // Tone 0 … 5 and Auto; the sender as the AI or as a person, or Auto.
    expect(within(settings).getAllByRole('radio', { name: 'Auto', checked: true })).toHaveLength(2)
    await userEvent.click(within(settings).getByRole('radio', { name: '2' }))
    await userEvent.click(within(settings).getByRole('radio', { name: 'En tant que personne' }))
    await userEvent.click(within(settings).getByRole('button', { name: 'OK' }))

    await userEvent.click(screen.getByRole('button', { name: 'Régénérer avec l’IA' }))
    const dialog = await screen.findByRole('dialog', { name: 'Régénérer le message Contact ?' })
    expect(dialog).toHaveTextContent('Le message repassera en Brouillon')
    expect(dialog).toHaveTextContent('Le texte actuel reste dans les versions')
    // « Retour » first: Enter never replaces by accident.
    expect(within(dialog).getByRole('button', { name: 'Retour' })).toHaveFocus()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Remplacer par la proposition' }))

    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('Objet IA 1')
    })
    expect(sent(api.requests, 'POST', `/api/prospects/${id}/messages/contact/generate`)[0]?.body).toEqual({
      expected_revision: 2,
      instruction: 'Plus court',
      options: { tone: 2, sender: 'person' },
      replace: true,
    })
    expect(announced()).toContain('Il est repassé en Brouillon : à revalider.')
    expect(within(screen.getByRole('tablist', { name: 'Messages et relances facultatives' })).getByRole('tab', { name: /^Contact/ })).toHaveTextContent(
      'Brouillon',
    )
  })

  it('regenerates a draft at once (its text stays in the versions): no confirmation', async () => {
    const { api, id } = open({ contact: message('contact', 'draft') })
    await userEvent.click(await screen.findByRole('button', { name: 'Régénérer avec l’IA' }))
    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('Objet IA 1')
    })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(sent(api.requests, 'POST', `/api/prospects/${id}/messages/contact/generate`)).toHaveLength(1)
  })

  it('« Retour » keeps the text and sends nothing', async () => {
    const { api, id } = open({ contact: message('contact', 'validated') })
    await userEvent.click(await screen.findByRole('button', { name: 'Régénérer avec l’IA' }))
    const dialog = await screen.findByRole('dialog', { name: 'Régénérer le message Contact ?' })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Retour' }))
    expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('Objet contact')
    expect(sent(api.requests, 'POST', `/api/prospects/${id}/messages/contact/generate`)).toHaveLength(0)
  })

  it('saves what is typed first, then generates over it: nothing typed is lost', async () => {
    const { api, id } = open()
    await userEvent.type(await screen.findByRole('textbox', { name: 'Objet' }), 'Mon objet')
    await userEvent.click(screen.getByRole('button', { name: 'Générer avec l’IA' }))
    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveValue('Objet IA 1')
    })
    const [put] = sent(api.requests, 'PUT', `/api/prospects/${id}/messages/contact`)
    expect(put?.body).toMatchObject({ subject: 'Mon objet' })
    expect(sent(api.requests, 'POST', `/api/prospects/${id}/messages/contact/generate`)[0]?.body).toMatchObject({
      expected_revision: 1,
      replace: true,
    })
  })

  it('shows the running state with a live counter and locks the editor meanwhile', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    open({}, { generation: 'hang' })
    const user = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) })
    await user.click(await screen.findByRole('button', { name: 'Générer avec l’IA' }))

    // Said once by the always-present live region, shown in the running block, which takes the focus from the
    // disabled button.
    await waitFor(() => {
      expect(announced()).toContain('L’IA rédige le message Contact…')
    })
    const running = actions().querySelector<HTMLElement>('.contact-ai__progress')
    expect(running).toHaveTextContent('L’IA rédige…')
    await waitFor(() => {
      expect(running).toHaveFocus()
    })
    expect(screen.getByRole('button', { name: 'Générer avec l’IA' })).toBeDisabled()
    expect(screen.getByRole('textbox', { name: 'Objet' })).toHaveAttribute('readonly')
    act(() => {
      vi.advanceTimersByTime(3000)
    })
    expect(actions().querySelector('.contact-ai__elapsed')?.textContent).toMatch(/^[3-4] s$/)
    expect(running).toHaveAttribute('title', expect.stringMatching(/Rien n’est modifié avant son arrivée/))
  })

  it('keeps each step’s instructions and tone across tab switches and says why the other tabs wait', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    open({}, { generation: 'hang' })
    const user = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) })
    await user.click(await screen.findByRole('button', { name: 'Paramètres avancés' }))
    const settings = await screen.findByRole('dialog', { name: 'Paramètres avancés' })
    await user.type(within(settings).getByRole('textbox', { name: 'Consignes supplémentaires' }), 'Plus court')
    await user.click(within(settings).getByRole('radio', { name: '4' }))
    await user.click(within(settings).getByRole('button', { name: 'OK' }))
    const tablist = screen.getByRole('tablist', { name: 'Messages et relances facultatives' })
    await user.click(within(tablist).getByRole('tab', { name: /^Relance manuelle/ }))
    // Relance manuelle has its own settings: still the defaults.
    await user.click(screen.getByRole('button', { name: 'Paramètres avancés' }))
    expect(within(await screen.findByRole('dialog', { name: 'Paramètres avancés' })).getByRole('textbox', { name: 'Consignes supplémentaires' })).toHaveValue('')
    await user.click(screen.getByRole('button', { name: 'OK' }))
    await user.click(within(tablist).getByRole('tab', { name: /^Contact/ }))
    await user.click(screen.getByRole('button', { name: 'Paramètres avancés' }))
    const again = await screen.findByRole('dialog', { name: 'Paramètres avancés' })
    expect(within(again).getByRole('textbox', { name: 'Consignes supplémentaires' })).toHaveValue('Plus court')
    expect(within(again).getByRole('radio', { name: '4' })).toBeChecked()
    await user.click(within(again).getByRole('button', { name: 'OK' }))

    await user.click(screen.getByRole('button', { name: 'Générer avec l’IA' }))
    await user.click(within(tablist).getByRole('tab', { name: /^Relance manuelle/ }))
    expect(screen.getByRole('button', { name: 'Générer avec l’IA' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'L’IA rédige déjà le message Contact : attendez qu’elle ait fini pour générer celui-ci.' })).toBeInTheDocument()
  })

  it('a rewrite of an AI text says the mention will go once saved', async () => {
    open({
      contact: message('contact', 'draft', { generation_model: 'fake-model', generation_prompt_version: 'contact-mail-fr-2026-09-v1' }),
    })
    expect(await screen.findByRole('button', { name: 'Rédigé par l’IA — à relire avant de valider.' })).toBeInTheDocument()
    await userEvent.type(screen.getByRole('textbox', { name: 'Objet' }), ' (relu)')
    expect(
      screen.getByRole('button', { name: 'Rédigé par l’IA, modifié par vous : la mention disparaîtra à l’enregistrement.' }),
    ).toBeInTheDocument()
    // Leaving the field saves the draft by itself.
    await userEvent.tab()
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /Rédigé par l’IA/ })).toBeNull()
    })
  })

  it.each([
    [503, 'ai_not_configured', /saisissez la clé et le modèle OpenAI dans Paramètres › Connexions/],
    [504, 'ai_timeout', /pas répondu à temps/],
    [502, 'ai_invalid_output', /inutilisable/],
  ])('says a failure (%s %s) and keeps the saved text', async (status, code, text) => {
    open({ contact: message('contact', 'draft', { subject: '', body_text: '' }) }, { generation: { status, code } })
    await userEvent.click(await screen.findByRole('button', { name: 'Générer avec l’IA' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(text)
    expect(alert).toHaveTextContent('Rien n’a été modifié')
    expect(screen.getByRole('button', { name: 'Générer avec l’IA' })).toBeEnabled()
  })

  it('is disabled with its reason when the server has no AI configured', async () => {
    open({}, {}, false)
    expect(await screen.findByRole('button', { name: 'Générer avec l’IA' })).toBeDisabled()
    expect(screen.getByRole('button', { name: /La rédaction par l’IA n’est pas configurée \(clé et modèle OpenAI/ })).toBeInTheDocument()
  })

  it('is disabled on a scheduled message and absent on a sent one', async () => {
    open({ contact: message('contact', 'sent'), r1: message('r1', 'scheduled') }, {}, true, 'r1')
    expect(await screen.findByRole('button', { name: 'Régénérer avec l’IA' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Message programmé : déprogrammez-le avant de le régénérer.' })).toBeInTheDocument()
    await userEvent.click(within(screen.getByRole('tablist', { name: 'Messages et relances facultatives' })).getByRole('tab', { name: /^Contact/ }))
    expect(screen.queryByRole('button', { name: /avec l’IA/ })).toBeNull()
  })
})

describe('the humanizer in « Paramètres avancés »', () => {
  function openWithHumanizer(
    humanizer: { enabled: boolean; configured: boolean; min_score: number },
    extra: Parameters<typeof stubContactApi>[0] = {},
  ) {
    const detail = person()
    const api = stubContactApi({
      dashboard: contactDashboard(),
      details: [detail],
      messages: { [detail.id]: { contact: message('contact', 'draft') } },
      defaults: {
        from_email: 'prospection@exemple.example',
        to: ['claire@exemple.example'],
        generation_available: true,
        humanizer,
        toolbox_connected: false,
        toolbox_state: 'disabled' as const,
        automatic_sending_active: false,
        dispatch_reason: 'toolbox_disabled' as const,
        dispatch_max_lateness_minutes: 360,
        dispatch_claim_ttl_seconds: 600,
      },
      ...extra,
    })
    const settings = stubIntegrationsApi()
    renderApp(`/contact?prospect=${detail.id}`)
    return { api, settings }
  }

  async function advanced() {
    await userEvent.click(await screen.findByRole('button', { name: 'Paramètres avancés' }))
    return within(await screen.findByRole('dialog', { name: 'Paramètres avancés' }))
  }

  it('switches the check off, saves the minimal score as the server’s global setting', async () => {
    const { settings } = openWithHumanizer({ enabled: true, configured: true, min_score: 70 })
    const dialog = await advanced()
    const toggle = await waitFor(() => {
      const found = dialog.getByRole('switch', { name: 'Contrôler le score avant l’envoi' })
      expect(found).toBeEnabled()
      return found
    })
    expect(toggle).toBeChecked()
    await userEvent.click(toggle)
    await waitFor(() => {
      expect(settings.puts.at(-1)).toEqual({ version: 0, humanizer_enabled: false })
    })

    const slider = dialog.getByRole('slider', { name: 'Score minimal' })
    expect(slider).toHaveValue('70')
    fireEvent.change(slider, { target: { value: '85' } })
    fireEvent.blur(slider)
    await waitFor(() => {
      expect(settings.puts.at(-1)).toEqual({ version: 1, humanizer_min_score: 85 })
    })
  })

  it('« Vérifier maintenant » scores the text on screen and says when it is below the minimum', async () => {
    const { api } = openWithHumanizer(
      { enabled: true, configured: true, min_score: 70 },
      { humanizerCheck: { human_score: 42, verdict: 'ai', passed: false, min_score: 70 } },
    )
    const dialog = await advanced()
    await userEvent.click(dialog.getByRole('button', { name: 'Vérifier maintenant' }))
    expect(await dialog.findByText('sous le minimum (70)')).toBeInTheDocument()
    expect(dialog.getByRole('status')).toHaveTextContent('42/100')
    expect(sent(api.requests, 'POST', '/api/contact/humanizer-check')[0]?.body).toEqual({ text: 'Corps contact' })
  })

  it('says when no HumanGPT key is saved, with the link to add it', async () => {
    openWithHumanizer({ enabled: false, configured: false, min_score: 70 })
    const dialog = await advanced()
    expect(dialog.getByRole('link', { name: 'Ajouter la clé' })).toHaveAttribute('href', '/config-ai/humanizer')
    expect(dialog.getByRole('button', { name: 'Vérifier maintenant' })).toBeDisabled()
  })
})

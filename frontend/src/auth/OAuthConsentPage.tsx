import { useState } from 'react'
import { useSearchParams } from 'react-router'

import { useOAuthDecision, useOAuthRequest } from '../api/oauth'
import { settingsRefusal } from '../api/settings'
import { useElapsed } from '../lib/useElapsed'
import { Checkbox } from '../ui/fields'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import './oauth-consent.css'

// « Autoriser … à accéder à VIPER ? » (`/autoriser?demande=<id>`): where `/oauth/authorize` sends the person when a
// connector (ChatGPT, Claude…) asks for MCP access. The page sits behind the sign-in like every page: approving needs
// the person's VIPER session. `?erreur=` carries a refusal the server would not send back to an untrusted address.
export function OAuthConsentPage() {
  const [params] = useSearchParams()
  const requestId = params.get('demande')
  return <Consent key={requestId} requestId={requestId} refused={params.get('erreur')} />
}

function Consent({ requestId, refused }: { requestId: string | null; refused: string | null }) {
  const request = useOAuthRequest(refused ? null : requestId)
  const [writeRecords, setWriteRecords] = useState(false)
  const [deleteRecords, setDeleteRecords] = useState(false)
  const decision = useOAuthDecision(requestId ?? '', writeRecords, deleteRecords)
  const seconds = useElapsed(decision.isPending ? decision.submittedAt : null)
  const [leaving, setLeaving] = useState<'approve' | 'deny' | null>(null)

  const decide = (choice: 'approve' | 'deny') => {
    decision.mutate(choice, {
      onSuccess: ({ redirect }) => {
        setLeaving(choice)
        window.location.assign(redirect)
      },
    })
  }

  if (refused || !requestId) {
    return (
      <div className="oauth-consent">
        <Card title="Connexion refusée">
          <p className="oauth-consent__text">
            {refused ?? 'Aucune demande d’autorisation.'} Recommencez la connexion depuis l’application qui l’a demandée.
          </p>
        </Card>
      </div>
    )
  }
  if (request.isLoading) return <p className="oauth-consent oauth-consent__muted">Chargement de la demande…</p>
  if (request.isError || !request.data) {
    return (
      <div className="oauth-consent">
        <Card title="Demande expirée">
          <p className="oauth-consent__text">
            Cette demande d’autorisation est inconnue, expirée ou déjà traitée. Recommencez la connexion depuis
            l’application qui l’a demandée.
          </p>
        </Card>
      </div>
    )
  }

  const { client_name: name, redirect_host: host } = request.data
  return (
    <div className="oauth-consent">
      <Card title={`Autoriser « ${name} » à accéder à VIPER ?`}>
        <div className="oauth-consent__body">
          <p className="oauth-consent__text">
            <strong>{name}</strong> (retour vers <code>{host}</code>) demande à utiliser le serveur MCP de VIPER en votre
            nom. Il pourra :
          </p>
          <ul className="oauth-consent__list">
            <li>Lire les fiches et le suivi de contact</li>
            <li>Gérer les missions et soumettre des propositions à valider</li>
            <li>Rédiger des brouillons de messages</li>
          </ul>
          {request.data.may_delegate_records && (
            <fieldset className="mcp-capabilities" disabled={decision.isPending || leaving !== null}>
              <legend className="field__label">Accès facultatifs, y compris par lot</legend>
              <Checkbox label="Créer et modifier directement les fiches, coordonnées et statuts"
                hint="Les changements sont appliqués sans mission ni validation supplémentaire."
                checked={writeRecords} onChange={(event) => { setWriteRecords(event.target.checked) }} />
              <Checkbox label="Supprimer définitivement des fiches et coordonnées après confirmation"
                checked={deleteRecords} onChange={(event) => { setDeleteRecords(event.target.checked) }} />
            </fieldset>
          )}
          <p className="oauth-consent__muted">
            L’accès apparaît dans Paramètres › MCP › Accès autorisés, où vous pouvez le révoquer à tout moment.
          </p>
          {decision.isError && (
            <p className="oauth-consent__error" role="alert">
              {settingsRefusal(decision.error)?.code === 'forbidden'
                ? 'Votre rôle ne permet pas de déléguer ces droits. Décochez les accès facultatifs.'
                : 'Autorisation impossible. Vérifiez la connexion et relancez la demande depuis l’application.'}
            </p>
          )}
          {decision.isPending && <p role="status">Décision en cours… {String(seconds)} s. Veuillez patienter.</p>}
          {leaving && (
            <p className="oauth-consent__muted" role="status">
              {leaving === 'approve' ? 'Accès accordé' : 'Accès refusé'} : retour vers {name}…
            </p>
          )}
          <div className="oauth-consent__actions">
            <Button
              variant="secondary"
              disabled={decision.isPending || leaving !== null}
              onClick={() => {
                decide('deny')
              }}
            >
              Refuser
            </Button>
            <Button
              variant="primary"
              loading={decision.isPending && decision.variables === 'approve'}
              disabled={decision.isPending || leaving !== null}
              onClick={() => {
                decide('approve')
              }}
            >
              Autoriser
            </Button>
          </div>
        </div>
      </Card>
    </div>
  )
}

# VIPER

**Validation Interface for Prospecting, Execution & Revenue**

VIPER est l’outil de prospection B2B de CIRCOÉ. Il regroupe les prospects, les entreprises et les entrepôts, les messages et le suivi commercial.

## Au quotidien

- **Accueil** affiche les indicateurs de la base, les rendez-vous et l’activité constatée. Les chiffres de la semaine décrivent les actions réalisées.
- **Prospection** permet de combiner les fonctions, les secteurs, les zones géographiques, les statuts et la validité des adresses. Un code NAF ou APE peut suggérer une catégorie à confirmer. Les catégories existantes restent modifiables.
- **Envoi groupé** se trouve dans Prospection. Choisissez la quantité, vérifiez les destinataires retenus, adaptez le modèle et prévisualisez les messages. Indiquez la date et l’heure avant de valider la programmation. [Fonctionnement des sélections](doc/features/prospects-dashboard.md)
- **Contact → Suivi** recense les envois confirmés et ceux déclarés manuellement. Consultez le contenu disponible, filtrez les retours et regroupez les statistiques par jour, semaine ou mois. Les relances sont facultatives. [Suivi commercial](doc/features/contact.md)
- **Agenda** reprend les rendez-vous Calendly. Dans **Config AI → Connexions**, vérifiez les créneaux proposés et le lien de prise de rendez-vous utilisé pour les prochains messages. [Connexions](doc/features/settings-connections.md)
- **Base de données** fournit un explorateur et une console SQL en lecture seule. La suppression définitive dans les fiches demande confirmation. Si des liens ou un historique protégé empêchent la suppression, consultez [les règles de conservation](doc/features/prospecting-lifecycle.md).
- **ChatGPT** peut créer ou modifier des fiches sans mission avec les autorisations du connecteur. La suppression nécessite un droit distinct, un aperçu et une confirmation. [Droits et outils du connecteur](doc/architecture/mcp-server.md#314-direct-changes-by-interactive-connectors)

Un changement manuel entre **À contacter** et **Déjà contacté** ne programme aucun message et laisse l’historique intact. Les exclusions restent indépendantes de ce choix. Une opposition survit aux réimports. La programmation seule ne vaut pas envoi.

Pour une mise à jour, appliquez les migrations avant de redémarrer le service et ses tâches de fond. Les connecteurs déjà autorisés conservent leurs droits actuels. Pour accorder les nouveaux droits d’écriture, renouvelez le consentement dans ChatGPT.

## Stack

- `backend/` — Python 3.14, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16 (pytest, ruff, mypy)
- `frontend/` — React 19, TypeScript, Vite, React Router, TanStack Query (Vitest, Playwright, axe-core)
- `docker-compose.yml` — PostgreSQL 16 on `127.0.0.1:5442` (databases `viper`, `viper_test`, `viper_e2e`)

Details and rationale: [ADR-0001](doc/adr/0001-stack.md).

## Quick start (PowerShell, from a fresh clone)

Prerequisites: Docker Desktop, Python 3.14, Node 24, Git; free ports 5442, 8042, 5173.

```powershell
python scripts/dev.py        # EVERY time, also after each git pull
```

`scripts/dev.py` is idempotent: it starts Docker Desktop and PostgreSQL if needed, installs backend/frontend
dependencies only when `requirements*.txt` / `package-lock.json` changed, applies migrations, provisions the SQL
reader role, asks for a login account once, then starts the API (8042) and Vite (5173). `--no-start` only prepares.
The manual steps are in [`doc/process/runbook-local-dev.md`](doc/process/runbook-local-dev.md).

## Configuration (OpenAI, CIRCOE Toolbox, envoi programmé)

**Tout se règle dans l’interface : Paramètres › Connexions.** Aucun fichier `backend/.env` n’est nécessaire pour ces
réglages, et rien n’exige de redémarrer : chaque enregistrement s’applique aussitôt.

- **Rédaction IA (OpenAI)** : saisir la clé d’API et le modèle (aucun modèle imposé), puis « Tester la clé ». Lien de
  prise de rendez-vous facultatif ; adresse de l’API, délai et nouvelles tentatives dans « Paramètres avancés ».
- **Expéditeur** : l’adresse « De » préremplie dans les nouveaux messages.
- **CIRCOE Toolbox** : un clic sur **« Se connecter à CIRCOE Toolbox »** (le jeton Infomaniak se saisit chez la
  Toolbox, pas dans VIPER). L’adresse du serveur Toolbox est connue de VIPER et l’adresse de retour est celle de la
  page ; les deux restent modifiables dans « Paramètres avancés ». « Se déconnecter… » efface l’accès et désactive
  l’intégration.
- **Envoi programmé** : désactivé par défaut ; choisir une fréquence une fois un premier envoi vérifié. Une liste
  d’adresses autorisées limite les destinataires pendant les essais.

La clé OpenAI n’est jamais renvoyée au navigateur (seuls ses 4 derniers caractères sont affichés). Ces réglages sont
conservés côté serveur dans un fichier privé, hors base et hors dépôt (`~/.viper/runtime-settings.json`) — **la clé y
est en clair**, et toute personne connectée à VIPER peut la remplacer : choix accepté pour ce pilote interne
(décision Humaine du 2026-10-01), le processus de gestion des secrets sera revu.

Pour les tests, l’E2E et les déploiements automatisés, les variables `VIPER_*` de
[`backend/.env.example`](backend/.env.example) restent possibles comme valeurs par défaut : une valeur saisie dans
l’interface les remplace, « Rétablir la valeur par défaut » y revient. Mise en service et premier envoi réel :
[runbook-production](doc/process/runbook-production.md).

## Quality gates

All quality gates: `python scripts/verify.py` (add `--e2e` for Playwright; run `npx playwright install chromium`
once in `frontend/`). Full guide, ports for parallel checkouts and troubleshooting:
[runbook-local-dev](doc/process/runbook-local-dev.md). Deployment requirements (no host chosen yet):
[runbook-production](doc/process/runbook-production.md).

## Documentation

Living documentation lives in [`doc/`](doc/README.md): product decisions and open questions, architecture,
feature specifications, ADRs and process. Start with the
[final implementation report](doc/process/final-implementation-report.md) for the state of V1.

## Confidentialité

Ce dépôt est **public**. Aucune donnée réelle de contact ne doit y être commitée : `tasks/**/sources/` et tous les
tableurs/CSV sont ignorés par git, et `scripts/check_private_data.py` (exécuté en CI) échoue si l’un d’eux est
suivi. Seules les fixtures synthétiques (`backend|frontend/tests/fixtures/synthetic/`) sont autorisées.

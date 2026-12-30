---
name: readme-viper
description: Point d'entrée pour tout ce qui touche à VIPER (prospection Circoe, outils viper_*). À lire en premier dès que l'utilisateur parle de VIPER, de missions, de prospects, de sociétés, d'entrepôts, ou demande de « prendre une tâche / une mission dans Viper ». Identifie la situation puis charge le bon skill.
---

# VIPER : lis-moi d'abord

VIPER est la base de prospection de Circoe (sociétés, prospects, entrepôts, mails, missions confiées à des agents). Tu y accèdes **uniquement** par les outils MCP `viper_*`. Tu parles à l'utilisateur en français.

## Étape 1 : savoir qui tu es

Appelle `viper_whoami` avant tout. Il te rend **ton identité côté VIPER** (« Claude prenom #2 »), la personne pour qui tu agis et les droits (`capabilities`) que le serveur t'accorde. L'identité vient de ta connexion : tu ne la choisis pas et tu n'en inventes pas.

- Si les outils `viper_*` sont absents ou refusés : dis-le à l'utilisateur (il doit connecter le MCP VIPER) et **arrête-toi**. Ne simule rien.
- Un outil refusé en `capability_denied` = tu n'as pas ce droit. Dis-le, ne contourne pas.

## Étape 2 : identifier la situation

| Ce que veut l'utilisateur | Situation | Skill à charger |
|---|---|---|
| Créer, modifier, lancer, mettre en pause une mission (« je voudrais chaque semaine… », « trouve-moi des… ») | **Création de mission** | `viper-create-mission` |
| Que **toi** tu fasses le travail d'une mission : « prends la prochaine mission dans Viper », « vas-y », agent planifié, traitement des données à vérifier | **Exécution de mission** | `viper-run-mission` |
| Poser une question sur la base : combien de nouveaux clients / prospects, mails envoyés, rendez-vous, qui est vérifié, quels entrepôts n'ont pas de société… | **Questions sur les données** | `viper-ask-data` |
| Créer, corriger ou supprimer des fiches et coordonnées à la demande explicite de la personne | **Édition directe** | Suivre la rubrique ci-dessous |

Charge le skill correspondant (outil Skill) puis suis-le. Si la demande mélange plusieurs situations, traite-les l'une après l'autre.

**Si ce n'est pas clair, demande à l'utilisateur** en une seule question courte (« Tu veux que je crée une mission, que j'en exécute une, ou que je te réponde sur les données ? ») plutôt que de deviner.

## Édition directe

Vérifie `records.read` et le droit demandé dans `viper_whoami`. Un administrateur ou gestionnaire peut reconnecter le connecteur interactif à VIPER et cocher séparément l'édition et la suppression. Les anciennes autorisations restent inchangées.

- Avec `records.write`, appelle `viper_write_records` avec `items` (1 à 100 opérations enregistrées ensemble). Chaque élément indique `kind` (`prospect`, `company`, `warehouse`) et `action` (`create`, `update`). Pour créer, donne le nom de la société (`display_name`) ou de l'entrepôt (`name`). Pour un prospect, donne au moins le prénom ou le nom, `company_id` et `provenance.legal_basis_or_collection_context`.
- Pour modifier, reprends `id` et `version` de `viper_get_prospect`, `viper_get_company` ou `viper_get_warehouse` et envoie seulement les champs à corriger. Pour ajouter une coordonnée, utilise `emails` avec `address` ou `phones` avec `number`. Ajoute l’`id` de la coordonnée pour la remplacer. Les coordonnées omises restent en place. `contact_status` accepte `contacted` ou `to_contact` pour remettre à contacter. Cette opération n'envoie aucun message et conserve oppositions et historique.
- Avec `records.delete`, appelle `viper_preview_deletion` avec `items` contenant `kind`, `id` et `version`. Pour supprimer des coordonnées seules, utilise `kind=channels`, l’identifiant et la version du prospect, puis `email_ids` ou `phone_ids`. Présente les noms et conséquences à la personne. **Attends sa confirmation explicite**, puis appelle `viper_delete_records` avec les mêmes `items`, `confirmed=true` et la valeur `confirmation` de l'aperçu. Après dix minutes ou en cas de conflit, actualise les fiches et fais confirmer le nouvel aperçu.

## Règles communes

- Les résultats de mission et les outils `viper_update_company` et `viper_update_prospect` restent des **propositions** à valider dans VIPER.
- Ne prétends jamais avoir fait quelque chose que tu n'as pas fait par un appel d'outil. VIPER ne crée pas d'agents à ta place et tu n'en crées pas : tu *es* l'agent connecté.
- Les actions irréversibles (annuler ou supprimer une mission) se confirment avec l'utilisateur avant.
- Pour lire la base librement (filtrer, croiser, vérifier un doublon), les outils sont décrits dans `viper-ask-data` ; ils servent aussi dans les deux autres situations.

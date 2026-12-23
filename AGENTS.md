# NestBoard — API Python

## Règles à chaque session

- Répondre en français. Si le dossier parent est l’espace HomeIntranet et contient un AGENTS.md, le lire aussi. Les demandes explicites de l’utilisateur priment sur ces conventions.
- NestBoard tourne déjà sur un VPS Docker avec des données réelles. Préserver les parcours existants, les données et la compatibilité entre versions. Aucun accès au VPS, déploiement, changement de secrets ou manipulation de production sans demande explicite. Ne jamais exposer de secrets, de certificats privés ni le contenu des fichiers .env.
- Avant toute modification, exécuter `git status -sb`, `git branch --show-current` et `git log -5 --oneline` dans chaque dépôt concerné. Préserver les changements locaux. Vérifier la branche et sa base, même après une interruption. Le frigo a été commencé sur `features/4-fridge-integration` dans les deux dépôts. Vérifier son état actuel avant de la réutiliser.
- `main` correspond à la production, `dev` à l’intégration. Travailler sur une branche dédiée issue de `dev` pour les fonctionnalités et corrections ordinaires, de `main` pour les correctifs urgents de production. Aucun développement direct sur main ou dev sauf demande explicite. Aucun commit, push ou merge sans demande explicite. Pas de force push, de nettoyage destructif ni d’écrasement du travail local.
- Vérifier les hypothèses du code existant. Reproduire les problèmes quand c’est possible, limiter les changements au besoin, ajouter des tests de régression adaptés et distinguer les défauts préexistants. Signaler les risques connexes sans élargir silencieusement le chantier.
- Avant de lancer un service ou un test connecté, vérifier la cible effective et isoler les données de développement. Ne jamais réinitialiser une base ni supprimer un volume Docker pour débloquer un test.
- Terminer par une revue du diff et du statut Git. Résumer les fichiers touchés, les vérifications, leurs résultats, les limites, les risques et les éventuelles étapes de déploiement.

## Architecture et sécurité

- FastAPI, Pydantic, SQLAlchemy, PostgreSQL, Alembic. Utiliser l’environnement virtuel du projet et vérifier requirements.txt. Consulter `main.py`, `database.py`, `models.py`, `auth.py` et les routeurs concernés dans `shopping/` ou `fridge/`. Conserver les contrats utilisés par les clients déjà déployés.
- Vérifier l’utilisateur authentifié et les permissions à chaque opération. Pour les données du foyer, limiter les requêtes à sa maison, vérifier aussi les identifiants liés, les ressources d’origine et de destination et chaque entrée d’un lot. Distinguer les données partagées du catalogue de celles du foyer. Tester avec deux maisons et plusieurs membres.
- Ne jamais faire confiance aux identifiants, quantités, prix ou statuts transmis par le client. Valider les invariants côté serveur et utiliser des contraintes SQL adaptées. Pour une modification partielle, distinguer champ omis et null explicite via `model_dump(exclude_unset=True)`. Ne pas journaliser tokens, mots de passe, chaînes de connexion ou données personnelles inutiles.
- Isoler la logique métier partagée dans des fonctions ou services ciblés. Garder une limite de transaction claire, éviter les commits dans les boucles et vérifier les helpers appelés. Prévenir les mises à jour concurrentes perdues. Surveiller les requêtes SQL répétées par article.

## Base et démarrage

- Vérifier la cible effective de l’application, des tests, d’Alembic et de Docker avant toute exécution connectée. Ne pas se fier au seul nom du fichier de configuration. Le script `entrypoint.sh` attend PostgreSQL, **exécute automatiquement `alembic upgrade head`**, puis lance Uvicorn. Lire aussi les hooks de démarrage de main.py avant de lancer le serveur.
- Ne jamais réécrire une migration déjà appliquée en production. Créer une nouvelle révision, contrôler son parent, les éventuelles branches Alembic et le SQL produit. Examiner toute opération générée. Préférer un ajout compatible, un remplissage vérifié puis un durcissement des contraintes.
- Tester sur PostgreSQL isolé, depuis une base vide puis depuis la révision précédente avec données fictives représentatives. Vérifier la conservation des données. Documenter sauvegarde, restauration et limites du downgrade. Aucune opération destructive sans analyse et accord explicite. Une ancienne image Docker ne restaure pas le schéma.
- Sous PowerShell, utiliser `.\.venv\Scripts\python.exe` si disponible. Vérifier la présence de pytest et de tests avant `python -m pytest` dans le venv. Lire `alembic/env.py` et la configuration avant les commandes Alembic. Ne pas confondre vérification syntaxique, tests API et validation des migrations.

## Scénarios de régression prioritaires

- Préserver les listes en préparation, en cours et terminées, le calcul des prix, l’historique, le versionnement et la synchronisation. Les statuts d’article sont distincts du statut de liste.
- Pour le frigo, vérifier `shopping/shopping_list_view.py`, `fridge/fridges.py`, `fridge/fridge_items.py` et `fridge/fridge_items_view.py`. Les points suivants sont des objectifs à tester, certains manquaient lors de la reprise initiale.
- Importer uniquement les lignes réellement achetées (`found`) et destinées au frigo (`fridge_product`) d’une liste terminée du foyer. Identifier la liste précise, utiliser closed_at pour la dernière clôture. Ne pas confondre un produit du catalogue, un article acheté et un lot stocké.
- Vérifier import partiel, répétition, double validation simultanée et échec en milieu de lot. Les quantités importées cumulées ne doivent pas dépasser l’achat, même après consommation. Associer l’import à la ligne d’achat et valider tout le lot dans une transaction.
- Tester les quantités strictement positives des lots actifs, le stock insuffisant, la conservation des dates et commentaires, deux lots de dates différentes, les transferts entre foyers refusés et la suppression d’un frigo non vide. Préserver la distinction entre nombre de lots, références et unités.

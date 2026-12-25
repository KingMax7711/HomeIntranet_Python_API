# Web Push dans NestBoard

## Configuration

Le service est désactivé si `WEB_PUSH_ENABLED` est absent ou différent de `true`.
Les notifications internes continuent de fonctionner indépendamment. Le test manuel est
disponible dans Paramètres → Notifications. Le traitement de la file est actif lorsque
le push est configuré. Les envois automatiques nécessitent un appareil abonné et
une préférence push activée pour chaque événement dans Paramètres → Notifications.

Créer une seule fois un fichier par environnement, hors du dépôt et du contexte Docker,
dans un dossier privé accessible uniquement au compte du service. Exemple sous Linux :

```sh
python generate_push_keys.py /chemin/prive/nestboard-push.json
```

Le générateur refuse d’écraser un fichier existant. En production, monter ce fichier
en lecture seule dans le conteneur backend, par exemple sous /run/secrets/nestboard-push.json.
Configurer les variables au démarrage du conteneur. Remplacer le contact par une adresse
réelle ou une URL HTTPS de contact avant activation.

```dotenv
WEB_PUSH_ENABLED=false
WEB_PUSH_KEYS_FILE=/run/secrets/nestboard-push.json
VAPID_SUBJECT=mailto:contact@example.org
```

En développement Windows, le chemin prévu est
`%LOCALAPPDATA%\NestBoard\Secrets\web-push-development.json`.
Utiliser le chemin absolu développé dans la configuration. Ne jamais copier ce fichier sur le VPS.
Sauvegarder séparément le fichier de clés et la base. Perdre la clé de chiffrement rend
les abonnements illisibles. Changer de clé VAPID impose de réabonner les navigateurs.
Seule la clé publique VAPID peut être communiquée au navigateur.

## Déploiement Docker sur le VPS

1. Vérifier la sauvegarde et la restauration décrites en fin de document. Conserver
   les tags des images précédentes. Vérifier que Compose injecte la configuration
   API au démarrage (`env_file` ou `environment`). Les fichiers .env du backend
   sont exclus du build. Vérifier notamment SECRET_KEY, les variables POSTGRES_*,
   FRONTEND_ORIGINS et DEFAULT_ADMIN_PASSWORD. Ne jamais utiliser les valeurs de
   secours pour initialiser une production. Côté frontend, .env.production
   doit contenir uniquement des valeurs publiques, notamment VITE_API_URL.
2. Construire les deux images et déployer avec WEB_PUSH_ENABLED=false.
   Vérifier les migrations, la connexion et les notifications internes.
3. Créer les clés de production une seule fois. Avec une image déjà construite,
   depuis le dossier Compose, adapter le service et le chemin au VPS.

   ```sh
   install -d -m 700 /etc/nestboard/secrets
   docker compose run --rm --no-deps -v /etc/nestboard/secrets:/keys backend python generate_push_keys.py /keys/nestboard-push.json
   ```

4. Ajouter ce fragment au service existant en conservant ses autres réglages.
   Remplacer le contact par une adresse réelle. Ne pas dupliquer ces variables
   dans environment et env_file, environment a priorité.

   ```yaml
   services:
     backend:
       stop_grace_period: 45s
       environment:
         WEB_PUSH_ENABLED: "true"
         WEB_PUSH_KEYS_FILE: /run/secrets/nestboard-push.json
         VAPID_SUBJECT: mailto:contact@example.org
       volumes:
         - /etc/nestboard/secrets/nestboard-push.json:/run/secrets/nestboard-push.json:ro
   ```

5. Valider avec `docker compose config --quiet`, puis recréer le backend.
   Le worker tourne avec FastAPI. Aucun port supplémentaire. Autoriser les
   connexions HTTPS sortantes vers les fournisseurs. Vérifier que le proxy sert
   /sw.js en JavaScript sans cache prolongé et /manifest.webmanifest sur le
   domaine HTTPS du frontend. Ne pas mettre en cache les réponses API privées.
6. Sur un compte pilote, vérifier le test manuel, puis un événement de courses
   initié par un autre membre. Contrôler le clic, le masquage et la déconnexion.
   Vérifier le point frigo et le filtre des lots au prochain horaire.
   Pour suspendre les envois, remettre WEB_PUSH_ENABLED=false et recréer le
   backend. Les messages déjà acceptés peuvent encore être livrés et les tâches
   non expirées peuvent repartir à la réactivation.

## Intégration

Toutes les routes sous `/notifications/push` exigent une session authentifiée.
`GET /config` expose la disponibilité et la clé publique. `GET /subscriptions`
liste les appareils du compte. `POST /subscriptions` enregistre l’appareil et
`DELETE /subscriptions/{id}` le retire. `POST /current` et `POST /test` reçoivent
l’abonnement du navigateur. Le test est limité à un envoi par compte toutes les
30 secondes par processus. Il expire au bout de 120 secondes.

- Fournir l’identité issue de la session authentifiée aux opérations d’abonnement.
  L’appelant gère le consentement, la transaction et les limites de fréquence.
- Revalider avant chaque envoi le foyer, les préférences, la validité de l’appareil,
  la date limite et le statut de la notification. Traiter la déconnexion et le changement de compte.
- Exécuter le transport synchrone hors transaction et hors de la boucle asyncio.
  Les origines admises sont celles de Google FCM, Apple Web Push et Mozilla Autopush.
  Les redirections sont refusées. Le masquage est désactivé à la création du compte.
  Les comptes existants sans réglages conservent le masquage. Quand il est
  désactivé, le push chiffré contient le type, le titre (72 caractères)
  et un extrait (180 caractères). Prénoms et produits peuvent alors apparaître
  sur l’écran verrouillé. Le masquage ne concerne pas la bannière interne.
- Le push contient un identifiant de livraison qui permet de remplacer un doublon
  et de retrouver la destination après authentification. Le serveur vérifie le
  destinataire, le foyer, le statut, la visibilité et la limite de 90 jours.
  Le navigateur choisit une route locale connue ou revient à l’historique.
  Aucun lien libre ni identifiant de lot ne figure dans le push.
- Une réponse `accepted` indique l’acceptation par le fournisseur. En cas de `gone`,
  révoquer l’abonnement concerné. Sur `retry`, respecter le délai éventuel en secondes
  et la date d’expiration. Ne jamais journaliser l’abonnement, le corps de la réponse
  du fournisseur, les paramètres SQL sensibles ou les clés.

## Événements du foyer

La publication exclut l’auteur et respecte la liste de destinataires de l’événement.
Les choix de la cloche et du push sont indépendants. Une notification réservée au
push ne figure pas dans l’historique de la cloche. Les heures silencieuses ne
reportent pas les alertes au lendemain.

| Événement | Durée maximale |
| --- | --- |
| Arrivée ou départ d’un membre | 6 h |
| Création d’une liste | 1 h |
| Début des courses | 15 min |
| Fin des courses | 2 h |
| Franchissement du seuil de stock | 1 h |
| Point frigo quotidien | 4 h |

Une transition de liste périmée est écartée au moment de la réservation.
Annuler un mouvement de stock annule l’envoi correspondant encore en file.
Un message déjà transmis au fournisseur ne peut plus être rappelé.
Le point frigo regroupe les lots sélectionnés une fois par canal, à l’heure du compte.
Le texte rassemble les lots de même nom et date sur quatre lignes logiques au plus.
Les filtres conservent tous les lots. Si les alertes de date dépassée sont désactivées
avant l’envoi d’un point mixte, la file annule ce point pour éviter de les divulguer.
Quand les deux sélections sont identiques, la lecture du récapitulatif interne
avant réservation du push supprime également l’envoi.

## File et cycle de vie FastAPI

Le producteur appelle `push_queue.enqueue(db, notification_id=..., user_ids=..., ttl=...)`
dans la même transaction que la notification. Il doit fournir les destinataires autorisés
par l’événement, y compris les personnes qui ont uniquement choisi le canal push.
Le délai de validité est exprimé en secondes depuis la création, entre 1 et 86 400.
Le test manuel reste direct et ne crée aucune ligne dans la file.

Chaque processus FastAPI démarre une tâche indépendante du point frigo. Elle attend cinq
secondes entre deux lectures à vide et termine l’envoi courant à l’arrêt. À chaque prise
en charge, PostgreSQL réserve une ligne disponible avec `FOR UPDATE SKIP LOCKED`.
Un seul envoi par couple notification et abonnement est enregistré. Un arrêt brutal
libère la réservation après 90 secondes. Une réponse d’une ancienne tentative est ignorée.
Un doublon reste possible si le fournisseur accepte un envoi juste avant une panne qui
empêche d’en enregistrer le résultat.

La file ignore les événements pendant les heures silencieuses (Europe/Paris), puis
revérifie les préférences, le foyer, la lecture, le masquage et l’appareil au départ.
Une alerte devenue inéligible est annulée. Les erreurs temporaires autorisent au plus
quatre tentatives avec des pauses de 30 secondes, 2 minutes et 10 minutes, allongées
si le fournisseur indique un délai supérieur. Une reprise hors délai est abandonnée.
Les réponses 404/410 désactivent l’abonnement concerné s’il n’a pas été renouvelé.
Les envois sont supprimés par cascade avec leur notification ou leur abonnement.

Pour les tests multi-connexions, activer `TEST_PUSH_QUEUE_LOCAL=1` uniquement sur
PostgreSQL local isolé. Les tests créent et retirent leur propre schéma temporaire
et simulent les fournisseurs.

## Migration et sauvegardes

La révision autogénérée `f1d94245db26` succède à `2e1729ea4bcf`.
Avant déploiement, vérifier la cible, faire un dump PostgreSQL au format personnalisé
avec `pg_dump -Fc`, puis tester `pg_restore --exit-on-error --no-owner --no-acl`
sur une base vide isolée. Vérifier la révision, les données et les droits attendus.
L’entrypoint Docker applique `alembic upgrade head`. Contrôler ensuite
`alembic current` et `alembic check`.

En cas de problème, désactiver le push en priorité. Une ancienne image ne restaure
pas le schéma. Un downgrade vers `2e1729ea4bcf` supprime les quatre tables push et
leur contenu. Ne le réaliser qu’après sauvegarde et accord explicite. Pour restaurer
des données, valider la copie restaurée et les clés associées avant toute bascule.

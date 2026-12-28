# NestBoard · API

**FastAPI · SQLAlchemy · Alembic · PostgreSQL 17 · Python 3.12/3.13**

L’API gère les comptes, les maisons, les catalogues, les courses, les frigos et les notifications de NestBoard. Elle conserve aussi la progression personnelle dans la découverte des versions. L’interface React produit les documents PDF et traite le texte collé depuis les listes de courses.

[Guide du foyer](https://github.com/KingMax7711/HomeIntranet_React_App/blob/dev/docs/guide-utilisateur.md) · [Frontend](https://github.com/KingMax7711/HomeIntranet_React_App/tree/dev) · [Référence des routes](docs/api.md) · [Web Push](docs/web-push.md) · [Déploiement et restauration](DEPLOYMENT.md)

## Démarrer en local

Les commandes PowerShell suivantes partent de la racine du dépôt backend. Elles visent une **nouvelle installation locale**. Si tu as déjà des comptes et des listes, conserve ton environnement, contrôle la cible et lis la section [Migrations](#migrations) avant toute mise à niveau.

### 1. Installer Python et PostgreSQL

Prépare Python 3.12 ou 3.13, PostgreSQL 17 et éventuellement pgAdmin. Dans PostgreSQL, crée un rôle local de connexion dédié, sans droits de superutilisateur, et une base vide appartenant à ce rôle. L’exemple utilise `nestboard_dev` pour les deux. Le rôle doit pouvoir créer les objets du schéma de cette base. pgAdmin sert à administrer le serveur PostgreSQL.

```powershell
py -3.13 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements-test.txt
if (!(Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
```

Adapte le sélecteur `-3.13` si tu utilises Python 3.12. Le fichier [requirements-test.txt](requirements-test.txt) inclut les [dépendances de l’application](requirements.txt) et le client HTTP de test. Redéfinis `$py` à chaque nouveau terminal.

**Environnement existant et changement de branche.** Arrête Uvicorn avant de mettre à jour les paquets. Avec le Python du venv, exécute `& $py -m pip install -r requirements-test.txt`, puis `& $py -m pip check`. Le backend 1.2.0 utilise `PyJWT` pour les jetons HS256. Si tu reviens sur une branche utilisant `python-jose`, réinstalle les dépendances de cette branche avant de relancer le serveur. Conserve la même `SECRET_KEY`. Les jetons déjà typés restent compatibles, ceux de la 1.1.3 nécessitent une reconnexion.

### 2. Configurer le fichier local

Copie [.env.example](.env.example) comme indiqué ci-dessus puis complète les trois valeurs vides **avant le premier démarrage**. Utilise des valeurs différentes pour la base, la signature des jetons et le premier compte. Génère-les dans un gestionnaire de mots de passe et garde-les hors de Git.

| Variables | Usage |
| --- | --- |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB` | Instance et base cibles. En local, `127.0.0.1` et `5432` si ton installation utilise le port standard. |
| `POSTGRES_USER`, `POSTGRES_PASSWORD` | Rôle et mot de passe PostgreSQL. [database.py](database.py) construit une URL par interpolation. Pour une nouvelle base locale, choisis un identifiant simple et un mot de passe aléatoire long composé de lettres, chiffres, `_` et `-` pour éviter les caractères réservés des URL et de la configuration Alembic. |
| `SECRET_KEY` | Obligatoire à chaque démarrage. Conserve la valeur exacte déjà utilisée pour signer les jetons. Utilise par exemple 32 octets aléatoires encodés en hexadécimal. |
| `DEFAULT_ADMIN_PASSWORD` | Obligatoire uniquement si la table `users` est vide. Aucune valeur de secours. Les mots de passe existants restent inchangés. |
| `APP_RELEASE_STATUS`, `APP_VERSION` | `dev` pour le développement local. Pour une livraison, utiliser `prod` et le numéro exact des notes publiées. |
| `API_ROOT_PATH` | Vide en accès direct. Le déploiement derrière le reverse proxy NestBoard utilise `/api`. |
| `FRONTEND_ORIGINS` | Origines exactes autorisées, séparées par des virgules, sans chemin ni barre finale. Inclure le protocole et le port. |
| `COOKIE_SECURE`, `COOKIE_SAMESITE` | L’exemple conserve HTTPS et `lax` pour le même hôte local. Garder les deux services sur le même nom d’hôte. |
| `DB_BOOTSTRAP` | Conserver `false`. L’activation appelle `create_all` à l’import de l’application et ne remplace pas l’historique Alembic. |
| `APP_LOG_DIR` | Facultatif. Dossier privé accessible en écriture au processus si le chemin standard ne convient pas. |
| `WEB_PUSH_ENABLED`, `WEB_PUSH_KEYS_FILE`, `VAPID_SUBJECT` | Push facultatif, fichier privé de clés VAPID et contact. Voir [Web Push](docs/web-push.md). |

Les variables déjà définies dans le terminal peuvent prendre le dessus sur `.env`. Contrôle les valeurs effectives avec cette commande qui n’imprime aucun secret.

```powershell
& $py -c "from database import engine; import os; u=engine.url; print(u.host, u.port, u.database, os.getenv('APP_RELEASE_STATUS')); assert all(os.getenv(k,'').strip() for k in ('POSTGRES_PASSWORD','SECRET_KEY')), 'Configuration incomplete'"
```

Arrête-toi si la commande échoue ou si l’hôte, la base ou le statut ne correspondent pas au développement local attendu.

Les valeurs absentes, vides ou composées uniquement d’espaces sont refusées. Pour vérifier uniquement la présence de la clé sans connexion à PostgreSQL, lance `& $py -m startup_config`. Ce contrôle ne compare pas la clé à celle de la version précédente.

### 3. Initialiser une base locale vide

Exécute les commandes une par une. En cas d’erreur, examine la cause avant de poursuivre.

```powershell
& $py -c "from dotenv import load_dotenv; load_dotenv(); from startup_config import require_setting; require_setting('DEFAULT_ADMIN_PASSWORD')"
& $py -m alembic heads
& $py -m alembic current
& $py -m alembic upgrade head
& $py -m alembic current
& $py -m alembic check
```

Sur une base vierge, `current` peut initialement ne donner aucune révision. Après la mise à niveau, la révision courante doit correspondre à la tête du dépôt. `check` recherche les différences de schéma qu’Alembic voudrait générer.

### 4. Lancer l’API en HTTPS

Le [guide frontend](https://github.com/KingMax7711/HomeIntranet_React_App/blob/dev/README.md) décrit le dossier partagé `../certs`. Le certificat doit couvrir le nom utilisé par le navigateur.

```powershell
& $py -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload --ssl-keyfile ../certs/dev-key.pem --ssl-certfile ../certs/dev-cert.pem
```

- Ouvre **https://localhost:8000/health**. Les deux champs `status` et `db_health` doivent valoir `ok`. `/ping` vérifie la réponse du service. `/docs` et `/openapi.json` décrivent les contrats de cette instance.
- Démarre ensuite le frontend sur **https://localhost:5173**. Pour un téléphone, utilise l’adresse LAN du PC dans `--host`, l’URL de l’API, les origines autorisées et le certificat.
- Au démarrage, [main.py](main.py) crée le compte `admin@admin.com` avec le privilège `owner` uniquement si la table des utilisateurs est vide. Modifie son mot de passe dans les paramètres. Changer la variable d’environnement ensuite n’actualise pas le compte existant. Utilise des comptes ordinaires pour tester les parcours du foyer.

**Un démarrage a des effets sur les données.** Le cycle de vie FastAPI lance aussi le planificateur et le traitement de la file push selon la configuration. Le point frigo peut rattraper une échéance passée et l’entretien supprime les anciennes notifications après 90 jours. Contrôle la cible avant même un essai rapide.

## Organisation de l’application

| Domaine | Points d’entrée et règles à préserver |
| --- | --- |
| Session et compte | [auth.py](auth.py), [users.py](users.py) et [admin.py](admin.py). Jeton d’accès Bearer de 15 minutes et renouvellement par cookie HttpOnly de 30 jours. Les routes d’administration exigent le privilège `owner`. |
| Maison et catalogue | [shopping](shopping). La maison du compte borne les magasins, les catégories, les produits et les récurrences. Une même catégorie, y compris l’absence de catégorie, ne doit pas recevoir deux produits homonymes dans la même maison. |
| Courses | [Listes](shopping/shopping_list.py), [articles](shopping/shopping_list_items.py), [vues](shopping/shopping_list_view.py) et [historique](shopping/shopping_list_history.py). La préparation, les courses en magasin et la fin de liste sont partagées. |
| Frigo | [fridge](fridge). Les lots conservent leurs propres dates, quantités et états. Les sorties distinguent consommation et perte. Le rangement et les suggestions de rachat nécessitent confirmation. |
| Notifications | [API interne](notifications.py), [planificateur](notification_scheduler.py), [file push](push_queue.py) et [envoi](push_service.py). Un horaire personnel en heure de Paris, des préférences par événement et des abonnements par appareil. |
| Nouveautés | [release_discovery.py](release_discovery.py). La progression appartient à l’utilisateur et à la version. L’aperçu est réservé au développement. |
| Infrastructure | [Modèles](models.py), [connexion](database.py), [erreurs](api_errors.py) et [journaux](log.py). Ne pas transmettre de données de session ou de journal brut dans une issue. |

Pour retrouver une opération, consulte la [référence par domaine](docs/api.md). Les vues synchronisées exploitent les ETag. Une réponse `304` permet au client de conserver son dernier état pour la même session et la même ressource.

## Migrations

**Base existante.** Vérifie la cible, la révision et les sauvegardes. Avant toute migration sur des données utiles, fais une sauvegarde et vérifie la restauration sur une base distincte. Le [guide de déploiement](DEPLOYMENT.md) décrit la répétition et la procédure de retour arrière. N’utilise ni une suppression de volume ni un changement artificiel de révision pour contourner une erreur.

La migration du catalogue commun choisit automatiquement l’unique maison si elle existe. Si la destination est ambiguë, la [révision de rattachement](alembic/versions/4396a5b6c650_catalogue_assign_existing.py) demande une décision explicite via `-x catalog_house_id=ID`. Vérifie les références des listes, des récurrences et des frigos avant de choisir. Des usages dans plusieurs foyers imposent une analyse distincte. Ne reporte jamais un identifiant local sur une autre installation.

**Évolution du schéma.** Pars d’une base de développement à jour, modifie [models.py](models.py) puis génère la révision depuis le dépôt sur une branche dédiée.

```powershell
& $py -m alembic revision --autogenerate -m "description du changement"
```

Relis les opérations générées dans les deux sens, notamment les suppressions, contraintes, index et valeurs par défaut. Isole les transformations de données qui ne peuvent pas être déduites des modèles. Répète la migration sur une copie isolée puis contrôle `current` et `check`. En production, applique les révisions relues et versionnées. Ne génère aucune révision sur le serveur.

## Tests

La découverte de tests utilise PostgreSQL **même sans les options supplémentaires**. [test_release_discovery.py](tests/test_release_discovery.py) ouvre une connexion locale et crée des tables temporaires. Prévois une base locale dédiée aux tests, joignable sur la boucle locale, avec les droits nécessaires aux objets temporaires et aux schémas de test. Garde les données personnelles et la production hors de cette exécution.

Dans un **terminal PowerShell distinct**, sur une installation de développement vérifiée, vise la base de test préalablement créée. L’exemple réutilise le rôle local si celui-ci possède aussi la base de test.

```powershell
$py = ".\.venv\Scripts\python.exe"
$env:POSTGRES_HOST = "127.0.0.1"
$env:POSTGRES_DB = "nestboard_test"
$env:WEB_PUSH_ENABLED = "false"
& $py -c "from database import engine; import os; u=engine.url; print(u.host,u.port,u.database); assert u.host=='127.0.0.1' and u.database=='nestboard_test' and os.getenv('APP_RELEASE_STATUS')=='dev'"
if ($LASTEXITCODE -ne 0) { throw "Cible de test incorrecte" }
& $py -m unittest discover -s tests
```

Pour inclure les tests optionnels du catalogue, des notifications, de la file push et des sessions, reste dans le même terminal de test. [Les tests de session](tests/test_auth_sessions.py) utilisent les routes FastAPI avec des comptes fictifs, des tables temporaires et une clé de signature éphémère. Pour les exécuter seuls, active `TEST_AUTH_LOCAL` puis lance `& $py -m unittest discover -s tests -p test_auth_sessions.py`.

```powershell
$env:TEST_AUTH_LOCAL = "1"
$env:TEST_NOTIFICATIONS_LOCAL = "1"
$env:TEST_PUSH_QUEUE_LOCAL = "1"
& $py -m unittest discover -s tests
```

Ferme ce terminal après les tests afin de ne pas réutiliser ses variables pour le serveur. Vérifie le nombre de tests ignorés ainsi que les échecs.

## Notifications et déploiement

Les notifications internes sont disponibles avec `WEB_PUSH_ENABLED=false`. Pour tester les envois, prépare une paire VAPID de développement hors du dépôt, un contact et un abonnement de test avec le [guide Web Push](docs/web-push.md). Conserve une paire stable par environnement. La clé privée reste côté API. Le planificateur et le traitement des envois s’exécutent dans FastAPI.

Le [dockerfile](dockerfile) utilise Python 3.12. L’[entrée du conteneur](entrypoint.sh) attend le port PostgreSQL, exécute `alembic upgrade head` puis démarre Uvicorn sur le port 8000. **Relancer le conteneur peut donc faire évoluer le schéma.** Le fichier Compose local et celui du serveur ont des usages distincts. Pour une livraison coordonnée des deux dépôts, suivre [DEPLOYMENT.md](DEPLOYMENT.md).

## Contribuer

Vérifie la branche et les modifications locales. Pars de `dev` sur une branche dédiée et propose une PR vers `dev`. La branche `main` correspond à la production. Teste les droits entre deux maisons, le comportement de la session et la compatibilité avec les clients existants pour chaque évolution concernée.

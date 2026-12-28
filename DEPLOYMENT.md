# NestBoard — Déploiement sur nestboard.fr

Ce guide concerne le VPS Hostinger Ubuntu 24.04, en session Bash root. Il décrit le passage de la 1.1.3 à la 1.2.0, avec le frigo, les notifications, le catalogue par maison et les nouvelles sessions. Pour les livraisons suivantes, voir [Mises à jour courantes](#mises-à-jour-courantes).

**Fenêtre de maintenance** — Construire et répéter la migration pendant que le site reste disponible. Annoncer la coupure avant l’étape 6. Garder les utilisateurs hors de l’application jusqu’à validation. En cas d’erreur, arrêter la procédure au premier contrôle en échec. [Retour arrière](#retour-arrière).

## Avant de fusionner la 1.2.0

Sur les deux branches de préparation, comparer le contenu avec la dernière référence distante de `main`. Les deux candidats doivent être validés ensemble. Dans le dépôt frontend, suivre la procédure de `app/releases/README.md` et lancer le contrôle `NESTBOARD_RELEASE=1.2.0` sur la fiche « Des courses au frigo » du 28 décembre 2026. Si la date change, corriger la fiche avant la fusion. Le build de production exclut le brouillon `next.ts`.

Dans chaque dépôt, ouvrir d’abord une PR de `release/1.2.0` vers `dev`. Choisir **Create a merge commit** pour garder l’historique, notamment la résolution du conflit de README du frontend. Vérifier que les fichiers de `dev` correspondent au candidat testé, puis préparer une PR de `dev` vers `main`. Si une branche a avancé, revoir les différences et rejouer les contrôles concernés avant de valider.

Relever les deux commits approuvés sur `main` après validation par le responsable. Les commandes VPS commencent à l’étape 2. La reconstruction Docker installe PyJWT et les versions Python testées. Aucune installation manuelle de paquet sur le VPS n’est nécessaire.

## 1. Repères et conditions de départ

| Élément | Configuration constatée |
|---|---|
| Projet Compose | `/opt/projects/nestboard/docker-compose.yml`, projet `nestboard` |
| Dépôts | `backend/` et `frontend/`, branche `main` dans chacun |
| Services Compose | `db`, `backend`, `frontend` |
| Conteneurs | `nestboard-db`, `nestboard-backend`, `nestboard-frontend` |
| PostgreSQL | 17, volume `nestboard_postgres_data`, réseau `nestboard_nestboard-net` |
| Nginx partagé avec NeoGend | `reverse-proxy`, réseau `proxy-net`, configuration `/opt/reverse-proxy/nginx/conf.d/nestboard.conf` |
| HTTPS | Certbot, `renew-certs.timer` présent. Vérifier la dernière exécution et le certificat servi. |
| Ressources | 1 vCPU, 3,8 Gio de RAM, pas de swap au relevé. Construire les images successivement. |

Nginx transmet `/api/` et `/api/auth/` au backend sur 8000 en conservant le chemin. FastAPI utilise `root_path=/api`. Le reste, dont `/sw.js` et `/manifest.webmanifest`, arrive au frontend sur 3000. Conserver `VITE_API_URL=/api` et les `proxy_pass` actuels. Aucun port supplémentaire, aucune modification de NeoGend. Les noms d’amont sont statiques. Après chaque remplacement de conteneur, vérifier puis recharger Nginx pour actualiser les adresses. Le rechargement concerne les deux sites.

Références initiales du VPS, à vérifier de nouveau au déploiement : backend `580375a`, frontend `92e4085`, PostgreSQL `ecad5a5a6357`. Attendre la validation et la fusion des deux versions sur GitHub par le responsable. Les commandes ci-dessous ne fusionnent aucune PR. Si la tête Alembic ou le schéma de départ diffère, revoir la chaîne avant d’utiliser ce parcours.

**Garde-fous** — Ne pas lancer `docker compose down -v`, `docker system prune`, `alembic stamp`, de régénération de migration ou de suppression du volume. Garder les sauvegardes Hostinger et une copie chiffrée hors VPS des sauvegardes applicatives. Une restauration complète du VPS affecterait aussi NeoGend.

## 2. Contrôles et sauvegarde des versions

Utiliser la même session Bash pour les blocs de déploiement. Exécuter bloc par bloc. `set -e` peut fermer la session en cas d’erreur. Noter le chemin affiché par `B` pour une reprise, sans relancer la création de sauvegarde. Les fichiers de ce répertoire contiennent des secrets. Ne jamais les partager.

```bash
cd /opt/projects/nestboard
set -euo pipefail
umask 077
docker compose config --quiet
docker compose ps
docker exec reverse-proxy nginx -t
systemctl list-timers --all renew-certs.timer
systemctl show renew-certs.service -p Result -p ExecMainStatus
openssl s_client -connect nestboard.fr:443 -servername nestboard.fr </dev/null 2>/dev/null |
  openssl x509 -noout -dates -checkend 604800
df -h /opt /var/lib/docker /var/backups
free -h
for repo in backend frontend; do
  test "$(git -C "$repo" branch --show-current)" = main
  test -z "$(git -C "$repo" status --porcelain)"
  git -C "$repo" fetch origin main
  git -C "$repo" merge-base --is-ancestor HEAD origin/main
  git -C "$repo" log -1 --oneline origin/main
done
```

Comparer ces deux commits aux versions approuvées sur GitHub. Si un dépôt est modifié, divergent ou si une version manque, suspendre ici. Ne pas écraser les modifications locales. Vérifier que le dernier point de restauration Hostinger est disponible.

```bash
B=/var/backups/nestboard/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p -m 700 "$B"
echo "$B"
cp -p docker-compose.yml .env "$B/"
for repo in backend frontend; do
  cp -p "$repo/.env.production" "$B/$repo.env"
  git -C "$repo" rev-parse HEAD > "$B/$repo.commit"
  git -C "$repo" rev-parse origin/main > "$B/$repo.target"
  image=$(docker inspect -f '{{.Image}}' "nestboard-$repo")
  echo "$image" > "$B/$repo.image"
  docker image tag "$image" "nestboard-$repo:rollback-${B##*/}"
done
docker inspect -f '{{.Image}}' nestboard-db > "$B/db.image"
if test -f secrets/nestboard-push.json; then
  cp -p secrets/nestboard-push.json "$B/"
fi
```

Ces tags locaux protègent les images en cours contre le remplacement du tag courant. Ils ne constituent pas une sauvegarde hors machine. Conserver les anciennes images privées, elles peuvent contenir des fichiers de configuration historiques.

## 3. Sauvegarde PostgreSQL à chaud

Définir ces fonctions dans la session. Elles utilisent le rôle et la base du conteneur, sans afficher le mot de passe. Les archives restent hors des deux dépôts.

```bash
nb_sql() {
  docker exec nestboard-db sh -ec '
    exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"
  ' sh "$1"
}
nb_dump() {
  local archive="$1"
  test ! -e "$archive"
  docker exec nestboard-db sh -ec '
    exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"
  ' > "$archive.partial"
  test -s "$archive.partial"
  docker exec -i nestboard-db pg_restore -l < "$archive.partial" >/dev/null
  mv "$archive.partial" "$archive"
  sha256sum "$archive" > "$archive.sha256"
}
counts='SELECT (SELECT count(*) FROM products), (SELECT count(*) FROM categories), (SELECT count(*) FROM malls), (SELECT count(*) FROM users), (SELECT count(*) FROM houses), (SELECT count(*) FROM shopping_lists), (SELECT count(*) FROM shopping_list_items), (SELECT count(*) FROM product_recurrences)'
nb_sql 'SELECT version_num FROM alembic_version' | tee "$B/before.rev"
test "$(cat "$B/before.rev")" = ecad5a5a6357
test "$(nb_sql 'SELECT id FROM houses')" = 1
nb_dump "$B/rehearsal.dump"
```

La lecture du catalogue de l’archive est un premier contrôle. La restauration effective est à l’étape 5. [Documentation pg_dump](https://www.postgresql.org/docs/17/app-pgdump.html).

## 4. Préparer les deux versions sans couper le site

```bash
for repo in backend frontend; do
  git -C "$repo" pull --ff-only origin main
  test "$(git -C "$repo" rev-parse HEAD)" = "$(cat "$B/$repo.target")"
done
test -f backend/generate_push_keys.py
test -f frontend/public/sw.js
test -s frontend/app/releases/1.2.0.ts
grep -Fq 'release1_2_0' frontend/app/releases/index.ts
nano backend/.env.production
nano frontend/.env.production
```

Conserver la configuration PostgreSQL et la valeur exacte de `SECRET_KEY`. Même avec la même clé, les membres devront se reconnecter une fois par appareil au passage de la 1.1.3 à la 1.2.0. La vérification ci-dessous refuse une clé absente, vide ou composée uniquement d’espaces. Elle ne détecte pas un remplacement de clé. `DEFAULT_ADMIN_PASSWORD` est obligatoire uniquement si la table `users` est vide. Son absence dans ce cas interrompt le démarrage de FastAPI avant les tâches planifiées. Les comptes existants conservent leur mot de passe. Le backend reçoit son environnement via `env_file: ./backend/.env.production`. Le fichier `.env` racine reste dédié à PostgreSQL. Ne pas modifier le nom du projet Compose.

Dans `backend/.env.production`, ajouter ou remplacer les lignes suivantes, une seule occurrence par clé.

```dotenv
APP_VERSION=1.2.0
APP_RELEASE_STATUS=prod
FRONTEND_ORIGINS=https://nestboard.fr
DB_BOOTSTRAP=false
WEB_PUSH_ENABLED=false
WEB_PUSH_KEYS_FILE=/run/secrets/nestboard-push.json
VAPID_SUBJECT=https://nestboard.fr
```

Dans `frontend/.env.production`, conserver `VITE_API_URL=/api`. Le nouveau frontend lit la version publique du backend dans `GET /api/users/me` après connexion. `APP_VERSION` règle le numéro affiché. Vérifier après déploiement que le pied de page correspond à la version choisie.

Après déploiement, ouvrir `/whats_new` avec un compte pilote. Vérifier la fiche 1.2.0, les cinq versions précédentes et les trois étapes de découverte. Une visite de `preview` en développement ne remplace pas celle de la version publiée. La clé `preview` doit être refusée en production.

`VITE_REACT_APP_VERSION` reste facultative pour une ancienne API qui ne renvoie pas le champ `app_version`. Cette valeur de secours sert uniquement à l’affichage. Les notes sont livrées dans le frontend et doivent correspondre à la version de l’API. Ne placer aucun secret dans le frontend.

<a id="invitations"></a>

**Invitations et confidentialité.** La révision autogénérée `cf093110b96a` suit `22c54a885535` et ajoute uniquement `houses.invitation_expires_at`. Une échéance absente invalide les codes précédents. Après la sauvegarde et la migration, la procédure ci-dessous efface les anciens codes sans échéance avant de redémarrer les services. Le nouveau backend stocke une empreinte liée à `SECRET_KEY`. Les invitations en attente expirent après 24 h et ne survivent pas à un changement de clé. Un downgrade supprime les échéances. En cas de restauration d’une ancienne base, révoquer ses codes avant de rouvrir les accès.

Le client à jour transmet le code dans le corps JSON de `POST /api/houses/join`. Pendant la transition, les anciens clients peuvent encore inclure un code dans le chemin. **Avant de rouvrir l’accès**, sauvegarder `nestboard.conf` hors de `conf.d` et ajouter au niveau `http`, à côté des `limit_req_zone`, ce [masquage Nginx](https://nginx.org/en/docs/http/ngx_http_map_module.html) et son [format de journal](https://nginx.org/en/docs/http/ngx_http_log_module.html).

```nginx
map $uri $nestboard_path {
    ~*/houses/join/ /api/houses/join/[masque];
    default $uri;
}
log_format nestboard_safe '$remote_addr [$time_local] "$request_method $nestboard_path $server_protocol" $status $body_bytes_sent';
```

Dans chacun des deux blocs `server` de NestBoard, utiliser la ligne suivante comme unique journal d’accès et vérifier que les `location` n’en déclarent pas d’autre.

```nginx
access_log /var/log/nginx/access.log nestboard_safe;
```

Contrôler `docker exec reverse-proxy nginx -t` puis appliquer le rechargement prévu après reconstruction. Vérifier localement avec un marqueur fictif que les chemins historiques réussis et refusés sont masqués. Vérifier séparément les journaux d’erreur, les éventuels intermédiaires et la rotation des anciennes archives. Le format ci-dessus ne modifie que les **nouveaux journaux d’accès**. Les fichiers JSON de l’API gardent jusqu’à 14 rotations quotidiennes. Ne pas copier de journaux bruts. Retirer la route historique après mise à jour des clients.

La révision autogénérée `22c54a885535` suit `d4e71769fa78`. Elle crée uniquement la table `user_release_discoveries`, vide à l’installation. Son retour arrière supprimerait toutes les progressions. Conserver la sauvegarde PostgreSQL préalable et utiliser la procédure de restauration séparée en cas de problème. Déployer l’API migrée avant le frontend. Aucune nouvelle variable n’est nécessaire.

Pour une version avec visite guidée, vérifier avec deux comptes de test que « Plus tard » retrouve la bonne étape après actualisation et que terminer la visite ne change rien pour l’autre compte. Le brouillon `preview` est réservé au développement et ne doit pas être accepté en production.

```bash
grep -qx 'VITE_API_URL=/api' frontend/.env.production
grep -qx 'WEB_PUSH_ENABLED=false' backend/.env.production
grep -Fxq 'APP_VERSION=1.2.0' backend/.env.production
grep -Fxq 'APP_RELEASE_STATUS=prod' backend/.env.production
docker compose build backend
docker compose run --rm --no-deps -T backend python -m startup_config
docker compose run --rm --no-deps -T backend python - <<'PY'
import os
expected = {"APP_VERSION": "1.2.0", "APP_RELEASE_STATUS": "prod",
            "DB_BOOTSTRAP": "false", "WEB_PUSH_ENABLED": "false"}
for name, value in expected.items():
    if os.getenv(name) != value:
        raise SystemExit(f"Configuration effective inattendue pour {name}")
print("Configuration 1.2.0 vérifiée avant migration")
PY
docker compose build frontend
docker run --rm --network none nestboard-backend:latest alembic heads
```

Attendre une seule tête `cf093110b96a`. Si la construction échoue, l’ancienne application reste en service. Corriger avant de continuer.

### Clés de production et montage

À faire une fois, avant d’ajouter le montage. Le backend observé fonctionne en root. Réévaluer les permissions en cas de changement d’utilisateur. Si un fichier existe déjà, vérifier sa provenance et le conserver. Ne jamais copier les clés de développement.

```bash
install -d -m 700 secrets
if ! test -e secrets/nestboard-push.json; then
  docker compose run --rm --no-deps -T -v "$PWD/secrets:/keys" backend \
    python generate_push_keys.py /keys/nestboard-push.json
fi
test -s secrets/nestboard-push.json
chmod 600 secrets/nestboard-push.json
stat -c '%a %U:%G %n' secrets/nestboard-push.json
nano docker-compose.yml
```

Dans le service `backend` existant, au même niveau que `build` et `env_file`, ajouter uniquement ce fragment. Le montage long évite de créer un répertoire si le fichier manque.

```yaml
    stop_grace_period: 45s
    volumes:
      - type: bind
        source: ./secrets/nestboard-push.json
        target: /run/secrets/nestboard-push.json
        read_only: true
        bind:
          create_host_path: false
```

```bash
docker compose config --quiet
docker compose run --rm --no-deps -T -e WEB_PUSH_ENABLED=true backend \
  python -c 'from push_service import PushService; assert PushService.from_env(); print("Clés chargées")'
```

Ce contrôle charge les clés sans démarrer FastAPI ni envoyer de notification. Sauvegarder le JSON séparément dans un stockage chiffré hors VPS. Il contient la clé privée VAPID et la clé Fernet des abonnements. [Détails Web Push](docs/web-push.md).

## 5. Répéter sur une copie isolée

L’archive contient des données familiales. La répétition reste sur le VPS, sans port publié, sans connexion au réseau de production et sans démarrage des workers. PostgreSQL temporaire utilise un stockage en mémoire pour cette petite base (environ 9 Mo au relevé). Vérifier la RAM disponible. La fonction nettoie uniquement les ressources qu’elle vient de créer. Le mot de passe temporaire est généré pour cette copie.

```bash
nb_rehearse() (
  set -euo pipefail
  local net="nb-check-${B##*/}" pg="nb-pg-${B##*/}" key
  key=$(openssl rand -hex 24)
  docker network create --internal "$net"
  trap 'docker network rm "$net" >/dev/null' EXIT
  docker run --rm -d --name "$pg" --network "$net" --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD="$key" "$(cat "$B/db.image")"
  trap 'docker stop "$pg" >/dev/null; docker network rm "$net" >/dev/null' EXIT
  for i in {1..45}; do
    if docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
    sleep 1
  done
  docker exec -i "$pg" pg_restore --exit-on-error --no-owner --no-acl -U postgres -d postgres < "$B/rehearsal.dump"
  docker exec "$pg" psql -XAt -U postgres -c "$counts" > "$B/sample.before"
  docker run --rm --network "$net" -e POSTGRES_HOST="$pg" -e POSTGRES_PORT=5432 -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD="$key" -e POSTGRES_DB=postgres -e WEB_PUSH_ENABLED=false -e DB_BOOTSTRAP=false -e APP_RELEASE_STATUS=prod nestboard-backend:latest sh -ec 'alembic upgrade head && alembic check'
  docker exec "$pg" psql -XAt -U postgres -c "$counts" > "$B/sample.after"
  diff -u "$B/sample.before" "$B/sample.after"
  test "$(docker exec "$pg" psql -XAt -U postgres -c 'SELECT version_num FROM alembic_version')" = cf093110b96a
  echo "Répétition validée sur cf093110b96a"
)
nb_rehearse
```

Exiger `cf093110b96a`, aucune différence de compteurs et aucune opération Alembic supplémentaire. Si un contrôle échoue, garder les anciens services et examiner l’erreur. Le test utilise un rôle temporaire privilégié. Il ne valide pas les droits du rôle réel sur le VPS.

Les treize révisions attendues sont `fe7bfeb5d119`, `f3616a2a49d8`, `559f0330640a`, `5064c33ee504`, `3c6568690919`, `7dbd60af3a3f`, `2e1729ea4bcf`, `f1d94245db26`, `ebdac8dc2a2b`, `4396a5b6c650`, `d4e71769fa78`, `22c54a885535` et `cf093110b96a`. La répétition ne doit jamais exécuter `alembic revision`.

### Catalogue par maison

Pour cette livraison le VPS doit toujours avoir une seule maison (ID 1). Les produits, catégories et magasins lui sont attribués, sans changement de leurs identifiants. Si un autre foyer est apparu, suspendre et analyser les usages avant de poursuivre. Sur une base avec plusieurs maisons, la révision de données exige une destination explicite et refuse les références d’un autre foyer. Ne pas réutiliser le choix de développement sur le VPS.

Après cette migration, une ancienne API exposerait à nouveau un catalogue global. Ne jamais la relancer sur le nouveau schéma. Les anciens index uniques peuvent également empêcher le downgrade une fois des homonymes créés entre maisons. Utiliser la restauration séparée décrite plus bas.

### Confirmer la cible avant la coupure

Le service PostgreSQL et le backend lisent deux fichiers différents. Comparer côté serveur l’adresse du conteneur sur son réseau privé, le nom de la base et sa révision. Cette commande utilise la configuration effective de la nouvelle image sans lancer son script de démarrage. Toute différence impose de s’arrêter et de vérifier les deux fichiers. Ne pas afficher les URL de connexion.

```bash
expected_ip=$(docker inspect -f '{{(index .NetworkSettings.Networks "nestboard_nestboard-net").IPAddress}}' nestboard-db)
test -n "$expected_ip"
expected_db=$(nb_sql 'SELECT current_database()')
docker compose run --rm --no-deps -T backend python - "$expected_ip" "$expected_db" "$(cat "$B/before.rev")" <<'PY'
import sys
from database import engine

with engine.connect() as conn:
    conn.exec_driver_sql("SET TRANSACTION READ ONLY")
    row = conn.exec_driver_sql(
        "SELECT host(inet_server_addr()), current_database(), version_num FROM alembic_version"
    ).one()
    if list(row) != sys.argv[1:]:
        raise SystemExit("Cible ou révision inattendue. Arrêter la procédure.")
    if not conn.exec_driver_sql("SELECT EXISTS (SELECT 1 FROM users)").scalar_one():
        from startup_config import require_setting
        require_setting("DEFAULT_ADMIN_PASSWORD")
    print("Cible PostgreSQL et configuration de démarrage vérifiées")
PY
```

## 6. Bascule en maintenance

**Première livraison des JWT typés.** Prévenir chaque membre qu’il devra se reconnecter sur chaque appareil. Conserver la clé existante. Dès la bascule, les anciens jetons et cookies sans type sont refusés, sans délai de transition. Arrêter toutes les anciennes instances de l’API avant de servir la nouvelle version. Un retour à l’ancienne image rétablirait aussi les anciennes règles de validation des jetons.

Prévenir le foyer, fermer les sessions actives et suspendre toute autre écriture. Ne pas arrêter PostgreSQL. Les erreurs 502 sont possibles pendant la coupure. Garder la session ouverte. En cas d’échec, aller au retour arrière.

```bash
docker compose stop frontend backend
test "$(nb_sql 'SELECT id FROM houses')" = 1
nb_sql "$counts" > "$B/final.before"
nb_dump "$B/final.dump"
sha256sum -c "$B/final.dump.sha256"
```

Sauvegarder cette archive chiffrée hors VPS avant la migration. Ne pas partager les fichiers. Vérifier la révision, puis lancer Alembic une seule fois en premier plan afin d’observer toute erreur sans boucle de redémarrage.

```bash
test "$(nb_sql 'SELECT version_num FROM alembic_version')" = "$(cat "$B/before.rev")"
docker compose run --rm --no-deps -T backend alembic upgrade head
test "$(nb_sql 'SELECT version_num FROM alembic_version')" = cf093110b96a
nb_sql 'UPDATE houses SET invitation_code = NULL WHERE invitation_expires_at IS NULL AND invitation_code IS NOT NULL'
docker compose run --rm --no-deps -T backend alembic check
test "$(nb_sql 'SELECT count(*) FROM (SELECT house_id FROM products UNION ALL SELECT house_id FROM categories UNION ALL SELECT house_id FROM malls) c WHERE house_id IS DISTINCT FROM 1')" = 0
nb_sql "$counts" > "$B/final.after"
diff -u "$B/final.before" "$B/final.after"
docker compose up -d --no-deps --no-build --force-recreate backend frontend
```

Le script de démarrage vérifie la clé avant de relancer `alembic upgrade head`. Les commandes Alembic lancées manuellement sont indépendantes de ce script. Sur une base déjà à jour, cette commande n’ajoute rien. Vérifier les logs localement, sans copier de données personnelles.

```bash
nb_check() {
  local ok=no
  for i in {1..45}; do
    if docker exec nestboard-backend python -c 'import urllib.request,json; d=json.load(urllib.request.urlopen("http://127.0.0.1:8000/api/health",timeout=3)); assert d["db_health"]=="ok"' 2>/dev/null; then
      ok=yes
      break
    fi
    sleep 2
  done
  test "$ok" = yes
  docker exec reverse-proxy nginx -t
  docker exec reverse-proxy nginx -s reload
  sleep 2
  curl -fsS --max-time 10 https://nestboard.fr/api/health | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d); assert d["status"]==d["db_health"]=="ok" and d["api_version"]=="1.2.0 (prod)"'
  curl -fsS --max-time 10 https://nestboard.fr/ -o /dev/null
  curl -fsS --max-time 10 https://nestboard.fr/sw.js | grep 'notificationclick' >/dev/null
  curl -fsS --max-time 10 https://nestboard.fr/manifest.webmanifest | python3 -m json.tool >/dev/null
  test "$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' https://nestboard.fr/api/notifications/push/config)" = 401
}
docker compose ps
docker compose logs --tail 30 backend
nb_check
docker compose exec -T backend alembic current
curl -fsSI https://nestboard.fr/sw.js
```

Contrôler la version affichée et les deux statuts `ok`, même si HTTP renvoie 200. Attendre du JavaScript pour le worker, sans cache prolongé, et un manifeste JSON. Le 401 sans connexion est voulu. Vérifier également l’accès à NeoGend. Si `nginx -t` échoue, ne pas redémarrer le proxy partagé.

## 7. Recette et activation progressive

Sur un appareil encore connecté avant la mise à jour, ouvrir une page protégée et vérifier le retour à l’écran de connexion sans boucle. Se reconnecter, actualiser la page et vérifier l’accès au bon foyer. Répéter sur un second appareil. Ne jamais copier les cookies ou les jetons dans un rapport de test.

Un ancien onglet peut demander un fichier JavaScript de la 1.1.3 qui n’existe plus et recevoir une erreur 404, notamment en ouvrant la liste de courses. Avant la coupure, terminer les saisies en cours. Après la bascule, recharger la page ou fermer puis rouvrir l’application installée avant de se reconnecter. Si l’erreur persiste après rechargement, contrôler les fichiers servis par le frontend et le routage Nginx avant de rouvrir.

Avant d’ouvrir aux autres utilisateurs, vérifier le compte pilote, la maison, les listes et l’historique existants. Vérifier le pied de page, la recherche, le frigo, l’export PDF et la cloche. Les produits historiques ont `fridge_product=false` par défaut. Identifier les produits à ranger. Le suivi du foyer commence à la migration, les anciennes courses ne doivent pas envahir les suggestions.

**Décision de remise en service** — Dès que des écritures reprennent, une restauration de `final.dump` peut les perdre. Privilégier ensuite une correction en avant. Pour tester une nouvelle liste ou le frigo, utiliser des données convenues avec le foyer.

Pour activer les push, passer uniquement `WEB_PUSH_ENABLED` à `true` dans `backend/.env.production`. Un simple restart ne relit pas les variables du conteneur.

```bash
nano backend/.env.production
grep -qx 'WEB_PUSH_ENABLED=true' backend/.env.production
docker compose config --quiet
docker compose up -d --no-deps --no-build --force-recreate backend
nb_check
```

- Depuis la PWA de production, abonner un appareil pilote et lancer le test manuel. L’abonnement DEV reste indépendant.
- Activer l’événement de démarrage des courses. Le faire déclencher par **un autre membre**. Vérifier réception application fermée, clic, destination et lecture.
- Contrôler « Toujours masquer le contenu », les heures silencieuses et le point frigo au prochain horaire. Vérifier les lots ciblés. Les anciens comptes sans réglage gardent le masquage.
- Tester la déconnexion et le changement de compte, puis Android. Une acceptation par le fournisseur ne garantit pas la réception. Le réseau doit autoriser les sorties HTTPS vers Apple, Google et Mozilla.

## Retour arrière

**Push uniquement** — Passer `WEB_PUSH_ENABLED=false`, recréer uniquement le backend comme à l’étape 7 et relancer `nb_check`. Les envois déjà transmis ne peuvent pas être rappelés. Les tâches encore valides pourront repartir après réactivation.

**Avant toute migration** — Si les anciens conteneurs tournent encore, les laisser en place. S’ils ont seulement été arrêtés et que la révision de départ est intacte, `docker compose start backend frontend` les redémarre avec leur environnement initial. Vérifier Nginx et le site. Les sources, les tags et la configuration préparés sur disque restent à réconcilier avant le prochain build.

**Après migration ou si l’état est incertain** — Ne pas lancer un downgrade automatique. En cas de reprise des écritures, arrêter et décider explicitement comment conserver les changements avant toute bascule. Conserver la base actuelle. Le parcours ci-dessous restaure une nouvelle base sur le même PostgreSQL, sans écraser l’ancienne. Il suppose le rôle propriétaire observé et le droit de créer une base. Si les droits manquent, suspendre sans élargir les privilèges.

En cas de reconnexion, revenir dans `/opt/projects/nestboard`, rétablir `set -euo pipefail`, `umask 077` et `B` avec le chemin exact noté, puis redéfinir les fonctions et `counts` sans réexécuter les appels des étapes 3 et 6.

```bash
test -s "$B/final.dump"
sha256sum -c "$B/final.dump.sha256"
docker compose stop frontend backend
nb_dump "$B/after-failure.dump"
restored="nestboard_restore_$(date -u +%Y%m%d%H%M%S)"
echo "$restored" > "$B/restored.name"
docker exec nestboard-db sh -ec 'createdb -U "$POSTGRES_USER" -T template0 "$1"' sh "$restored"
docker exec -i nestboard-db sh -ec 'pg_restore --exit-on-error --no-owner --no-acl -U "$POSTGRES_USER" -d "$1"' sh "$restored" < "$B/final.dump"
nb_restored_sql() {
  docker exec nestboard-db sh -ec 'psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -c "$2"' sh "$restored" "$1"
}
test "$(nb_restored_sql 'SELECT version_num FROM alembic_version')" = "$(cat "$B/before.rev")"
nb_restored_sql "$counts" > "$B/restored.counts"
diff -u "$B/final.before" "$B/restored.counts"
# Révoquer les anciens codes sur la copie 1.1.3 avant de relancer l’ancienne API.
nb_restored_sql 'UPDATE houses SET invitation_code = NULL WHERE invitation_code IS NOT NULL'
test "$(nb_restored_sql 'SELECT count(*) FROM houses WHERE invitation_code IS NOT NULL')" = 0
```

Après validation explicite de la copie et de la perte éventuelle des écritures postérieures, rétablir la configuration sauvegardée et pointer uniquement l’ancien backend vers la copie. Ne pas relancer l’image récente sur cette copie.

```bash
cp -p "$B/docker-compose.yml" docker-compose.yml
cp -p "$B/backend.env" backend/.env.production
cp -p "$B/frontend.env" frontend/.env.production
test "$(grep -c '^POSTGRES_DB=' backend/.env.production)" = 1
sed -i "s/^POSTGRES_DB=.*/POSTGRES_DB=$restored/" backend/.env.production
for repo in backend frontend; do
  docker image tag "$(cat "$B/$repo.image")" "nestboard-$repo:latest"
done
docker compose config --quiet
docker compose up -d --no-deps --no-build --force-recreate backend frontend
docker compose ps
docker exec reverse-proxy nginx -t
docker exec reverse-proxy nginx -s reload
```

Attendre le démarrage, vérifier les logs, la connexion et les données des courses. L’ancienne version peut ne pas avoir les endpoints push. Vérifier les appareils ayant installé la nouvelle PWA. Les dépôts restent sur les nouvelles sources. Consigner les anciennes références Git et images. **La base active est désormais la copie**. Adapter les prochaines sauvegardes, les requêtes de contrôle et la configuration à son nom avant toute autre intervention. Ne pas supprimer l’autre base. Ne pas restaurer l’ensemble du VPS pour une panne limitée à NestBoard.

## Mises à jour courantes

1. Vérifier les deux `main` approuvées, l’état des dépôts, le nom de la base réellement utilisée et la sauvegarde hors VPS. Créer un nouveau dossier `B` et conserver les références et configurations comme à l’étape 2.
2. Examiner les migrations de la livraison. Actualiser les révisions attendues et les contrôles métier. Les identifiants de ce guide sont propres à la première bascule.
3. Mettre à jour les deux dépôts en avance rapide, ajuster `APP_VERSION` et vérifier la fiche correspondante dans le frontend, conserver les clés et le réglage push choisi. Construire successivement backend et frontend. Ne jamais régénérer les clés à chaque build.
4. Si le schéma évolue, répéter sur une copie, prévoir une coupure, sauvegarder après arrêt des écritures et vérifier avant réouverture. Même sans migration, sauvegarder avant intervention.
5. Recréer uniquement les services concernés avec `--no-deps --no-build`, recharger Nginx après validation et contrôler le site. Noter date, versions Git, images, révision, sauvegarde et résultat.

## Dépannage rapide

| Symptôme | Premier contrôle |
|---|---|
| 502 après remplacement | État des conteneurs, logs, `proxy-net`, puis `nginx -t` et rechargement du proxy partagé |
| 429 pendant les essais | Attendre avant de réessayer. Nginx limite l’authentification à 2 requêtes/s et l’API à 10 par IP avec tolérance de rafales. |
| Page HTML à la place du worker | Vérifier le contenu de `/sw.js`, le type MIME et le build frontend |
| Version absente ou inattendue | Vérifier `APP_VERSION` dans la configuration du backend et recréer son conteneur après modification. Actualiser la session et contrôler le pied de page. |
| Push indisponible | Vérifier montage en lecture seule, droits, contact, chargement des clés, puis état de l’abonnement et préférences |
| Migration en erreur | Garder les applications arrêtées, relever la révision et l’erreur sans divulguer de secrets, comparer à la répétition |
| Build interrompu | Vérifier RAM, disque et journaux système. Ne pas purger les images de secours. |

Références : [réseaux Compose](https://docs.docker.com/compose/how-tos/networking/), [recréation des services](https://docs.docker.com/reference/cli/docker/compose/up/), [rechargement Nginx](https://nginx.org/en/docs/control.html), [restauration PostgreSQL](https://www.postgresql.org/docs/17/app-pgrestore.html).

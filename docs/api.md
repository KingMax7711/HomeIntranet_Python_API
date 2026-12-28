# NestBoard · Référence HTTP

[Installation et tests](../README.md) · [Notifications push](web-push.md) · [Déploiement](../DEPLOYMENT.md)

Cet index recense **129 opérations** déclarées dans [main.py](../main.py) et ses routeurs. Les chemins sont relatifs à la racine de l’API. Pour les schémas de requête et de réponse, les champs obligatoires et les paramètres, consulter `/docs` ou `/openapi.json` sur l’instance de développement correspondante.

| Accès | Exemple de contrôle |
| --- | --- |
| Uvicorn local en HTTPS | `GET https://localhost:8000/health` |
| Reverse proxy avec préfixe | `GET /api/health` sur l’origine de NestBoard |

## Utiliser l’API

1. Vérifier les champs `status` et `db_health` du contrôle de santé. Un HTTP 200 peut aussi signaler un état `degraded` dans le corps.
2. Pour ouvrir une session, envoyer un formulaire `application/x-www-form-urlencoded` à `POST /auth/token`. Le champ `username` contient l’adresse e-mail. Le second champ est `password`.
3. Utiliser `Authorization: Bearer <jeton>` pour les routes protégées. Le navigateur conserve le cookie HttpOnly de renouvellement. Inclure les cookies dans les requêtes vers l’origine de confiance. Lire `GET /users/me` pour connaître la session et la version.
4. Si le jeton expire, utiliser `POST /auth/refresh` avec le cookie. Éviter les boucles de renouvellement. À la déconnexion, appeler `POST /auth/logout` et abandonner les données locales de la session.

**Synchronisation.** Sur les vues compatibles, conserver l’ETag avec la réponse de la ressource et renvoyer sa valeur dans `If-None-Match`. Un `304` conserve cette vue. Un `204` indique une réussite sans corps à décoder. Oublier les vues précédentes lors d’un changement de compte ou de maison.

**Du magasin au frigo.** Une fois la liste clôturée, lire `GET /fridge_imports/pending` puis `GET /fridge_imports/preview/{list_id}`. Présenter les lots, emplacements et dates au membre du foyer. Appeler `POST /fridge_imports/confirm` uniquement après son choix. Relire la vue du stock après confirmation.

**Erreurs.** Les [gestionnaires communs](../api_errors.py) renvoient un code stable, un message utilisateur et un champ `detail` compatible avec les anciens clients. Exemple d’invitation invalide.

```json
{
  "code": "invalid_invitation",
  "message": "Ce code est invalide, expiré ou déjà utilisé. Demande une nouvelle invitation.",
  "detail": "Ce code est invalide, expiré ou déjà utilisé. Demande une nouvelle invitation."
}
```

Pour une erreur de validation `422`, `detail` peut être une liste. Si une réponse contient une `reference`, conserver cette référence pour le diagnostic. Un proxy peut également renvoyer un corps non JSON. Après une coupure pendant une écriture, relire la ressource avant de répéter l’opération. Ne jamais inclure les cookies, les jetons ou les données d’abonnement dans une capture de diagnostic.

## Domaines

[État du service](#service) · [Connexion et compte](#session) · [Maison et invitations](#foyer) · [Catalogues du foyer](#catalogues) · [Listes de courses](#courses) · [Frigos et lots](#frigos) · [Rangement, préférences et mouvements](#rangement) · [Notifications internes](#notifications) · [Appareils et Web Push](#push) · [Découverte des versions](#versions) · [Administration](#admin)

<a id="service"></a>
## État du service

Contrôler le service et la disponibilité de PostgreSQL.

### [main.py](../main.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/health` | `health` |
| GET | `/ping` | `ping` |

<a id="session"></a>
## Connexion et compte

Inscrire un utilisateur, établir ou renouveler sa session, modifier le profil et terminer les sessions.

Le champ `token_type` **de la réponse HTTP** reste `bearer`. Dans les JWT signés, `token_type` vaut `access` pour l’accès aux routes protégées (15 minutes) ou `refresh` pour le cookie HttpOnly présenté à `POST /auth/refresh` (30 jours). Le serveur vérifie la signature, l’usage, l’expiration, le compte et la version de session. Le client traite ces jetons comme des valeurs opaques.

Un ancien jeton sans type, incomplet, expiré ou présenté pour le mauvais usage renvoie `401`. En cas de refus du renouvellement, terminer la session locale et proposer la connexion. Un jeton dont la version de session a été révoquée renvoie `403`. Un refus métier `403` sur une autre ressource ne signifie pas nécessairement que la session a pris fin.

### [auth.py](../auth.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| POST | `/auth/token` | `login_for_acces_token` |
| POST | `/auth/refresh` | `refresh_access_token` |
| POST | `/auth/register` | `register` |
| POST | `/auth/logout` | `logout` |

### [users.py](../users.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/users/me` | `read_user_me` |
| POST | `/users/update` | `update_user_me` |
| POST | `/users/update_password` | `update_user_password` |
| POST | `/users/end_all_sessions` | `end_all_sessions` |

<a id="foyer"></a>
## Maison et invitations

`GET /houses/all` renvoie uniquement la maison du compte ou `[]`, y compris pour un propriétaire de l’installation. La liste globale est réservée à `/admin/houses`. Les membres de `/houses/my_house` sont identifiés par leur ID, leur prénom, leur nom et leur rôle.

Un membre peut générer un code de neuf caractères alphanumériques sensible à la casse. La réponse contient `invitation_code` et `expires_at` (UTC). Partager le code en privé. Il expire après 24 h, dès son utilisation, son remplacement, une réinitialisation ou le départ d’un membre. L’API ne restitue jamais le code dans les listes ni dans l’administration.

Un compte sans foyer peut rejoindre la maison avec `POST /houses/join` et un corps JSON contenant la chaîne `invitation_code`. Quitter explicitement la maison précédente avant de changer de foyer. Un code absent de la base, expiré ou consommé donne la même erreur `404 invalid_invitation`. La variante historique avec le code dans le chemin est réservée aux anciens clients. Voir les [précautions de journalisation](../DEPLOYMENT.md#invitations).

### [shopping/houses.py](../shopping/houses.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/houses/all` | `get_all_houses` |
| GET | `/houses/my_house` | `get_house` |
| POST | `/houses/create` | `create_house` |
| PUT | `/houses/update` | `update_house` |
| POST | `/houses/generate_invitation_code` | `generate_invitation_code` |
| POST | `/houses/join` | `join_house` |
| POST | `/houses/join/{invitation_code}` | `join_house_legacy` (obsolète) |
| POST | `/houses/leave` | `leave_house` |

<a id="catalogues"></a>
## Catalogues du foyer

Gérer les magasins, les catégories, les produits et les achats récurrents. Les identifiants doivent appartenir à la maison courante.

### [shopping/malls.py](../shopping/malls.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/malls/all` | `get_all_malls` |
| GET | `/malls/{mall_id}` | `get_mall` |
| POST | `/malls/create` | `create_mall` |
| PUT | `/malls/update/{mall_id}` | `update_mall` |
| DELETE | `/malls/delete/{mall_id}` | `delete_mall` |

### [shopping/category.py](../shopping/category.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/categories/all` | `get_all_categories` |
| GET | `/categories/search/{name}` | `search_categories` |
| GET | `/categories/total` | `get_total_categories` |
| POST | `/categories/create` | `create_category` |
| PUT | `/categories/update/{category_id}` | `update_category` |
| DELETE | `/categories/delete/{category_id}` | `delete_category` |

### [shopping/product.py](../shopping/product.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/products/all` | `get_all_products` |
| GET | `/products/get/{product_id}` | `get_product` |
| GET | `/products/total` | `get_total_products` |
| GET | `/products/search/{name}` | `search_products` |
| DELETE | `/products/delete/{product_id}` | `delete_product` |
| PUT | `/products/update/{product_id}` | `update_product` |
| POST | `/products/create` | `create_product` |

### [shopping/starter_catalogue.py](../shopping/starter_catalogue.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/catalogue/starter` | `suggestions` |
| POST | `/catalogue/starter` | `populate` |

### [shopping/product_recurrences.py](../shopping/product_recurrences.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/product_recurrences/all` | `get_all_product_recurrences` |
| GET | `/product_recurrences/all_detailled` | `get_all_product_recurrences_detailled` |
| POST | `/product_recurrences/create` | `create_product_recurrence` |
| DELETE | `/product_recurrences/delete/{product_recurrence_id}` | `delete_product_recurrence` |

<a id="courses"></a>
## Listes de courses

Créer une liste, modifier ses articles, suivre les courses et consulter les vues partagées et historiques.

### [shopping/shopping_list.py](../shopping/shopping_list.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/shopping_lists/all` | `get_all_shopping_lists` |
| GET | `/shopping_lists/get/{shopping_list_id}` | `get_shopping_list` |
| POST | `/shopping_lists/create_fresh` | `create_shopping_list` |
| POST | `/shopping_lists/create_from_old/{old_shopping_list_id}` | `create_shopping_list_from_old` |
| POST | `/shopping_lists/update/{shopping_list_id}` | `update_shopping_list` |
| POST | `/shopping_lists/close/{shopping_list_id}` | `close_shopping_list` |
| POST | `/shopping_lists/set_in_progress/{shopping_list_id}` | `set_in_progress_shopping_list` |
| GET | `/shopping_lists/current_shopping_list` | `get_current_shopping_list` |
| POST | `/shopping_lists/close_all_current` | `close_all_current_shopping_lists` |
| GET | `/shopping_lists/shopping_list/last_closed` | `get_last_closed_shopping_list` |
| POST | `/shopping_lists/sort_items/{shopping_list_id}` | `sort_items_in_shopping_list` |

### [shopping/shopping_list_items.py](../shopping/shopping_list_items.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/shopping_list_items/shopping_list/{shopping_list_id}` | `get_shopping_list_items_by_shopping_list` |
| GET | `/shopping_list_items/shopping_list_synch/{shopping_list_id}` | `get_shopping_list_items_synch` |
| POST | `/shopping_list_items/create` | `create_shopping_list_item` |
| DELETE | `/shopping_list_items/delete/{shopping_list_item_id}` | `delete_shopping_list_item` |
| PUT | `/shopping_list_items/update/{shopping_list_item_id}` | `update_shopping_list_item` |
| POST | `/shopping_list_items/update_status/{shopping_list_item_id}` | `update_shopping_list_item_status` |
| POST | `/shopping_list_items/update_price/{shopping_list_item_id}` | `update_shopping_list_item_price` |
| POST | `/shopping_list_items/update_quantity/{shopping_list_item_id}` | `update_shopping_list_item_quantity` |
| POST | `/shopping_list_items/affect_to_user/{shopping_list_item_id}/{user_id}` | `affect_shopping_list_item_to_user` |
| POST | `/shopping_list_items/custom_update/{shopping_list_item_id}` | `custom_update_shopping_list_item` |

### [shopping/shopping_list_globals.py](../shopping/shopping_list_globals.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/shopping_list_globals/shopping_list_active` | `get_shopping_list_active` |
| GET | `/shopping_list_globals/all_products_lite` | `get_all_products` |
| GET | `/shopping_list_globals/all_categories` | `get_all_categories` |
| POST | `/shopping_list_globals/register_article` | `register_article` |
| POST | `/shopping_list_globals/create_product_custom` | `create_products_custom` |
| POST | `/shopping_list_globals/update_product_custom` | `update_products_custom` |
| GET | `/shopping_list_globals/catalogue_recap` | `get_catalogue_recap` |

### [shopping/shopping_list_view.py](../shopping/shopping_list_view.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/shopping_list_view/shopping_list/current` | `get_current_shopping_list_view` |
| GET | `/shopping_list_view/shopping_list/last` | `get_last_shopping_list_view` |
| GET | `/shopping_list_view/shopping_list/synchronize` | `synchronize_current_shopping_list_view` |
| GET | `/shopping_list_view/shopping_list/recap` | `get_last_shopping_list_recap` |
| GET | `/shopping_list_view/last_shopping_list/recap_for_fridge` | `get_last_shopping_list_recap_for_fridge` |

### [shopping/shopping_list_history.py](../shopping/shopping_list_history.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/shopping_list_history/recap_list` | `get_shopping_lists_recap` |
| GET | `/shopping_list_history/recap/{list_id}` | `get_shopping_list_recap_detailed` |

<a id="frigos"></a>
## Frigos et lots

Gérer les emplacements et les lots. Les vues de synthèse et de synchronisation évitent de reconstituer le stock depuis chaque détail.

### [fridge/fridges.py](../fridge/fridges.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| POST | `/fridges/create` | `create_fridge` |
| POST | `/fridges/update/{fridge_id}` | `update_fridge` |
| DELETE | `/fridges/delete/{fridge_id}` | `delete_fridge` |

### [fridge/fridge_items.py](../fridge/fridge_items.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| POST | `/fridge_items/create` | `create_fridge_item` |
| POST | `/fridge_items/update/{fridge_item_id}` | `update_fridge_item` |
| POST | `/fridge_items/move/{fridge_item_id}` | `move_fridge_item` |
| DELETE | `/fridge_items/{fridge_item_id}` | `delete_fridge_item` |
| POST | `/fridge_items/massive_create` | `massive_create_fridge_items` |
| POST | `/fridge_items/change_state/{fridge_item_id}` | `set_state` |
| POST | `/fridge_items/consume/{fridge_item_id}` | `consume_item` |
| POST | `/fridge_items/discard/{fridge_item_id}` | `discard_item` |
| POST | `/fridge_items/restock` | `restock` |

### [fridge/fridge_items_view.py](../fridge/fridge_items_view.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/fridge_items_view/my_fridges_recap` | `get_my_fridges_recap` |
| GET | `/fridge_items_view/fridge_detailed/{fridge_id}` | `get_fridge_detailed` |
| GET | `/fridge_items_view/home_summary` | `home_summary` |
| GET | `/fridge_items_view/synchronize` | `synchronize` |

<a id="rangement"></a>
## Rangement, préférences et mouvements

Prévisualiser les achats à ranger, confirmer la sélection et suivre les sorties. Vérifier la réponse avant toute nouvelle tentative.

### [fridge/fridge_imports.py](../fridge/fridge_imports.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/fridge_imports/pending` | `pending` |
| GET | `/fridge_imports/preview/{list_id}` | `preview` |
| POST | `/fridge_imports/confirm` | `confirm` |

### [fridge/fridge_preferences.py](../fridge/fridge_preferences.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/fridge_preferences/{product_id}` | `read_preferences` |
| GET | `/fridge_preferences/{product_id}/manual` | `manual_defaults` |
| PUT | `/fridge_preferences/{product_id}` | `save_preferences` |
| DELETE | `/fridge_preferences/{product_id}` | `reset_preferences` |
| PATCH | `/fridge_preferences/{product_id}/restock` | `configure_restock` |

### [fridge/fridge_movements.py](../fridge/fridge_movements.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/fridge_movements/history` | `history` |
| POST | `/fridge_movements/undo/{movement_id}` | `undo` |

<a id="notifications"></a>
## Notifications internes

Consulter le fil personnel, ses préférences et le compteur de non-lus. Le fil accepte une limite de 1 à 100 éléments, 30 par défaut.

### [notifications.py](../notifications.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/notifications/preferences` | `get_preferences` |
| PATCH | `/notifications/preferences` | `save_preferences` |
| GET | `/notifications` | `list_notifications` |
| GET | `/notifications/push/{delivery_id}/destination` | `push_destination` |
| GET | `/notifications/unread-count` | `unread_count` |
| PATCH | `/notifications/read-all` | `read_all` |
| PATCH | `/notifications/{notification_id}/read` | `read_notification` |
| PATCH | `/notifications/{notification_id}/unread` | `unread_notification` |
| DELETE | `/notifications/{notification_id}` | `dismiss_notification` |

<a id="push"></a>
## Appareils et Web Push

Consulter la configuration, gérer ses abonnements et demander un test. Le test peut envoyer une vraie notification.

### [push_routes.py](../push_routes.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/notifications/push/config` | `config` |
| GET | `/notifications/push/subscriptions` | `devices` |
| PATCH | `/notifications/push/subscriptions/{device_id}` | `change_device` |
| POST | `/notifications/push/subscriptions` | `register` |
| DELETE | `/notifications/push/subscriptions/{device_id}` | `remove` |
| POST | `/notifications/push/current` | `current` |
| POST | `/notifications/push/test` | `test_push` |

<a id="versions"></a>
## Découverte des versions

Conserver la progression de la personne connectée pour la version indiquée.

### [release_discovery.py](../release_discovery.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/users/me/discovery/{release_key}` | `read_discovery` |
| POST | `/users/me/discovery/{release_key}/open` | `open_discovery` |
| PUT | `/users/me/discovery/{release_key}` | `save_discovery` |

<a id="admin"></a>
## Administration

Accès réservé au privilège `owner`. Certaines opérations agissent directement sur les comptes et les invitations.

### [admin.py](../admin.py)

| Méthode | Chemin | Fonction |
| --- | --- | --- |
| GET | `/admin/users` | `get_all_users` |
| GET | `/admin/users/{user_id}` | `get_user` |
| GET | `/admin/houses` | `get_all_houses` |
| GET | `/admin/houses/{house_id}` | `get_house` |
| POST | `/admin/reset_password/{user_id}` | `reset_password` |
| POST | `/admin/kick_user_from_house/{user_id}` | `kick_user_from_house` |
| POST | `/admin/reset_invitations/{house_id}` | `reset_invitations` |

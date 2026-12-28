"""Tests de cloisonnement sur un schéma temporaire PostgreSQL."""
import os
import unittest
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import auth
from database import Base, engine
from fridge import fridge_imports, fridge_items, fridge_preferences
from shopping import (category, malls, product, product_recurrences, shopping_list,
                      shopping_list_globals, shopping_list_items, starter_catalogue)


@unittest.skipUnless(os.getenv("TEST_NOTIFICATIONS_LOCAL") == "1", "PostgreSQL local sur demande")
class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.assertIn(engine.url.host, ("localhost", "127.0.0.1", "::1"))
        self.assertNotIn(os.getenv("APP_RELEASE_STATUS", "").lower(), ("prod", "production"))
        conn = engine.connect()
        self.addCleanup(conn.close)
        self.addCleanup(conn.begin().rollback)
        self.sql = conn.exec_driver_sql
        self.sql("SET LOCAL search_path TO pg_temp")
        self.sql("CREATE TEMP TABLE probe(id int)")
        self.assertTrue(self.sql("SELECT current_schema()").scalar().startswith("pg_temp_"))
        Base.metadata.create_all(conn, checkfirst=False)
        self.sql("INSERT INTO houses(id) VALUES(1),(2)")
        self.sql("INSERT INTO users(id,house_id) VALUES(1,1),(2,2)")
        db = Session(conn, autoflush=False, join_transaction_mode="create_savepoint")
        self.addCleanup(db.close)
        self.user = SimpleNamespace(id=1, house_id=1, first_name="Test")
        app = FastAPI()
        app.dependency_overrides[auth.get_current_user] = lambda: self.user
        for module in (auth, category, malls, product, product_recurrences, shopping_list,
                       shopping_list_globals, shopping_list_items, starter_catalogue,
                       fridge_preferences, fridge_items, fridge_imports):
            if module is not auth:
                app.include_router(module.router)
            if hasattr(module, "get_db"):
                app.dependency_overrides[module.get_db] = lambda: db
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_isolation(self):
        c = self.client
        for path in ("categories", "products", "malls"):
            self.assertEqual(c.post(f"/{path}/create", json={"name": "Test", "house_id": 2}).json()["id"], 1)
        self.user.id = self.user.house_id = 2
        for path in ("categories", "products", "malls"):
            self.assertEqual(c.get(f"/{path}/all").json(), [])
            self.assertEqual(c.put(f"/{path}/update/1", json={"name": "Autre"}).status_code, 404)
            self.assertEqual(c.delete(f"/{path}/delete/1").status_code, 404)
            self.assertEqual(c.post(f"/{path}/create", json={"name": "Test"}).json()["id"], 2)
        for path in ("/products/get/1", "/fridge_preferences/1", "/malls/1"):
            self.assertEqual(c.get(path).status_code, 404)
        for path, data in [
            ("/shopping_lists/create_fresh", {"mall_id": 1}),
            ("/products/create", {"name": "test", "category_id": 1}),
            ("/product_recurrences/create", {"product_id": 1}),
            ("/shopping_list_globals/create_product_custom", {"id": 1}),
            ("/shopping_list_globals/create_product_custom", {"name": "a", "category_id": {"id": 1}}),
        ]:
            self.assertEqual(c.post(path, json=data).status_code, 404, path)
        self.assertEqual(c.get("/products/total").json(), 1)
        self.assertEqual(c.get("/shopping_list_globals/catalogue_recap").json()["products_total"], 1)
        self.assertEqual(c.post("/products/create", json={"name": "Test"}).status_code, 409)
        self.user.house_id = None
        self.assertEqual(c.get("/products/all").status_code, 403)

    def test_preserve_history(self):
        c = self.client
        self.sql("INSERT INTO products(id,house_id,name) VALUES(1,1,'a'),(2,2,'b')")
        self.sql("INSERT INTO shopping_lists(id,house_id) VALUES(1,1),(2,2)")
        line = dict(product_id=2, shopping_list_id=1, quantity=1, in_promotion=False, need_coupons=False)
        self.assertEqual(c.post("/shopping_list_items/create", json=line).status_code, 404)
        line["product_id"] = 1
        self.assertEqual(c.post("/shopping_list_items/create", json=line).json()["product_id"], 1)
        self.assertEqual(c.delete("/products/delete/1").status_code, 409)
        self.assertEqual(self.sql("SELECT product_id FROM shopping_list_items").scalar_one(), 1)

    def seed_recurrences(self):
        self.sql("""INSERT INTO products(id,house_id,name,fridge_product)
                    VALUES (1,1,'lait',true),(2,2,'lait',true),(3,1,'riz',false)""")
        self.sql("INSERT INTO product_recurrences(house_id,product_id) VALUES(2,2)")
        for product_id in (1, 3):
            response = self.client.post("/product_recurrences/create", json={"product_id": product_id})
            self.assertEqual(response.status_code, 200, response.text)

    def lines(self, list_id):
        return self.sql("""SELECT product_id, quantity FROM shopping_list_items
                           WHERE shopping_list_id=%s ORDER BY product_id""", (list_id,)).all()

    def test_recurrences_scoped_and_repeatable(self):
        self.seed_recurrences()
        c = self.client
        path = "/product_recurrences"
        before = c.get(path + "/all_detailled").json()
        self.assertEqual({row["product_name"] for row in before}, {"lait", "riz"})
        repeated = c.post(path + "/create", json={"product_id": 1})
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.json()["id"], next(x["id"] for x in before if x["product_id"] == 1))
        self.assertEqual(self.sql("SELECT count(*) FROM product_recurrences WHERE house_id=1").scalar_one(), 2)
        self.assertEqual(len(c.get(path + "/all").json()), 2)
        self.assertEqual(c.get("/shopping_list_globals/catalogue_recap").json()["recurrences_total"], 2)
        self.assertEqual(c.delete(path + "/delete/1").status_code, 404)
        self.assertEqual(c.delete(path + "/delete/" + str(before[0]["id"])).status_code, 200)
        self.user.id = self.user.house_id = 2
        self.assertEqual([x["product_id"] for x in c.get(path + "/all").json()], [2])
        key = c.post("/shopping_lists/create_fresh", json={}).json()["id"]
        self.assertEqual(self.lines(key), [(2, 1)])

    def test_old_duplicate_and_invalid_recurrence(self):
        self.seed_recurrences()
        self.sql("INSERT INTO product_recurrences(house_id,product_id) VALUES(1,3),(1,2)")
        c = self.client
        rows = c.get("/product_recurrences/all_detailled").json()
        self.assertEqual(sorted(row["product_id"] for row in rows), [1, 3])
        self.assertEqual(c.get("/shopping_list_globals/catalogue_recap").json()["recurrences_total"], 2)
        rice = next(row["id"] for row in rows if row["product_id"] == 3)
        self.assertEqual(c.delete(f"/product_recurrences/delete/{rice}").status_code, 200)
        self.assertEqual(self.sql("SELECT count(*) FROM product_recurrences WHERE product_id=3").scalar_one(), 0)
        key = c.post("/shopping_lists/create_fresh", json={}).json()["id"]
        self.assertEqual(self.lines(key), [(1, 1)])

    def test_recurrences_from_history(self):
        self.seed_recurrences()
        self.sql("INSERT INTO product_recurrences(house_id,product_id) VALUES(1,3)")
        self.sql("INSERT INTO shopping_lists(id,house_id,status) VALUES(70,1,'completed')")
        self.sql("""INSERT INTO shopping_list_items(shopping_list_id,product_id,status,quantity,need_coupons)
                    VALUES(70,1,'not_found',4,true)""")
        key = self.client.post("/shopping_lists/create_from_old/70", json={}).json()["id"]
        self.assertEqual(self.lines(key), [(1, 4), (3, 1)])
        self.assertTrue(self.sql("SELECT need_coupons FROM shopping_list_items WHERE product_id=1 AND shopping_list_id=%s", (key,)).scalar_one())

    def test_recurrence_through_fridge_and_restock(self):
        self.seed_recurrences()
        c = self.client
        self.sql("INSERT INTO fridges(id, house_id, name) VALUES(1,1,'A'),(2,2,'B')")
        key = c.post("/shopping_lists/create_fresh", json={}).json()["id"]
        self.assertEqual(self.lines(key), [(1, 1), (3, 1)])
        self.sql("UPDATE shopping_list_items SET status='found' WHERE shopping_list_id=%s", (key,))
        self.assertEqual(c.post(f"/shopping_lists/close/{key}").status_code, 200)
        preview = c.get(f"/fridge_imports/preview/{key}").json()
        self.assertEqual([item["name"] for item in preview], ["lait"])
        choice = dict(shopping_list_item_id=preview[0]["shopping_list_item_id"], action="import",
                      fridge_id=2, remember=True, units_per_package=6)
        payload = dict(shopping_list_id=key, items=[choice])
        self.assertEqual(c.post("/fridge_imports/confirm", json=payload).status_code, 404)
        choice["fridge_id"] = 1
        self.assertEqual(c.post("/fridge_imports/confirm", json=payload).status_code, 200)
        lot = self.sql("SELECT id, quantity, version FROM fridge_items").one()
        self.assertEqual(lot.quantity, 6)
        movement = c.post(f"/fridge_items/consume/{lot.id}", json={"version": lot.version, "quantity": 6})
        restock = dict(movement_id=movement.json()["movement_id"], quantity=2, create_list=True, list_id=None)
        new_key = c.post("/fridge_items/restock", json=restock).json()["list_id"]
        self.assertFalse(c.post("/fridge_items/restock", json=restock).json()["added"])
        self.assertEqual(self.lines(new_key), [(1, 2), (3, 1)])
        self.assertEqual(self.lines(key), [(1, 1), (3, 1)])

    def test_starter(self):
        c = self.client
        path = "/catalogue/starter"
        groups = c.get(path).json()
        names = [name for group in groups for name in group["items"]]
        self.assertEqual(len(names), 120)
        self.assertEqual(len(set(n.casefold() for n in names)), len(names))
        self.assertEqual(c.get("/products/all").json(), [])
        self.assertEqual(c.post(path, json={"groups": ["unknown"]}).status_code, 422)
        c.post("/products/create", json={"name": "Lait", "comment": "préserver"})
        selection = {"items": ["Lait", "Beurre", "Riz", "Beurre"]}
        self.assertEqual(c.get(path).json()[0]["existing"], ["Lait"])
        for invalid in ([], ["Riz", "Inconnu"]):
            self.assertEqual(c.post(path, json={"items": invalid}).status_code, 422)
        self.assertEqual(c.get("/categories/all").json(), [])
        for count in (2, 0):
            self.assertEqual(c.post(path, json=selection).json(), {"added": count})
        rows = c.get("/products/all").json()
        self.assertEqual({p["name"]: p["fridge_product"] for p in rows},
                         {"lait": False, "beurre": True, "riz": False})
        self.assertEqual(len(c.get("/categories/all").json()), 2)
        self.assertEqual(c.get("/products/get/1").json()["comment"], "préserver")
        self.user.id = self.user.house_id = 2
        self.assertEqual(c.get("/categories/all").json(), [])
        self.assertFalse(any(g["existing"] for g in c.get(path).json()))
        self.assertEqual(c.post(path, json=selection).json(), {"added": 3})

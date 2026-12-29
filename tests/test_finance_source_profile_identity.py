"""Synthetic owner-scoped source-profile display identity and filter acceptance."""
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import unittest

from bs4 import BeautifulSoup

from app import app, db
from app.finance_source_profiles import list_source_profiles, source_profile_display_refs
from tests.http_api_fixture import PublicHttpTestCase

URL = '/documents/business/bookkeeping/finances/source-profiles'
PREVIEW = '/documents/business/bookkeeping/finances/amazon-preview'


class SourceProfileIdentityHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.other = app.test_client()
        # First-run registration is closed after the owner has been added.
        from app.password_security import hash_password
        with app.app_context():
            connection=db.get_db()
            connection.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                               ('other',hash_password('test-only-api-password')))
            connection.commit()
        self._login(self.other, 'other')
        self.ids = ['0'*25+str(i)+'aaaaaa' for i in range(1,8)]
        self.foreign_id = 'f'+'0'*24+'1aaaaaa'
        self.profiles = (
            ('amazon','private','Haus'), ('amazon','private','Haus'), ('amazon','private','haus'),
            ('amazon','business','Haus'), ('paypal','private','Haus'),
            ('amazon','private','Café'), ('amazon','private','Cafe\u0301'),
        )
        headers=self._csrf_headers(self.client,URL)
        with patch('app.finance_source_profiles.uuid4',side_effect=[SimpleNamespace(hex=x) for x in self.ids]):
            for provider,usage,label in self.profiles:
                response=self.client.post(URL,data={'provider':provider,'usage':usage,'label':label},headers=headers)
                self.assertEqual(303,response.status_code)
        with patch('app.finance_source_profiles.uuid4',return_value=SimpleNamespace(hex=self.foreign_id)):
            response=self.other.post(URL,data={'provider':'amazon','usage':'private','label':'Haus'},headers=self._csrf_headers(self.other,URL))
            self.assertEqual(303,response.status_code)
        with app.app_context():
            connection=db.get_db()
            self.owner_id=connection.execute("SELECT id FROM user WHERE username='owner'").fetchone()[0]
            self.other_id=connection.execute("SELECT id FROM user WHERE username='other'").fetchone()[0]

    def snapshot(self):
        with app.app_context():
            connection=db.get_db()
            return [tuple(row) for row in connection.execute('SELECT * FROM finance_source_profile ORDER BY id')]

    @staticmethod
    def links(page):
        return {parse_qs(urlsplit(link['href']).query)['source'][0]:link for link in page.select('a[href*="amazon-preview?source="]')}

    def test_exact_same_name_same_use_case_and_unicode_collision_filter_and_links(self):
        before=self.snapshot()
        expected_refs={self.ids[i]:str(i+1)+'aaaaaa' for i in (0,1,2,5,6)}
        with app.app_context():
            owned=list_source_profiles(db.get_db(),self.owner_id)
            self.assertEqual(expected_refs,source_profile_display_refs(owned))
            self.assertEqual(expected_refs,source_profile_display_refs(reversed(owned)))
            self.assertEqual(expected_refs,source_profile_display_refs(list_source_profiles(db.get_db(),self.owner_id,'private')))
            self.assertEqual({},source_profile_display_refs(list_source_profiles(db.get_db(),self.other_id)))
        for language,identity,use in (('de','Kennung','Privat'),('en','ID','Personal')):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state['simpleoffice_language']=language
                all_response=self.client.get(URL)
                self.assertEqual(200,all_response.status_code)
                self.assertEqual('private, no-store',all_response.headers['Cache-Control'])
                self.assertEqual('no-referrer',all_response.headers['Referrer-Policy'])
                page=BeautifulSoup(all_response.data,'html.parser')
                links=self.links(page)
                self.assertEqual(set(self.ids)-{self.ids[4]},set(links))
                self.assertEqual(len(links),len({link['aria-label'].casefold() for link in links.values()}))
                for key,ref in expected_refs.items():
                    link=links[key]
                    self.assertTrue(link['aria-label'].endswith(identity+' '+ref))
                    self.assertIn(use,link['aria-label'])
                    self.assertEqual(ref,link.find_parent('li').select_one('[data-source-profile-ref] span').get_text(strip=True))
                self.assertIsNone(links[self.ids[3]].find_parent('li').select_one('[data-source-profile-ref]'))
                self.assertNotIn(self.foreign_id,all_response.get_data(as_text=True))
                personal=BeautifulSoup(self.client.get(URL+'?usage=private').data,'html.parser')
                private_links=self.links(personal)
                self.assertEqual(set(expected_refs),set(private_links))
                for key,link in private_links.items(): self.assertEqual(links[key]['aria-label'],link['aria-label'])
                self.assertEqual('page',personal.select_one('a[href$="usage=private"]')['aria-current'])
                business=BeautifulSoup(self.client.get(URL+'?usage=business').data,'html.parser')
                self.assertEqual({self.ids[3]},set(self.links(business)))
                self.assertIsNone(business.select_one('[data-source-profile-ref]'))
                for key in expected_refs:
                    chosen=self.client.get(links[key]['href'])
                    self.assertEqual(200,chosen.status_code)
                    form=BeautifulSoup(chosen.data,'html.parser').select_one('form[enctype="multipart/form-data"]')
                    self.assertEqual(key,parse_qs(urlsplit(form['action']).query)['source'][0])
        for key in (self.foreign_id,self.ids[4]):
            self.assertEqual(404,self.client.get(PREVIEW+'?source='+key).status_code)
        other=BeautifulSoup(self.other.get(URL).data,'html.parser')
        self.assertEqual({self.foreign_id},set(self.links(other)))
        self.assertIsNone(other.select_one('[data-source-profile-ref]'))
        self.assertEqual(404,self.other.get(PREVIEW+'?source='+self.ids[0]).status_code)
        self.assertEqual(before,self.snapshot())

    def test_current_session_revoked_during_listing_render(self):
        from flask import render_template as original_render
        def revoke(template,*args,**kwargs):
            output=original_render(template,*args,**kwargs)
            if template=='finance/source_profiles.html':
                conn=db.get_db(); conn.execute('UPDATE user SET auth_version=auth_version+1 WHERE id=?',(self.owner_id,)); conn.commit()
            return output
        with patch('flask.render_template',side_effect=revoke):
            response=self.client.get(URL)
        self.assertEqual(403,response.status_code)
        self.assertIn('no-store',response.headers['Cache-Control'])
        body=response.get_data(as_text=True)
        self.assertNotIn('Haus',body); self.assertNotIn(self.ids[0],body); self.assertNotIn('1aaaaaa',body)

    def test_owner_transfer_during_render_discarded_not_just_session_check(self):
        from flask import render_template as original_render
        def transfer(template,*args,**kwargs):
            output=original_render(template,*args,**kwargs)
            if template=='finance/source_profiles.html':
                conn=db.get_db(); conn.execute('UPDATE finance_source_profile SET user_id=? WHERE id=?',(self.other_id,self.ids[0])); conn.commit()
            return output
        with patch('flask.render_template',side_effect=transfer):
            response=self.client.get(URL+'?usage=private')
        self.assertEqual(409,response.status_code)
        self.assertEqual('private, no-store',response.headers['Cache-Control'])
        self.assertNotIn(self.ids[0],response.get_data(as_text=True))
        self.assertNotIn('Haus',response.get_data(as_text=True))
        self.assertEqual(404,self.client.get(PREVIEW+'?source='+self.ids[0]).status_code)

    def test_selected_preview_matches_list_and_post_keeps_exact_source(self):
        from io import BytesIO

        before = self.snapshot()
        for language, identity, personal, business in (
            ("de", "Kennung", "Privat", "Geschäftlich"), ("en", "ID", "Personal", "Business"),
        ):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            links = self.links(BeautifulSoup(self.client.get(URL).data, "html.parser"))
            for key, ref, use in ((self.ids[0], "1aaaaaa", personal),
                                  (self.ids[1], "2aaaaaa", personal),
                                  (self.ids[3], "", business)):
                with self.subTest(language=language, key=key):
                    chosen = self.client.get(links[key]["href"])
                    self.assertEqual(200, chosen.status_code)
                    self.assertEqual("private, no-store", chosen.headers["Cache-Control"])
                    path = PREVIEW + "?source=" + key
                    posted = self.client.post(path, data={
                        "orders": (BytesIO(b"Order ID,Order Date\n123-1234567-1234567,2026-01-03\n"), "orders.csv"),
                    }, headers=self._csrf_headers(self.client, path))
                    self.assertEqual(200, posted.status_code)
                    for result in (chosen, posted):
                        soup = BeautifulSoup(result.data, "html.parser")
                        selected = soup.select_one("#amazon-preview-source")
                        self.assertIn(use, selected.get_text(" ", strip=True))
                        suffix = selected.select_one("[data-source-profile-ref]")
                        if ref:
                            self.assertEqual(identity + " " + ref, suffix.get_text(" ", strip=True).lstrip("· "))
                            self.assertEqual(ref, suffix.select_one("span").get_text(strip=True))
                            self.assertTrue(links[key]["aria-label"].endswith(identity + " " + ref))
                        else:
                            self.assertIsNone(suffix)
                        form = soup.select_one("form[enctype='multipart/form-data']")
                        self.assertEqual(key, parse_qs(urlsplit(form["action"]).query)["source"][0])
                        self.assertNotIn(self.foreign_id, result.get_data(as_text=True))
            self.assertEqual(400, self.client.get(PREVIEW + "?source=" + self.ids[0] + "&source=" + self.ids[1]).status_code)
        self.assertEqual(before, self.snapshot())

    def test_unselected_preview_does_not_discover_profiles(self):
        with patch("app.finance_source_profiles.list_source_profiles", side_effect=AssertionError("unexpected discovery")):
            response = self.client.get(PREVIEW)
        self.assertEqual(200, response.status_code)
        self.assertIsNone(BeautifulSoup(response.data, "html.parser").select_one("#amazon-preview-source [data-source-profile-ref]"))
        self.assertNotIn(self.ids[0], response.get_data(as_text=True))

    def test_selected_preview_rejects_revision_identity_and_session_races(self):
        from flask import render_template as original_render

        mutations = (
            ("UPDATE finance_source_profile SET label='Changed' WHERE id=?", (self.ids[0],), 409),
            ("UPDATE finance_source_profile SET user_id=? WHERE id=?", (self.other_id, self.ids[0]), 409),
            ("UPDATE finance_source_profile SET label='Other' WHERE id IN (?,?)", (self.ids[1], self.ids[2]), 409),
            ("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.owner_id,), 403),
        )
        # Restore synthetic profile fixture between independent cases.
        for sql, args, expected in mutations:
            with self.subTest(sql=sql):
                def change(template, *params, **kwargs):
                    output = original_render(template, *params, **kwargs)
                    if template == "finance/amazon_preview.html":
                        connection = db.get_db()
                        connection.execute(sql, args)
                        connection.commit()
                    return output
                with patch("flask.render_template", side_effect=change):
                    response = self.client.get(PREVIEW + "?source=" + self.ids[0])
                self.assertEqual(expected, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                body = response.get_data(as_text=True)
                self.assertNotIn("Haus", body)
                self.assertNotIn("1aaaaaa", body)
                self.assertNotIn(self.ids[0], body)
                with app.app_context():
                    connection = db.get_db()
                    for index in (0, 1, 2):
                        connection.execute("UPDATE finance_source_profile SET user_id=?, label=? WHERE id=?",
                                           (self.owner_id, self.profiles[index][2], self.ids[index]))
                    connection.commit()

    def test_selected_profile_transferred_during_real_ordinary_csv_and_json_parse(self):
        import json
        from io import BytesIO
        from app.finance_amazon_preview import parse_orders, parse_physical_orders

        order = "123-1234567-1234567"
        fixtures = (
            (self.ids[0], "parse_orders", parse_orders, "synthetic.csv",
             f"Order ID,Order Date\n{order},2026-01-03\n".encode()),
            (self.ids[1], "parse_physical_orders", parse_physical_orders, "synthetic.json",
             json.dumps([{"marketplace": "DE", "orderId": order,
                          "orderDate": "2026-01-03", "eventDate": "2026-01-04"}]).encode()),
        )
        for profile_id, name, parser, filename, raw in fixtures:
            with self.subTest(parser=name):
                path = PREVIEW + "?source=" + profile_id
                headers = self._csrf_headers(self.client, path)

                def transfer(data):
                    result = parser(data)
                    self.assertEqual(order, result.orders[0].id)
                    connection = db.get_db()
                    connection.execute("UPDATE finance_source_profile SET user_id=? WHERE id=?",
                                       (self.other_id, profile_id))
                    connection.commit()
                    return result

                with patch("app.finance_amazon_preview." + name, side_effect=transfer) as called:
                    response = self.client.post(path, data={"orders": (BytesIO(raw), filename)},
                                                headers=headers)
                called.assert_called_once()
                self.assertEqual(409, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assertNotIn(order, response.get_data(as_text=True))
                self.assertNotIn(profile_id, response.get_data(as_text=True))
                self.assertNotIn("Haus", response.get_data(as_text=True))
                self.assertEqual(404, self.client.get(path).status_code)
        self._assert_no_ordinary_preview_persistence(order)

    def _assert_no_ordinary_preview_persistence(self, order):
        root = Path(app.config["DOCUMENT_ROOT"])
        files = [path for path in root.rglob("*") if path.is_file()]
        self.assertFalse(any(path.suffix in {".pdf", ".csv"} or path.name == "synthetic.json" for path in files))
        for path in files:
            self.assertNotIn(order.encode(), path.read_bytes(), str(path.relative_to(root)))
        with app.app_context():
            connection = db.get_db()
            audit = "".join(row[0] for row in connection.execute("SELECT detail FROM security_event"))
            self.assertNotIn(order, audit)
            self.assertNotIn("synthetic.csv", audit)
            self.assertNotIn("synthetic.json", audit)
            self.assertNotIn("synthetic.pdf", audit)

    def _revoke_during_real_separate_pdf_extraction(self, selected):
        import shutil
        from io import BytesIO
        from reportlab.pdfgen import canvas
        from app.finance_amazon_preview import _pdf_text

        if shutil.which("pdftotext") is None:
            self.skipTest("real Poppler required for bounded separate PDF extraction")
        order = "123-1234567-1234567"
        path = PREVIEW + "?source=" + self.ids[0] if selected else PREVIEW
        headers = self._csrf_headers(self.client, path)
        pdf = BytesIO()
        document = canvas.Canvas(pdf)
        document.drawString(20, 800, "Invoice")
        document.drawString(20, 780, "Order ID: " + order)
        document.save()
        pdf.seek(0)
        before = self.snapshot()

        def extract_and_revoke(data):
            text = _pdf_text(data)
            self.assertIn(order, text)  # real bounded extraction ran
            connection = db.get_db()
            connection.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.owner_id,))
            connection.commit()
            return text

        with patch("app.finance_amazon_preview._pdf_text", side_effect=extract_and_revoke) as extract:
            response = self.client.post(path, data={
                "orders": (BytesIO(f"Order ID,Order Date\n{order},2026-01-03\n".encode()), "synthetic.csv"),
                "pdfs": (pdf, "synthetic.pdf"),
            }, headers=headers)
        extract.assert_called_once()
        self.assertEqual(403, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        body = response.get_data(as_text=True)
        self.assertNotIn(order, body)
        self.assertNotIn(self.ids[0], body)
        self.assertNotIn("Haus", body)
        self.assertEqual(before, self.snapshot())
        self._assert_no_ordinary_preview_persistence(order)

    def test_selected_session_revoked_during_real_separate_pdf_extraction(self):
        self._revoke_during_real_separate_pdf_extraction(True)

    def test_profileless_session_revoked_during_real_separate_pdf_extraction(self):
        self._revoke_during_real_separate_pdf_extraction(False)

    @unittest.skipUnless(os.environ.get('SIMPLEOFFICE_SOURCE_PROFILE_BROWSER')=='1','prepared Chromium runner required')
    def test_same_name_link_keyboard_visible_identity_de_en(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        cookie_name=app.config.get('SESSION_COOKIE_NAME','session')
        with make_server('127.0.0.1',0,app,threaded=True) as server:
            origin=f'http://127.0.0.1:{server.server_port}'
            turn=threading.Thread(target=server.serve_forever,daemon=True); turn.start()
            try:
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=os.environ.get('SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH') or None)
                    try:
                        for language,width,identity,action,use in (
                            ('de',390,'Kennung','Amazon-Dateien abgleichen für','Privat'),
                            ('en',1280,'ID','Compare Amazon files for','Personal'),
                        ):
                            with self.client.session_transaction() as state:
                                state['simpleoffice_language']=language
                            cookie=self.client.get_cookie(cookie_name)
                            with browser.new_context(viewport={'width':width,'height':844}) as ctx:
                                ctx.add_cookies([{'name':cookie_name,'value':cookie.value,'url':origin}]); page=ctx.new_page()
                                page.goto(origin+URL+'?usage=private')
                                first=page.get_by_role('link',name=f'{action} Haus · {use} · {identity} 1aaaaaa',exact=True)
                                second=page.get_by_role('link',name=f'{action} Haus · {use} · {identity} 2aaaaaa',exact=True)
                                expect(first).to_be_visible(); expect(second).to_be_visible()
                                expect(first.locator('xpath=..').locator('[data-source-profile-ref]')).to_contain_text('1aaaaaa')
                                first.focus(); expect(first).to_be_focused(); page.keyboard.press('Tab'); expect(second).to_be_focused()
                                screenshots=os.environ.get('SIMPLEOFFICE_SOURCE_PROFILE_SCREENSHOTS')
                                if screenshots:
                                    Path(screenshots).mkdir(parents=True,exist_ok=True)
                                    page.screenshot(path=str(Path(screenshots)/f'source-profiles-{language}-{width}.png'),full_page=True)
                                page.keyboard.press('Enter')
                                expect(page.locator('form[enctype="multipart/form-data"]')).to_have_attribute('action',PREVIEW+'?source='+self.ids[1])
                                expect(page.locator('#amazon-preview-source')).to_contain_text(f'{identity} 2aaaaaa')
                                expect(page.locator('#amazon-preview-source [data-source-profile-ref]')).to_be_visible()
                    finally: browser.close()
            finally: server.shutdown(); turn.join(timeout=5)

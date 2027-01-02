"""Real synthetic loopback HTTP; no external model or credentials."""
import json
import os
from pathlib import Path
import sqlite3
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from bs4 import BeautifulSoup
from app import app, db, vision_config
from tests.http_api_fixture import PublicHttpTestCase

MODEL = "Synthetic-Model"
PROMPT = "Only typed synthetic text <not HTML>"
ANSWER = "Actual loopback fixture response <not HTML>"


class AgentLocalFirstTurnTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.requests = []
        self.response_status = 200
        self.reply = {"model": MODEL, "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": ANSWER}}]}
        self.on_request = None
        fixture = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                payload = self.rfile.read(int(self.headers['Content-Length']))
                fixture.requests.append((self.path, self.headers.get('Authorization'), json.loads(payload)))
                if fixture.on_request:
                    fixture.on_request()
                encoded = json.dumps(fixture.reply).encode()
                self.send_response(fixture.response_status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(encoded)))
                self.send_header('Location', 'http://example.invalid/never-follow')
                self.end_headers()
                self.wfile.write(encoded)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.path = Path(app.config['DATABASE']).parent / 'fixture-vision.json'
        self.endpoint = f'http://127.0.0.1:{self.server.server_port}/v1'
        self.config = {**vision_config.DEFAULTS, 'provider': 'compatible', 'openai_model': MODEL, 'openai_endpoint': self.endpoint}
        self.write_config()
        patcher = patch.object(vision_config, 'settings_path', return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        for path in ('app.contextflow.openai_provider.OpenAIVisionProvider._post_chat', 'app.contextflow.vision.MetaVisionProvider.complete_text', 'app.chat_store.ChatStore.create_room', 'app.v3_jobs.JobStore.enqueue'):
            probe = patch(path, side_effect=AssertionError('no cloud, human chat or job'))
            probe.start()
            self.addCleanup(probe.stop)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def write_config(self, **changes):
        self.config.update(changes)
        temp = self.path.with_suffix('.tmp')
        temp.write_text(json.dumps(self.config), encoding='utf-8')
        temp.replace(self.path)

    def change_db(self, sql, args=()):
        with sqlite3.connect(app.config['DATABASE'], timeout=10) as conn:
            conn.execute('PRAGMA foreign_keys=ON')
            conn.execute(sql, args)

    def profile(self, name='Fixture profile', provider='compatible'):
        url = '/chat/agents'
        response = self.client.post(url, data={'name':name,'role':'qa','provider':provider,'model':MODEL}, headers=self._csrf_headers(self.client,url))
        self.assertEqual(303,response.status_code)
        page = BeautifulSoup(self.client.get(url).data,'html.parser')
        row = next(r for r in page.select('[data-agent-profile]') if r.select_one('[data-agent-name]').get_text(strip=True)==name)
        return row.select_one('[data-agent-first-turn]')['href']

    def form(self, url):
        response = self.client.get(url)
        self.assertEqual(200,response.status_code)
        self.assertEqual('private, no-store',response.headers['Cache-Control'])
        dom = BeautifulSoup(response.data,'html.parser')
        self.assertIsNotNone(dom.select_one('[data-agent-first-turn-form]'))
        return {'_csrf_token':dom.select_one('input[name=_csrf_token]')['value'],'binding':dom.select_one('input[name=binding]')['value'],'consent':'1','prompt':PROMPT}

    def rows(self):
        with app.app_context():
            return [dict(row) for row in db.get_db().execute('SELECT * FROM private_agent_first_turn')]

    def test_explicit_wire_once_and_private_result(self):
        target=self.profile()
        for lang in ('de','en'):
            with self.client.session_transaction() as state: state['simpleoffice_language']=lang
            form=self.form(target)
            self.assertIn(b'127.0.0.1',self.client.get(target).data)
            self.assertEqual([],self.requests)
        self.assertEqual(403,self.client.post(target,data={k:v for k,v in form.items() if k!='_csrf_token'}).status_code)
        self.assertEqual(400,self.client.post(target,data={**form,'consent':'0'}).status_code)
        self.assertEqual(400,self.client.post(target,data={**form,'binding':'ä'}).status_code)
        self.assertEqual([],self.requests)
        response=self.client.post(target,data=form)
        self.assertEqual(303,response.status_code)
        history=response.headers['Location']
        self.assertTrue(history.startswith('/chat/private-agent/agent-'))
        self.assertEqual([('/v1/chat/completions',None,{'model':MODEL,'messages':[{'role':'user','content':PROMPT}],'max_tokens':512,'stream':False})],self.requests)
        html=self.client.get(history); dom=BeautifulSoup(html.data,'html.parser')
        self.assertEqual('private, no-store',html.headers['Cache-Control'])
        self.assertEqual(PROMPT,dom.select_one('[data-agent-turn-prompt]').get_text(strip=True))
        self.assertEqual(ANSWER,dom.select_one('[data-agent-turn-answer] p').get_text(strip=True))
        self.assertIn('model locality unverified',dom.get_text(' ',strip=True))
        self.assertEqual(history,self.client.post(target,data={**form,'prompt':'Different replay'}).headers['Location'])
        self.assertEqual(1,len(self.requests))
        row,=self.rows();self.assertEqual(('completed',1,ANSWER,PROMPT),(row['state'],row['dispatch_started'],row['answer'],row['prompt']))
        self._register(self.client,'foreign')
        other=app.test_client();self._login(other,'foreign')
        self.assertEqual(403,other.get(target).status_code)
        self.change_db("UPDATE user SET is_admin=1 WHERE username='foreign'")
        self.assertEqual(404,other.get(target).status_code)
        self.assertEqual(404,other.get(history).status_code)
        self.assertNotIn(ANSWER.encode(),other.get(history).data)

    def test_small_urlencoded_only_before_csrf_and_multibyte_boundary(self):
        from io import BytesIO
        from werkzeug.datastructures import MultiDict
        target=self.profile(); form=self.form(target)
        self.assertIn((self.endpoint+'/chat/completions').encode(),self.client.get(target).data)
        # Missing CSRF intentionally: 415/413 before any form/CSRF access.
        multipart=self.client.post(target, data={'file':(BytesIO(b'x'*100),'fixture.txt')},content_type='multipart/form-data')
        self.assertEqual(415,multipart.status_code)
        oversized=self.client.post(target,data='prompt='+'a'*(16*1024),content_type='application/x-www-form-urlencoded')
        self.assertEqual(413,oversized.status_code)
        self.assertEqual(415,self.client.post(target,data=b'{}',content_type='application/json').status_code)
        self.assertEqual(400,self.client.get(target+'?ignored=1').status_code)
        self.assertEqual(400,self.client.post(target+'?ignored=1',data=form).status_code)
        self.assertEqual(400,self.client.post(target,data=MultiDict([*form.items(),('prompt','duplicate')])).status_code)
        self.assertEqual(400,self.client.post(target,data={**form,'prompt':'ä'*2049}).status_code)
        self.assertEqual([],self.rows());self.assertEqual([],self.requests)
        boundary='ä'*2048
        accepted=self.client.post(target,data={**form,'prompt':boundary});self.assertEqual(303,accepted.status_code)
        self.assertEqual(1,len(self.requests));self.assertEqual(boundary,self.requests[0][2]['messages'][0]['content'])
        self.assertEqual(self.endpoint+'/chat/completions',self.rows()[0]['target'])

    def test_rejected_private_agent_forms_never_reparse_body_during_audit(self):
        target = self.profile()
        profile = target.removesuffix("/local-turn")
        cases = (("/chat/agents", 4096), (profile, 4096), (profile + "/remove", 4096), (target, 16 * 1024))
        for path, limit in cases:
            with self.subTest(path=path):
                # The pre-CSRF guard has already rejected these envelopes.
                # Neither CSRF nor the post-response audit may parse them.
                with patch.object(app.request_class, "_load_form_data",
                                  side_effect=AssertionError("rejected body must not be parsed")):
                    for data, content_type, suffix, status in (
                        (b"private-marker=" + b"x" * limit, "application/x-www-form-urlencoded", "", 413),
                        (b"fixture", "multipart/form-data; boundary=fixture", "", 415),
                        (b"{}", "application/json", "", 415),
                        (b"private-marker=x", "application/x-www-form-urlencoded", "?ignored=1", 400),
                    ):
                        response = self.client.post(path + suffix, data=data, content_type=content_type)
                        self.assertEqual(status, response.status_code)
                        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual([], self.requests)
        self.assertEqual([], self.rows())
        names = {"chat.agent_profiles", "chat.agent_profile_edit", "chat.agent_profile_remove",
                 "chat.agent_local_first_turn"}
        with app.app_context():
            rows = db.get_db().execute("SELECT actor_name,outcome,detail FROM security_event ORDER BY id DESC")
            rejected = [(row, json.loads(row["detail"])) for row in rows]
            rejected = [(row, detail) for row, detail in rejected
                        if detail.get("endpoint") in names and detail.get("status", 0) >= 400]
            self.assertEqual(names, {detail["endpoint"] for _, detail in rejected})
            self.assertEqual(16, len(rejected))
            for row, detail in rejected:
                self.assertEqual("owner", row["actor_name"])
                self.assertEqual("failed", row["outcome"])
                self.assertIn(detail["status"], {400, 413, 415})
                self.assertTrue(detail["route"].startswith("/chat/agents"))
                self.assertEqual([], detail["form_fields"])
                self.assertEqual([], detail["file_fields"])
                self.assertNotIn("private-marker", json.dumps(detail))

    def test_unconfigured_key_cloud_and_stale_token_not_sent(self):
        target=self.profile(); form=self.form(target)
        self.write_config()
        self.assertEqual(409,self.client.post(target,data=form).status_code)
        self.write_config(openai_api_key_enc='enc:v1:synthetic-marker')
        self.assertEqual(409,self.client.post(target,data=form).status_code)
        self.write_config(openai_api_key_enc='',openai_endpoint='https://example.invalid/v1')
        self.assertEqual(409,self.client.post(target,data=form).status_code)
        self.write_config(openai_endpoint=self.endpoint,openai_model='Different')
        self.assertEqual(409,self.client.post(target,data=form).status_code)
        self.write_config(openai_model=MODEL)
        cloud=self.profile(name='Cloud draft',provider='openai')
        self.assertIsNone(BeautifulSoup(self.client.get(cloud).data,'html.parser').select_one('[data-agent-first-turn-form]'))
        self.assertEqual([],self.requests);self.assertEqual([],self.rows())

    def test_both_protocols_reject_ambiguous_or_malformed_local_config(self):
        for provider in ("compatible", "local"):
            if provider == "local":
                self.native_config()
            target = self.profile(name=f"{provider} malformed configuration", provider=provider)
            form = self.form(target)
            valid = json.dumps(self.config)
            cases = (
                json.dumps({**self.config, "enabled": False})[:-1] + ', "enabled": true}',
                json.dumps({**self.config, "enabled": "false"}),
                json.dumps({**self.config, "enabled": 1}),
                json.dumps({**self.config, "enabled": float("nan")}),
                json.dumps({**self.config, "ollama_timeout": "overflow"}).replace('"overflow"', "1e309"),
                "null", "[]",
            )
            cases += tuple(json.dumps({**self.config, flag: value})
                           for flag in ("meta_consent", "openai_consent")
                           for value in ("false", 1, 0, None, [], {}, 1.0))
            cases += tuple(json.dumps({**self.config, "version": version})
                           for version in (2, 0, -1, None, "1", 1.0, True))
            cases += tuple(json.dumps({**self.config, "ollama_timeout": timeout})
                           for timeout in (15.5, 15.0, "15", None, True))
            for index, raw in enumerate(cases):
                with self.subTest(provider=provider, case=index):
                    self.path.write_text(raw, encoding="utf-8")
                    response = self.client.get(target)
                    self.assertEqual(200, response.status_code)
                    self.assertIsNone(BeautifulSoup(response.data, "html.parser")
                                      .select_one("[data-agent-first-turn-form]"))
                    self.assertEqual(409, self.client.post(target, data=form).status_code)
                    self.assertEqual([], self.requests)
                    self.assertEqual([], self.rows())
            self.path.write_text(valid, encoding="utf-8")
            self.form(target)  # A corrected configuration remains usable.
            legacy = {key: value for key, value in self.config.items()
                      if key not in {"version", "ollama_timeout", "meta_consent", "openai_consent"}}
            self.path.write_text(json.dumps(legacy), encoding="utf-8")
            self.form(target)  # Omitted fields still use their documented defaults.
            self.path.write_text(valid, encoding="utf-8")

    def test_private_loopback_overrides_must_match_value_and_type(self):
        for provider in ("compatible", "local"):
            if provider == "local":
                self.native_config()
            target = self.profile(name=f"{provider} typed overrides", provider=provider)
            form = self.form(target)
            cases = [("CONTEXTFLOW_ML_ENABLED", value) for value in (1, 1.0, False, "true")]
            if provider == "local":
                cases.extend(("CONTEXTFLOW_OLLAMA_TIMEOUT", value) for value in (15.0, "15", True, 16))
            for key, value in cases:
                with self.subTest(provider=provider, key=key, value=value), patch.dict(app.config, {key: value}):
                    response = self.client.get(target)
                    self.assertEqual(200, response.status_code)
                    self.assertIsNone(BeautifulSoup(response.data, "html.parser")
                                      .select_one("[data-agent-first-turn-form]"))
                    self.assertEqual(409, self.client.post(target, data=form).status_code)
                    self.assertEqual([], self.requests)
                    self.assertEqual([], self.rows())
            matching = {"CONTEXTFLOW_ML_ENABLED": True, "CONTEXTFLOW_VISION_PROVIDER": provider}
            if provider == "local":
                matching["CONTEXTFLOW_OLLAMA_TIMEOUT"] = 15
            with patch.dict(app.config, matching):
                self.form(target)
            with patch.dict(app.config, {"CONTEXTFLOW_ML_ENABLED": None}):
                self.form(target)

    def test_failure_redirect_not_followed_no_retry(self):
        target=self.profile();form=self.form(target)
        self.response_status=302
        response=self.client.post(target,data=form);self.assertEqual(303,response.status_code)
        history=self.client.get(response.headers['Location'])
        self.assertIsNone(BeautifulSoup(history.data,'html.parser').select_one('[data-agent-turn-answer]'))
        self.assertNotIn(b'example.invalid',history.data)
        self.assertEqual(303,self.client.post(target,data=form).status_code)
        row,=self.rows();self.assertEqual(('failed',1,''),(row['state'],row['dispatch_started'],row['answer']))
        self.assertEqual(1,len(self.requests))

    def test_profile_aba_and_config_replacement_cancel_late_reply(self):
        target=self.profile(); pid=target.split('/')[-2]; form=self.form(target)
        def change_profile():
            self.change_db("UPDATE agent_profile_draft SET name='Changed in flight' WHERE profile_id=?",(pid,))
            self.change_db("UPDATE agent_profile_draft SET name='Fixture profile' WHERE profile_id=?",(pid,))
        self.on_request=change_profile
        response=self.client.post(target,data=form);self.assertEqual(303,response.status_code)
        self.assertNotIn(ANSWER.encode(),self.client.get(response.headers['Location']).data)
        self.assertEqual('cancelled',self.rows()[0]['state'])
        target2=self.profile(name='Config fixture');form2=self.form(target2);self.on_request=self.write_config
        response2=self.client.post(target2,data=form2);self.assertEqual(303,response2.status_code)
        self.assertNotIn(ANSWER.encode(),self.client.get(response2.headers['Location']).data)
        self.assertEqual(['cancelled','cancelled'],[r['state'] for r in self.rows()])
        self.assertEqual(2,len(self.requests))

    def test_simultaneous_replay_reserved_then_one_completed_turn(self):
        target=self.profile(); form=self.form(target)
        client2=app.test_client(); self._login(client2,'owner')
        dom=BeautifulSoup(client2.get(target).data,'html.parser')
        other_form={**form,'_csrf_token':dom.select_one('input[name=_csrf_token]')['value'],'binding':dom.select_one('input[name=binding]')['value']}
        entered, release = threading.Event(), threading.Event()
        replies=[]
        def wait_reply():
            entered.set()
            if not release.wait(5):
                raise RuntimeError('fixture release timeout')
        self.on_request=wait_reply
        worker=threading.Thread(target=lambda: replies.append(self.client.post(target,data=form)))
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            second=client2.post(target,data={**other_form,'prompt':'Concurrent duplicate'})
            self.assertEqual(303,second.status_code)
            pending=client2.get(second.headers['Location'])
            self.assertIsNone(BeautifulSoup(pending.data,'html.parser').select_one('[data-agent-turn-answer]'))
            self.assertEqual(1,len(self.requests))
        finally:
            release.set(); worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(1,len(replies));self.assertEqual(303,replies[0].status_code)
        self.assertEqual(second.headers['Location'],replies[0].headers['Location'])
        self.assertEqual(1,len(self.requests));self.assertEqual('completed',self.rows()[0]['state'])

    def test_invalid_provider_model_and_tool_response_not_released(self):
        target=self.profile(); form=self.form(target)
        self.reply['model']='Other-model'
        response=self.client.post(target,data=form);self.assertEqual(303,response.status_code)
        self.assertNotIn(ANSWER.encode(),self.client.get(response.headers['Location']).data)
        target2=self.profile(name='Tool-response fixture');form2=self.form(target2)
        self.reply['model']=MODEL
        self.reply['choices'][0]['message']['tool_calls']=[{'type':'function','function':{'name':'synthetic_tool'}}]
        response2=self.client.post(target2,data=form2);self.assertEqual(303,response2.status_code)
        self.assertNotIn(ANSWER.encode(),self.client.get(response2.headers['Location']).data)
        self.assertEqual(['failed','failed'],[r['state'] for r in self.rows()])
        self.assertEqual(2,len(self.requests))

    def test_auth_revocation_and_profile_removal_never_release(self):
        target=self.profile();form=self.form(target)
        self.on_request=lambda:self.change_db("UPDATE user SET auth_version=auth_version+1 WHERE username='owner'")
        revoked=self.client.post(target,data=form);self.assertEqual(403,revoked.status_code)
        self.assertNotIn(ANSWER.encode(),revoked.data)
        row,=self.rows();self.assertEqual(('pending',1,''),(row['state'],row['dispatch_started'],row['answer']))
        self._login(self.client,'owner')
        self.assertNotIn(ANSWER.encode(),self.client.get('/chat/private-agent/'+row['thread_id']).data)
        target2=self.profile(name='Removed fixture');pid=target2.split('/')[-2];form2=self.form(target2)
        self.on_request=lambda:self.change_db('DELETE FROM agent_profile_draft WHERE profile_id=?',(pid,))
        removed=self.client.post(target2,data=form2);self.assertEqual(303,removed.status_code)
        self.assertNotIn(ANSWER.encode(),self.client.get(removed.headers['Location']).data)
        self.assertEqual({'pending','cancelled'},{r['state'] for r in self.rows()})
        self.assertEqual(2,len(self.requests))

    def native_config(self):
        endpoint = self.endpoint.removesuffix("/v1")
        self.write_config(provider="local", ollama_url=endpoint, ollama_model=MODEL, ollama_timeout=15)
        self.reply = {"model": MODEL, "done": True, "done_reason": "stop",
                      "message": {"role": "assistant", "content": ANSWER, "thinking": "Not exported"}}
        return endpoint

    def test_native_ollama_explicit_text_once_no_credentials_or_foreign_history(self):
        endpoint = self.native_config()
        self.write_config(openai_api_key_enc="enc:v1:unused-synthetic-marker",
                          meta_api_key_enc="enc:v1:unused-synthetic-marker")
        with patch.object(vision_config, "effective_settings", side_effect=AssertionError("private rendering reads global keys")), \
                patch.object(vision_config, "secret", side_effect=AssertionError("no decryption")):
            target = self.profile(provider="local")
            for lang, protocol in (("de", "Nativer Ollama-Textdialog"), ("en", "Native Ollama text chat")):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                form = self.form(target)
                dom = BeautifulSoup(self.client.get(target).data, "html.parser")
                self.assertEqual(protocol, dom.select_one("[data-loopback-protocol]").get_text(strip=True))
                self.assertIn(endpoint + "/api/chat", dom.select_one("[data-loopback-target]").get_text(strip=True))
                self.assertEqual([], self.requests)
            self.assertEqual(400, self.client.post(target, data={**form, "consent": "0"}).status_code)
            self.assertEqual([], self.requests)
            result = self.client.post(target, data=form)
            self.assertEqual(303, result.status_code)
            history = result.headers["Location"]
            dom = BeautifulSoup(self.client.get(history).data, "html.parser")
            self.assertEqual("Native Ollama text chat", dom.select_one("[data-agent-turn-protocol]").get_text(strip=True))
            self.assertEqual(ANSWER, dom.select_one("[data-agent-turn-answer] p").get_text(strip=True))
            self.assertNotIn("Not exported", dom.get_text())
            self.assertEqual(history, self.client.post(target, data={**form, "prompt": "Repeated prompt"}).headers["Location"])
            self.assertEqual([("/api/chat", None, {"model": MODEL, "messages": [{"role": "user", "content": PROMPT}],
                                                 "stream": False, "options": {"num_predict": 512}})], self.requests)
            row, = self.rows()
            self.assertEqual(("completed", 1, endpoint + "/api/chat", MODEL, ANSWER),
                             (row["state"], row["dispatch_started"], row["target"], row["model"], row["answer"]))
        # Use the same private history/owner lookup: even another admin cannot read or send.
        self.write_config(openai_api_key_enc="", meta_api_key_enc="")
        self._register(self.client, "native-foreign")
        other = app.test_client()
        self._login(other, "native-foreign")
        self.change_db("UPDATE user SET is_admin=1 WHERE username='native-foreign'")
        self.assertEqual(404, other.get(target).status_code)
        self.assertEqual(404, other.get(history).status_code)
        self.assertEqual(404, other.post(target, data={**form, "_csrf_token":
                         self._csrf_headers(other, "/chat/agents")["X-CSRF-Token"]}).status_code)
        self.assertEqual(1, len(self.requests))

    def test_native_ollama_invalid_completion_error_redirect_no_retry(self):
        self.native_config()
        valid = dict(self.reply)
        cases = (
            (200, {**valid, "model": MODEL.lower()}),
            (200, []),
            (200, {**valid, "done": False}),
            (200, {**valid, "done_reason": "length"}),
            (200, {**valid, "error": "synthetic backend error"}),
            (200, {**valid, "message": {"role": "assistant", "content": ANSWER, "tool_calls": [{"function": {"name": "fixture"}}]}}),
            (200, {**valid, "message": {"role": "assistant", "content": "ä" * 8193}}),
            (302, valid),
            (500, valid),
        )
        for i, (status, reply) in enumerate(cases, 1):
            with self.subTest(case=i):
                target = self.profile(name=f"Native failure {i}", provider="local")
                form = self.form(target)
                self.response_status, self.reply = status, reply
                result = self.client.post(target, data=form)
                self.assertEqual(303, result.status_code)
                self.assertNotIn(ANSWER.encode(), self.client.get(result.headers["Location"]).data)
                self.assertEqual(303, self.client.post(target, data=form).status_code)
                self.assertEqual(i, len(self.requests))
        self.assertEqual({"failed"}, {r["state"] for r in self.rows()})
        self.assertEqual({""}, {r["answer"] for r in self.rows()})

    def test_native_ollama_config_drift_gateway_and_current_grant(self):
        endpoint = self.native_config()
        target = self.profile(provider="local")
        form = self.form(target)
        self.write_config()  # same bytes, new file identity
        self.assertEqual(409, self.client.post(target, data=form).status_code)
        for changes in ({"ollama_url": "http://host.docker.internal:11434"},
                        {"ollama_url": "http://example.invalid:11434"},
                        {"ollama_url": endpoint, "ollama_model": MODEL.lower()},
                        {"ollama_model": MODEL, "provider": "compatible"},
                        {"provider": "local", "enabled": False}):
            self.write_config(**changes)
            self.assertIsNone(BeautifulSoup(self.client.get(target).data, "html.parser").select_one("[data-agent-first-turn-form]"))
            self.assertEqual(409, self.client.post(target, data=form).status_code)
        self.write_config(enabled=True, provider="local", ollama_url=endpoint, ollama_model=MODEL)
        with patch.dict(app.config, {"CONTEXTFLOW_OLLAMA_MODEL": "Other-Model"}):
            self.assertIsNone(BeautifulSoup(self.client.get(target).data, "html.parser").select_one("[data-agent-first-turn-form]"))
        for model in ("Synthetic-Model:cloud", "Synthetic-Model:128b-cloud"):
            self.write_config(ollama_model=model)
            profile_page = self.client.post("/chat/agents", data={
                "name": model, "role": "qa", "provider": "local", "model": model},
                headers=self._csrf_headers(self.client, "/chat/agents"))
            self.assertEqual(303, profile_page.status_code)
            article = next(row for row in BeautifulSoup(self.client.get("/chat/agents").data, "html.parser")
                           .select("[data-agent-profile]") if row.select_one("[data-agent-name]").get_text(strip=True) == model)
            self.assertIsNone(BeautifulSoup(self.client.get(article.select_one("[data-agent-first-turn]")["href"]).data,
                                            "html.parser").select_one("[data-agent-first-turn-form]"))
        self.write_config(ollama_model=MODEL)
        self.assertEqual([], self.rows())
        self.assertEqual([], self.requests)
        form = self.form(target)
        self.on_request = self.write_config
        result = self.client.post(target, data=form)
        self.assertEqual(303, result.status_code)
        self.assertNotIn(ANSWER.encode(), self.client.get(result.headers["Location"]).data)
        row, = self.rows()
        self.assertEqual(("cancelled", 1, ""), (row["state"], row["dispatch_started"], row["answer"]))
        self.assertEqual(303, self.client.post(target, data=form).status_code)
        self.assertEqual(1, len(self.requests))

    def test_both_protocols_reject_malformed_or_nontext_message_fields(self):
        cases = (
            {"tool_calls": False}, {"tool_calls": {}}, {"tool_calls": ""},
            {"function_call": {}}, {"function_call": False},
            {"images": ["synthetic"]}, {"images": False},
            {"audio": {}}, {"audio": {"id": "synthetic"}},
            {"tool_calls": [{"type": "function"}]},
        )
        for provider in ("compatible", "local"):
            if provider == "local":
                self.native_config()
            for index, fields in enumerate(cases):
                with self.subTest(provider=provider, fields=fields):
                    target = self.profile(name=f"{provider} malformed {index}", provider=provider)
                    message = {"role": "assistant", "content": ANSWER, **fields}
                    if provider == "local":
                        self.reply = {"model": MODEL, "done": True, "done_reason": "stop", "message": message}
                    else:
                        self.reply = {"model": MODEL, "choices": [{"finish_reason": "stop", "message": message}]}
                    form = self.form(target)
                    before = len(self.requests)
                    result = self.client.post(target, data=form)
                    self.assertEqual(303, result.status_code)
                    self.assertNotIn(ANSWER.encode(), self.client.get(result.headers["Location"]).data)
                    self.assertEqual(303, self.client.post(target, data=form).status_code)
                    self.assertEqual(before + 1, len(self.requests))
        self.assertEqual(20, len(self.rows()))
        self.assertEqual({"failed"}, {row["state"] for row in self.rows()})
        self.assertEqual({""}, {row["answer"] for row in self.rows()})

    def test_both_protocols_accept_explicit_empty_optional_message_fields(self):
        for provider in ("compatible", "local"):
            if provider == "local":
                self.native_config()
            target = self.profile(name=f"{provider} text only", provider=provider)
            message = {"role": "assistant", "content": ANSWER, "tool_calls": [],
                       "function_call": None, "images": [], "audio": None}
            if provider == "local":
                self.reply = {"model": MODEL, "done": True, "done_reason": "stop", "message": message}
            else:
                self.reply = {"model": MODEL, "choices": [{"finish_reason": "stop", "message": message}]}
            result = self.client.post(target, data=self.form(target))
            self.assertEqual(303, result.status_code)
            self.assertIn(ANSWER.encode().replace(b"<", b"&lt;").replace(b">", b"&gt;"),
                          self.client.get(result.headers["Location"]).data)
        self.assertEqual({"completed"}, {row["state"] for row in self.rows()})
        self.assertEqual(2, len(self.requests))

    def test_native_transport_operation_rejects_nonloopback_key_and_prefix_before_connect(self):
        from app.contextflow.provider_transport import request_json
        from app.contextflow.vision import VisionError
        with patch("app.contextflow.provider_transport._connect", side_effect=AssertionError("must fail before connect")):
            for endpoint, key, body in (
                ("https://example.invalid", "", {}),
                ("http://host.docker.internal:11434", "", {}),
                ("http://127.0.0.1:11434/v1", "", {}),
                ("http://127.0.0.1:11434", "synthetic-key", {}),
                ("http://127.0.0.1:11434", "", None),
            ):
                with self.subTest(endpoint=endpoint), self.assertRaises(VisionError):
                    request_json(endpoint, key, "/api/chat", body)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AGENT_LOCAL_BROWSER") == "1", "prepared Chromium runner")
    def test_explicit_de_en_first_turn_by_keyboard_390_1280(self):
        self._keyboard_first_turn(native=False)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AGENT_OLLAMA_BROWSER") == "1", "prepared Chromium runner")
    def test_native_ollama_de_en_first_turn_by_keyboard_390_1280(self):
        self.native_config()
        self._keyboard_first_turn(native=True)

    def _keyboard_first_turn(self, *, native):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        def walk(page, control):
            for _ in range(120):
                page.keyboard.press("Tab")
                if control.evaluate("el => el === document.activeElement"):
                    break
            expect(control).to_be_focused()
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin=f"http://127.0.0.1:{server.server_port}"
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            try:
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
                    try:
                        for width,lang in ((390,"de"),(1280,"en")):
                            with self.subTest(width=width,lang=lang):
                                with self.client.session_transaction() as state: state['simpleoffice_language']=lang
                                self.profile(name=f"Keyboard first turn {lang}", provider="local" if native else "compatible")
                                name=app.config.get("SESSION_COOKIE_NAME","session");cookie=self.client.get_cookie(name)
                                context=browser.new_context(viewport={"width":width,"height":850})
                                try:
                                    context.add_cookies([{"name":name,"value":cookie.value,"url":origin}])
                                    page=context.new_page();page.goto(origin+"/chat/agents")
                                    row=page.locator("[data-agent-profile]").filter(has_text=f"Keyboard first turn {lang}")
                                    walk(page,row.locator("[data-agent-first-turn]"));page.keyboard.press("Enter")
                                    target=page.locator("[data-loopback-target]");expect(target).to_contain_text(MODEL)
                                    expect(target).to_contain_text("127.0.0.1")
                                    if native:
                                        expect(target).to_contain_text("/api/chat")
                                        expect(page.locator("[data-loopback-protocol]")).to_have_text(
                                            "Nativer Ollama-Textdialog" if lang == "de" else "Native Ollama text chat")
                                    form=page.locator("[data-agent-first-turn-form]");expect(form).to_be_visible()
                                    before=len(self.requests)
                                    prompt=form.locator("textarea[name=prompt]");walk(page,prompt);prompt.fill(PROMPT)
                                    consent=form.locator("input[name=consent]");walk(page,consent);expect(consent).not_to_be_checked()
                                    self.assertEqual(before,len(self.requests))
                                    page.keyboard.press("Space");expect(consent).to_be_checked()
                                    walk(page,form.locator("button[type=submit]"));page.keyboard.press("Enter")
                                    result=page.locator("[data-agent-turn-answer] p");expect(result).to_have_text(ANSWER)
                                    expect(page.locator("[data-agent-turn-prompt]")).to_have_text(PROMPT)
                                    self.assertEqual(before+1,len(self.requests))
                                    if native:
                                        self.assertEqual("/api/chat", self.requests[-1][0])
                                        expect(page.locator("[data-agent-turn-protocol]")).to_have_text(
                                            "Nativer Ollama-Textdialog" if lang == "de" else "Native Ollama text chat")
                                    self.assertTrue(page.locator("#main-content").evaluate("el => el.scrollWidth <= el.clientWidth + 1"))
                                finally:
                                    context.close()
                    finally:
                        browser.close()
            finally:
                server.shutdown();worker.join(timeout=5)

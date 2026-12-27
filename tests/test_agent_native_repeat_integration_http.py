"""One real synthetic native loopback turn followed by a wholly inactive repeat."""
import json
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

from app import app, db, vision_config
from tests.http_api_fixture import PublicHttpTestCase


class AgentNativeRepeatIntegrationTests(PublicHttpTestCase):
    def test_native_wire_once_then_repeat_only_copies_exact_prompt(self):
        requests = []
        model = "Synthetic-Combined"
        prompt = "Synthetic request <not HTML>\nZeile zwei"
        answer = "Synthetic native answer, never copied"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append((self.path, self.headers.get("Authorization"), json.loads(raw)))
                response = json.dumps({"model": model, "done": True, "done_reason": "stop",
                                       "message": {"role": "assistant", "content": answer}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        path = Path(app.config["DATABASE"]).parent / "combined-synthetic-vision.json"
        endpoint = f"http://127.0.0.1:{server.server_port}"
        path.write_text(json.dumps({**vision_config.DEFAULTS, "provider": "local", "ollama_url": endpoint,
                                    "ollama_model": model, "ollama_timeout": 15,
                                    "openai_api_key_enc": "enc:v1:unused-fixture", "meta_api_key_enc": "enc:v1:unused-fixture"}))
        with ExitStack() as stack:
            stack.enter_context(patch.object(vision_config, "settings_path", return_value=path))
            for target in ("app.vision_config.effective_settings", "app.vision_config.secret",
                           "app.contextflow.openai_provider.OpenAIVisionProvider._post_chat",
                           "app.v3_jobs.JobStore.enqueue", "app.v3_automation.AutomationStore.create",
                           "app.v3_automation.AutomationStore.update", "app.v3_automation.AutomationStore.set_enabled"):
                stack.enter_context(patch(target, side_effect=AssertionError("unrelated config/provider/automation forbidden")))
            profiles = "/chat/agents"
            result = self.client.post(profiles, data={"name": "Combined native fixture", "role": "qa", "provider": "local", "model": model},
                                      headers=self._csrf_headers(self.client, profiles))
            self.assertEqual(303, result.status_code)
            profile_page = BeautifulSoup(self.client.get(profiles).data, "html.parser")
            target = profile_page.select_one("[data-agent-first-turn]")["href"]
            self.assertEqual([], requests)
            dom = BeautifulSoup(self.client.get(target).data, "html.parser")
            turn_form = {"_csrf_token": dom.select_one("[name=_csrf_token]")["value"],
                         "binding": dom.select_one("[name=binding]")["value"], "prompt": prompt, "consent": "1"}
            response = self.client.post(target, data=turn_form)
            self.assertEqual(303, response.status_code)
            history = response.headers["Location"]
            history_page = BeautifulSoup(self.client.get(history).data, "html.parser")
            self.assertEqual(answer, history_page.select_one("[data-agent-turn-answer] p").get_text())
            self.assertIn("Ollama", history_page.select_one("[data-agent-turn-protocol]").get_text())
            repeat = history_page.select_one("[data-repeat-history]")["href"]
            wire = [("/api/chat", None, {"model": model, "messages": [{"role": "user", "content": prompt}],
                                        "stream": False, "options": {"num_predict": 512}})]
            self.assertEqual(wire, requests)
            repeat_response = self.client.get(repeat)
            self.assertEqual(200, repeat_response.status_code)
            repeat_page = BeautifulSoup(repeat_response.data, "html.parser")
            self.assertEqual(prompt, repeat_page.select_one("[data-repeat-prompt]").get_text())
            self.assertNotIn(answer, repeat_page.get_text())
            self.assertEqual(wire, requests)
            with app.app_context():
                self.assertEqual(0, db.get_db().execute("SELECT COUNT(*) FROM private_agent_schedule_draft").fetchone()[0])
            result = self.client.post(repeat, data={"title": "Repeat native request", "recurrence": "daily", "every_minutes": "10",
                "local_time": "17:25", "timezone": "Europe/Berlin",
                "binding": repeat_page.select_one("[name=binding]")["value"],
                "_csrf_token": repeat_page.select_one("[name=_csrf_token]")["value"]})
            self.assertEqual(303, result.status_code)
            with app.app_context():
                conn = db.get_db()
                draft, = conn.execute("SELECT profile_id,prompt,state,trigger_json FROM private_agent_schedule_draft").fetchall()
                turn, = conn.execute("SELECT profile_ref,prompt,answer,state FROM private_agent_first_turn").fetchall()
                self.assertEqual((turn["profile_ref"], prompt, "draft"), (draft["profile_id"], draft["prompt"], draft["state"]))
                self.assertEqual("17:25", json.loads(draft["trigger_json"])["local_time"])
                self.assertEqual((prompt, answer, "completed"), (turn["prompt"], turn["answer"], turn["state"]))
            self.assertEqual(wire, requests)

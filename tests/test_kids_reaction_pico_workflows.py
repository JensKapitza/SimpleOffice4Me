"""Actual same-origin authenticated HTTPS Flask requests to V3 and the task store."""

from app import app
from app.settings_store import SettingsStore
from app.todo_store import TodoStore
from app.v3_automation import AutomationStore
from tests.http_api_fixture import CsrfMetadata, PublicHttpTestCase

ORIGIN = "https://192.168.5.10:8443"
PAGE = "/kids/reaktionsparcours/rooms"
PROFILE = PAGE + "/pico-profile/0123456789abcdef"
WORKFLOW = PROFILE + "/workflow"


class PicoWorkflowHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = app.config["DOCUMENT_ROOT"]
        settings = SettingsStore(self.root)
        values = settings.settings()
        values["v3"]["v3.automation"] = True
        settings.save(values, "owner")
        cookie = self.client.get_cookie(app.config["SESSION_COOKIE_NAME"])
        self.client.set_cookie(cookie.key, cookie.value, domain="192.168.5.10")
        page = self.client.get(PAGE, base_url=ORIGIN)
        parser = CsrfMetadata()
        parser.feed(page.get_data(as_text=True))
        self.assertTrue(parser.token)
        self.headers = {"X-CSRF-Token": parser.token, "Origin": ORIGIN}
        self.automation = AutomationStore(self.root)
        self.rule = self.create_rule()

    def create_rule(self, actor="owner", title="Review shelf"):
        return self.automation.create(actor, {
            "name": "Local Pico task", "enabled": True, "trigger": {"type": "event", "name": "pico.button"},
            "actions": [{"type": "task.create", "payload": {"title": title, "values": {}}}],
        })

    def post(self, action, **data):
        return self.client.post(WORKFLOW, base_url=ORIGIN, headers=self.headers, json={"action": action, **data})

    def bind(self, rule=None):
        rule = rule or self.rule
        return self.client.post(PROFILE, base_url=ORIGIN, headers=self.headers,
                                json={"name": "Pico", "bindings": {"3": "task:" + rule.rule_id}})

    def test_opted_in_button_executes_only_once(self):
        self.assertEqual(200, self.bind().status_code)
        self.assertEqual([], TodoStore(self.root).items("owner"))
        armed = self.post("arm")
        self.assertEqual(201, armed.status_code, armed.get_json())
        token = armed.json["token"]
        self.assertEqual(30, armed.json["expires_in"])
        self.assertEqual(200, self.post("press", button="3", token=token).status_code)
        self.assertEqual(409, self.post("press", button="3", token=token).status_code)
        self.assertEqual(["Review shelf"], [row["title"] for row in TodoStore(self.root).items("owner")])

    def test_rule_version_revoke_and_foreign_reference_fail_closed(self):
        self.assertEqual(409, self.bind(self.create_rule(actor="other")).status_code)
        self.assertEqual(200, self.bind().status_code)
        token = self.post("arm").json["token"]
        self.automation.update(self.rule.rule_id, "owner", {"name": "Changed rule"})
        self.assertEqual(409, self.post("press", button="3", token=token).status_code)
        token = self.post("arm").json["token"]
        self.assertEqual(200, self.post("revoke", token=token).status_code)
        self.assertEqual(409, self.post("press", button="3", token=token).status_code)
        self.assertEqual([], TodoStore(self.root).items("owner"))

    def test_requires_local_https_csrf_and_no_dynamic_payload(self):
        self.assertEqual(200, self.bind().status_code)
        self.assertEqual(400, self.post("arm", title="Injected").status_code)
        for base, headers in (
            ("http://192.168.5.10:8443", self.headers),
            (ORIGIN, {"Origin": ORIGIN}),
            (ORIGIN, {**self.headers, "Origin": "https://example.invalid"}),
        ):
            response = self.client.post(WORKFLOW, base_url=base, json={"action": "arm"}, headers=headers)
            self.assertEqual(403, response.status_code)

    def test_private_default_is_checked_before_creating_a_task(self):
        store = TodoStore(self.root)
        list_id = store.default_list_id("owner")
        store.create_list({"name": "Shared default"}, "owner", list_id=list_id)
        store.update_list(list_id, {"permissions": {"other": ["read"]}}, "owner")
        self.assertEqual(200, self.bind().status_code)
        token = self.post("arm").json["token"]
        self.assertEqual(409, self.post("press", button="3", token=token).status_code)
        self.assertEqual([], store.items("owner"))

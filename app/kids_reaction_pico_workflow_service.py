"""Connect typed Pico bindings to the existing private V3 task engine."""

from hashlib import sha256
import json
from time import time
from uuid import uuid4

from .kids_reaction_pico_workflow_arm import ARM_SECONDS, DDL, RULE_ID, RuleSelection, arm, consume, local_pico_task, revoke
from .sqlite_utils import connect
from .v3_automation import AutomationEngine, AutomationStore, default_action_registry


def rule_reference(action):
    if not isinstance(action, str) or not action.startswith("task:"):
        return None
    identifier = action[5:]
    return identifier if RULE_ID.fullmatch(identifier) else None


def profile_digest(profile):
    data = json.dumps(profile, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return sha256(data.encode("ascii")).hexdigest()


class PicoWorkflows:
    def __init__(self, root):
        self.store = AutomationStore(root)
        self.root = root

    def _db(self):
        db = connect(self.store.path, timeout=10)
        db.executescript(DDL)
        return db

    def choices(self, actor):
        return {rule.rule_id: rule.name for rule in self.store.list(actor, enabled_only=True) if local_pico_task(rule)}

    def _binding_rules(self, actor, profile):
        bindings = {}
        for button, action in profile["bindings"].items():
            ref = rule_reference(action)
            if ref is None:
                continue
            try:
                rule = self.store.get(ref, actor)
            except LookupError as exc:
                raise ValueError("workflow_unavailable") from exc
            if not local_pico_task(rule):
                raise ValueError("workflow_unavailable")
            bindings[button] = RuleSelection(ref, rule.version)
        return bindings

    def verify_bindings(self, actor, profile):
        self._binding_rules(actor, profile)

    def arm(self, actor, browser, station, profile):
        bindings = self._binding_rules(actor, profile)
        if not bindings:
            raise ValueError("workflow_unavailable")
        token = arm(self._db(), principal=actor, browser=browser, station=station,
                    profile=profile_digest(profile), bindings=bindings, now=int(time()))
        return {"token": token, "expires_in": ARM_SECONDS}

    def press(self, actor, browser, station, current_profile, button, token):
        profile = current_profile()
        selection = consume(self._db(), token=token, principal=actor, browser=browser, station=station,
                            profile=profile_digest(profile), button=button, now=int(time()))
        if selection is None:
            return "not_armed"
        with self.store.rule_lock(selection.rule_id):
            try:
                rule = self.store.get(selection.rule_id, actor)
            except LookupError:
                return "workflow_unavailable"
            profile = current_profile()
            if (rule.version != selection.version or not local_pico_task(rule)
                    or rule_reference(profile["bindings"].get(button)) != rule.rule_id):
                return "workflow_unavailable"
            event_id = uuid4().hex
            result = AutomationEngine(self.store, default_action_registry(self.root, require_private_default=True)).execute(
                rule, {"id": event_id, "name": "pico.button", "station": station, "button": button},
                principal=actor, trigger_type="event", correlation_id=event_id,
            )
        return result.status

    def revoke(self, actor, station, *, browser=None, token=None):
        revoke(self._db(), principal=actor, station=station, browser=browser, token=token)

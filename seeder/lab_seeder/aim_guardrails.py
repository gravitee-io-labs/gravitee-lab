"""Reusable Guardrails from seed/aim/guardrails/*.yaml, deployed and attached to the named LLM proxies."""

from . import versions
from .aim_catalog import unmet_need
from .common import SeedError, adopted, created, files, forget, load, log, making, owned, record
from .gamma import CATALOG, Gamma

SECTION = "aim-guardrails"
FOLDERS = ("aim/guardrails",)
GAMMA = ("aim",)
KIND = "guardrail"
ORDER = [KIND]
LABEL = "guardrails"
PHASES = ("REQUEST", "RESPONSE")
KEYS = {"name", "description", "phase", "apiTypes", "policies", "proxies", "needs"}
POLICY_KEYS = {"name", "policy", "enabled", "configuration"}


def name_of(value):
    return isinstance(value, str) and bool(value.strip())


def fields(spec, where):
    if not isinstance(spec, dict) or not name_of(spec.get("name")):
        raise SeedError(f"{where}: a guardrail needs a name")
    unknown = sorted(map(str, spec.keys() - KEYS))
    if unknown:
        raise SeedError(f"{where}: unknown guardrail fields: {', '.join(unknown)}")
    if "needs" in spec and not name_of(spec["needs"]):
        raise SeedError(f"{where}: needs names an environment variable")


def policy_of(where, spec):
    if not isinstance(spec, dict) or not (name_of(spec.get("name")) and name_of(spec.get("policy"))):
        raise SeedError(f"{where}: each guardrail policy needs a name and a policy id")
    if spec.keys() - POLICY_KEYS:
        raise SeedError(f"{where}: a policy takes name, policy, enabled and configuration")
    if not isinstance(spec.get("enabled", True), bool):
        raise SeedError(f"{where}: policy enabled is true or false")
    if not isinstance(spec.get("configuration", {}), dict):
        raise SeedError(f"{where}: policy configuration is a mapping")
    return {"name": spec["name"], "policy": spec["policy"], "enabled": spec.get("enabled", True),
            "configuration": spec.get("configuration", {})}


def definition(spec, where):
    """The guardrail body and its proxy names, with only the supported seed fields."""
    fields(spec, where)
    phase = spec.get("phase", "REQUEST")
    if phase not in PHASES:
        raise SeedError(f"{where}: phase is REQUEST or RESPONSE")
    api_types = spec.get("apiTypes", ["llm-proxy"])
    if api_types != ["llm-proxy"]:
        raise SeedError(f"{where}: apiTypes is [llm-proxy]")
    listed = spec.get("policies")
    if not isinstance(listed, list) or not listed:
        raise SeedError(f"{where}: policies lists at least one guardrail policy")
    policies = [policy_of(where, policy) for policy in listed]
    if len({policy["name"] for policy in policies}) != len(policies):
        raise SeedError(f"{where}: two policies have the same name")
    proxies = spec.get("proxies", [])
    if not isinstance(proxies, list) or not all(name_of(name) for name in proxies):
        raise SeedError(f"{where}: proxies is a list of LLM proxy API names")
    if len(set(proxies)) != len(proxies):
        raise SeedError(f"{where}: an LLM proxy is named twice")
    body = {"name": spec["name"], "phase": phase, "apiTypes": api_types, "policies": policies}
    if "description" in spec:
        if not isinstance(spec["description"], str):
            raise SeedError(f"{where}: description is text")
        body["description"] = spec["description"]
    return body, proxies


def specs(quiet=True):
    found = {}
    for path in files("aim", "guardrails", suffixes=(".yaml", ".yml")):
        spec = load(path)
        fields(spec, path.name)
        if need := unmet_need(spec):
            if not quiet:
                log(SECTION, f"Skipped {spec['name']}: {need} is not set")
            continue
        body, proxies = definition(spec, path.name)
        if body["name"] in found:
            raise SeedError(f"{path.name}: another guardrail has the name '{body['name']}'")
        found[body["name"]] = (path, body, proxies)
    return found.values()


def check():
    """Resolve proxy names from the same API exports APIM will seed, before any module writes."""
    wanted = specs()
    if not wanted:
        return
    if versions.variant("secure-guardrails") != "served":
        raise SeedError(f"Guardrails need {versions.where('secure-guardrails', 'served')}")
    apis = {}
    if any(proxies for _, _, proxies in wanted):
        for path in files("apim", "apis", suffixes=(".json",)):
            export = load(path)
            if not isinstance(export, dict) or not isinstance(export.get("api"), dict):
                raise SeedError(f"{path.name}: an API export needs an api object")
            api = export["api"]
            name = api.get("name", path.name)
            if not name_of(name):
                raise SeedError(f"{path.name}: an API export needs a text name")
            apis.setdefault(name, []).append(api.get("type"))
    for path, _, proxies in wanted:
        for name in proxies:
            if apis.get(name) != ["LLM_PROXY"]:
                raise SeedError(f"{path.name}: '{name}' must name one LLM proxy export in seed/apim/apis")


def differs(found, body):
    policies = [{key: policy.get(key, default) for key, default in
                 (("name", None), ("policy", None), ("enabled", True), ("configuration", {}))}
                for policy in found.get("policies") or []]
    return any((policies if key == "policies" else found.get(key)) != value for key, value in body.items())


def api_ids():
    return {row["name"]: row["id"] for row in owned(created(), "apim", ("api",)) if not row.get("env")}


def save(entry, ids, pending):
    if "attachments" not in entry or set(entry["attachments"]) != ids or entry.get("deployPending") != pending:
        entry.update(attachments=sorted(ids), deployPending=pending)
        record(SECTION, KIND, LABEL, entry["name"], entry["id"], attachments=entry["attachments"], deployPending=pending)


def revision(answer):
    etag = answer.headers.get("ETag")
    if etag:
        return etag
    version = answer.json().get("version")
    if version is None:
        raise SeedError("Guardrail revision is missing")
    return f'"{version}"'


class Guardrails:
    def __init__(self):
        self.g = Gamma()
        self.api = self.g.environment
        self.aim = self.g.aim

    def connect(self):
        self.g.connect(SECTION, lambda: self.api.get("/guardrails", params={"perPage": 1}, what="List guardrails"),
                       "Guardrails")

    def find(self, name):
        live = self.api.rows("/guardrails", CATALOG)
        named = [row for row in live if row.get("name") == name]
        mine = owned(created(), SECTION, ORDER)
        found = next((entry for entry in mine if entry["name"] == name and
                      any(row["id"] == entry["id"] for row in live)), None)
        if found:
            if any(row["id"] != found["id"] for row in named):
                raise SeedError(f"Another guardrail already holds the name '{name}'")
            return found
        if len(named) == 1 and adopted(SECTION, KIND, name, named[0]["id"]):
            return next(entry for entry in owned(created(), SECTION, ORDER) if entry["id"] == named[0]["id"])
        if named:
            raise SeedError(f"The guardrail '{name}' exists and was not created by this playground: rename the seed file's guardrail")
        return None

    def create(self, body):
        name = body["name"]
        with making(SECTION, KIND, LABEL, name, missing=True, attachments=[], deployPending=True):
            made = self.api.post("/guardrails", json={key: value for key, value in body.items() if key != "policies"},
                                 what=f"Create guardrail '{name}'").json()
            record(SECTION, KIND, LABEL, name, made["id"], attachments=[], deployPending=True)
        log(SECTION, f"✓ Guardrail created: {name}")
        return {"name": name, "id": made["id"], "attachments": [], "deployPending": True}

    def set_attachment(self, proxy, guardrail, phase=None):
        """Set the guardrail's phase on this proxy, preserving the order of all other entries."""
        path = f"/llm-proxies/{proxy}/guardrails"
        what = f"Guardrails on LLM proxy {proxy}"
        answer = self.aim.get(path, expect=(200, 404) if phase is None else (200,), what=what)
        if answer.status_code == 404:
            return
        sequence = answer.json()
        before = {key: [ref["guardrailId"] for ref in sequence.get(key) or []] for key in ("request", "response")}
        after = {}
        for key, ids in before.items():
            kept = [item for item in ids if item != guardrail]
            if key == phase:
                index = ids.index(guardrail) if guardrail in ids else len(ids)
                kept.insert(index, guardrail)
            after[key] = kept
        if after != before:
            self.aim.put(path, json=after, expect=(200, 202, 204, 404) if phase is None else (200, 202, 204), what=what)

    def apply(self, body, desired):
        name = body["name"]
        entry = self.find(name) or self.create(body)
        guardrail = entry["id"]
        path = f"/guardrails/{guardrail}"
        held = self.api.get(path, what=f"Read guardrail '{name}'")
        live = held.json()
        attached = set(entry.get("attachments", ()))
        pending = entry.get("deployPending", False)
        # Remember every candidate before a write so a lost reply cannot hide an attachment from removal.
        save(entry, attached | desired, pending)
        changed = differs(live, body)
        if changed:
            save(entry, attached | desired, True)
            self.api.put(path, json=body, headers={"If-Match": revision(held)}, what=f"Write guardrail '{name}'")
        if changed or pending or live.get("lifecycleState") == "UNDEPLOYED":
            self.api.post(f"{path}/_deploy", what=f"Deploy guardrail '{name}'")
            log(SECTION, f"✓ Guardrail deployed: {name}")
            save(entry, attached | desired, False)
        for proxy in sorted(attached - desired):
            self.set_attachment(proxy, guardrail)
        for proxy in sorted(desired):
            self.set_attachment(proxy, guardrail, body["phase"].lower())
        save(entry, desired, False)

    def delete(self, entry):
        guardrail, name = entry["id"], entry["name"]
        for proxy in entry.get("attachments", ()):
            self.set_attachment(proxy, guardrail)
        path = f"/guardrails/{guardrail}"
        answer = self.api.get(path, expect=(200, 404), what=f"Read guardrail '{name}'")
        if answer.status_code != 404 and answer.json().get("lifecycleState") != "UNDEPLOYED":
            self.api.post(f"{path}/_undeploy", expect=(200, 202, 204, 404), what=f"Undeploy guardrail '{name}'")
            answer = self.api.get(path, expect=(200, 404), what=f"Read guardrail '{name}'")
        if answer.status_code != 404:
            self.api.delete(path, headers={"If-Match": revision(answer)}, what=f"Delete guardrail '{name}'")
        forget(entry)
        log(SECTION, f"✓ Deleted guardrail '{name}'")


def seed():
    wanted = specs(quiet=False)
    if not wanted:
        return
    imported = api_ids()
    checked = []
    for path, body, names in wanted:
        for name in names:
            if name not in imported:
                raise SeedError(f"{path.name}: the LLM proxy '{name}' has no record from this seed")
        checked.append((body, {imported[name] for name in names}))
    guardrails = Guardrails()
    guardrails.connect()
    for body, desired in checked:
        guardrails.apply(body, desired)


def remove(records):
    mine = owned(records, SECTION, ORDER)
    if not mine:
        return
    guardrails = Guardrails()
    guardrails.connect()
    for entry in mine:
        guardrails.delete(entry)

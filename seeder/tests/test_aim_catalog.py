"""The AI catalog: credentials, providers, model sources, models, the providers of an LLM proxy, MCP servers, documents, skills,
agents, the tools of an API and workflow tools, seeded against a memory that behaves like Gamma where it matters: one manual
source and one source of each model kind, a duplicate entity id refused, a model in use that cannot be deleted, an object
stored with less and more than it was sent, a secret never given back, the endpoints of an LLM proxy rewritten from its
providers, a governance kept in the shape Gamma keeps, and a copy of the providers that only a delete through Gamma takes."""

import copy
import io
import itertools
import json
import os
import re
import zipfile
from unittest import mock

import requests
import yaml

from lab_seeder import aim_catalog
from lab_seeder import versions
from lab_seeder import apim
from lab_seeder import common
from lab_seeder.testkit import PLAYGROUNDS, Response, Seed
from tests import doubling

SCOPE = "/gamma/organizations/DEFAULT/environments/DEFAULT/modules/aim"
ENVIRONMENT = "/gamma/organizations/DEFAULT/environments/DEFAULT"   # what Gamma keeps of the environment: its credentials
V2 = "/management/v2/organizations/DEFAULT/environments/DEFAULT"
GOVERNANCE = {"aliasOnly": False, "prefixPolicy": {"policy": "PREFIXED_BOTH"}, "modelPattern": ""}   # Gamma's, when none is sent
CREDENTIAL_KEYS = {"API_KEY": "apiKey", "BEARER": "bearer"}   # the key of the secret a provider of a source sends, by its auth
MCP = "http://bakery-mcp:8000"
MOVED = "http://127.0.0.1:8000"
AGENT = "http://bakery-agent:8000"
CARD = AGENT + aim_catalog.CARD_PATH
REAL = PLAYGROUNDS / "acme-bakery" / "seed" / "aim"
MINE = {folder.split("/")[1] for folder in aim_catalog.FOLDERS}   # the folders of the seed that this module reads
ENV = {"OLLAMA_URL": "http://ollama:11434", "BAKERY_MCP_URL": MCP, "BAKERY_AGENT_URL": AGENT}


def path(pattern=""):
    """A route for any path that starts with this of the AI module, `*` standing for an id."""
    return re.compile(re.escape(SCOPE) + pattern.replace("*", "[^/]+"))


def slug(text):
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9_-]+", "-", text.lower())).strip("-")


def last(call):
    return call.path.rsplit("/", 1)[1]


def v2(pattern=""):
    """A route of API Management's v2 API, `*` standing for an id."""
    return re.compile(re.escape(V2) + pattern.replace("*", "[^/]+"))


def listing(rows):
    rows = list(rows)
    return 200, {"data": rows, "pagination": {"page": 1, "perPage": 200, "totalCount": len(rows)}}


class World:
    """Agent Management as far as the catalog goes. It keeps what it is given and gives ids. It has a single manual
    source, whatever the name asked for; refuses a duplicate entity id with a 500; keeps of an agent card only what it
    knows and adds a field of its own; stamps a price it is given; and never gives a secret back."""

    def __init__(self):
        self.ids = itertools.count(1)
        self.credentials, self.secrets, self.providers, self.sources, self.items = {}, {}, {}, {}, {}
        self.apis = {}   # id -> {"name": ..., "operations": [...], "errors": [...]}
        self.workflows = {}
        self.proxies, self.entities = {}, {}   # LLM proxies as Gamma holds them, and the APIs of API Management, by id
        self.slugged = False   # as 4.14.x: an LLM provider source gets a slug, a model in it is stored as
        # model.<slug>.<entityId>, and the credentials of an LLM proxy's provider are kept with the auth type
        self.one_source_per_kind = True   # False as 4.14.6, which keeps several LLM provider sources of one kind
        self.used_sources = set()   # sources an LLM proxy uses, which 4.14.6 refuses to delete
        self.env_credentials, self.env_secrets = {}, {}   # the credentials of the environment, and the secret each stores
        self.mcp = {"name": "Acme Bakery MCP", "protocol": "2025-11-25", "pages": 1, "sse": False, "session": None,
                    "tools": [{"name": "get_balance", "description": "Balance", "title": "Get balance",
                               "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
                              {"name": "transfer_funds", "description": "Transfer", "inputSchema": {"type": "object"}}],
                    "prompts": [{"name": "dispute_charge", "description": "Dispute"}],
                    "resources": [{"uri": "acme://policies/fees", "name": "fees", "mimeType": "text/markdown", "size": 3}]}
        self.card = {"name": "Ace", "description": "Acme Bakery's assistant", "version": "1.0.0",
                     "supportedInterfaces": [{"url": "http://gateway/ace/", "protocolBinding": "JSONRPC"}],
                     "capabilities": {"streaming": False, "extendedAgentCard": False},
                     "skills": [{"id": "accounts", "name": "Accounts", "description": "Balances", "tags": ["bank"]}]}

    def new(self):
        return f"id-{next(self.ids)}"

    def add_item(self, kind, entity_id, source_id, definition, **more):
        item = {"id": self.new(), "entityId": entity_id, "sourceId": source_id, "kind": kind, "definition": definition, **more}
        self.items[item["id"]] = item
        return item

    def taken(self, entity_id):
        return any(i["entityId"] == entity_id for i in self.items.values())

    def of_kind(self, kind):
        return [i for i in self.items.values() if i["kind"] == kind]

    def named(self, kind, entity_id):
        """The item of this entity id, with or without the slug of its source."""
        return next((i for i in self.of_kind(kind) if i["entityId"].rpartition(".")[2] == entity_id), None)

    def children(self, parent):
        return [i for i in self.items.values() if i.get("parentId") == parent["id"]]

    def empty(self):
        return not (self.items or self.sources or self.providers or self.credentials)

    # --- Credentials and providers -------------------------------------------------------------

    def create_credential(self, call):
        if not call.json.get("allowedUsageSurfaces"):   # Gamma refuses a credential that may be used from nowhere
            return 400, {"message": "must not be empty", "path": "create.arg0.allowedUsageSurfaces"}
        credential = {"id": self.new(), **{k: call.json.get(k) for k in ("name", "strategy", "serviceId")}}
        self.credentials[credential["id"]] = credential
        self.secrets[credential["id"]] = call.json["credentials"]
        return 201, credential

    def update_credential(self, call):
        """PUT /auth-profiles/{id}: what it is given replaces what it holds, the secret too; the id stays."""
        credential = self.credentials.get(last(call))
        if credential is None:
            return 404, {"message": "not found"}
        credential.update({k: call.json[k] for k in ("name", "serviceId") if k in call.json})
        if "credentials" in call.json:
            self.secrets[credential["id"]] = call.json["credentials"]
        return 200, credential

    def delete_credential(self, call):
        return 204 if self.credentials.pop(last(call), None) else 404

    @staticmethod
    def model_as_stored(model):
        if "pricingOverride" in model:
            stamps = {"updatedAt": "2026-10-05T10:00:00Z", "updatedByName": "admin"}
            model = {**model, "pricingOverride": {**model["pricingOverride"], **stamps}}
        if "registryRef" in model:
            model = {**model, "summary": model.get("summary", "From the registry"), "pricing": {"inputPer1M": 0.3}}
        return {"taskType": "CHAT", **{k: v for k, v in model.items() if k != "registryRef"}}

    def create_provider(self, call):
        if not call.json.get("authProfileId"):   # Gamma asks for a credential on every provider
            return 400, {"message": "must not be null", "path": "create.arg0.authProfileId"}
        if any(p["slug"] == call.json["slug"] for p in self.providers.values()):
            return 409, {"message": "slug taken"}
        provider = {**call.json, "id": self.new(), "connection": {**call.json["connection"], "headerNames": []},
                    "models": [{"id": self.new(), **self.model_as_stored(m)} for m in call.json["models"]]}
        self.providers[provider["id"]] = provider
        return 201, provider

    def save_provider(self, call):
        provider = self.providers[last(call)]
        held = {m["name"]: m for m in provider["models"]}
        models = [held.get(m["name"]) or {"id": self.new(), **self.model_as_stored(m)} for m in call.json["models"]]
        provider.update({**call.json, "models": models, "connection": {**call.json["connection"], "headerNames": []}})
        return 200, provider

    def save_model(self, call):
        model = next(m for m in self.providers[call.path.split("/")[-3]]["models"] if m["id"] == last(call))
        model.update(self.model_as_stored(call.json))
        return 200, model

    def delete_provider(self, call):
        return 204 if self.providers.pop(last(call), None) else 404

    # --- Sources and items ----------------------------------------------------------------------

    def credential_missing(self, definition):
        """What 4.14.6 answers a custom source of a BEARER or API_KEY auth that names no credential, or one not there."""
        if definition.get("credentialId"):
            return None if definition["credentialId"] in self.env_credentials else (404, {"code": "llm-provider.credential.not-found"})
        if definition["authMethod"]["type"] in ("BEARER", "API_KEY"):
            return 400, {"code": "llm-provider.invalid", "message": f"credentialId is required for {definition['authMethod']['type']}."}
        return None

    def create_source(self, call):
        kind = call.json["sourceKind"]
        if kind == "llm.provider.custom" and self.credential_missing(call.json["definition"]):
            return self.credential_missing(call.json["definition"])
        same = next((s for s in self.sources.values() if s["sourceKind"] == kind), None)
        if same and (kind == "manual" or (self.one_source_per_kind and kind.startswith("llm.provider."))):   # one of each: a create gives it back, unchanged
            return 200, same
        source = {"id": self.new(), **call.json}
        if self.slugged and kind.startswith("llm.provider."):
            source["definition"] = {**source["definition"], "slug": slug(source["definition"]["name"])}
        self.sources[source["id"]] = source
        return 201, source

    def replace_source(self, call):
        if call.json["sourceKind"] == "llm.provider.custom" and self.credential_missing(call.json["definition"]):
            return self.credential_missing(call.json["definition"])
        stored = self.sources[last(call)]["definition"]
        self.sources[last(call)]["definition"] = {**call.json["definition"], **({"slug": stored["slug"]} if "slug" in stored else {})}
        return 200, self.sources[last(call)]

    def delete_source(self, call):
        if last(call) in self.used_sources:
            return 409, {"code": "source.in_use"}
        self.sources.pop(last(call), None)
        self.items = {i: item for i, item in self.items.items() if item["sourceId"] != last(call)}
        return 204

    # --- Credentials of the environment ---------------------------------------------------------

    def create_env_credential(self, call):
        body, field = call.json, {"BEARER": "token", "API_KEY": "value"}[call.json["strategy"]]
        if set(body.get("values") or {}) != {field}:
            return 400, {"message": f"A {body['strategy']} credential needs exactly the secret fields [{field}]."}
        credential = {"id": self.new(), "name": body["name"], "strategy": body["strategy"],
                      "configuration": body.get("configuration") or {}, "managed": True}
        self.env_credentials[credential["id"]] = credential
        self.env_secrets[credential["id"]] = body["values"][field]
        return 201, credential

    def update_env_credential(self, call):
        self.env_credentials[last(call)].update(name=call.json["name"], configuration=call.json.get("configuration") or {})
        return 200, self.env_credentials[last(call)]

    def rotate_env_credential(self, call):
        credential_id = call.path.split("/")[-2]
        self.env_secrets[credential_id] = next(iter(call.json["values"].values()))
        return 200, self.env_credentials[credential_id]

    def delete_env_credential(self, call):
        """4.14.6 refuses to delete a credential that a source still names."""
        if any(s["definition"].get("credentialId") == last(call) for s in self.sources.values()):
            return 409, {"message": "The credential is still used by llm-provider. Remove it from them before you delete it."}
        self.env_secrets.pop(last(call), None)
        return 204 if self.env_credentials.pop(last(call), None) else 404

    @staticmethod
    def card_as_stored(definition):
        capabilities = {k: v for k, v in definition.get("capabilities", {}).items() if k != "extendedAgentCard"}
        return {**definition, "capabilities": {**capabilities, "stateTransitionHistory": False}}

    def definition_as_stored(self, kind, definition):
        return self.card_as_stored(definition) if kind == "agent" else definition

    def create_item(self, kind):
        def create(call):
            prefix = self.sources.get(call.json["sourceId"], {}).get("definition", {}).get("slug") if kind == "model" else None
            entity_id = ".".join(filter(None, (kind, prefix, call.json["entityId"])))
            if self.taken(entity_id):
                return 500, {"message": "E11000 duplicate key"}
            more = {"metadata": call.json["metadata"]} if "metadata" in call.json else {}
            definition = self.definition_as_stored(kind, call.json["definition"])
            return 201, self.add_item(kind, entity_id, call.json["sourceId"], definition, **more)
        return create

    def replace_item(self, call):
        item = self.items[last(call)]
        item.update(sourceId=call.json["sourceId"], definition=self.definition_as_stored(item["kind"], call.json["definition"]))
        item.update({k: call.json[k] for k in ("metadata", "extensions") if k in call.json})
        return 200, item

    def in_use(self, model_id):
        return any(m["catalogId"] == model_id for p in self.proxies.values() for provider in p["providers"]
                   for m in provider.get("models", []) if provider["kind"] == "catalog")

    def delete_item(self, call):
        if self.in_use(last(call)):
            return 409, {"code": "model.in_use", "message": "This model is referenced by one or more LLM proxies"}
        return 204 if self.items.pop(last(call), None) else 404

    # --- LLM proxies and their APIs -------------------------------------------------------------

    def add_proxy(self, api_id, name):
        """An LLM proxy as an import of its file leaves it: inline providers, and an endpoint of each in its API."""
        auth = {"type": "API_KEY", "headerName": "x-api-key", "apiKey": "file-key"}
        self.proxies[api_id] = {"id": api_id, "name": name, "providers": [
            {"kind": "inline", "name": "anthropic", "routingName": "anthropic", "authentication": auth, "models": []}]}
        self.entities[api_id] = {"id": api_id, "name": name, "type": "LLM_PROXY", "deploymentState": "DEPLOYED",
                                 "flows": [{"name": "Protections"}], "endpointGroups": [{"name": "models", "endpoints": [
                                     {"name": "anthropic", "secondary": False, "configuration": {"provider": "ANTHROPIC", "authentication": auth}},
                                     {"name": "on-prem", "secondary": True, "configuration": {"provider": "OPEN_AI_COMPATIBLE"}}]}]}

    def save_providers(self, call):
        """PUT /llm-proxies/{id}/providers: the list replaces what Gamma holds, which it gives back with the routing name it
        gives each (its source's id), and the endpoints of the API are written from it, named so, each keeping the
        `secondary` of an endpoint of its name. The flows stay."""
        proxy = self.proxies[call.path.split("/")[-2]]
        api = self.entities[proxy["id"]]
        held = {e["name"]: e for e in api["endpointGroups"][0]["endpoints"]}
        stored, endpoints = [], []
        for provider in call.json["providers"]:
            source = self.sources[provider["catalogSourceId"]]
            definition, credentials = source["definition"], provider["credentials"]
            key = CREDENTIAL_KEYS.get(definition["authMethod"]["type"])
            if key and key not in credentials:
                return 400, {"message": f"$.authentication: required property '{key}' not found"}
            if any(self.items[m["catalogId"]]["sourceId"] != source["id"] for m in provider["models"]):
                return 400, {"message": "Catalog model does not belong to source", "technicalCode": "catalog_reference_mismatch"}
            models = [{k: v for k, v in m.items() if v is not None} for m in provider["models"]]
            governance = self.governance_as_stored(provider.get("modelGovernance"))
            if governance is None:
                return 500, {"message": "An unexpected error occurred"}
            kept = {**credentials, "type": definition["authMethod"]["type"]} if self.slugged else credentials
            stored.append({"kind": "catalog", "catalogSourceId": source["id"], "credentials": kept, "routingName": source["id"],
                           "models": models, "modelGovernance": governance})
            endpoints.append({"name": source["id"], "secondary": held.get(source["id"], {}).get("secondary", False), "configuration": {
                "provider": definition["format"], "target": definition["baseUrl"],
                "authentication": {**{k: v for k, v in definition["authMethod"].items() if k in ("type", "headerName")}, **credentials},
                "models": [{"name": self.items[m["catalogId"]]["definition"]["queryName"], **{k: v for k, v in m.items() if k != "catalogId"}}
                           for m in models]}})
        proxy["providers"] = stored
        self.write_endpoints(api, endpoints)
        return 200, copy.deepcopy(proxy)

    @staticmethod
    def governance_as_stored(governance):
        """What Gamma keeps of a governance: with no pattern (none or blank) the registered models and "" for the pattern,
        with one the models that match it and never aliasOnly. A governance without a prefix policy fails (None)."""
        if governance is None:
            return GOVERNANCE
        if not governance.get("prefixPolicy"):
            return None   # a NullPointerException
        pattern = governance.get("modelPattern")
        if pattern is None or not pattern.strip():
            return {"aliasOnly": bool(governance.get("aliasOnly")), "prefixPolicy": governance["prefixPolicy"], "modelPattern": ""}
        return {"aliasOnly": False, "prefixPolicy": governance["prefixPolicy"], "modelPattern": pattern}

    def stop(self, call):
        return (200, {}) if call.path.split("/")[-2] in self.entities else (404, {"message": "Api not found"})

    def delete_entity(self, call):
        """DELETE of the API through API Management: Gamma's copy of its providers stays."""
        return 204 if self.entities.pop(last(call), None) else 404

    def delete_deployable(self, call):
        """DELETE /deployable/{id}?kind=LLM, the console's delete: the API goes, and Gamma's copy with it."""
        if call.params.get("kind") != "LLM" or last(call) not in self.entities:
            return 404, {"message": "Deployable not found"}
        self.entities.pop(last(call))
        self.proxies.pop(last(call), None)
        return 204

    @staticmethod
    def write_endpoints(api, endpoints):
        if api["endpointGroups"][0]["endpoints"] != endpoints:
            api["endpointGroups"][0]["endpoints"] = endpoints
            api["deploymentState"] = "NEED_REDEPLOY"

    def update_entity(self, call):
        api = self.entities[last(call)]
        if call.json != api:
            api.update({k: v for k, v in call.json.items() if k != "deploymentState"}, deploymentState="NEED_REDEPLOY")
        return 200, copy.deepcopy(api)

    def deploy(self, call):
        self.entities[call.path.split("/")[-2]]["deploymentState"] = "DEPLOYED"
        return 202, {}

    # --- MCP servers ----------------------------------------------------------------------------

    def import_server(self, call):
        source_id, found = call.path.split("/")[-3], call.json["discoverResult"]
        server = next((i for i in self.of_kind("mcp-server") if i["sourceId"] == source_id), None)
        name = slug(found["serverInfo"]["name"])
        server = server or self.add_item("mcp-server", f"mcp-server.{name}", source_id, {}, slug=name)
        server["definition"] = {k: v for k, v in found.items() if k not in ("tools", "prompts", "resources")}
        server["extensions"] = {k: call.json[k] for k in ("transport", "endpoint", "authType")}
        for child in self.children(server):
            del self.items[child["id"]]
        for kind, key in (("mcp-tool", "tools"), ("mcp-prompt", "prompts"), ("mcp-resource", "resources")):
            for row in found[key]:
                self.add_item(kind, f"{kind}.{name}.{slug(row['name'])}", source_id, row, parentId=server["id"])
        return 200, {"server": server, "toolCount": len(found["tools"]), "promptCount": len(found["prompts"]),
                     "resourceCount": len(found["resources"])}

    def rpc(self, call):
        method, server = call.json["method"], self.mcp
        headers = {"Mcp-Session-Id": server["session"]} if server["session"] else {}
        if method == "notifications/initialized":
            return Response(202, None, headers)
        if method == "initialize":
            result = {"protocolVersion": server["protocol"], "instructions": "Accounts and cards",
                      "serverInfo": {"name": server["name"], "title": server["name"], "version": "1.0.0"},
                      "capabilities": {"tools": {}, "prompts": {}, "resources": {}}}
        else:
            key = method.split("/")[0]
            rows, start = server[key], int((call.json["params"] or {}).get("cursor") or 0)
            size = -(-len(rows) // server["pages"])
            more = {"nextCursor": str(start + size)} if start + size < len(rows) else {}
            result = {key: rows[start:start + size], **more}
        body = {"jsonrpc": "2.0", "id": call.json["id"], "result": result}
        if server["sse"]:
            stream = f"event: message\ndata: {json.dumps(body)}\n\n"
            return Response(200, stream, {**headers, "Content-Type": "text/event-stream"})
        return Response(200, body, headers)

    # --- Skills ---------------------------------------------------------------------------------

    def upload_skill(self, call):
        package = zipfile.ZipFile(io.BytesIO(call.files["file"][1]))
        text = package.read(next(n for n in package.namelist() if n.endswith("SKILL.md"))).decode()
        meta = yaml.safe_load(re.match(r"---\n(.*?)\n---", text, re.S).group(1))
        if self.taken(f"skill.{meta['name']}"):
            return 500, {"message": "E11000 duplicate key"}
        return 201, self.add_item("skill", f"skill.{meta['name']}", "builtin", meta)

    # --- Tools of an API ------------------------------------------------------------------------

    def generate(self, call):
        api_id = call.json["apiIds"][0]
        api = self.apis[api_id]
        tools = [{"toolDefinition": {"name": op, "description": f"Does {op}", "inputSchema": {"type": "object"},
                                     "outputSchema": {"type": "object", "properties": {"bodySchema": {}}}},
                  "gatewayMapping": {"http": {"method": "GET", "path": f"/{op}"}}} for op in api["operations"]]
        errors = [{"key": "x", "message": m} for m in api.get("errors", [])]
        return 200, {"data": [{"apiId": api_id, "tools": tools, "errors": errors}]}

    def import_tools(self, call):
        wanted = call.json["sources"][0]
        source = next((s for s in self.sources.values() if s["definition"].get("apiId") == wanted["apiId"]), None)
        if source is None:
            source = {"id": self.new(), "sourceKind": "apim.api", "definition": wanted}
            self.sources[source["id"]] = source
        created = []
        for tool in call.json["tools"]:
            entity_id = f"mcp-tool.{slug(wanted['apiName'])}-{slug(tool['definition']['name'])}"
            if self.taken(entity_id):
                return 500, {"message": "E11000 duplicate key"}
            created.append(self.add_item("mcp-tool", entity_id, source["id"], tool["definition"]))
        return 201, {"data": created}

    def create_workflow(self, call):
        workflow = {"id": self.new(), "status": "DRAFT", "entityId": f"workflow-tool.{slug(call.json['name'])}", **call.json}
        self.workflows[workflow["id"]] = workflow
        return 201, workflow

    @staticmethod
    def validate_workflow(call):
        if "not arazzo" in call.json["draftArazzo"]:
            return 200, {"valid": False, "issues": [{"path": "workflows[0]", "message": "steps is required"}]}
        return 200, {"valid": True, "issues": []}

    def publish_workflow(self, call):
        workflow = self.workflows[call.path.split("/")[-2]]
        workflow["status"] = "ACTIVE"
        tool = self.add_item("mcp-tool", f"mcp-tool.{slug(workflow['name'])}", "workflow-source", {},
                             metadata={"workflowToolId": workflow["id"]})
        workflow["publishedMcpToolId"] = tool["id"]
        return 200, {"tool": workflow, "deployedToGateway": False, "mustBeResavedIn": []}

    def delete_workflow(self, call):
        workflow = self.workflows.pop(last(call), None)
        if workflow is None:
            return 404
        for item in [i for i in self.items.values() if i.get("metadata", {}).get("workflowToolId") == workflow["id"]]:
            del self.items[item["id"]]
        return 204

    # --- The routes -----------------------------------------------------------------------------

    def routes(self):
        routes = {
            ("GET", SCOPE + "/auth-profiles"): lambda call: listing(self.credentials.values()),
            ("POST", SCOPE + "/auth-profiles"): self.create_credential,
            ("PUT", path("/auth-profiles/*")): self.update_credential,
            ("DELETE", path("/auth-profiles/*")): self.delete_credential,
            ("GET", SCOPE + "/providers"): lambda call: listing(self.providers.values()),
            ("POST", SCOPE + "/providers"): self.create_provider,
            ("PUT", path("/providers/*")): self.save_provider,
            ("PUT", path("/providers/*/models/*")): self.save_model,
            ("DELETE", path("/providers/*")): self.delete_provider,
            ("GET", ENVIRONMENT + "/credentials"): lambda call: listing(self.env_credentials.values()),
            ("POST", ENVIRONMENT + "/credentials"): self.create_env_credential,
            ("PUT", re.compile(re.escape(ENVIRONMENT) + "/credentials/[^/]+")): self.update_env_credential,
            ("POST", re.compile(re.escape(ENVIRONMENT) + "/credentials/[^/]+/_rotate")): self.rotate_env_credential,
            ("DELETE", re.compile(re.escape(ENVIRONMENT) + "/credentials/[^/]+")): self.delete_env_credential,
            ("GET", SCOPE + "/catalog/sources"):
                lambda call: listing(s for s in self.sources.values() if s["sourceKind"] == call.params["sourceKind"]),
            ("POST", SCOPE + "/catalog/sources"): self.create_source,
            ("PUT", path("/catalog/sources/*")): self.replace_source,
            ("DELETE", path("/catalog/sources/*")): self.delete_source,
            ("GET", SCOPE + "/llm-proxies"): lambda call: (200, {"content": [{"id": p["id"], "name": p["name"]} for p in self.proxies.values()],
                                                               "pageNumber": 1, "totalElements": len(self.proxies)}),
            ("GET", path("/llm-proxies/*")): lambda call: (200, copy.deepcopy(self.proxies[last(call)])) if last(call) in self.proxies
                                                     else (404, {"message": "LLM proxy not found"}),
            ("PUT", path("/llm-proxies/*/providers")): self.save_providers,
            ("GET", v2("/apis/*")): lambda call: (200, copy.deepcopy(self.entities[last(call)])),
            ("PUT", v2("/apis/*")): self.update_entity,
            ("POST", v2("/apis/*/_stop")): self.stop,
            ("DELETE", v2("/apis/*")): self.delete_entity,
            ("DELETE", path("/deployable/*")): self.delete_deployable,
            ("POST", v2("/apis/*/deployments")): self.deploy,
            ("POST", path("/catalog/sources/*/imports/mcp-server")): self.import_server,
            ("GET", SCOPE + "/catalog/items"):
                lambda call: listing(i for i in self.items.values() if i["sourceId"] == call.params["sourceId"]),
            ("POST", SCOPE + "/catalog/skills"): self.upload_skill,
            ("GET", SCOPE + "/catalog/api-tools/sources"):
                lambda call: listing({"id": i, "name": api["name"]} for i, api in self.apis.items()),
            ("POST", SCOPE + "/catalog/api-tools/_generateCapabilities"): self.generate,
            ("POST", SCOPE + "/catalog/mcp-tools/_importFromApis"): self.import_tools,
            ("DELETE", path("/mcp-proxies/*")): lambda call: (204, None),
            ("GET", SCOPE + "/workflow-tools"): lambda call: listing(self.workflows.values()),
            ("POST", SCOPE + "/workflow-tools"): self.create_workflow,
            ("POST", SCOPE + "/workflow-tools/validate"): self.validate_workflow,
            ("POST", path("/workflow-tools/*/publish")): self.publish_workflow,
            ("GET", path("/workflow-tools/*")): lambda call: (200, self.workflows[last(call)]),
            ("DELETE", path("/workflow-tools/*")): self.delete_workflow,
            ("POST", MCP): self.rpc,
            ("GET", CARD): lambda call: (200, self.card),
        }
        collections = {"model": "models", "knowledge": "knowledge", "agent": "agents", "mcp-server": "mcp-servers",
                       "skill": "skills"}
        for kind, collection in collections.items():
            routes[("GET", f"{SCOPE}/catalog/{collection}")] = lambda call, kind=kind: listing(self.of_kind(kind))
            routes[("PUT", path(f"/catalog/{collection}/*"))] = self.replace_item
            routes[("DELETE", path(f"/catalog/{collection}/*"))] = self.delete_item
            if kind in ("model", "knowledge", "agent"):
                routes[("POST", f"{SCOPE}/catalog/{collection}")] = self.create_item(kind)
        return routes


class Catalog(Seed):
    """A seed run against the world, with the files a test writes."""

    def setUp(self):
        super().setUp()
        self.world = World()
        self.answer(self.world.routes())
        self.env(**ENV)

    def run_seed(self):
        """What the run changed in Gamma. Generating the tools of an API only computes, and a server is read from here."""
        self.platform.calls.clear()
        aim_catalog.seed()
        return [(c.method, c.path.replace(SCOPE, "")) for c in self.platform.calls
                if c.method != "GET" and c.path.startswith(SCOPE) and not c.path.endswith("_generateCapabilities")]

    def records(self, kind=None):
        return [x for x in common.created() if x["product"] == aim_catalog.SECTION and kind in (None, x["kind"])]

    def sent(self, method, pattern):
        return self.platform.sent(method, path(pattern))

    def real_files(self):
        """The seed files of Acme Bakery that this module reads."""
        for file in REAL.rglob("*"):
            if file.is_file() and file.relative_to(REAL).parts[0] in MINE:
                self.seed_files({f"aim/{file.relative_to(REAL).as_posix()}": file.read_text(encoding="utf-8")})


CREDENTIAL = """\
name: Gemini key
service: google
credentials: {type: api-key, headerName: x-goog-api-key, value: "${KEY:-placeholder}"}
"""
OLLAMA = """\
name: Ollama
slug: ollama
visibility: EVERYONE
credential: Ollama key
connection: {type: openai-compatible, targetUri: "${OLLAMA_URL}/v1"}
models:
  - {name: "qwen3:1.7b", taskType: CHAT, summary: Small, pricingOverride: {inputPer1M: 50, outputPer1M: 50, currency: USD}}
  - {name: "qwen3:0.6b", taskType: CHAT, pricingOverride: {inputPer1M: 20, outputPer1M: 20, currency: USD}}
"""
OLLAMA_KEY = """\
name: Ollama key
credentials: {type: bearer, token: ollama}
"""
GEMINI = """\
name: Gemini
slug: gemini
credential: Gemini key
connection: {type: gemini, targetUri: "https://generativelanguage.googleapis.com/v1beta"}
models:
  - {name: gemini-3.5-flash-lite, registryRef: {templateId: google, modelId: gemini-3.5-flash-lite}}
"""
MODEL = """\
entityId: qwen
source: Acme Bakery
definition: {name: Qwen, queryName: "qwen3:1.7b", contextWindow: 40960, pricing: {inputPer1M: 50, outputPer1M: 50}}
"""
SERVER = """\
name: Acme Bakery MCP
entityId: mcp-server.acme-bakery-mcp
endpoint: ${BAKERY_MCP_URL}
description: The bank
"""
DOCUMENT = """\
entityId: fees
source: Acme Bakery
name: Fees
description: What it costs
content: |
  # Fees
  4.90 per month
"""
AGENT_FILE = "entityId: ace\nsource: Acme Bakery\nurl: ${BAKERY_AGENT_URL}\n"
TOOLS = "api: Acme Bakery Open API\n"
SKILL = "---\nname: complaints\ndescription: Takes a complaint.\nversion: 1.0.0\n---\n\n# Complaints\n\nListen first.\n"
MANUAL_SOURCE = {"id": "theirs", "sourceKind": "manual", "definition": {"type": "manual", "name": "Inline documents"}}


class AgentFromCard(Catalog):
    """A platform that reads a card itself (agent-registration: card): the agent is registered as Add agent > From agent card
    makes it, with the card whole and its risk classification as a field of its own."""

    PARSE = "/catalog/agents/_parseCard"

    def setUp(self):
        super().setUp()
        self.version("4.14.0-alpha.1", versions.APIM)
        self.seed_files({"aim/agents/acme-bakery-ace.yaml": AGENT_FILE + "metadata:\n  riskClassification: limited\n  team: desk\n"})
        self.answer({("POST", path("/catalog/agents/_parseCard")): self.parse})

    @staticmethod
    def parse(call):
        card = json.loads(call.json["card"])
        return 200, {"name": card["name"], "description": card.get("description"), "a2aCard": call.json["card"],
                     "entrypoints": [{"protocol": "A2A", "name": "JSONRPC", "url": "http://gateway/ace/", "transport": "JSONRPC"}]}

    def test_the_platform_reads_the_card_and_the_agent_is_registered_from_it(self):
        self.assertEqual([c for c in self.run_seed() if c[1] != "/catalog/sources"], [("POST", self.PARSE), ("POST", "/catalog/agents")])
        [sent] = self.sent("POST", "/catalog/agents$")
        self.assertEqual((sent.json["origin"], sent.json["riskClassification"], sent.json["metadata"]),
                         ("AGENT_CARD", "LIMITED", {"team": "desk"}))
        self.assertEqual(json.loads(sent.json["definition"]["a2aCard"])["name"], "Ace")
        self.assertEqual(sent.json["definition"]["entrypoints"][0]["url"], "http://gateway/ace/")

    def test_a_second_run_only_reads_the_card_again(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [("POST", self.PARSE)])

    def test_an_agent_replaced_keeps_its_owner(self):
        self.run_seed()
        agent = self.world.named("agent", "ace")
        agent["ownerId"] = "user-camille"
        self.seed_files({"aim/agents/acme-bakery-ace.yaml": AGENT_FILE + "metadata:\n  riskClassification: high\n"})
        self.assertEqual(self.run_seed(), [("POST", self.PARSE), ("PUT", f"/catalog/agents/{agent['id']}")])
        [sent] = self.sent("PUT", "/catalog/agents/*")
        self.assertEqual((sent.json["ownerId"], sent.json["riskClassification"]), ("user-camille", "HIGH"))

    def test_the_sponsor_the_file_names_is_the_id_of_that_user(self):
        self.answer({("GET", "/management/organizations/DEFAULT/users"): (200, {"data": [
            {"id": "user-camille", "source": "memory", "sourceId": "camille"},
            {"id": "user-2", "source": "memory", "sourceId": "camille.d"},
            {"id": "user-camille-g", "source": "gravitee", "sourceId": "camille", "status": "ARCHIVED"}]})})
        self.seed_files({"aim/agents/acme-bakery-ace.yaml": AGENT_FILE + "sponsor: {user: camille}\n"})
        aim_catalog.check()
        self.run_seed()
        [sent] = self.sent("POST", "/catalog/agents$")
        self.assertEqual(sent.json["sponsorId"], "user-camille")
        self.seed_files({"aim/agents/acme-bakery-ace.yaml": AGENT_FILE + "sponsor: {user: camille, source: memory}\n"})
        aim_catalog.check()
        self.assertEqual(self.run_seed(), [("POST", self.PARSE)], "the same sponsor, named with its source")

    def test_a_sponsor_that_is_no_user_stops_the_seed(self):
        self.answer({("GET", "/management/organizations/DEFAULT/users"): (200, {"data": []})})
        self.seed_files({"aim/agents/acme-bakery-ace.yaml": AGENT_FILE + "sponsor: {user: camille}\n"})
        with self.assertRaisesRegex(common.SeedError, "The user 'camille' is not known to API Management: it signs in once "
                                                      "first, or a group of the seed makes it"):
            self.run_seed()
        self.seed_files({"aim/agents/acme-bakery-ace.yaml": AGENT_FILE + "sponsor: camille\n"})
        with self.assertRaisesRegex(common.SeedError, r"The agent 'ace': its sponsor is \{user: NAME\} or "):
            aim_catalog.check()

    def test_a_sponsor_on_a_platform_that_keeps_none_stops_the_seed_before_any_call(self):
        self.version("4.13.6", versions.APIM)
        self.seed_files({"aim/agents/acme-bakery-ace.yaml": AGENT_FILE + "sponsor: {user: camille}\n"})
        with self.assertRaisesRegex(common.SeedError, "The agent 'ace' names a sponsor or is entered by hand: API "
                                                      "Management 4.14.0 and later, the build 4.14.0-alpha.1"):
            aim_catalog.check()
        self.assertEqual(self.platform.calls, [])


CUSTOM_AGENT = ("entityId: triage\nsource: Acme Bakery\ndefinition:\n  name: Triage\n  description: Sorts the new tickets\n"
                "metadata:\n  riskClassification: limited\n")


class AgentByHand(Catalog):
    """An agent that serves no card is an entry made by hand, as Add agent > Custom makes it, where the platform keeps one
    (agent-registration: card): its definition as the file gives it, origin CUSTOM, no card read."""

    def setUp(self):
        super().setUp()
        self.version("4.14.0-alpha.1", versions.APIM)
        self.seed_files({"aim/agents/acme-bakery-ace.yaml": CUSTOM_AGENT})

    def test_it_is_registered_from_its_definition_and_no_card_is_read(self):
        aim_catalog.check()
        self.assertEqual([c for c in self.run_seed() if c[1] != "/catalog/sources"], [("POST", "/catalog/agents")])
        [sent] = self.sent("POST", "/catalog/agents$")
        self.assertEqual((sent.json["definition"], sent.json["origin"], sent.json["riskClassification"]),
                         ({"name": "Triage", "description": "Sorts the new tickets"}, "CUSTOM", "LIMITED"))

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_a_file_with_both_or_neither_stops_the_seed_before_any_call(self):
        for text in (CUSTOM_AGENT + "url: http://triage\n", "entityId: triage\nsource: Acme Bakery\n"):
            with self.subTest(text=text):
                self.seed_files({"aim/agents/acme-bakery-ace.yaml": text})
                with self.assertRaisesRegex(common.SeedError, "The agent 'triage': its file gives the url of its card or its "
                                                              "definition, one of them"):
                    aim_catalog.check()
        for text in ("entityId: triage\nsource: Acme Bakery\ndefinition: {description: x}\n",
                     "entityId: triage\nsource: Acme Bakery\ndefinition: Triage\n"):
            with self.subTest(text=text):
                self.seed_files({"aim/agents/acme-bakery-ace.yaml": text})
                with self.assertRaisesRegex(common.SeedError, "The agent 'triage': its definition is a mapping with a name"):
                    aim_catalog.check()
        self.assertEqual(self.platform.calls, [])

    def test_a_platform_that_registers_from_a_card_only_stops_the_seed_before_any_call(self):
        self.version("4.13.6", versions.APIM)
        with self.assertRaisesRegex(common.SeedError, "The agent 'triage' names a sponsor or is entered by hand: API "
                                                      "Management 4.14.0 and later, the build 4.14.0-alpha.1"):
            aim_catalog.check()
        self.assertEqual(self.platform.calls, [])


class Credentials(Catalog):

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/credentials/gemini.yaml": CREDENTIAL})

    def test_a_credential_is_created_with_its_secret_and_recorded(self):
        self.assertEqual(self.run_seed(), [("POST", "/auth-profiles")])
        [credential] = self.world.credentials.values()
        self.assertEqual((credential["name"], credential["strategy"], credential["serviceId"]),
                         ("Gemini key", "API_KEY", "google"))
        self.assertEqual(self.world.secrets[credential["id"]],
                         {"type": "api-key", "headerName": "x-goog-api-key", "value": "placeholder"})
        self.assertEqual([(x["kind"], x["label"], x["name"]) for x in self.records()],
                         [("credential", "credentials", "Gemini key")])

    def test_a_credential_type_is_sent_as_the_strategy_the_platform_names_it(self):
        for kind, strategy in (("service-account", "SERVICE_ACCOUNT"), ("oauth2", "OAUTH2"), ("api_key", "API_KEY")):
            with self.subTest(kind=kind):
                self.seed_files({"aim/credentials/gemini.yaml": f"name: {kind}\ncredentials: {{type: {kind}}}\n"})
                self.run_seed()
                self.assertEqual(self.sent("POST", "/auth-profiles")[-1].json["strategy"], strategy)

    def test_a_file_that_needs_a_setting_is_skipped_while_it_is_empty(self):
        self.seed_files({"aim/credentials/gemini.yaml": "needs: GEMINI_KEY\n" + CREDENTIAL})
        self.assertEqual(self.run_seed(), [])
        self.assertIn("Skipped Gemini key: GEMINI_KEY is not set", self.output())
        self.env(GEMINI_KEY="AIza-real-key")
        self.assertEqual(self.run_seed(), [("POST", "/auth-profiles")])

    def test_a_secret_from_the_environment_is_stored_and_shown_nowhere(self):
        self.env(KEY="AIza-real-key")
        self.run_seed()
        [credential] = self.world.credentials.values()
        self.assertEqual(self.world.secrets[credential["id"]]["value"], "AIza-real-key")
        self.assertNotIn("AIza-real-key", self.output())
        self.assertNotIn("AIza-real-key", self.state.read_text(encoding="utf-8"))

    def test_a_second_run_with_the_same_secret_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_a_secret_the_file_changes_is_sent_again_in_an_update_and_the_credential_keeps_its_id(self):
        """A key mistyped in the settings, fixed, then Re-seed: the provider that names the credential gets the new key."""
        self.run_seed()
        [before] = self.world.credentials
        self.env(KEY="AIza-fixed-key")
        self.assertEqual(self.run_seed(), [("PUT", f"/auth-profiles/{before}")])
        self.assertEqual(list(self.world.credentials), [before])
        self.assertEqual(self.world.secrets[before]["value"], "AIza-fixed-key")
        self.assertIn("✓ Credential updated: Gemini key", self.output())
        self.assertEqual(self.run_seed(), [], "and only once")

    def test_a_credential_recorded_before_its_secret_had_a_fingerprint_is_updated_once(self):
        self.run_seed()
        common.save_created([{k: v for k, v in x.items() if k != "digest"} for x in common.created()])
        [credential] = self.world.credentials
        self.assertEqual(self.run_seed(), [("PUT", f"/auth-profiles/{credential}")])
        self.assertEqual(self.run_seed(), [])

    def test_a_credential_of_that_name_that_the_seed_did_not_create_stops_the_seed_and_is_left_alone(self):
        theirs = {"id": "theirs", "name": "Gemini key", "strategy": "BEARER"}
        self.world.credentials["theirs"] = dict(theirs)
        with self.assertRaisesRegex(common.SeedError, "The credential 'Gemini key' exists and was not created by this playground"):
            self.run_seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertEqual(self.world.credentials, {"theirs": theirs})

    def lose_the_answer(self, lost):
        """Gamma makes the credential, and the seed gets `lost` in place of its answer."""
        def made(call):
            self.world.create_credential(call)
            raise lost
        self.platform.add({("POST", SCOPE + "/auth-profiles"): made})

    def test_a_credential_whose_answer_was_lost_is_the_seeds_at_the_next_run(self):
        """A timeout after Gamma made it, or a seed stopped in the middle of the request: the next run does not stop on it."""
        for lost in (requests.ReadTimeout("slow"), KeyboardInterrupt()):
            with self.subTest(lost=type(lost).__name__):
                self.setUp()
                self.lose_the_answer(lost)
                with self.assertRaises((common.SeedError, KeyboardInterrupt)):
                    self.run_seed()
                self.assertEqual(self.records(), [], "nothing says yet that the seed made it")
                self.platform.add({("POST", SCOPE + "/auth-profiles"): self.world.create_credential})
                [made] = self.world.credentials
                self.assertEqual(self.run_seed(), [("PUT", f"/auth-profiles/{made}")], "not made a second time: its secret is sent again")
                self.assertEqual(list(self.world.credentials), [made])
                self.assertEqual([(x["name"], x["id"]) for x in self.records()], [("Gemini key", made)])
                self.assertIn("! Gemini key: made by an earlier seed that lost the platform's answer", self.output())

    def test_a_credential_deleted_by_hand_and_made_again_with_a_lost_answer_is_the_seeds_at_the_next_run(self):
        """The record names a credential that is gone: the create is noted all the same."""
        self.run_seed()
        self.world.credentials.clear()   # the person deletes it in the Gamma console
        self.lose_the_answer(requests.ReadTimeout("slow"))
        with self.assertRaises(common.SeedError):
            self.run_seed()
        self.platform.add({("POST", SCOPE + "/auth-profiles"): self.world.create_credential})
        [made] = self.world.credentials
        self.run_seed()
        self.assertEqual([(x["name"], x["id"]) for x in self.records()], [("Gemini key", made)])

    def test_a_refused_create_of_a_credential_deleted_by_hand_takes_back_the_note_and_leaves_the_record(self):
        self.run_seed()
        before = self.records()
        self.world.credentials.clear()
        self.platform.add({("POST", SCOPE + "/auth-profiles"): (400, {"message": "no"})})
        with self.assertRaises(common.HttpError):
            self.run_seed()
        self.assertEqual((self.records(), common.notes(aim_catalog.SECTION, "credential")), (before, []))

    def test_a_create_the_platform_refused_leaves_no_note_so_a_credential_someone_makes_later_is_not_taken(self):
        self.platform.add({("POST", SCOPE + "/auth-profiles"): (400, {"message": "no"})})
        with self.assertRaises(common.HttpError):
            self.run_seed()
        self.world.credentials["theirs"] = {"id": "theirs", "name": "Gemini key", "strategy": "BEARER"}
        with self.assertRaisesRegex(common.SeedError, "The credential 'Gemini key' exists and was not created by this playground"):
            self.run_seed()

    def test_a_file_without_what_the_seed_needs_says_what_is_missing(self):
        self.seed_files({"aim/credentials/gemini.yaml": "name: Key\n"})
        with self.assertRaisesRegex(common.SeedError, "gemini.yaml: credentials missing"):
            self.run_seed()


class Providers(Catalog):

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/credentials/gemini.yaml": CREDENTIAL, "aim/credentials/ollama.yaml": OLLAMA_KEY,
                         "aim/providers/a-gemini.yaml": GEMINI, "aim/providers/ollama.yaml": OLLAMA})

    def provider(self, provider_slug):
        return next(p for p in self.world.providers.values() if p["slug"] == provider_slug)

    def test_a_provider_is_created_with_its_declared_models_and_prices_and_recorded(self):
        self.run_seed()
        ollama = self.provider("ollama")
        self.assertEqual((ollama["visibility"], ollama["connection"]["targetUri"]),
                         ("EVERYONE", "http://ollama:11434/v1"))
        self.assertEqual({m["name"]: m["pricingOverride"]["inputPer1M"] for m in ollama["models"]},
                         {"qwen3:1.7b": 50, "qwen3:0.6b": 20})
        self.assertEqual([(x["name"], x["label"]) for x in self.records("provider")],
                         [("Gemini", "AI providers"), ("Ollama", "AI providers")])

    def test_a_model_that_the_registry_prices_is_declared_without_a_price(self):
        self.run_seed()
        declared = self.sent("POST", "/providers")[0].json["models"]
        self.assertEqual(declared, [{"name": "gemini-3.5-flash-lite",
                                     "registryRef": {"templateId": "google", "modelId": "gemini-3.5-flash-lite"}}])

    def test_a_provider_that_has_a_credential_uses_the_one_the_seed_made(self):
        self.run_seed()
        self.assertEqual(self.provider("gemini")["authProfileId"], next(iter(self.world.credentials)))

    def test_a_provider_whose_credential_is_not_seeded_says_so(self):
        (common.SEED_DIR / "aim/credentials/gemini.yaml").unlink()
        with self.assertRaisesRegex(common.SeedError, "The credential 'Gemini key' is not there"):
            self.run_seed()

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_models_that_have_no_id_are_left_as_they_are(self):
        self.run_seed()
        for provider in self.world.providers.values():
            for model in provider["models"]:
                model.pop("id")
                model.pop("pricingOverride", None)
        self.run_seed()
        self.assertEqual([m for m in self.platform.changes() if "/models/" in m[1] and m[0] == "PUT"], [])

    def test_a_changed_price_is_sent_for_that_model_alone(self):
        self.run_seed()
        self.seed_files({"aim/providers/ollama.yaml": OLLAMA.replace("outputPer1M: 50", "outputPer1M: 55")})
        self.assertEqual([method for method, _ in self.run_seed()], ["PUT"])
        [call] = self.sent("PUT", "/providers/*/models/*")
        self.assertEqual(call.json, {"pricingOverride": {"inputPer1M": 50, "outputPer1M": 55, "currency": "USD"}})
        self.assertEqual(self.run_seed(), [])

    def test_a_model_that_is_declared_no_more_is_dropped_by_saving_the_provider(self):
        self.run_seed()
        self.seed_files({"aim/providers/ollama.yaml": OLLAMA.split('  - {name: "qwen3:0.6b"')[0]})
        self.assertEqual([method for method, _ in self.run_seed()], ["PUT"])
        self.assertEqual([m["name"] for m in self.provider("ollama")["models"]], ["qwen3:1.7b"])

    def test_a_provider_that_changed_is_saved_with_all_its_models(self):
        self.run_seed()
        self.seed_files({"aim/providers/ollama.yaml": OLLAMA.replace("name: Ollama", "name: Ollama on the host")})
        self.assertEqual([method for method, _ in self.run_seed()], ["PUT"])
        [saved] = self.sent("PUT", "/providers/*")
        self.assertEqual(saved.json["name"], "Ollama on the host")
        self.assertEqual(len(saved.json["models"]), 2)

    def test_a_provider_with_the_slug_of_another_stops_the_seed_and_is_left_alone(self):
        self.world.providers["theirs"] = {"id": "theirs", "name": "My Ollama", "slug": "ollama", "models": []}
        with self.assertRaisesRegex(common.SeedError, r"The provider 'Ollama' \(ollama\) exists and was not created by this playground"):
            self.run_seed()
        self.assertEqual([method for method, _ in self.platform.changes() if method in ("PUT", "DELETE")], [])
        self.assertEqual(self.world.providers["theirs"]["name"], "My Ollama")

    def test_a_provider_with_the_name_of_another_stops_the_seed_too(self):
        self.world.providers["theirs"] = {"id": "theirs", "name": "Ollama", "slug": "my-ollama", "models": []}
        with self.assertRaisesRegex(common.SeedError, "The provider 'Ollama'"):
            self.run_seed()


class Items(Catalog):
    """Models, documents and agents, which the one manual source holds."""

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/models/qwen.yaml": MODEL, "aim/knowledge/fees.yaml": DOCUMENT,
                         "aim/agents/acme-bakery-ace.yaml": AGENT_FILE})

    def test_each_is_created_in_the_manual_source_which_the_seed_makes_once(self):
        self.assertEqual(self.run_seed(), [("POST", "/catalog/sources"), ("POST", "/catalog/models"),
                                           ("POST", "/catalog/knowledge"), ("POST", "/catalog/agents")])
        [source] = self.world.sources.values()
        self.assertEqual(source["definition"], {"type": "manual", "name": "Acme Bakery"})
        self.assertEqual({i["sourceId"] for i in self.world.items.values()}, {source["id"]})
        self.assertEqual([(x["kind"], x["label"], x["name"]) for x in self.records()],
                         [("model", "AI models", "Qwen"), ("knowledge", "knowledge documents", "Fees"),
                          ("agent", "agents", "Ace")])

    def test_a_manual_source_that_exists_under_another_name_is_used_and_left_as_it_is(self):
        self.world.sources["theirs"] = dict(MANUAL_SOURCE)
        self.run_seed()
        self.assertEqual({i["sourceId"] for i in self.world.items.values()}, {"theirs"})
        self.assertEqual(self.world.named("knowledge", "fees")["metadata"]["sourceName"], "Inline documents")
        self.assertEqual(self.world.sources, {"theirs": MANUAL_SOURCE})

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_an_agent_card_that_the_platform_stores_otherwise_is_not_sent_again(self):
        self.run_seed()
        stored = self.world.named("agent", "ace")["definition"]
        self.assertEqual(stored["capabilities"], {"streaming": False, "stateTransitionHistory": False})
        self.assertEqual(self.run_seed(), [])

    def test_a_document_that_changed_is_replaced_whole(self):
        self.run_seed()
        self.seed_files({"aim/knowledge/fees.yaml": DOCUMENT.replace("4.90", "5.90")})
        document = self.world.named("knowledge", "fees")
        self.assertEqual(self.run_seed(), [("PUT", f"/catalog/knowledge/{document['id']}")])
        [call] = self.sent("PUT", "/catalog/knowledge/*")
        content = call.json["definition"]["content"]
        self.assertIn("5.90", content)
        self.assertEqual(call.json["metadata"]["inlineBytes"], str(len(content.encode())))
        self.assertEqual(self.run_seed(), [])

    def test_a_document_renamed_is_replaced_in_place_with_one_record_under_its_new_name(self):
        self.run_seed()
        document = self.world.named("knowledge", "fees")
        self.seed_files({"aim/knowledge/fees.yaml": DOCUMENT.replace("name: Fees", "name: Fees and charges")})
        self.assertEqual(self.run_seed(), [("PUT", f"/catalog/knowledge/{document['id']}")])
        self.assertEqual([(x["name"], x["id"]) for x in self.records("knowledge")], [("Fees and charges", document["id"])])

    def test_a_document_has_what_the_console_reads_to_fill_its_row(self):
        self.run_seed()
        self.assertEqual(self.world.named("knowledge", "fees")["metadata"], {
            "family": "documents", "providerLabel": "Inline", "sourceName": "Acme Bakery", "origin": "inline",
            "resourceShape": "individual", "documentType": "Individual document", "technicalLabel": "fees",
            "delivery": "direct-resource", "location": "Inline content",
            "inlineBytes": str(len("# Fees\n4.90 per month\n"))})

    def test_an_agent_is_registered_from_its_card_with_the_address_of_its_interface(self):
        self.run_seed()
        definition = self.world.named("agent", "ace")["definition"]
        self.assertEqual((definition["name"], definition["url"]), ("Ace", "http://gateway/ace/"))
        self.assertNotIn("supportedInterfaces", definition)

    def test_a_card_of_an_older_version_keeps_its_url(self):
        old = {"name": "Old", "url": "http://old/a2a", "protocolVersion": "0.3.0"}
        self.assertEqual(aim_catalog.catalog_card(old), {"name": "Old", "url": "http://old/a2a"})

    def test_the_json_rpc_interface_of_a_card_is_its_address_and_its_security_requirements_its_security(self):
        card = {"name": "N", "securityRequirements": [{"bearer": []}],
                "supportedInterfaces": [{"url": "http://x/rest", "protocolBinding": "HTTP+JSON"},
                                        {"url": "http://x/rpc", "protocolBinding": "jsonrpc"}]}
        self.assertEqual(aim_catalog.catalog_card(card),
                         {"name": "N", "url": "http://x/rpc", "security": [{"bearer": []}]})

    def test_an_agent_that_does_not_answer_stops_the_seed_saying_whose_card(self):
        self.platform.add({("GET", CARD): 404})
        with self.assertRaisesRegex(common.SeedError, "The agent card of http://bakery-agent:8000: GET /.well-known"):
            self.run_seed()

    def test_an_item_with_the_entity_id_of_another_stops_the_seed_and_is_left_alone(self):
        for kind, entity_id in (("model", "qwen"), ("knowledge", "fees"), ("agent", "ace")):
            with self.subTest(kind=kind):
                self.world.__init__()
                common.save_created([])
                theirs = self.world.add_item(kind, f"{kind}.{entity_id}", "s", {"name": "Theirs"})
                self.platform.calls.clear()
                with self.assertRaisesRegex(common.SeedError, f"The {aim_catalog.noun(kind)} '{kind}.{entity_id}' exists and was not created by this playground"):
                    aim_catalog.seed()
                self.assertEqual(theirs["definition"], {"name": "Theirs"})
                self.assertEqual([m for m, _ in self.platform.changes() if m in ("PUT", "DELETE")], [])

    def test_two_items_of_one_kind_with_one_name_stop_the_seed_before_either_is_written(self):
        """The record keeps an item under its name: the second would take the first one's record."""
        for kind, file, entity, text, stop in (
                ("model", "aim/models/qwen-cloud.yaml", "qwen", MODEL, aim_catalog.check),
                ("knowledge", "aim/knowledge/fees-2.yaml", "fees", DOCUMENT, aim_catalog.check),
                ("agent", "aim/agents/ace-2.yaml", "ace", AGENT_FILE, self.run_seed)):
            with self.subTest(kind=kind):
                self.seed_files({file: text.replace(f"entityId: {entity}\n", f"entityId: {entity}-2\n")})
                with self.assertRaises(common.SeedError) as raised:
                    stop()
                self.assertEqual(sorted(re.findall("'([^']+)'", str(raised.exception))[:2]), [entity, f"{entity}-2"])
                self.assertIn(f"The {aim_catalog.LABELS[kind]} ", str(raised.exception))
                self.assertEqual(self.sent("POST", f"{aim_catalog.PATHS[kind]}$"), [])
                (common.SEED_DIR / file).unlink()

    def test_an_entity_id_is_a_slug(self):
        self.seed_files({"aim/models/qwen.yaml": MODEL.replace("entityId: qwen", "entityId: Qwen 1.7B")})
        with self.assertRaisesRegex(common.SeedError, "Qwen 1.7B: an entity id is made of lower case letters"):
            self.run_seed()


class Discovery(Catalog):
    """What the seed asks an MCP server, since the platform does not discover a private address."""

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/mcp-servers/bank.yaml": SERVER})

    def asked(self):
        return [(c.json["method"], c.headers.get("MCP-Protocol-Version"), c.headers.get("Mcp-Session-Id"))
                for c in self.platform.sent("POST", MCP)]

    def methods_asked(self):
        return [method for method, _, _ in self.asked()]

    def test_the_server_is_asked_what_it_offers_and_the_import_gets_the_result(self):
        self.run_seed()
        self.assertEqual(self.methods_asked(),
                         ["initialize", "notifications/initialized", "tools/list", "prompts/list", "resources/list"])
        [call] = self.sent("POST", "/catalog/sources/*/imports/mcp-server")
        self.assertEqual({k: call.json[k] for k in ("endpoint", "transport", "authType")},
                         {"endpoint": MCP, "transport": "http", "authType": "none"})
        self.assertEqual(call.json["discoverResult"], {
            "serverInfo": {"name": "Acme Bakery MCP", "version": "1.0.0"}, "protocolVersion": "2025-11-25",
            "capabilities": {"tools": {}, "prompts": {}, "resources": {}}, "instructions": "Accounts and cards",
            "tools": [{"name": "get_balance", "description": "Balance", "inputSchema": {"type": "object"},
                       "annotations": {"readOnlyHint": True}},
                      {"name": "transfer_funds", "description": "Transfer", "inputSchema": {"type": "object"}}],
            "prompts": [{"name": "dispute_charge", "description": "Dispute"}],
            "resources": [{"uri": "acme://policies/fees", "name": "fees", "mimeType": "text/markdown"}]})

    def test_the_server_is_asked_in_the_version_it_answers_and_in_its_session(self):
        self.world.mcp.update(protocol="2025-06-18", session="s-1")
        self.run_seed()
        self.assertEqual(self.asked(), [
            ("initialize", "2025-11-25", None), ("notifications/initialized", "2025-06-18", "s-1"),
            ("tools/list", "2025-06-18", "s-1"), ("prompts/list", "2025-06-18", "s-1"),
            ("resources/list", "2025-06-18", "s-1")])

    def test_a_list_in_pages_is_read_to_its_end(self):
        self.world.mcp["pages"] = 2
        self.run_seed()
        self.assertEqual(self.methods_asked().count("tools/list"), 2)
        self.assertEqual(len(self.world.of_kind("mcp-tool")), 2)

    def test_an_answer_in_an_event_stream_is_read(self):
        self.world.mcp["sse"] = True
        self.run_seed()
        self.assertEqual(len(self.world.of_kind("mcp-tool")), 2)

    def test_what_a_server_does_not_declare_is_not_asked(self):
        answer = self.world.rpc

        def tools_only(call):
            reply = answer(call)
            if call.json["method"] == "initialize":
                reply.body["result"]["capabilities"] = {"tools": {}}
            return reply
        self.platform.add({("POST", MCP): tools_only})
        self.run_seed()
        self.assertEqual(self.methods_asked(), ["initialize", "notifications/initialized", "tools/list"])

    def test_a_server_that_does_not_answer_stops_the_seed_before_any_write(self):
        self.platform.add({("POST", MCP): 502})
        with self.assertRaisesRegex(common.SeedError, "MCP initialize at http://bakery-mcp:8000: HTTP 502"):
            self.run_seed()
        self.assertEqual([c for c in self.platform.calls if c.path.startswith(SCOPE) and c.method != "GET"], [])

    def test_a_page_in_place_of_a_result_stops_the_seed_in_one_line(self):
        self.platform.add({("POST", MCP): (200, "<html>\n<body>Sign in</body>\n</html>", {"Content-Type": "text/html"})})
        with self.assertRaises(common.SeedError) as stopped:
            self.run_seed()
        self.assertEqual(str(stopped.exception), f"MCP initialize at {MCP}: no result in <html> <body>Sign in</body> </html>")

    def test_an_answer_without_a_result_stops_the_seed(self):
        error = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32600, "message": "bad"}}
        self.platform.add({("POST", MCP): (200, error)})
        with self.assertRaisesRegex(common.SeedError, "no result"):
            self.run_seed()


class McpServers(Catalog):

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/mcp-servers/bank.yaml": SERVER})

    def server(self):
        return self.world.named("mcp-server", "acme-bakery-mcp")

    def test_the_server_is_imported_under_its_own_source_described_and_recorded_with_its_source(self):
        changes = self.run_seed()
        server = self.server()
        self.assertEqual(changes, [("POST", "/catalog/sources"),
                                   ("POST", f"/catalog/sources/{server['sourceId']}/imports/mcp-server"),
                                   ("PUT", f"/catalog/mcp-servers/{server['id']}")])
        self.assertEqual((server["entityId"], server["extensions"]["endpoint"], server["extensions"]["description"]),
                         ("mcp-server.acme-bakery-mcp", MCP, "The bank"))
        self.assertEqual(self.world.sources[server["sourceId"]]["definition"], {"type": "mcp-gateway", "name": MCP})
        self.assertEqual([len(self.world.of_kind(k)) for k in ("mcp-tool", "mcp-prompt", "mcp-resource")], [2, 1, 1])
        [record] = self.records("mcp-server")
        self.assertEqual((record["id"], record["source"], record["label"]),
                         (server["id"], server["sourceId"], "MCP servers"))
        self.assertIn("2 tools, 1 prompts, 1 resources", self.output())

    def test_a_second_run_asks_the_server_again_and_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])
        self.assertEqual(len(self.platform.sent("POST", MCP)), 5)

    def test_a_server_whose_tools_changed_is_imported_again_and_described_again(self):
        self.run_seed()
        server_id = self.server()["id"]
        self.world.mcp["tools"][0]["description"] = "Balance of an account"
        self.assertEqual([method for method, _ in self.run_seed()], ["POST", "PUT"])
        self.assertEqual(self.server()["id"], server_id)
        self.assertEqual(self.server()["extensions"]["description"], "The bank")
        self.assertEqual(len(self.world.sources), 1)
        self.assertEqual(self.run_seed(), [])

    def test_a_server_that_moved_is_imported_again_and_the_stored_endpoint_follows(self):
        self.run_seed()
        server_id, source_id = self.server()["id"], self.server()["sourceId"]
        self.platform.add({("POST", MOVED): self.world.rpc})
        self.env(BAKERY_MCP_URL=MOVED)
        self.assertEqual(self.run_seed(), [("POST", f"/catalog/sources/{source_id}/imports/mcp-server"),
                                           ("PUT", f"/catalog/mcp-servers/{server_id}")])
        self.assertEqual((self.server()["id"], self.server()["sourceId"], self.server()["extensions"]["endpoint"]),
                         (server_id, source_id, MOVED))
        self.assertEqual(len(self.world.sources), 1)
        self.assertEqual(self.run_seed(), [])

    def test_a_description_that_changed_is_all_that_is_sent(self):
        self.run_seed()
        self.seed_files({"aim/mcp-servers/bank.yaml": SERVER.replace("The bank", "ACME's bank")})
        self.assertEqual(self.run_seed(), [("PUT", f"/catalog/mcp-servers/{self.server()['id']}")])
        self.assertEqual(self.server()["extensions"]["description"], "ACME's bank")

    def test_a_server_that_gives_itself_another_name_stops_the_seed_naming_both_entity_ids(self):
        self.world.mcp["name"] = "Acme Bakery"
        with self.assertRaisesRegex(common.SeedError, "calls itself 'Acme Bakery', so its entity id is mcp-server.acme-bakery and not mcp-server.acme-bakery-mcp"):
            self.run_seed()
        self.assertEqual(len(self.records("mcp-server")), 1)   # it was imported: removing the playground deletes it

    def test_a_server_of_that_entity_id_that_the_seed_did_not_create_stops_the_seed_and_is_left_alone(self):
        theirs = self.world.add_item("mcp-server", "mcp-server.acme-bakery-mcp", "s", {}, extensions={"endpoint": "http://x"})
        with self.assertRaisesRegex(common.SeedError, "The MCP server 'Acme Bakery MCP'"):
            self.run_seed()
        self.assertEqual(self.sent("POST", "/catalog/sources/*/imports/mcp-server"), [])
        self.assertEqual([method for method, _ in self.platform.changes() if method in ("PUT", "DELETE")], [])
        self.assertEqual(theirs["extensions"], {"endpoint": "http://x"})

    def test_a_server_at_that_endpoint_that_the_seed_did_not_create_stops_the_seed_too(self):
        self.world.add_item("mcp-server", "mcp-server.mine", "s", {}, extensions={"endpoint": MCP})
        with self.assertRaisesRegex(common.SeedError, r"The MCP server 'Acme Bakery MCP' \(http://bakery-mcp:8000\) exists"):
            self.run_seed()


class Skills(Catalog):

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/skills/complaints/SKILL.md": SKILL,
                         "aim/skills/complaints/references/escalation.md": "Hand over money.\n"})

    def package(self):
        upload = self.sent("POST", "/catalog/skills")[-1]
        return zipfile.ZipFile(io.BytesIO(upload.files["file"][1]))

    def test_the_skill_is_uploaded_as_a_zip_of_its_folder_and_recorded(self):
        self.assertEqual(self.run_seed(), [("POST", "/catalog/skills")])
        package = self.package()
        self.assertIsNone(package.testzip())
        self.assertEqual(sorted(package.namelist()), ["complaints/SKILL.md", "complaints/references/escalation.md"])
        text = package.read("complaints/SKILL.md").decode()
        self.assertEqual(yaml.safe_load(text.split("---")[1]),
                         {"name": "complaints", "description": "Takes a complaint.", "version": "1.0.0"})
        self.assertIn("# Complaints", text)
        self.assertEqual([(x["label"], x["name"]) for x in self.records("skill")], [("skills", "complaints")])

    def test_a_binary_file_is_zipped_as_it_is_and_what_running_a_script_leaves_stays_out(self):
        folder = common.SEED_DIR / "aim/skills/complaints"
        for file, data in (("assets/logo.png", b"\x89PNG\r\n\x1a\n\xff"), ("scripts/__pycache__/x.cpython-312.pyc", b"\xff\x00"),
                           (".cache/state", b"\xff")):
            (folder / file).parent.mkdir(parents=True, exist_ok=True)
            (folder / file).write_bytes(data)
        self.assertEqual(self.run_seed(), [("POST", "/catalog/skills")])
        package = self.package()
        self.assertEqual(sorted(package.namelist()), ["complaints/SKILL.md", "complaints/assets/logo.png",
                                                      "complaints/references/escalation.md"])
        self.assertEqual(package.read("complaints/assets/logo.png"), b"\x89PNG\r\n\x1a\n\xff")
        self.assertEqual(self.run_seed(), [])

    def test_a_hidden_folder_beside_the_skills_is_no_skill(self):
        self.seed_files({"aim/skills/.git/HEAD": "ref: refs/heads/main\n"})
        self.assertEqual(self.run_seed(), [("POST", "/catalog/skills")])
        self.assertEqual([x["name"] for x in self.records("skill")], ["complaints"])

    def test_it_is_sent_as_a_file_and_not_as_json(self):
        self.run_seed()
        [call] = self.sent("POST", "/catalog/skills")
        self.assertEqual(call.files["file"][0], "complaints.zip")
        self.assertNotIn("Content-Type", call.headers)

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_a_file_that_changed_deletes_the_skill_and_uploads_it_again(self):
        self.run_seed()
        old = self.world.named("skill", "complaints")["id"]
        self.seed_files({"aim/skills/complaints/references/escalation.md": "Hand over money and cards.\n"})
        self.assertEqual(self.run_seed(), [("DELETE", f"/catalog/skills/{old}"), ("POST", "/catalog/skills")])
        self.assertIn("and cards", self.package().read("complaints/references/escalation.md").decode())
        self.assertEqual(len(self.world.of_kind("skill")), 1)
        self.assertEqual(self.run_seed(), [])

    def upload_loses_its_answer(self):
        def made(call):   # the platform makes the skill, and the seed never gets the answer
            self.world.upload_skill(call)
            raise requests.ReadTimeout("slow")
        self.platform.add({("POST", SCOPE + "/catalog/skills"): made})
        with self.assertRaises(common.SeedError):
            self.run_seed()
        self.platform.add({("POST", SCOPE + "/catalog/skills"): self.world.upload_skill})
        self.run_seed()
        [skill] = self.world.of_kind("skill")
        self.assertEqual([x["id"] for x in self.records("skill")], [skill["id"]])

    def test_a_skill_replaced_whose_answer_was_lost_is_the_seeds_at_the_next_run(self):
        self.run_seed()
        self.seed_files({"aim/skills/complaints/references/escalation.md": "Hand over money and cards.\n"})
        self.upload_loses_its_answer()

    def test_a_skill_deleted_by_hand_and_uploaded_again_with_a_lost_answer_is_the_seeds_at_the_next_run(self):
        self.run_seed()
        del self.world.items[self.world.named("skill", "complaints")["id"]]   # the person deletes it in the Gamma console
        self.upload_loses_its_answer()

    def test_a_skill_without_a_front_matter_with_a_name_and_a_description_is_refused_before_any_call(self):
        for text in ("# No front matter\n", "---\nname: x\n---\n", "---\ndescription: y\n---\n"):
            with self.subTest(text=text):
                self.seed_files({"aim/skills/complaints/SKILL.md": text})
                with self.assertRaisesRegex(common.SeedError, "complaints/SKILL.md must start with a front matter"):
                    aim_catalog.seed()
        (common.SEED_DIR / "aim/skills/complaints/SKILL.md").write_bytes(b"---\nname: \xff\n---\n")
        with self.assertRaisesRegex(common.SeedError, "complaints/SKILL.md is not UTF-8 text"):
            aim_catalog.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_front_matter_that_is_a_bomb_of_pairs_or_no_yaml_stops_the_seed_on_one_line(self):
        for text, why in (("---\n" + doubling(22) + "---\n", "merges mappings with << keys"), ("---\nx: 2026-13-45\n---\n", "it is not valid YAML$")):
            with self.subTest(why=why):
                self.seed_files({"aim/skills/complaints/SKILL.md": text})
                with self.assertRaisesRegex(common.SeedError, f"complaints/SKILL.md: .*{why}"):
                    aim_catalog.seed()

    def test_a_skill_of_that_name_that_the_seed_did_not_create_stops_the_seed_and_is_left_alone(self):
        theirs = self.world.add_item("skill", "skill.complaints", "builtin", {})
        with self.assertRaisesRegex(common.SeedError, "The skill 'complaints' exists and was not created by this playground"):
            self.run_seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertIn(theirs["id"], self.world.items)


class ApiTools(Catalog):

    def setUp(self):
        super().setUp()
        self.world.apis["api-1"] = {"name": "Acme Bakery Open API", "operations": ["listBranches", "getBranch"]}
        self.seed_files({"aim/api-tools/open.yaml": TOOLS})

    def test_the_tools_of_the_api_are_imported_and_recorded_by_their_source(self):
        self.assertEqual(self.run_seed(), [("POST", "/catalog/mcp-tools/_importFromApis")])
        self.assertEqual(sorted(i["entityId"] for i in self.world.of_kind("mcp-tool")),
                         ["mcp-tool.acme-bakery-open-api-getbranch", "mcp-tool.acme-bakery-open-api-listbranches"])
        [source] = self.world.sources.values()
        self.assertEqual([(x["id"], x["label"], x["name"]) for x in self.records("api-tools")],
                         [(source["id"], "API tools", "Acme Bakery Open API")])

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_the_record_keeps_the_fingerprint_of_what_was_imported_and_tools_that_differ_from_it_are_replaced(self):
        self.run_seed()
        [call] = self.sent("POST", "/catalog/mcp-tools/_importFromApis")
        [record] = self.records("api-tools")
        self.assertEqual(record["digest"], aim_catalog.digest_of(call.json["tools"]))
        common.record(aim_catalog.SECTION, "api-tools", "API tools", record["name"], record["id"],
                      digest=aim_catalog.digest_of([{"definition": {"outputSchema": {}}}]))
        self.assertEqual([m for m, p in self.run_seed()], ["DELETE", "POST"])

    def test_the_studios_the_seed_made_go_before_tools_that_changed_so_that_none_holds_them(self):
        self.run_seed()
        common.record("aim-proxies", "studio", "MCP studios", "Acme Bakery Toolkit", "studio-1", digest="x")
        common.record("aim-proxies", "mcp-proxy", "MCP proxy APIs", "Acme Bakery MCP", "proxy-1")
        old = next(iter(self.world.sources))
        self.world.apis["api-1"]["operations"].append("listRates")
        self.assertEqual(self.run_seed(), [("DELETE", "/mcp-proxies/studio-1"), ("DELETE", f"/catalog/sources/{old}"),
                                           ("POST", "/catalog/mcp-tools/_importFromApis")])
        self.assertIn("Studio 'Acme Bakery Toolkit' deleted: it is made again from the new tools", self.output())

    def test_a_studio_is_left_alone_while_the_tools_are_up_to_date(self):
        self.run_seed()
        common.record("aim-proxies", "studio", "MCP studios", "Acme Bakery Toolkit", "studio-1", digest="x")
        self.assertEqual(self.run_seed(), [])

    def test_tools_that_changed_are_deleted_with_their_source_and_imported_again(self):
        self.run_seed()
        old = next(iter(self.world.sources))
        self.world.apis["api-1"]["operations"].append("listRates")
        self.assertEqual(self.run_seed(), [("DELETE", f"/catalog/sources/{old}"),
                                           ("POST", "/catalog/mcp-tools/_importFromApis")])
        self.assertEqual(len(self.world.of_kind("mcp-tool")), 3)
        self.assertEqual([x["id"] for x in self.records("api-tools")], list(self.world.sources))

    def test_tools_replaced_whose_answer_was_lost_are_the_seeds_at_the_next_run(self):
        self.run_seed()
        self.world.apis["api-1"]["operations"].append("listRates")

        def made(call):   # the platform imports the new tools, and the seed never gets the answer
            self.world.import_tools(call)
            raise requests.ReadTimeout("slow")
        self.platform.add({("POST", SCOPE + "/catalog/mcp-tools/_importFromApis"): made})
        with self.assertRaises(common.SeedError):
            self.run_seed()
        self.platform.add({("POST", SCOPE + "/catalog/mcp-tools/_importFromApis"): self.world.import_tools})
        self.run_seed()
        self.assertEqual([x["id"] for x in self.records("api-tools")], list(self.world.sources))

    def test_the_studios_deleted_for_new_tools_lose_their_record_at_once(self):
        self.run_seed()
        common.record("aim-proxies", "studio", "MCP studios", "Acme Bakery Toolkit", "studio-1", digest="x")
        self.world.apis["api-1"]["operations"].append("listRates")
        self.platform.add({("POST", SCOPE + "/catalog/mcp-tools/_importFromApis"): (400, {"message": "refused"})})
        with self.assertRaises(common.SeedError):
            self.run_seed()
        self.assertEqual([x for x in common.created() if x["kind"] == "studio"], [], "the studio is gone, and so is its record")

    def test_an_api_that_cannot_give_tools_stops_the_seed_saying_what_it_needs(self):
        self.world.apis.clear()
        with self.assertRaisesRegex(common.SeedError, "No API named 'Acme Bakery Open API' can give tools: it must be a v4 HTTP proxy API"):
            self.run_seed()

    def test_an_api_that_the_catalog_lists_a_moment_after_it_was_made_is_waited_for(self):
        asked = []

        def late(call):   # the catalog lists nothing the first two times it is asked
            asked.append(1)
            return listing({"id": i, "name": api["name"]} for i, api in self.world.apis.items() if len(asked) > 2)
        self.platform.add({("GET", SCOPE + "/catalog/api-tools/sources"): late})
        self.run_seed()
        self.assertGreaterEqual(len(asked), 3)
        self.assertGreater(len(self.clock.sleeps), 0, "it waited")
        self.assertEqual(len(self.world.of_kind("mcp-tool")), 2)

    def test_an_openapi_page_that_gives_errors_or_no_operation_stops_the_seed(self):
        self.world.apis["api-1"]["errors"] = ["no\nservers"]
        with self.assertRaisesRegex(common.SeedError, "gives no tools: no servers"):
            self.run_seed()
        self.world.apis["api-1"].update(errors=[], operations=[])
        with self.assertRaisesRegex(common.SeedError, "gives no tools: it has no operation"):
            self.run_seed()

    def test_a_playground_without_the_file_has_no_tools_of_an_api_and_does_not_look_for_the_api(self):
        (common.SEED_DIR / "aim/api-tools/open.yaml").unlink()
        self.seed_files({"aim/models/qwen.yaml": MODEL})
        self.run_seed()
        self.assertEqual(self.records("api-tools"), [])
        self.assertEqual(self.sent("GET", "/catalog/api-tools/sources"), [])


WORKFLOW = """\
name: order_cake
description: Checks the shop, then places the order
sources:
  - {source: bakery, api: Acme Bakery Open API, headerName: X-Gravitee-Api-Key, apiKey: "${BAKERY_TOOL_KEY}"}
arazzo: |
  arazzo: 1.1.0
  info: {title: Order a cake, version: 1.0.0}
  sourceDescriptions:
    - {name: bakery, url: "apim://api/<api:Acme Bakery Open API>", type: openapi}
  workflows:
    - workflowId: order
      steps:
        - {stepId: shop, operationId: getBranch}
canvas: |
  {"version": 1, "meta": {"sources": [{"apiId": "<api:Acme Bakery Open API>", "sourceRef": "bakery"}]}}
"""


class WorkflowTools(Catalog):
    """A workflow tool is made as the console makes one from an Arazzo document, then published to the catalog."""

    def setUp(self):
        super().setUp()
        self.world.apis["api-1"] = {"name": "Acme Bakery Open API", "operations": ["getBranch"]}
        self.env(BAKERY_TOOL_KEY="bakery-key")
        self.seed_files({"aim/workflow-tools/order.yaml": WORKFLOW})

    def made(self):
        [workflow] = self.world.workflows.values()
        return workflow

    def test_it_is_made_with_a_credential_per_source_its_document_and_canvas_then_published(self):
        changes = self.run_seed()
        self.assertEqual(changes, [("POST", "/workflow-tools/validate"), ("POST", "/auth-profiles"),
                                   ("POST", "/workflow-tools"), ("POST", f"/workflow-tools/{self.made()['id']}/publish")])
        [credential] = self.world.credentials.values()
        self.assertEqual((credential["name"], credential["strategy"]), ("order_cake · bakery", "API_KEY"))
        self.assertEqual(self.world.secrets[credential["id"]], {"type": "api-key", "headerName": "X-Gravitee-Api-Key", "value": "bakery-key"})
        workflow = self.made()
        self.assertIn("apim://api/api-1", workflow["draftArazzo"])
        self.assertEqual(json.loads(workflow["graphState"])["meta"]["sources"][0]["apiId"], "api-1")
        self.assertEqual(workflow["sourceAuth"], [{"sourceRef": "bakery", "apiEntityId": "api-1", "authProfileId": credential["id"]}])
        self.assertEqual(workflow["status"], "ACTIVE")
        self.assertEqual([i["entityId"] for i in self.world.of_kind("mcp-tool")], ["mcp-tool.order_cake"])
        self.assertEqual(sorted(x["kind"] for x in self.records()), ["workflow-credential", "workflow-tool"])

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_one_made_but_not_published_is_published(self):
        self.run_seed()
        self.made()["status"] = "DRAFT"
        self.assertEqual(self.run_seed(), [("POST", f"/workflow-tools/{self.made()['id']}/publish")])

    def test_a_document_that_changed_releases_the_studios_and_is_made_again_with_new_credentials(self):
        self.run_seed()
        common.record("aim-proxies", "studio", "MCP studios", "Acme Bakery Toolkit", "studio-1", digest="x")
        old, [old_credential] = self.made()["id"], list(self.world.credentials)
        self.seed_files({"aim/workflow-tools/order.yaml": WORKFLOW.replace("Checks the shop", "Checks the branch")})
        self.assertEqual(self.run_seed()[:4], [("POST", "/workflow-tools/validate"), ("DELETE", "/mcp-proxies/studio-1"),
                                               ("DELETE", f"/workflow-tools/{old}"), ("DELETE", f"/auth-profiles/{old_credential}")])
        self.assertEqual(self.made()["description"], "Checks the branch, then places the order")
        self.assertEqual(len(self.world.credentials), 1)
        self.assertEqual(len(self.records()), 2)

    def test_a_document_the_platform_refuses_stops_the_seed_with_its_issues_before_anything_is_made(self):
        self.seed_files({"aim/workflow-tools/order.yaml": WORKFLOW.replace("arazzo: 1.1.0", "arazzo: 1.1.0\n  x-note: not arazzo")})
        with self.assertRaisesRegex(common.SeedError, "Workflow 'order_cake': the platform refuses its document: workflows\\[0\\]: steps is required"):
            self.run_seed()
        self.assertEqual((self.world.workflows, self.world.credentials), ({}, {}))

    def test_a_name_a_studio_would_refuse_stops_the_seed_before_anything_is_made(self):
        self.seed_files({"aim/workflow-tools/order.yaml": WORKFLOW.replace("name: order_cake", "name: Order a cake")})
        with self.assertRaisesRegex(common.SeedError, "Workflow 'Order a cake': its name is the name of its MCP tool"):
            self.run_seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_source_the_document_does_not_describe_stops_the_seed(self):
        self.seed_files({"aim/workflow-tools/order.yaml": WORKFLOW.replace("{source: bakery,", "{source: shop,")})
        with self.assertRaisesRegex(common.SeedError, "the document has no source 'shop' at apim://api/<api:Acme Bakery Open API>"):
            self.run_seed()

    def test_an_api_no_source_names_stops_the_seed(self):
        self.seed_files({"aim/workflow-tools/order.yaml": WORKFLOW.replace('"<api:Acme Bakery Open API>", "sourceRef"', '"<api:Other API>", "sourceRef"')})
        with self.assertRaisesRegex(common.SeedError, "the canvas names the API 'Other API', which no source of the file is"):
            self.run_seed()

    def test_a_document_that_is_no_yaml_or_no_mapping_stops_the_seed_on_one_line(self):
        for arazzo, why in (("arazzo: |\n  arazzo: 1.1.0\n  info: [unclosed\n", "The document of the workflow 'order_cake': it is not valid YAML"),
                            ("arazzo: |\n  - just a list\n", "Workflow 'order_cake': its arazzo is no Arazzo document"),
                            ("arazzo: [not, a, text]\n", "Workflow 'order_cake': arazzo and canvas are texts"),
                            ("arazzo: |\n  sourceDescriptions: 5\n", "sourceDescriptions is a list of sources"),
                            ("arazzo: |\n  sourceDescriptions: [{name: [x], url: y}]\n", "sourceDescriptions is a list of sources")):
            with self.subTest(why=why):
                self.seed_files({"aim/workflow-tools/order.yaml": WORKFLOW.split("arazzo: |")[0] + arazzo})
                with self.assertRaisesRegex(common.SeedError, why):
                    self.run_seed()
                self.assertEqual(self.platform.changes(), [])

    def test_a_credential_left_by_a_workflow_the_platform_refused_goes_and_is_made_again(self):
        self.platform.add({("POST", SCOPE + "/workflow-tools"): lambda call: (400, {"message": "sourceAuth refused"})})
        with self.assertRaises(common.HttpError):
            self.run_seed()
        [left] = self.world.credentials
        self.platform.add({("POST", SCOPE + "/workflow-tools"): self.world.create_workflow})
        self.assertIn(("DELETE", f"/auth-profiles/{left}"), self.run_seed())
        [credential] = self.world.credentials
        self.assertEqual(self.made()["sourceAuth"][0]["authProfileId"], credential)
        self.assertEqual(sorted((x["kind"], x["id"]) for x in self.records()),
                         [("workflow-credential", credential), ("workflow-tool", self.made()["id"])])

    def test_a_credential_whose_answer_was_lost_is_the_seeds_at_the_next_run_and_is_made_again(self):
        def made(call):
            self.world.create_credential(call)
            raise requests.ReadTimeout("slow")
        self.platform.add({("POST", SCOPE + "/auth-profiles"): made})
        with self.assertRaises(common.SeedError):
            self.run_seed()
        [lost] = self.world.credentials
        self.platform.add({("POST", SCOPE + "/auth-profiles"): self.world.create_credential})
        self.run_seed()
        self.assertNotIn(lost, self.world.credentials)
        self.assertEqual(len(self.world.credentials), 1)
        self.assertIn("! order_cake · bakery: made by an earlier seed that lost the platform's answer", self.output())

    def test_a_credential_of_that_name_that_the_seed_did_not_create_stops_the_seed_and_is_left_alone(self):
        self.world.credentials["theirs"] = {"id": "theirs", "name": "order_cake · bakery", "strategy": "API_KEY"}
        with self.assertRaisesRegex(common.SeedError, "The workflow credential 'order_cake · bakery' exists and was not created by this playground"):
            self.run_seed()
        self.assertIn("theirs", self.world.credentials)
        self.assertEqual(self.world.workflows, {})

    def test_a_workflow_of_that_name_that_the_seed_did_not_create_stops_the_seed_and_is_left_alone(self):
        self.world.workflows["theirs"] = {"id": "theirs", "name": "order_cake", "status": "ACTIVE"}
        with self.assertRaisesRegex(common.SeedError, "The workflow tool 'order_cake' exists and was not created by this playground"):
            self.run_seed()
        self.assertIn("theirs", self.world.workflows)

    def test_a_removal_deletes_the_workflow_then_its_credential(self):
        self.run_seed()
        self.platform.calls.clear()
        aim_catalog.remove(common.created())
        self.assertEqual([re.sub(r"/[^/]+$", "", p.replace(SCOPE, "")) for m, p in self.platform.changes() if m == "DELETE"],
                         ["/workflow-tools", "/auth-profiles"])
        self.assertEqual((self.world.workflows, self.world.credentials, self.world.of_kind("mcp-tool")), ({}, {}, []))


ANTHROPIC_SOURCE = """\
name: Anthropic
kind: anthropic
baseUrl: http://relay:8000/anthropic
format: ANTHROPIC
auth: {type: API_KEY, headerName: x-api-key}
"""
ONPREM_SOURCE = """\
name: On-prem
kind: ollama
baseUrl: http://relay:8000/ollama/v1
format: OPEN_AI_COMPATIBLE
auth: {type: BEARER}
"""
HAIKU = """\
entityId: claude-haiku
source: Anthropic
definition: {name: Claude Haiku, queryName: claude-haiku-5-5, pricing: {inputPer1M: 1, outputPer1M: 5, currency: USD}}
"""
GEMMA = """\
entityId: gemma
source: On-prem
definition: {name: Gemma, queryName: "gemma4:e4b", pricing: {inputPer1M: 0, outputPer1M: 0, currency: USD}}
"""
PROXY = """\
api: LLM Gateway
providers:
  - source: Anthropic
    credentials: {apiKey: "${ANTHROPIC_API_KEY}"}
    models:
      - {model: claude-haiku, aliases: [fast]}
  - source: On-prem
    credentials: {bearer: ollama}
    secondary: true
    models:
      - {model: gemma, aliases: [fast, smart], parametersOverride: '{"reasoning_effort": "none"}'}
"""
MODEL_FILES = {"aim/model-sources/anthropic.yaml": ANTHROPIC_SOURCE, "aim/model-sources/on-prem.yaml": ONPREM_SOURCE,
               "aim/models/claude-haiku.yaml": HAIKU, "aim/models/gemma.yaml": GEMMA}


class ModelSources(Catalog):
    """A model source, one of each kind, and the models that go into it."""

    def setUp(self):
        super().setUp()
        self.seed_files(MODEL_FILES)

    def source(self, kind):
        return next(s for s in self.world.sources.values() if s["sourceKind"] == f"llm.provider.{kind}")

    def source_named(self, name):
        return next(s for s in self.world.sources.values() if s["definition"]["name"] == name)

    def test_each_is_created_of_its_kind_with_its_definition_and_recorded(self):
        self.assertEqual(self.run_seed()[:2], [("POST", "/catalog/sources"), ("POST", "/catalog/sources")])
        self.assertEqual(self.source("anthropic")["definition"], {
            "type": "llm-provider", "name": "Anthropic", "baseUrl": "http://relay:8000/anthropic", "format": "ANTHROPIC",
            "authMethod": {"type": "API_KEY", "headerName": "x-api-key"}})
        self.assertEqual([(x["name"], x["id"]) for x in self.records("model-source")],
                         [("Anthropic", self.source("anthropic")["id"]), ("On-prem", self.source("ollama")["id"])])

    def test_a_model_that_names_a_model_source_goes_into_it_and_its_record_says_which(self):
        self.run_seed()
        source = self.source("anthropic")
        self.assertEqual(self.world.named("model", "claude-haiku")["sourceId"], source["id"])
        [record] = [x for x in self.records("model") if x["name"] == "Claude Haiku"]
        self.assertEqual(record["modelSource"], source["id"])
        self.assertFalse([s for s in self.world.sources.values() if s["sourceKind"] == "manual"])

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_a_source_that_changed_is_replaced_whole_and_keeps_its_id(self):
        self.run_seed()
        source = self.source("anthropic")
        self.seed_files({"aim/model-sources/anthropic.yaml": ANTHROPIC_SOURCE.replace("relay:8000", "relay:9000")})
        self.assertEqual(self.run_seed(), [("PUT", f"/catalog/sources/{source['id']}")])
        self.assertEqual(self.source("anthropic")["definition"]["baseUrl"], "http://relay:9000/anthropic")
        self.assertEqual(self.run_seed(), [])

    def test_a_source_renamed_is_one_record_under_its_new_name(self):
        self.run_seed()
        self.seed_files({"aim/model-sources/anthropic.yaml": ANTHROPIC_SOURCE.replace("name: Anthropic", "name: Claude")
                         .replace("source: Anthropic", "source: Claude"), "aim/models/claude-haiku.yaml": HAIKU.replace("source: Anthropic", "source: Claude")})
        self.run_seed()
        self.assertEqual([x["name"] for x in self.records("model-source")], ["On-prem", "Claude"])

    def test_a_source_whose_kind_changed_is_deleted_with_its_models_which_are_made_again_in_the_new_one(self):
        self.run_seed()
        old = self.source("ollama")
        self.seed_files({"aim/model-sources/on-prem.yaml": ONPREM_SOURCE.replace("kind: ollama", "kind: vllm")})
        self.run_seed()
        new = self.source("vllm")
        self.assertNotIn(old["id"], self.world.sources)
        self.assertEqual(self.world.named("model", "gemma")["sourceId"], new["id"])
        self.assertEqual([(x["name"], x["id"]) for x in self.records("model-source")], [("Anthropic", self.source("anthropic")["id"]),
                                                                                       ("On-prem", new["id"])])
        self.assertEqual(self.run_seed(), [])

    def test_a_source_renamed_and_of_another_kind_at_once_is_its_file_so_the_old_one_goes_with_its_models(self):
        self.run_seed()
        old = self.source("ollama")
        self.seed_files({"aim/model-sources/on-prem.yaml": ONPREM_SOURCE.replace("kind: ollama", "kind: vllm")
                         .replace("name: On-prem", "name: Local"), "aim/models/gemma.yaml": GEMMA.replace("source: On-prem", "source: Local")})
        self.run_seed()
        new = self.source("vllm")
        self.assertNotIn(old["id"], self.world.sources)
        self.assertEqual(self.world.named("model", "gemma")["sourceId"], new["id"])
        self.assertEqual([(x["name"], x["id"], x["file"]) for x in self.records("model-source")],
                         [("Anthropic", self.source("anthropic")["id"], "anthropic.yaml"), ("Local", new["id"], "on-prem.yaml")])
        self.assertEqual(self.run_seed(), [])

    def test_a_source_whose_record_names_another_file_or_none_gets_its_file_and_nothing_is_written(self):
        self.run_seed()
        common.save_created([{k: v for k, v in x.items() if k != "file"} for x in common.created()])
        self.assertEqual(self.run_seed(), [])
        self.assertEqual([x["file"] for x in self.records("model-source")], ["anthropic.yaml", "on-prem.yaml"])
        (common.SEED_DIR / "aim/model-sources/on-prem.yaml").unlink()
        self.seed_files({"aim/model-sources/local.yaml": ONPREM_SOURCE})
        self.assertEqual(self.run_seed(), [])
        self.assertEqual(sorted(x["file"] for x in self.records("model-source")), ["anthropic.yaml", "local.yaml"])

    def test_a_source_of_that_kind_the_seed_did_not_create_is_left_alone(self):
        theirs = {"id": "theirs", "sourceKind": "llm.provider.anthropic", "definition": {"type": "llm-provider", "name": "Mine"}}
        for one_per_kind in (True, False):
            with self.subTest(one_per_kind=one_per_kind):
                self.setUp()
                self.world.one_source_per_kind = one_per_kind
                self.world.sources["theirs"] = copy.deepcopy(theirs)
                if one_per_kind:   # the create gives theirs back: the seed stops and records nothing of it
                    with self.assertRaisesRegex(common.SeedError, "'Mine' and 'Anthropic' are both of kind anthropic"):
                        self.run_seed()
                    self.assertEqual(common.notes(aim_catalog.SECTION, "model-source"), [])
                    self.assertNotIn("theirs", [x["id"] for x in common.created()])
                    self.assertFalse([x for x in common.created() if x["name"] == "Anthropic"])
                else:
                    self.run_seed()
                    self.assertNotEqual(self.source_named("Anthropic")["id"], "theirs")
                self.assertEqual(self.world.sources["theirs"], theirs)
                self.assertEqual([m for m, _ in self.platform.changes() if m in ("PUT", "DELETE")], [])

    def test_a_source_of_that_kind_and_name_the_seed_did_not_create_stops_the_seed_and_is_left_alone(self):
        self.world.one_source_per_kind = False
        theirs = {"id": "theirs", "sourceKind": "llm.provider.anthropic", "definition": {"type": "llm-provider", "name": "Anthropic"}}
        self.world.sources["theirs"] = copy.deepcopy(theirs)
        with self.assertRaisesRegex(common.SeedError, "The model source 'Anthropic' of kind anthropic exists and was not created"):
            self.run_seed()
        self.assertEqual(self.world.sources["theirs"], theirs)

    def test_two_sources_of_one_kind_are_two_sources_where_gamma_keeps_several(self):
        self.world.one_source_per_kind = False
        self.seed_files({"aim/model-sources/other.yaml": ONPREM_SOURCE.replace("On-prem", "Other")})
        self.run_seed()
        self.assertNotEqual(self.source_named("On-prem")["id"], self.source_named("Other")["id"])
        self.assertEqual(sorted(x["name"] for x in self.records("model-source")), ["Anthropic", "On-prem", "Other"])
        self.seed_files({"aim/model-sources/other.yaml": ONPREM_SOURCE.replace("On-prem", "Other").replace("8000", "9000")})
        self.assertEqual(self.run_seed(), [("PUT", f"/catalog/sources/{self.source_named('Other')['id']}")])
        self.assertEqual(self.source_named("On-prem")["definition"]["baseUrl"], "http://relay:8000/ollama/v1")

    def test_a_kind_already_taken_where_gamma_keeps_one_stops_the_seed_before_the_old_source_goes(self):
        self.run_seed()
        before, records = copy.deepcopy(self.world.sources), copy.deepcopy(common.created())
        self.seed_files({"aim/model-sources/on-prem.yaml": ONPREM_SOURCE.replace("kind: ollama", "kind: anthropic")})
        with self.assertRaisesRegex(common.SeedError, "'Anthropic' and 'On-prem' are both of kind anthropic"):
            self.run_seed()
        self.assertEqual(self.world.sources, before)
        self.assertEqual(common.created(), records)
        self.assertEqual(common.notes(aim_catalog.SECTION, "model-source"), [])

    def test_a_source_whose_kind_changed_while_an_llm_proxy_uses_it_stops_the_seed_and_changes_nothing(self):
        self.run_seed()
        old = self.source("ollama")
        self.world.used_sources.add(old["id"])
        before, records = copy.deepcopy(self.world.sources), copy.deepcopy(common.created())
        self.seed_files({"aim/model-sources/on-prem.yaml": ONPREM_SOURCE.replace("kind: ollama", "kind: vllm")})
        with self.assertRaisesRegex(common.SeedError, "Gamma keeps the old one while an LLM proxy uses it"):
            self.run_seed()
        self.assertEqual(self.world.sources, before)
        self.assertEqual(common.created(), records)
        self.assertEqual(common.notes(aim_catalog.SECTION, "model-source"), [])

    def test_a_source_whose_kind_changed_and_whose_create_lost_its_answer_takes_the_old_one_away_at_the_next_run(self):
        self.world.one_source_per_kind = False
        self.run_seed()
        old = self.source("ollama")

        def made(call):
            self.world.create_source(call)
            raise requests.ReadTimeout("slow")
        self.platform.add({("POST", SCOPE + "/catalog/sources"): made})
        self.seed_files({"aim/model-sources/on-prem.yaml": ONPREM_SOURCE.replace("kind: ollama", "kind: vllm")})
        with self.assertRaises(common.SeedError):
            self.run_seed()
        self.assertIn(old["id"], self.world.sources)
        self.platform.add({("POST", SCOPE + "/catalog/sources"): self.world.create_source})
        self.run_seed()
        new = self.source("vllm")
        self.assertNotIn(old["id"], self.world.sources)
        self.assertEqual(self.world.named("model", "gemma")["sourceId"], new["id"])
        self.assertEqual(sorted((x["name"], x["id"]) for x in self.records("model-source")),
                         [("Anthropic", self.source("anthropic")["id"]), ("On-prem", new["id"])])
        self.assertEqual(self.run_seed(), [])

    def test_two_files_of_one_source_name_stop_the_seed_before_any_call(self):
        self.seed_files({"aim/model-sources/zz.yaml": ONPREM_SOURCE.replace("8000", "9000")})
        with self.assertRaisesRegex(common.SeedError, "on-prem.yaml and zz.yaml both give the model source 'On-prem'"):
            aim_catalog.model_sources()

    def test_two_sources_of_one_kind_stop_the_seed_where_gamma_keeps_one(self):
        self.seed_files({"aim/model-sources/other.yaml": ONPREM_SOURCE.replace("On-prem", "Other")})
        with self.assertRaisesRegex(common.SeedError, "'On-prem' and 'Other' are both of kind ollama"):
            self.run_seed()
        self.assertEqual(common.notes(aim_catalog.SECTION, "model-source"), [])
        self.assertFalse([x for x in common.created() if x["name"] == "Other"])

    def test_what_gamma_does_not_take_stops_the_seed_before_any_call(self):
        for text, why in ((ANTHROPIC_SOURCE.replace("format: ANTHROPIC", "format: CLAUDE"), "format 'CLAUDE' is not one of"),
                          (ANTHROPIC_SOURCE.replace("type: API_KEY", "type: OAUTH"), "its type one of NONE"),
                          (ANTHROPIC_SOURCE.replace(", headerName: x-api-key", ""), "names the header of the key"),
                          (ANTHROPIC_SOURCE.replace("headerName: x-api-key", 'headerName: " "'), "names the header of the key"),
                          (ANTHROPIC_SOURCE.replace("x-api-key}", "x-api-key, prefix: Key}"), "auth cannot say prefix"),
                          (ONPREM_SOURCE.replace("{type: BEARER}", "{type: BEARER, headerName: Authorization}"),
                           "only an API_KEY auth names a header, a BEARER one does not"),
                          (ONPREM_SOURCE.replace("{type: BEARER}", "{type: NONE, headerName: X-Key}"), "a NONE one does not"),
                          (ANTHROPIC_SOURCE.replace("kind: anthropic", "kind: Anthropic AI"), "its kind is made of"),
                          (ANTHROPIC_SOURCE.replace("baseUrl: http://relay:8000/anthropic\n", ""), "baseUrl missing")):
            with self.subTest(why=why):
                self.seed_files({"aim/model-sources/anthropic.yaml": text})
                with self.assertRaisesRegex(common.SeedError, why):
                    aim_catalog.model_sources()
                self.seed_files({"aim/model-sources/anthropic.yaml": ANTHROPIC_SOURCE})

    def test_a_model_whose_source_changed_is_moved_by_a_put_and_keeps_its_id(self):
        self.run_seed()
        model = self.world.named("model", "claude-haiku")
        self.seed_files({"aim/models/claude-haiku.yaml": HAIKU.replace("source: Anthropic", "source: Acme")})
        self.assertEqual(self.run_seed(), [("POST", "/catalog/sources"), ("PUT", f"/catalog/models/{model['id']}")])
        manual = next(s for s in self.world.sources.values() if s["sourceKind"] == "manual")
        self.assertEqual((model["sourceId"], self.world.named("model", "claude-haiku")["id"]), (manual["id"], model["id"]))
        [record] = [x for x in self.records("model") if x["name"] == "Claude Haiku"]
        self.assertNotIn("modelSource", record)

    def test_a_prefixed_model_is_kept_when_an_exact_id_belongs_to_another_source(self):
        self.world.slugged = True
        self.run_seed()
        model = self.world.named("model", "gemma")
        self.assertEqual(model["entityId"], "model.on-prem.gemma")
        unrelated = self.world.add_item("model", "model.gemma", "manual-source", {"name": "Manual Gemma"})
        self.assertEqual(self.run_seed(), [])
        self.assertIn("✓ AI model up to date: Gemma", self.output())
        self.assertEqual((model["sourceId"], unrelated["sourceId"]), (self.source("ollama")["id"], "manual-source"))

    def test_a_prefixed_model_whose_source_changed_is_moved_by_a_put(self):
        self.world.slugged = True
        self.run_seed()
        model = self.world.named("model", "gemma")
        self.seed_files({"aim/models/gemma.yaml": GEMMA.replace("source: On-prem", "source: Anthropic")})
        self.assertEqual(self.run_seed(), [("PUT", f"/catalog/models/{model['id']}")])
        self.assertEqual(model["sourceId"], self.source("anthropic")["id"])

    def test_a_prefixed_model_whose_answer_was_lost_is_the_seeds_at_the_next_run(self):
        self.world.slugged = True
        def made(call):
            self.world.create_item("model")(call)
            raise requests.ReadTimeout("slow")
        self.platform.add({("POST", SCOPE + "/catalog/models"): made})
        with self.assertRaises(common.SeedError):
            self.run_seed()
        self.platform.add({("POST", SCOPE + "/catalog/models"): self.world.create_item("model")})
        [lost] = self.world.of_kind("model")
        self.assertIn(".", lost["entityId"].removeprefix("model."), "stored under the slug of its source")
        self.run_seed()
        models = self.world.of_kind("model")
        self.assertEqual(sorted(m["entityId"].rpartition(".")[2] for m in models), ["claude-haiku", "gemma"], "none made twice")
        self.assertEqual(sorted(x["id"] for x in self.records("model")), sorted(m["id"] for m in models))
        self.assertIn("made by an earlier seed that lost the platform's answer", self.output())

    def test_a_model_made_by_hand_in_its_source_is_named_by_the_id_the_platform_gave_it(self):
        self.world.slugged = True
        self.run_seed()
        model = self.world.named("model", "gemma")
        common.forget(*[x for x in common.created() if x["id"] == model["id"]])
        with self.assertRaisesRegex(common.SeedError, "The AI model 'model.on-prem.gemma' exists and was not created"):
            self.run_seed()

    def test_a_skipped_source_skips_its_models_rather_than_seeding_them_elsewhere(self):
        self.seed_files({"aim/model-sources/on-prem.yaml": "needs: ONPREM_URL\n" + ONPREM_SOURCE})
        self.run_seed()
        self.assertIsNone(self.world.named("model", "gemma"))
        self.assertIn("Skipped On-prem: ONPREM_URL is not set", self.output())
        self.assertIn("Skipped Gemma: its model source On-prem is skipped", self.output())

    def test_a_removal_deletes_the_sources_with_their_models_and_never_a_model_an_llm_proxy_uses(self):
        self.run_seed()
        self.world.proxies["p"] = {"id": "p", "name": "x", "providers": [
            {"kind": "catalog", "models": [{"catalogId": self.world.named("model", "claude-haiku")["id"]}]}]}
        self.platform.calls.clear()
        aim_catalog.remove(common.created())
        self.assertEqual([re.sub(r"/[^/]+$", "", p.replace(SCOPE, "")) for m, p in self.platform.changes() if m == "DELETE"],
                         ["/catalog/sources", "/catalog/sources"])
        self.assertEqual((self.records(), self.world.of_kind("model")), ([], []))
        self.assertIn("✓ Deleted model 'Claude Haiku' with its model source", self.output())


SERVER_SOURCE = """\
name: Model server
kind: custom
baseUrl: http://relay:8000/server/v1
format: OPEN_AI_COMPATIBLE
auth: {type: BEARER}
key: "${SERVER_KEY:-}"
"""


class SourceKeys(Catalog):
    """The key of a model source, kept in a credential of the environment that the source names."""

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/model-sources/server.yaml": SERVER_SOURCE})
        self.env(SERVER_KEY="sk-first")

    def source(self):
        return next(s for s in self.world.sources.values() if s["definition"]["name"] == "Model server")

    def credential_calls(self):
        return [(c.method, c.path.replace(ENVIRONMENT, "")) for c in self.platform.calls if c.method != "GET" and c.path.startswith(ENVIRONMENT + "/credentials")]

    def test_a_key_is_a_credential_the_source_names_and_its_record_keeps_no_secret(self):
        self.run_seed()
        [credential] = self.world.env_credentials.values()
        self.assertEqual((credential["name"], credential["strategy"], self.world.env_secrets[credential["id"]]),
                         ("Model server key", "BEARER", "sk-first"))
        self.assertEqual(self.source()["definition"]["credentialId"], credential["id"])
        [x] = self.records("source-credential")
        self.assertEqual((x["id"], x["file"]), (credential["id"], "server.yaml"))
        self.assertNotIn("sk-first", json.dumps(common.created()))

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.platform.calls.clear()
        self.assertEqual((self.run_seed(), self.credential_calls()), ([], []))

    def test_another_key_is_rotated_into_the_credential_and_the_source_is_left_as_it_is(self):
        self.run_seed()
        [credential] = self.world.env_credentials.values()
        self.env(SERVER_KEY="sk-second")
        self.platform.calls.clear()
        self.assertEqual(self.run_seed(), [])
        self.assertEqual(self.credential_calls(), [("POST", f"/credentials/{credential['id']}/_rotate")])
        self.assertEqual(self.world.env_secrets[credential["id"]], "sk-second")
        self.platform.calls.clear()
        self.run_seed()
        self.assertEqual(self.credential_calls(), [])

    def test_an_api_key_names_its_header_in_the_credential(self):
        self.seed_files({"aim/model-sources/server.yaml": SERVER_SOURCE.replace("{type: BEARER}", "{type: API_KEY, headerName: X-Key}")})
        self.run_seed()
        [credential] = self.world.env_credentials.values()
        self.assertEqual((credential["name"], credential["strategy"], credential["configuration"]),
                         ("Model server key (X-Key)", "API_KEY", {"headerName": "X-Key"}))
        self.seed_files({"aim/model-sources/server.yaml": SERVER_SOURCE.replace("{type: BEARER}", "{type: API_KEY, headerName: Api-Key}")})
        self.platform.calls.clear()
        self.run_seed()
        self.assertEqual(self.credential_calls(), [("PUT", f"/credentials/{credential['id']}")], "another header: the same credential")
        self.assertEqual([x["name"] for x in self.records("source-credential")], ["Model server key (Api-Key)"])

    def test_an_empty_key_is_no_key_and_the_source_is_reached_with_no_auth(self):
        self.env(SERVER_KEY="")
        self.run_seed()
        self.assertEqual((self.world.env_credentials, self.source()["definition"]["authMethod"]), ({}, {"type": "NONE"}))
        self.assertNotIn("credentialId", self.source()["definition"])
        self.assertEqual(self.run_seed(), [])

    def test_a_key_emptied_puts_the_source_on_no_auth_then_deletes_its_credential(self):
        self.run_seed()
        [credential] = self.world.env_credentials.values()
        self.env(SERVER_KEY="")
        self.platform.calls.clear()
        self.assertEqual(self.run_seed(), [("PUT", f"/catalog/sources/{self.source()['id']}")])
        self.assertEqual(self.credential_calls(), [("DELETE", f"/credentials/{credential['id']}")])
        self.assertEqual((self.world.env_credentials, self.records("source-credential")), ({}, []))

    def test_a_key_given_again_makes_a_credential_again(self):
        self.env(SERVER_KEY="")
        self.run_seed()
        self.env(SERVER_KEY="sk-first")
        self.run_seed()
        [credential] = self.world.env_credentials.values()
        self.assertEqual(self.source()["definition"]["credentialId"], credential["id"])

    def test_an_auth_of_another_strategy_gets_a_new_credential_and_the_old_one_goes(self):
        self.run_seed()
        [old] = self.world.env_credentials.values()
        self.seed_files({"aim/model-sources/server.yaml": SERVER_SOURCE.replace("{type: BEARER}", "{type: API_KEY, headerName: X-Key}")})
        self.run_seed()
        [new] = self.world.env_credentials.values()
        self.assertEqual((new["strategy"], self.source()["definition"]["credentialId"]), ("API_KEY", new["id"]))
        self.assertNotEqual(new["id"], old["id"])
        self.assertEqual([x["id"] for x in self.records("source-credential")], [new["id"]])

    def test_a_change_of_strategy_stopped_before_the_old_credential_goes_deletes_it_at_the_next_run(self):
        self.run_seed()
        [old] = self.world.env_credentials.values()
        self.seed_files({"aim/model-sources/server.yaml": SERVER_SOURCE.replace("{type: BEARER}", "{type: API_KEY, headerName: X-Key}")})
        self.platform.add({("PUT", path("/catalog/sources/*")): lambda call: (400, {"message": "refused"})})
        with self.assertRaises(common.SeedError):
            self.run_seed()
        self.assertEqual(len(self.records("source-credential")), 2, "the old one keeps its record while it is there")
        self.platform.add({("PUT", path("/catalog/sources/*")): self.world.replace_source})
        self.run_seed()
        [new] = self.world.env_credentials.values()
        self.assertNotEqual(new["id"], old["id"])
        self.assertEqual([x["id"] for x in self.records("source-credential")], [new["id"]])
        aim_catalog.remove(common.created())
        self.assertEqual((self.world.env_credentials, self.records()), ({}, []))

    def test_a_file_renamed_with_another_strategy_gets_a_new_credential_and_the_old_one_goes(self):
        self.run_seed()
        [old] = self.world.env_credentials.values()
        (common.SEED_DIR / "aim/model-sources/server.yaml").unlink()
        self.seed_files({"aim/model-sources/model-server.yaml": SERVER_SOURCE.replace("{type: BEARER}", "{type: API_KEY, headerName: X-Key}")})
        self.platform.calls.clear()
        self.run_seed()
        [new] = self.world.env_credentials.values()
        self.assertNotIn(("POST", f"/credentials/{old['id']}/_rotate"), self.credential_calls(), "no API_KEY secret in the BEARER one")
        self.assertEqual((new["strategy"], self.source()["definition"]["credentialId"]), ("API_KEY", new["id"]))
        self.assertEqual([x["id"] for x in self.records("source-credential")], [new["id"]])

    def test_a_file_renamed_with_its_key_emptied_deletes_the_credential(self):
        self.run_seed()
        (common.SEED_DIR / "aim/model-sources/server.yaml").unlink()
        self.seed_files({"aim/model-sources/model-server.yaml": SERVER_SOURCE})
        self.env(SERVER_KEY="")
        self.run_seed()
        self.assertEqual((self.world.env_credentials, self.records("source-credential")), ({}, []))

    def test_a_source_renamed_renames_its_credential(self):
        self.run_seed()
        [credential] = self.world.env_credentials.values()
        self.seed_files({"aim/model-sources/server.yaml": SERVER_SOURCE.replace("name: Model server", "name: AI factory")})
        self.platform.calls.clear()
        self.run_seed()
        self.assertEqual(self.credential_calls(), [("PUT", f"/credentials/{credential['id']}")], "the same key: no rotation")
        self.assertEqual((credential["name"], [x["name"] for x in self.records("source-credential")]),
                         ("AI factory key", ["AI factory key"]))
        self.assertEqual(self.world.env_secrets[credential["id"]], "sk-first")

    def test_a_credential_of_that_name_the_seed_did_not_create_stops_it(self):
        self.world.env_credentials["theirs"] = {"id": "theirs", "name": "Model server key", "strategy": "BEARER"}
        with self.assertRaisesRegex(common.SeedError, "The credential 'Model server key' exists and was not created"):
            self.run_seed()
        self.assertEqual(list(self.world.env_credentials), ["theirs"])

    def test_a_create_whose_answer_was_lost_is_the_seeds_at_the_next_run(self):
        def made(call):
            self.world.create_env_credential(call)
            raise requests.ReadTimeout("slow")
        self.platform.add({("POST", ENVIRONMENT + "/credentials"): made})
        with self.assertRaises(common.SeedError):
            self.run_seed()
        self.platform.add({("POST", ENVIRONMENT + "/credentials"): self.world.create_env_credential})
        self.run_seed()
        [credential] = self.world.env_credentials.values()
        self.assertEqual(self.source()["definition"]["credentialId"], credential["id"])

    def test_a_key_that_is_no_text_or_on_an_auth_without_a_secret_stops_the_seed_before_any_call(self):
        for text, why in ((SERVER_SOURCE.replace('"${SERVER_KEY:-}"', "12345"), "its key is a text"),
                          (SERVER_SOURCE.replace("{type: BEARER}", "{type: NONE}"), "for a BEARER or API_KEY auth")):
            with self.subTest(why=why):
                self.seed_files({"aim/model-sources/server.yaml": text})
                with self.assertRaisesRegex(common.SeedError, why):
                    aim_catalog.model_sources()

    def test_a_removal_deletes_the_source_then_its_credential(self):
        self.run_seed()
        self.platform.calls.clear()
        aim_catalog.remove(common.created())
        deletes = [p for m, p in self.platform.changes() if m == "DELETE"]
        self.assertEqual([re.sub(r"/[^/]+$", "", p) for p in deletes], [SCOPE + "/catalog/sources", ENVIRONMENT + "/credentials"])
        self.assertEqual((self.records(), self.world.env_credentials), ([], {}))


class LlmProxies(Catalog):
    """The providers of an LLM proxy of seed/apim, from the model sources: what Gamma holds of them and the endpoints of
    the API it writes from them."""

    def setUp(self):
        super().setUp()
        self.seed_files({**MODEL_FILES, "aim/llm-proxies/llm-gateway.yaml": PROXY})
        self.env(ANTHROPIC_API_KEY="sk-ant-test")
        self.world.add_proxy("api-llm", "LLM Gateway")
        common.record("apim", "api", "APIs", "LLM Gateway", "api-llm")   # what apim.py records of the API it imported

    def api(self):
        return self.world.entities["api-llm"]

    def v2_changes(self):
        return [(m, p.replace(V2, "")) for m, p in self.platform.changes() if p.startswith(V2)]

    def test_the_providers_are_saved_from_the_catalog_then_the_api_is_deployed(self):
        self.assertIn(("PUT", "/llm-proxies/api-llm/providers"), self.run_seed())
        anthropic, onprem = (next(s["id"] for s in self.world.sources.values() if s["sourceKind"] == f"llm.provider.{k}")
                             for k in ("anthropic", "ollama"))
        [call] = self.sent("PUT", "/llm-proxies/*/providers")
        self.assertEqual(call.json, {"providers": [
            {"kind": "catalog", "catalogSourceId": anthropic, "credentials": {"apiKey": "sk-ant-test"},
             "models": [{"catalogId": self.world.named("model", "claude-haiku")["id"], "aliases": ["fast"]}]},
            {"kind": "catalog", "catalogSourceId": onprem, "credentials": {"bearer": "ollama"},
             "models": [{"catalogId": self.world.named("model", "gemma")["id"], "aliases": ["fast", "smart"],
                         "parametersOverride": '{"reasoning_effort": "none"}'}]}]})
        self.assertEqual([(e["name"], e["secondary"]) for e in self.api()["endpointGroups"][0]["endpoints"]],
                         [(anthropic, False), (onprem, True)])
        self.assertEqual(self.v2_changes(), [("PUT", "/apis/api-llm"), ("POST", "/apis/api-llm/deployments")])
        self.assertEqual(self.api()["deploymentState"], "DEPLOYED")
        self.assertNotIn("sk-ant-test", self.output())

    def test_a_proxy_uses_the_prefixed_model_of_its_source_when_the_exact_id_is_elsewhere(self):
        self.world.slugged = True
        self.run_seed()
        model = self.world.named("model", "gemma")
        self.world.add_item("model", "model.gemma", "manual-source", {"name": "Manual Gemma"})
        self.world.add_proxy("api-llm", "LLM Gateway")
        self.assertEqual(self.run_seed(), [("PUT", "/llm-proxies/api-llm/providers")])
        [call] = self.sent("PUT", "/llm-proxies/*/providers")
        [wanted] = call.json["providers"][1]["models"]
        self.assertEqual(wanted["catalogId"], model["id"])
        self.assertEqual(self.run_seed(), [])

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.platform.calls.clear()
        aim_catalog.seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertIn("✓ Providers of the LLM proxy LLM Gateway up to date", self.output())

    def test_a_source_slug_and_an_auth_type_that_4_14_x_adds_are_no_change_for_a_second_run(self):
        self.world.slugged = True
        self.run_seed()
        [call] = self.sent("PUT", "/llm-proxies/*/providers")
        self.assertEqual([m["catalogId"] for p in call.json["providers"] for m in p["models"]],
                         [self.world.named("model", "claude-haiku")["id"], self.world.named("model", "gemma")["id"]])
        self.assertEqual(self.run_seed(), [])

    def test_a_change_of_the_file_or_of_a_key_is_a_save_and_a_deployment(self):
        for files, env in (({"aim/llm-proxies/llm-gateway.yaml": PROXY.replace("aliases: [fast]}", "aliases: [quick]}")}, {}),
                           ({}, {"ANTHROPIC_API_KEY": "sk-ant-rotated"})):
            with self.subTest(files=list(files), env=list(env)):
                self.run_seed()
                self.seed_files(files)
                self.env(**env)
                self.assertEqual([c for c in self.run_seed() if c[0] != "GET"], [("PUT", "/llm-proxies/api-llm/providers")])
                self.assertEqual(self.v2_changes()[-1], ("POST", "/apis/api-llm/deployments"))

    def test_an_api_imported_again_from_its_file_gets_its_providers_again_though_gamma_still_holds_them(self):
        self.run_seed()
        self.world.add_proxy("api-llm", "LLM Gateway")
        self.world.proxies["api-llm"]["providers"] = copy.deepcopy(self.sent("PUT", "/llm-proxies/*/providers")[0].json["providers"])
        self.assertEqual(self.run_seed(), [("PUT", "/llm-proxies/api-llm/providers")])

    def test_a_model_source_that_changed_is_saved_again_into_the_endpoints(self):
        self.run_seed()
        self.seed_files({"aim/model-sources/anthropic.yaml": ANTHROPIC_SOURCE.replace("relay:8000", "relay:9000")})
        self.assertEqual([path for _, path in self.run_seed()][-1], "/llm-proxies/api-llm/providers")
        self.assertEqual(self.api()["endpointGroups"][0]["endpoints"][0]["configuration"]["target"], "http://relay:9000/anthropic")

    def test_an_api_that_waits_for_a_deployment_is_deployed_and_nothing_else_is_written(self):
        self.run_seed()
        self.api()["deploymentState"] = "NEED_REDEPLOY"
        self.assertEqual(self.run_seed(), [])
        self.assertEqual(self.v2_changes(), [("POST", "/apis/api-llm/deployments")])

    def test_a_governance_the_file_gives_is_sent_and_kept(self):
        governance = {"aliasOnly": False, "prefixPolicy": {"policy": "NO_PREFIX"}, "modelPattern": ""}
        self.seed_files({"aim/llm-proxies/llm-gateway.yaml": PROXY.replace(
            "    secondary: true\n", f"    secondary: true\n    governance: {json.dumps(governance)}\n")})
        self.run_seed()
        self.assertEqual(self.world.proxies["api-llm"]["providers"][1]["modelGovernance"], governance)
        self.assertEqual(self.run_seed(), [])

    def test_a_governance_is_sent_in_the_shape_gamma_keeps_so_a_second_run_writes_nothing(self):
        no_prefix = {"policy": "NO_PREFIX"}
        cases = (({"prefixPolicy": no_prefix}, {"aliasOnly": False, "prefixPolicy": no_prefix, "modelPattern": ""}),
                 ({"aliasOnly": True, "prefixPolicy": no_prefix, "modelPattern": "  "},
                  {"aliasOnly": True, "prefixPolicy": no_prefix, "modelPattern": ""}),
                 ({"prefixPolicy": no_prefix, "modelPattern": "gemma*"},
                  {"aliasOnly": False, "prefixPolicy": no_prefix, "modelPattern": "gemma*"}))
        for given, kept in cases:
            with self.subTest(given=given):
                self.seed_files({"aim/llm-proxies/llm-gateway.yaml": PROXY.replace(
                    "    secondary: true\n", f"    secondary: true\n    governance: {json.dumps(given)}\n")})
                self.run_seed()
                self.assertEqual(self.sent("PUT", "/llm-proxies/*/providers")[-1].json["providers"][1]["modelGovernance"], kept)
                self.assertEqual(self.world.proxies["api-llm"]["providers"][1]["modelGovernance"], kept)
                self.assertEqual(self.run_seed(), [])

    def test_the_proxy_is_recorded_under_the_id_of_its_api_and_counts_as_nothing(self):
        self.run_seed()
        self.assertEqual([(x["name"], x["id"], x["count"]) for x in self.records("llm-proxy")], [("LLM Gateway", "api-llm", 0)])
        self.run_seed()
        self.assertEqual(len(self.records("llm-proxy")), 1)
        self.seed_files({"aim/llm-proxies/llm-gateway.yaml": PROXY.replace("api: LLM Gateway", "api: Company LLM proxy")})
        self.world.proxies["api-llm"]["name"] = "Company LLM proxy"
        common.record("apim", "api", "APIs", "Company LLM proxy", "api-llm")
        self.run_seed()
        self.assertEqual([(x["name"], x["id"]) for x in self.records("llm-proxy")], [("Company LLM proxy", "api-llm")])

    def removed(self):
        """A removal of the catalog, then of API Management, as seed.py runs them: the subscriptions of the API, then the API."""
        common.record("apim", "subscription", "subscriptions", "LLM Gateway / Help center", "sub-1", api="api-llm")
        self.platform.add({("GET", V2 + "/apis"): listing([]),
                           ("POST", v2("/apis/*/subscriptions/*/_close")):
                               lambda call: 204 if call.path.split("/")[-4] in self.world.entities else (404, {"message": "Api not found"})})
        self.platform.calls.clear()
        aim_catalog.remove(common.created())
        apim.remove(common.created())

    def test_a_removal_deletes_the_proxy_through_gamma_with_its_copy_of_the_providers_and_api_management_finds_it_gone(self):
        self.run_seed()
        self.removed()
        self.assertEqual([(m, p.replace(SCOPE, "").replace(V2, "")) for m, p in self.platform.changes()][:2],
                         [("POST", "/apis/api-llm/_stop"), ("DELETE", "/deployable/api-llm")])
        self.assertEqual(self.sent("DELETE", "/deployable/*")[0].params, {"kind": "LLM"})
        self.assertEqual((self.world.proxies, self.world.entities, common.created()), ({}, {}, []))
        self.assertIn("✓ Deleted api 'LLM Gateway'", self.output())

    def test_a_proxy_whose_api_was_deleted_by_hand_counts_as_deleted_and_the_removal_goes_on(self):
        self.run_seed()
        self.world.entities.pop("api-llm")   # through API Management, which leaves Gamma's copy: no route deletes it then
        aim_catalog.remove(common.created())
        self.assertEqual(self.records(), [])
        self.assertIn("✓ Deleted llm-proxy 'LLM Gateway'", self.output())

    def test_the_proxy_is_read_by_the_id_apim_recorded_and_not_from_a_list_that_still_counts_an_api_just_deleted(self):
        self.platform.add({("GET", SCOPE + "/llm-proxies"): (400, {"message": "Pagination is not valid"})})
        self.assertIn(("PUT", "/llm-proxies/api-llm/providers"), self.run_seed())
        self.world.proxies.pop("api-llm")
        with self.assertRaisesRegex(common.SeedError, "No LLM proxy named 'LLM Gateway' was imported by this seed"):
            self.run_seed()

    def test_a_proxy_the_seed_did_not_import_stops_the_seed_and_a_copy_of_its_name_is_left_alone(self):
        self.world.add_proxy("copy", "LLM Gateway")
        self.run_seed()
        self.assertEqual([c.path.replace(SCOPE, "") for c in self.sent("PUT", "/llm-proxies/*/providers")], ["/llm-proxies/api-llm/providers"])
        common.save_created([x for x in common.created() if x["product"] != "apim"])
        with self.assertRaisesRegex(common.SeedError, "No LLM proxy named 'LLM Gateway' was imported by this seed"):
            self.run_seed()

    def test_what_a_file_asks_that_gamma_does_not_do_stops_the_seed_before_the_proxy_is_written(self):
        cases = ((PROXY.replace("  - source: On-prem\n", "  - source: On-prem\n    name: on-prem\n"), "cannot say name"),
                 (PROXY.replace("{model: gemma,", "{model: claude-haiku,"), "takes the model claude-haiku from On-prem, and"),
                 (PROXY.replace("source: On-prem", "source: Anthropic"), "The provider Anthropic of 'LLM Gateway' is listed twice"),
                 (PROXY.replace("{model: gemma,", "{model: mistral,"), "uses the model mistral, which aim/models does not make"),
                 (PROXY.replace("source: On-prem", "source: Mistral"), "names no model source"),
                 (PROXY.replace("{bearer: ollama}", "{bearer: 12}"), "credentials maps each key to a text"),
                 (PROXY.replace("    secondary: true\n", "    secondary: true\n    governance: {aliasOnly: false}\n"),
                  "governance needs its prefixPolicy"),
                 (PROXY.replace("    secondary: true\n", "    secondary: true\n    governance: {prefixPolicy: {policy: NONE}}\n"),
                  "governance needs its prefixPolicy, {policy: one of PREFIXED_BOTH"),
                 (PROXY.replace("    secondary: true\n", "    secondary: true\n    governance: "
                                "{aliasOnly: true, prefixPolicy: {policy: NO_PREFIX}, modelPattern: 'gemma*'}\n"),
                  "aliasOnly and a modelPattern do not go together"),
                 (PROXY.replace("    secondary: true\n", "    secondary: true\n    governance: {prefixPolicy: {policy: NO_PREFIX}, glob: x}\n"),
                  "governance cannot say glob"),
                 ("api: LLM Gateway\nproviders: []\n", "lists none"))
        for text, why in cases:
            with self.subTest(why=why):
                self.seed_files({"aim/llm-proxies/llm-gateway.yaml": text})
                self.platform.calls.clear()
                with self.assertRaisesRegex(common.SeedError, why):
                    aim_catalog.check()   # what seed.py runs before any module changes anything
                self.assertEqual(self.platform.calls, [])
                with self.assertRaisesRegex(common.SeedError, why):
                    self.run_seed()
                self.assertEqual(self.sent("PUT", "/llm-proxies/*/providers"), [])

    def test_a_provider_of_a_skipped_source_is_left_out(self):
        self.seed_files({"aim/model-sources/on-prem.yaml": "needs: ONPREM_URL\n" + ONPREM_SOURCE})
        self.run_seed()
        [call] = self.sent("PUT", "/llm-proxies/*/providers")
        self.assertEqual(len(call.json["providers"]), 1)
        self.assertIn("Skipped the provider On-prem of LLM Gateway: its model source is skipped", self.output())


class Removal(Catalog):
    """What a removal deletes: what the records say, dependents first, and nothing else."""

    def seeded(self):
        self.real_files()
        self.env(GEMINI_API_KEY="AIza-real-key")
        self.world.apis["api-1"] = {"name": "Acme Bakery Open API", "operations": ["listBranches"]}
        aim_catalog.seed()
        self.platform.calls.clear()

    def deleted(self):
        return [re.sub(r"/[^/]+$", "", p.replace(SCOPE, "")) for m, p in self.platform.changes() if m == "DELETE"]

    def test_it_deletes_what_the_seed_created_in_the_order_of_its_kinds_and_the_source_it_made(self):
        self.seeded()
        records = common.created()
        aim_catalog.remove(records)
        kinds = [x["kind"] for x in common.owned(records, aim_catalog.SECTION, aim_catalog.ORDER)]
        self.assertEqual(kinds, ["workflow-tool", "api-tools", "agent", "skill", "knowledge", "knowledge", "mcp-server", "model",
                                 "model", "provider", "provider", "credential", "credential"])
        self.assertEqual(self.deleted(), [
            "/workflow-tools", "/catalog/sources", "/catalog/agents", "/catalog/skills", "/catalog/knowledge", "/catalog/knowledge",
            "/catalog/sources", "/catalog/models", "/catalog/models", "/providers", "/providers", "/auth-profiles", "/auth-profiles",
            "/catalog/sources"])
        self.assertTrue(self.world.empty())

    def test_a_server_is_deleted_through_its_source_which_takes_its_tools_with_it(self):
        self.seeded()
        server = self.world.named("mcp-server", "acme-bakery-mcp")
        aim_catalog.remove(self.records("mcp-server"))
        self.assertEqual([p.replace(SCOPE, "") for _, p in self.platform.changes()],
                         [f"/catalog/sources/{server['sourceId']}"])
        self.assertEqual(self.world.children(server), [])
        self.assertEqual(len(self.world.of_kind("mcp-tool")), 2)   # the tool of the API and the workflow's are other sources

    def test_what_is_gone_already_counts_as_deleted(self):
        self.seeded()
        records = common.created()
        self.world.__init__()
        aim_catalog.remove(records)
        self.assertIn("✓ Deleted credential 'Acme Bakery Gemini key'", self.output())

    def test_what_the_seed_did_not_create_is_left_alone(self):
        self.seeded()
        self.world.credentials["theirs"] = {"id": "theirs", "name": "Theirs", "strategy": "BEARER"}
        self.world.providers["theirs"] = {"id": "theirs", "name": "Theirs", "slug": "theirs", "models": []}
        source = next(s for s in self.world.sources.values() if s["sourceKind"] == "manual")
        self.world.items["theirs"] = {"id": "theirs", "entityId": "knowledge.theirs", "sourceId": source["id"],
                                      "kind": "knowledge", "definition": {}}
        others = [{"product": "apim", "kind": "api", "name": "x", "id": "x", "label": ""},
                  {"product": aim_catalog.SECTION, "kind": "other", "name": "y", "id": "y", "label": ""}]
        aim_catalog.remove(common.created() + others)
        self.assertEqual((list(self.world.credentials), list(self.world.providers), list(self.world.items)),
                         (["theirs"], ["theirs"], ["theirs"]))
        self.assertIn(source["id"], self.world.sources)   # it still holds an item of someone else

    def test_a_manual_source_the_seed_did_not_name_is_never_deleted(self):
        self.world.sources["theirs"] = dict(MANUAL_SOURCE)
        self.seeded()
        aim_catalog.remove(common.created())
        self.assertEqual(list(self.world.sources), ["theirs"])

    def test_a_refused_delete_stops_the_removal_with_its_reason(self):
        self.seeded()
        self.platform.add({("DELETE", path("/providers/*")): (409, {"message": "provider.in_use"})})
        with self.assertRaisesRegex(common.SeedError, "HTTP 409.*provider.in_use"):
            aim_catalog.remove(common.created())


class Playground(Catalog):
    """The seed files of Acme Bakery, which are what this module is for."""

    def setUp(self):
        super().setUp()
        self.real_files()
        self.env(GEMINI_API_KEY="AIza-real-key")   # Gamma tests a Gemini provider with it: no key, no provider
        operations = ["listBranches", "getBranch", "listRates", "getRate"]
        self.world.apis["api-1"] = {"name": "Acme Bakery Open API", "operations": operations}

    def test_the_catalog_seeded_with_the_requests_a_seed_has_in_flight_by_default_is_the_one_seeded_in_order(self):
        """The cards and the servers are read at the same time: the catalog they make is the same, and so is its record."""
        aim_catalog.seed()
        alone = (sorted((i["kind"], i["entityId"]) for i in self.world.items.values()), sorted(x["name"] for x in self.records()))
        self.setUp()
        self.workers(4)
        aim_catalog.seed()
        self.assertEqual((sorted((i["kind"], i["entityId"]) for i in self.world.items.values()), sorted(x["name"] for x in self.records())),
                         alone)

    def test_the_seed_makes_every_kind_of_the_catalog(self):
        self.run_seed()
        # the sample's workflow calls a keyless API, so it has no credential (WorkflowTools makes one), its models are in
        # the manual source (ModelSources makes a model source, SourceKeys one with a key), and it gives no LLM proxy its
        # providers (LlmProxies does)
        self.assertEqual({x["kind"] for x in self.records()},
                         set(aim_catalog.ORDER) - {"workflow-credential", "model-source", "source-credential", "llm-proxy"})

    def test_without_a_key_there_is_no_gemini_provider_to_test_and_the_rest_is_seeded(self):
        self.env(GEMINI_API_KEY="")
        self.run_seed()
        self.assertEqual([c["name"] for c in self.world.credentials.values()], ["Acme Bakery Ollama key"])
        self.assertEqual([p["slug"] for p in self.world.providers.values()], ["acme-bakery-ollama"])
        self.assertIn("Skipped Acme Bakery Gemini: GEMINI_API_KEY is not set", self.output())

    def test_a_second_run_writes_nothing(self):
        self.run_seed()
        self.assertEqual(self.run_seed(), [])

    def test_a_removal_leaves_nothing_and_a_seed_again_makes_it_all(self):
        self.run_seed()
        count = len(self.world.items)
        aim_catalog.remove(common.created())
        self.assertTrue(self.world.empty())
        common.save_created([])
        self.run_seed()
        self.assertEqual(len(self.world.items), count)

    def test_the_log_says_what_it_did_in_the_words_of_the_lab_ui(self):
        self.run_seed()
        for line in ("✓ Credential created: Acme Bakery Gemini key", "✓ AI provider created: Acme Bakery Ollama",
                     "✓ AI model created: Acme Bakery Qwen3 1.7B", "✓ Knowledge document created: Acme Bakery fee schedule",
                     "✓ MCP server imported: Acme Bakery MCP (2 tools, 1 prompts, 1 resources)",
                     "✓ Skill uploaded: acme-bakery-complaint-handling", "✓ Agent created: Ace",
                     "✓ API tool imported: Acme Bakery Open API (4 tools)"):
            self.assertIn("[aim-catalog] " + line, self.output())


class Guard(Catalog):

    def test_a_playground_that_seeds_none_of_its_folders_needs_no_setting_and_makes_no_call(self):
        self.seed_files({"aim/workspaces/team.yaml": "name: Team\n", "authz/policies.yaml": "x: 1\n"})
        with mock.patch.dict(os.environ, {}, clear=True):
            aim_catalog.check()
            aim_catalog.seed()
        self.assertEqual(self.platform.calls, [])
        self.assertEqual(self.output(), "")

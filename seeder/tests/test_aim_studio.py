"""The MCP studio of the new shape (`access` in its file), against a platform that keeps what it is given and does what
the real one was seen to do: the studio is made with its registration plan, the plan of the agents is published, the
registration plan closed, the switches write their flows (any flow with an authz-pep step is the authorization check's),
an update of an API without its visibility makes it private.
The requests are those of the scripts that were run against the live platform."""

import copy
import itertools
import re
from types import SimpleNamespace

import requests

from lab_seeder import aim_proxies
from lab_seeder import common
from lab_seeder import versions
from lab_seeder.testkit import Seed

AIM = "/gamma/organizations/DEFAULT/environments/DEFAULT/modules/aim"
V1 = "/management/organizations/DEFAULT/environments/DEFAULT"
V2 = "/management/v2/organizations/DEFAULT/environments/DEFAULT"
SETTINGS = {"AM_GATEWAY_URL": "http://am-gateway:8092", "ORCHID_TOOLS_KEY": "orchid-key-123"}
PATH = "/mcp/customer-desk"
READ_ONLY = ("id", "apiId", "createdAt", "updatedAt", "publishedAt", "closedAt", "status", "type", "referenceId", "referenceType")

STUDIO = """\
name: Customer desk
description: The tools of Orchid's customer desk team, made of three REST APIs
contextPath: /mcp/customer-desk
protocolVersion: "2025-11-25"
tools:
  - {api: Orchid Customers API, tool: searchCustomers, alias: search_customers}
  - {api: Orchid Customers API, tool: getCustomer, alias: get_customer}
  - {api: Orchid Orders API, tool: createRefund, alias: create_refund}
upstreamAuth:
  - {api: Orchid Customers API, type: api-key, apiKeyHeader: X-Gravitee-Api-Key, apiKey: "${ORCHID_TOOLS_KEY}"}
  - {api: Orchid Orders API, type: api-key, apiKeyHeader: X-Gravitee-Api-Key, apiKey: "${ORCHID_TOOLS_KEY}"}
access:
  registration:
    name: Registration
    type: OAUTH2_AM
  agents:
    name: Agents
    type: JWT
    jwksUrl: ${AM_GATEWAY_URL}/orchid/oidc/.well-known/jwks.json
    clientIdClaim: client_id
authorization:
  enabled: true
  attributes:
    - {name: customer_ref, value: 'Customer::"{#request.jsonContent.params.arguments.customerId}"'}
    - {name: arg_amount, value: '{#request.jsonContent.params.arguments.amount}'}
  subject:
    region: "{#context.attributes['jwt.claims']['region']}"
    team: "{#context.attributes['jwt.claims']['team']}"
  context:
    amount: "{#context.attributes['arg_amount']}"
    customer: "{#context.attributes['customer_ref']}"
humanApproval:
  enabled: true
  holdWindowMs: 60000
"""
OLD_STUDIO = """\
name: Old studio
contextPath: /old
supportedProtocolVersions: ["2025-11-25"]
plan: {name: Agents, security: {type: OAUTH2_AM, configuration: {scopes: []}}}
fga: true
tools:
  - {api: Orchid Customers API, tool: getCustomer}
"""

WANTED_ATTRIBUTES = [{"name": "customer_ref", "value": 'Customer::"{#request.jsonContent.params.arguments.customerId}"'},
                     {"name": "arg_amount", "value": "{#request.jsonContent.params.arguments.amount}"}]
WANTED_SUBJECT = [{"name": "region", "value": "{#context.attributes['jwt.claims']['region']}"},
                  {"name": "team", "value": "{#context.attributes['jwt.claims']['team']}"}]
WANTED_CONTEXT = [{"name": "amount", "value": "{#context.attributes['arg_amount']}"},
                  {"name": "customer", "value": "{#context.attributes['customer_ref']}"}]


def ids(call):
    return tuple(re.findall(r"/(?:apis|plans|mcp-proxies|mcp-studios)/([^/]+)", call.path))


def checks(flow):
    """Whether Agent Management takes a flow for the studio's authorization check: any flow whose request has an authz-pep
    step, whatever its name (McpFgaFlows.isFga and McpProxyAdapter.detectFgaEnabled, AIM 5.0.10, 5.2.1 and 6.0.1)."""
    return any(step.get("policy") == "authz-pep" for step in flow.get("request") or [])


def switch_check(api, enabled, **keys):
    """PUT /mcp-studios/{id}/fga as Agent Management does it (ApimMcpStudioWriter.setFgaEnabled): every flow it takes for the
    check goes, a custom one too, then its own is added when the check is on. That flow's check reads the user and the tool,
    and nothing of the call. `keys`: what the API of a fake adds to a flow it writes (its id)."""
    api["flows"] = [flow for flow in api.get("flows") or [] if not checks(flow)]
    if enabled:
        api["flows"].append({**keys, "name": "FGA Authorization", "enabled": True, "selectors": [{"type": "MCP", "methods": ["tools/call"]}],
                             "request": [{"name": "Fine-Grained Authorization", "enabled": True, "policy": "authz-pep", "configuration": {
                                 "subjectExpr": "{#context.attributes['user']}", "subjectType": "User", "resourceType": "MCPTool",
                                 "actionExpr": "{#context.attributes['mcp_tool_name']}",
                                 "resourceExpr": "{#context.attributes['mcp_tool_name']}", "denyStatus": 403}}], "response": []})
    api["deploymentState"] = "NEED_REDEPLOY"


class World:
    """The catalog and API Management as far as a studio reaches them."""

    def __init__(self, operations):
        self.studio_ids, self.plan_ids = itertools.count(1), itertools.count(1)
        self.apim = {"Orchid Customers API": "apim-customers", "Orchid Orders API": "apim-orders", "Orchid Catalog API": "apim-catalog"}
        self.tools = {f"mcp-tool.{re.sub(r'[^a-z0-9_-]+', '-', api.lower())}-{op.lower()}": f"tool-{op}" for api, op in operations}
        self.studios, self.apis, self.plans = {}, {}, {}
        self.all_statuses = False   # a platform that lists the closed plans too
        self.gateway_calls, self.gateway_serves_after, self.gateway_status = [], 0, 401
        self.applications = [{"id": "app-copilot", "name": "Steward on 13 tools"}, {"id": "app-desk", "name": "Steward on 6 tools"}]
        self.subscriptions, self.subscription_ids = {}, itertools.count(1)
        self.subscriptions_wait = False   # a plan that leaves a subscription pending for someone to accept
        self.platform_flow = False   # human approval read on its own route, its step in a flow the API does not show
        self.specification_status = 200  # what a write of the tools of a studio answers: 405 on a platform without it

    def routes(self):
        every = re.compile
        return {
            ("GET", AIM + "/mcp-proxies"): self.list_proxies,
            ("GET", every(AIM + "/mcp-proxies/[^/]+")): self.detail,
            ("DELETE", every(AIM + "/mcp-proxies/[^/]+")): self.delete,
            ("POST", AIM + "/mcp-studios"): self.create,
            ("PUT", every(AIM + "/mcp-studios/[^/]+/fga")): self.set_fga,
            ("PUT", every(AIM + "/mcp-proxies/[^/]+/human-approval")): self.set_approval,
            ("GET", every(AIM + "/mcp-proxies/[^/]+/human-approval")):
                lambda call: (200, {"enabled": self.studios[ids(call)[0]]["approval"], "managedByAutomation": False}),
            ("GET", AIM + "/catalog/mcp-tools"): lambda call: self.paged([{"id": i, "entityId": e} for e, i in self.tools.items()]),
            ("GET", AIM + "/catalog/api-tools/sources"): self.api_tools,
            ("GET", AIM + "/catalog/sources?sourceKind=apim.api"): lambda call: self.paged(
                [{"id": f"source-{i}", "definition": {"apiId": i}} for i in self.apim.values()]),
            ("GET", every(V2 + "/apis/[^/]+")): lambda call: (200, copy.deepcopy(self.apis[ids(call)[0]])),
            ("PUT", every(V2 + "/apis/[^/]+")): self.put_api,
            ("GET", every(V2 + "/apis/[^/]+/plans")): self.list_plans,
            ("POST", every(V2 + "/apis/[^/]+/plans")): self.create_plan,
            ("PUT", every(V2 + "/apis/[^/]+/plans/[^/]+")): self.put_plan,
            ("POST", every(V2 + "/apis/[^/]+/plans/[^/]+/_publish")): lambda call: self.plan_status(call, "PUBLISHED"),
            ("POST", every(V2 + "/apis/[^/]+/plans/[^/]+/_close")): lambda call: self.plan_status(call, "CLOSED"),
            ("POST", every(V2 + "/apis/[^/]+/deployments")): self.deployments,
            ("PUT", every(AIM + "/mcp-studios/[^/]+/specification")): self.set_specification,
            ("GET", V1 + "/applications"): lambda call: (200, [a for a in self.applications
                                                               if "query" not in call.params or a["name"] == call.params["query"]]),
            ("GET", every(V2 + "/apis/[^/]+/subscriptions")): self.list_subscriptions,
            ("POST", every(V2 + "/apis/[^/]+/subscriptions")): self.subscribe,
            ("POST", every(V2 + "/apis/[^/]+/subscriptions/[^/]+/_accept")): lambda call: self.settle(call, "ACCEPTED"),
            ("POST", every(V2 + "/apis/[^/]+/subscriptions/[^/]+/_close")): lambda call: self.settle(call, "CLOSED"),
            ("POST", "http://gateway" + PATH): self.gateway,
        }

    @staticmethod
    def paged(rows):
        return 200, {"data": rows, "pagination": {"totalCount": len(rows)}}

    # --- The catalog -------------------------------------------------------------------------

    def api_tools(self, call):
        return self.paged([{"id": i, "name": n} for n, i in self.apim.items() if call.params["q"] in n])

    # --- Gamma's view of the studios ---------------------------------------------------------

    def list_proxies(self, call):
        rows = [{"id": i, "contextPath": s["contextPath"], "name": s["name"], "mode": "STUDIO"} for i, s in self.studios.items()]
        return 200, {"content": rows, "totalElements": len(rows)}

    def detail(self, call):
        """A studio as Gamma gives it: its switches, and the tools of each source on an endpoint of its API, each with its
        catalog id, its entity id and its alias."""
        studio = self.studios[ids(call)[0]]
        groups = [{"name": "tools", "type": "tools-http", "endpoints": [{"name": "tools", "configuration": {
            "groupName": "Orchid", "specification": {"tools": copy.deepcopy(studio.get("tools", []))}}}]}]
        fga = any(checks(flow) for flow in self.apis[ids(call)[0]]["flows"])
        switches = {"fgaEnabled": fga} if self.platform_flow else {"fgaEnabled": fga, "humanApprovalEnabled": studio["approval"]}
        return 200, {"id": ids(call)[0], **switches, "mode": "STUDIO", "endpointGroups": groups}

    def served(self, specification):
        entities = {i: e for e, i in self.tools.items()}
        return [{"id": t["id"], "entityId": entities.get(t["id"]), "name": t["id"].removeprefix("tool-"), "alias": t.get("alias")}
                for t in specification["tools"]]

    def set_specification(self, call):
        """Edit tools, as the platform does it: the tools are replaced, and with the check on, its flow is written again
        as the switch writes it (what was written on it is lost)."""
        if self.specification_status != 200:
            return self.specification_status, {"message": "HTTP 405 Method Not Allowed"}
        studio_id = ids(call)[0]
        self.studios[studio_id]["tools"] = self.served(call.json["specification"])
        self.studios[studio_id]["upstreamAuth"] = call.json.get("upstreamAuth")
        if any(checks(flow) for flow in self.apis[studio_id]["flows"]):
            self.set_fga(SimpleNamespace(path=call.path.replace("/specification", "/fga"), json={"enabled": True}))
        self.apis[studio_id]["deploymentState"] = "NEED_REDEPLOY"
        return 200, {"id": studio_id}

    # --- Subscriptions through the management API ---------------------------------------------

    def list_subscriptions(self, call):
        statuses = call.params["statuses"].split(",")
        rows = [s for s in self.subscriptions.values() if s["apiId"] == ids(call)[0] and s["applicationId"] == call.params["applicationIds"]
                and s["planId"] == call.params["planIds"] and s["status"] in statuses]
        return 200, {"data": copy.deepcopy(rows)}

    def subscribe(self, call):
        sub = {"id": f"sub-{next(self.subscription_ids)}", "apiId": ids(call)[0],
               "status": "PENDING" if self.subscriptions_wait else "ACCEPTED", **call.json}
        self.subscriptions[sub["id"]] = sub
        return 201, copy.deepcopy(sub)

    def settle(self, call, status):
        sub = self.subscriptions[call.path.split("/")[-2]]
        sub["status"] = status
        if status == "ACCEPTED" and call.json.get("customApiKey"):
            sub["customApiKey"] = call.json["customApiKey"]
        return 200, copy.deepcopy(sub)

    def delete(self, call):
        studio_id = ids(call)[0]
        self.studios.pop(studio_id, None)
        for sub in self.subscriptions.values():   # the API is deleted with its plans closed
            if sub["apiId"] == studio_id:
                sub["status"] = "CLOSED"
        self.apis.pop(studio_id, None)
        self.plans.pop(studio_id, None)
        return 204

    def create(self, call):
        studio_id = f"studio-{next(self.studio_ids)}"
        body = call.json
        self.studios[studio_id] = {"request": body, "name": body["name"], "contextPath": body["contextPath"], "approval": False,
                                   "tools": self.served(body["specification"])}
        self.apis[studio_id] = {"id": studio_id, "name": body["name"], "visibility": "PUBLIC", "lifecycleState": "STARTED",
                                "deploymentState": "DEPLOYED", "definitionVersion": "V4", "type": "MCP_PROXY", "flows": [],
                                "createdAt": "2026-10-13T08:00:00Z", "updatedAt": "2026-10-13T08:00:00Z", "state": "STARTED",
                                "primaryOwner": {"id": "admin"}, "definitionContext": {"origin": "MANAGEMENT"}, "_links": {}}
        registration = body["plans"][0]
        self.plans[studio_id] = [self.plan(studio_id, registration["name"], registration["security"], "PUBLISHED")]
        return 201, {"id": studio_id, "name": body["name"], "contextPath": body["contextPath"], "mode": "STUDIO"}

    def plan(self, api_id, name, security, status):
        return {"id": f"plan-{next(self.plan_ids)}", "apiId": api_id, "name": name, "status": status, "definitionVersion": "V4",
                "mode": "STANDARD", "validation": "AUTO", "type": "API", "referenceId": api_id, "referenceType": "API",
                "createdAt": "2026-10-13T08:00:00Z", "updatedAt": "2026-10-13T08:00:00Z", "order": 1, "flows": [], "security": security}

    def set_fga(self, call):
        switch_check(self.apis[ids(call)[0]], call.json["enabled"])
        return 200, {}

    def set_approval(self, call):
        studio_id = ids(call)[0]
        self.studios[studio_id]["approval"] = call.json["enabled"]
        api = self.apis[studio_id]
        api["flows"] = [f for f in api["flows"] if f["name"] != "Human approval"]
        if call.json["enabled"] and not self.platform_flow:
            step = {"name": "Human approval", "enabled": True, "policy": "human-approval",
                    "configuration": {"holdWindowMs": 40000, "guardSetRefreshSeconds": 30, "onBrokerUnavailable": "DENY"}}
            api["flows"].append({"name": "Human approval", "enabled": True, "selectors": [{"type": "MCP", "methods": ["tools/call"]}],
                                 "request": [copy.deepcopy(step)], "response": [copy.deepcopy(step)]})
        api["deploymentState"] = "NEED_REDEPLOY"
        return 200, {}

    # --- APIM ---------------------------------------------------------------------------------

    def put_api(self, call):
        """An update that does not say the visibility or the lifecycle puts the API back to private and created."""
        api = self.apis[ids(call)[0]]
        api.update({k: v for k, v in call.json.items() if k not in ("id", "deploymentState")})
        api["visibility"], api["lifecycleState"] = call.json.get("visibility", "PRIVATE"), call.json.get("lifecycleState", "CREATED")
        api["deploymentState"] = "NEED_REDEPLOY"
        return 200, api

    def list_plans(self, call):
        plans = [p for p in self.plans[ids(call)[0]] if self.all_statuses or p["status"] == "PUBLISHED"]
        return self.paged(copy.deepcopy(plans))

    def create_plan(self, call):
        plan = self.plan(ids(call)[0], call.json["name"], call.json["security"], "STAGING")
        plan.update({k: v for k, v in call.json.items() if k != "security"})
        self.plans[ids(call)[0]].append(plan)
        return 201, copy.deepcopy(plan)

    def find_plan(self, call):
        return next(p for p in self.plans[ids(call)[0]] if p["id"] == ids(call)[1])

    def put_plan(self, call):
        plan = self.find_plan(call)
        plan.update(call.json)
        self.apis[ids(call)[0]]["deploymentState"] = "NEED_REDEPLOY"
        return 200, copy.deepcopy(plan)

    def plan_status(self, call, status):
        plan = self.find_plan(call)
        plan["status"] = status
        self.apis[ids(call)[0]]["deploymentState"] = "NEED_REDEPLOY"
        return 200, copy.deepcopy(plan)

    def deployments(self, call):
        self.apis[ids(call)[0]]["deploymentState"] = "DEPLOYED"
        return 202

    def gateway(self, call):
        self.gateway_calls.append(call)
        if len(self.gateway_calls) <= self.gateway_serves_after:
            return 404, {"message": "No context-path matches the request URI."}
        return self.gateway_status, {"error": "unauthorized"}


class Studios(Seed):
    OPERATIONS = [("Orchid Customers API", "searchCustomers"), ("Orchid Customers API", "getCustomer"),
                  ("Orchid Customers API", "deleteCustomer"), ("Orchid Orders API", "createRefund"), ("Orchid Orders API", "cancelOrder")]

    def setUp(self):
        super().setUp()
        self.world = World(self.OPERATIONS)
        self.platform.add(self.world.routes())
        self.env(**SETTINGS, GATEWAY_INTERNAL_URL="http://gateway", GATEWAY_READY_TIMEOUT="30")
        self.file(STUDIO)

    def file(self, text, name="customer-desk"):
        self.seed_files({f"aim/studios/{name}.yaml": text})

    def seed(self):
        aim_proxies.seed()

    def again(self):
        """A run, and the calls of that run alone kept."""
        self.platform.calls.clear()
        self.seed()

    def run_twice(self):
        self.seed()
        self.again()

    def the_studio(self):
        [studio_id] = self.world.studios
        return studio_id

    def the_api(self):
        return self.world.apis[self.the_studio()]

    def the_flow(self, name):
        return next(f for f in self.the_api()["flows"] if f["name"] == name)

    def changes(self):
        """What was written to the platform, as method and path without its prefix. The call to the gateway that asks
        whether it serves the studio is a POST that writes nothing."""
        return [(m, p.replace(V2, "").replace(AIM, "")) for m, p in self.platform.changes() if p != PATH]

    def answer_lost(self, route, answer):
        """A run in which the platform does what `route` asks and the seed never gets the answer; then it answers again."""
        def made(call):
            answer(call)
            raise requests.ReadTimeout("slow")
        self.platform.add({route: made})
        with self.assertRaises(common.SeedError):
            self.seed()
        self.platform.add({route: answer})

    def plan_named(self, name, status=None):
        return next(p for p in self.world.plans[self.the_studio()] if p["name"] == name and status in (None, p["status"]))


class Creation(Studios):

    def test_the_studio_is_created_with_the_body_the_live_platform_took(self):
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual(call.json, {
            "name": "Customer desk", "description": "The tools of Orchid's customer desk team, made of three REST APIs",
            "contextPath": "/mcp/customer-desk", "supportedProtocolVersions": ["2025-11-25"],
            "specification": {"tools": [{"id": "tool-searchCustomers", "alias": "search_customers"},
                                        {"id": "tool-getCustomer", "alias": "get_customer"},
                                        {"id": "tool-createRefund", "alias": "create_refund"}]},
            "plans": [{"name": "Registration", "security": {"type": "OAUTH2_AM", "configuration": {"scopes": []}}}],
            "fgaEnabled": False,
            "upstreamAuth": [
                {"catalogSourceId": "source-apim-customers", "upstreamAuth": {"type": "api-key", "apiKeyHeader": "X-Gravitee-Api-Key", "apiKey": "orchid-key-123"}},
                {"catalogSourceId": "source-apim-orders", "upstreamAuth": {"type": "api-key", "apiKeyHeader": "X-Gravitee-Api-Key", "apiKey": "orchid-key-123"}}]})

    def test_a_file_with_the_list_of_versions_is_created_with_it_as_api_management_4_13_1_asks(self):
        self.env(SEED_WAIT_GATEWAY="1")   # the wait for the gateway, which says the first of the versions
        self.file(STUDIO.replace('protocolVersion: "2025-11-25"', 'supportedProtocolVersions: ["2025-11-25"]'))
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual(call.json["supportedProtocolVersions"], ["2025-11-25"])
        self.assertNotIn("protocolVersion", call.json)
        self.assertEqual(self.world.gateway_calls[0].json["params"]["protocolVersion"], "2025-11-25")

    def test_a_release_gets_the_list_of_versions_from_a_file_that_gives_one(self):
        self.version("4.13.3", versions.APIM)
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual(call.json["supportedProtocolVersions"], ["2025-11-25"])
        self.assertNotIn("protocolVersion", call.json)

    def test_the_amp_demo_build_takes_the_one_version_its_file_gives_and_refuses_a_list(self):
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual((call.json["protocolVersion"], "supportedProtocolVersions" in call.json), ("2025-11-25", False))

    def test_the_amp_demo_build_gets_one_value_written_as_a_list_of_one_as_the_value(self):
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        self.env(SEED_WAIT_GATEWAY="1")
        self.file(STUDIO.replace('protocolVersion: "2025-11-25"', 'protocolVersion: ["2025-11-25"]'))
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual(call.json["protocolVersion"], "2025-11-25")
        self.assertEqual(self.world.gateway_calls[0].json["params"]["protocolVersion"], "2025-11-25")

    def test_the_amp_demo_build_refuses_a_file_that_gives_a_list(self):
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        self.file(STUDIO.replace('protocolVersion: "2025-11-25"', 'supportedProtocolVersions: ["2025-11-25", "2025-06-18"]'))
        with self.assertRaisesRegex(common.SeedError, "this platform takes one protocol version: write protocolVersion"):
            self.seed()

    def test_a_tool_without_an_alias_goes_by_its_own_name(self):
        self.file(STUDIO.replace(", alias: search_customers", ""))
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual(call.json["specification"]["tools"][0], {"id": "tool-searchCustomers"})

    def test_a_workflow_tool_is_found_by_the_entity_id_of_its_name(self):
        self.world.tools["mcp-tool.refund_order"] = "tool-workflow"
        self.file(STUDIO.replace("  - {api: Orchid Orders API, tool: createRefund, alias: create_refund}\n",
                                 "  - {workflow: refund_order, alias: refund_order}\n"))
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual(call.json["specification"]["tools"][2], {"id": "tool-workflow", "alias": "refund_order"})

    def test_a_studio_without_a_description_is_made_without_one(self):
        self.file(STUDIO.replace("description: The tools of Orchid's customer desk team, made of three REST APIs\n", ""))
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertNotIn("description", call.json)

    def test_every_step_runs_in_order_and_the_registration_plan_is_closed_after_the_agents_plan_is_published(self):
        self.seed()
        self.assertEqual(self.changes(), [
            ("POST", "/mcp-studios"),
            ("POST", "/apis/studio-1/plans"),
            ("POST", "/apis/studio-1/plans/plan-2/_publish"),
            ("POST", "/apis/studio-1/plans/plan-1/_close"),
            ("PUT", "/mcp-studios/studio-1/fga"),
            ("PUT", "/mcp-proxies/studio-1/human-approval"),
            ("PUT", "/apis/studio-1"),
            ("POST", "/apis/studio-1/deployments")])

    def test_the_agents_plan_is_the_jwt_plan_that_was_run_for_real(self):
        self.seed()
        [call] = self.platform.sent("POST", V2 + "/apis/studio-1/plans")
        self.assertEqual(call.json, {
            "definitionVersion": "V4", "name": "Agents", "mode": "STANDARD", "validation": "AUTO",
            "description": "Callers signed in with Access Management, one subscription each",
            "characteristics": [], "tags": [], "excludedGroups": [], "commentRequired": False, "flows": [],
            "security": {"type": "JWT", "configuration": {
                "signature": "RSA_RS256", "publicKeyResolver": "JWKS_URL",
                "resolverParameter": "http://am-gateway:8092/orchid/oidc/.well-known/jwks.json",
                "connectTimeout": 2000, "requestTimeout": 2000, "followRedirects": False, "useSystemProxy": False,
                "extractClaims": True, "propagateAuthHeader": True, "userClaim": "sub", "clientIdClaim": "client_id",
                "checkRequiredScopes": False, "modeStrict": True}}})
        self.assertEqual(self.plan_named("Agents")["status"], "PUBLISHED")
        self.assertEqual(self.plan_named("Registration")["status"], "CLOSED")

    def test_the_studio_is_recorded_with_its_digest_for_its_removal(self):
        self.seed()
        [studio] = [x for x in common.created() if x["kind"] == "studio"]
        self.assertEqual((studio["product"], studio["label"], studio["name"], studio["id"]),
                         ("aim-proxies", "MCP studios", "Customer desk", "studio-1"))
        self.assertEqual(len(studio["digest"]), 64)

    def test_the_api_key_never_reaches_the_log(self):
        self.seed()
        self.assertNotIn("orchid-key-123", self.output())


class Flows(Studios):

    def test_the_authorization_flow_reads_the_call_and_the_person(self):
        self.seed()
        steps = self.the_flow("FGA Authorization")["request"]
        self.assertEqual([s["policy"] for s in steps], ["policy-assign-attributes", "authz-pep"])
        self.assertEqual(steps[0]["enabled"], True)
        self.assertEqual(steps[0]["configuration"], {"scope": "REQUEST", "attributes": WANTED_ATTRIBUTES})
        check = steps[1]["configuration"]
        self.assertEqual((check["subjectPropertiesExpr"], check["contextExpr"]), (WANTED_SUBJECT, WANTED_CONTEXT))
        self.assertEqual(check["resourceType"], "MCPTool")   # what the switch wrote stays

    def test_the_hold_window_is_on_the_step_of_each_phase(self):
        self.seed()
        flow = self.the_flow("Human approval")
        windows = [s["configuration"]["holdWindowMs"] for phase in ("request", "response") for s in flow[phase]]
        self.assertEqual(windows, [60000, 60000])
        self.assertEqual(flow["request"][0]["configuration"]["onBrokerUnavailable"], "DENY")

    def test_flows_in_the_other_order_are_put_in_this_one(self):
        # the platform appends the flow of the switch turned on last: human approval first, then the authorization flow
        self.seed()
        self.the_api()["flows"].reverse()
        self.again()
        self.assertEqual([f["name"] for f in self.the_api()["flows"]], ["FGA Authorization", "Human approval"])
        self.assertEqual(self.changes(), [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])

    def test_a_custom_flow_renamed_in_the_file_replaces_the_old_one_after_the_checks(self):
        self.file(STUDIO + "\nflows: [{name: Guardrails, request: [{policy: request-content-limit}]}]\n")
        self.seed()
        self.the_api()["flows"].reverse()
        self.file(STUDIO + "\nflows: [{name: Limits, request: [{policy: request-content-limit}]}]\n")
        self.again()
        self.assertEqual([f["name"] for f in self.the_api()["flows"]], ["FGA Authorization", "Human approval", "Limits"])
        self.assertEqual(self.changes(), [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])

    def test_a_custom_flow_the_file_drops_is_removed_from_a_studio_without_checks(self):
        unchecked = STUDIO.split("authorization:\n")[0]
        self.file(unchecked + "flows: [{name: Guardrails, request: [{policy: request-content-limit}]}]\n")
        self.seed()
        self.assertEqual([f["name"] for f in self.the_api()["flows"]], ["Guardrails"])
        for flows in ("flows: []\n", ""):
            with self.subTest(flows=flows):
                self.file(unchecked + "flows: [{name: Guardrails, request: [{policy: request-content-limit}]}]\n")
                self.seed()
                self.file(unchecked + flows)
                self.again()
                self.assertEqual(self.the_api()["flows"], [])
                self.assertEqual(self.changes(), [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])

    def test_the_visibility_and_the_lifecycle_of_the_api_are_kept(self):
        self.seed()
        [call] = self.platform.sent("PUT", V2 + "/apis/studio-1")
        self.assertEqual((call.json["visibility"], call.json["lifecycleState"]), ("PUBLIC", "STARTED"))
        self.assertEqual((self.the_api()["visibility"], self.the_api()["lifecycleState"]), ("PUBLIC", "STARTED"))

    def test_the_api_is_written_without_what_it_does_not_take(self):
        self.seed()
        [call] = self.platform.sent("PUT", V2 + "/apis/studio-1")
        for key in ("id", "deploymentState", "createdAt", "updatedAt", "state", "definitionContext", "_links", "primaryOwner"):
            self.assertNotIn(key, call.json)
        self.assertEqual((call.json["name"], call.json["definitionVersion"]), ("Customer desk", "V4"))

    def test_the_response_templates_of_the_file_are_written_with_the_flows_and_kept_on_the_next_run(self):
        template = {"GAPL_AUTHZ": {"*/*": {"statusCode": 200, "body": '{"jsonrpc":"2.0","id":null,"error":{"code":-32001,"message":"Not allowed"}}'}}}
        self.file(STUDIO + "responseTemplates:\n  GAPL_AUTHZ:\n    \"*/*\": {statusCode: 200, body: '"
                  + template["GAPL_AUTHZ"]["*/*"]["body"] + "'}\n")
        self.seed()
        self.assertEqual(self.the_api()["responseTemplates"], template)
        self.again()
        self.assertEqual(self.changes(), [])

    def test_templates_that_are_not_media_types_and_templates_stop_the_seed_before_anything_is_made(self):
        for text in ("responseTemplates: [GAPL_AUTHZ]\n", "responseTemplates:\n  GAPL_AUTHZ: 403\n",
                     "responseTemplates:\n  GAPL_AUTHZ: {\"*/*\": denied}\n"):
            with self.subTest(text=text), self.assertRaisesRegex(common.SeedError, "responseTemplates maps each key to its media types"):
                self.file(STUDIO + text)
                self.seed()
            self.assertEqual(self.world.studios, {})

    def test_a_template_of_the_file_replaces_only_its_own_media_type_of_what_the_platform_keeps(self):
        self.file(STUDIO)
        self.seed()
        self.the_api()["responseTemplates"] = {"GAPL_AUTHZ": {"application/xml": {"statusCode": 403}}, "OTHER": {"*/*": {"statusCode": 500}}}
        self.file(STUDIO + "responseTemplates:\n  GAPL_AUTHZ:\n    \"*/*\": {statusCode: 200}\n")
        self.again()
        self.assertEqual(self.the_api()["responseTemplates"], {"GAPL_AUTHZ": {"application/xml": {"statusCode": 403}, "*/*": {"statusCode": 200}},
                                                               "OTHER": {"*/*": {"statusCode": 500}}})

    def test_an_authorization_check_without_attributes_adds_no_step(self):
        text = re.sub(r"  attributes:\n(    - .*\n)+", "", STUDIO)
        self.file(text)
        self.seed()
        self.assertEqual([s["policy"] for s in self.the_flow("FGA Authorization")["request"]], ["authz-pep"])

    def test_the_subject_and_the_context_may_be_written_as_lists(self):
        text = re.sub(r"  subject:\n(    .*\n)+", "  subject:\n    - {name: region, value: \"{#context.attributes['jwt.claims']['region']}\"}\n"
                      "    - {name: team, value: \"{#context.attributes['jwt.claims']['team']}\"}\n", STUDIO, count=1)
        self.file(text)
        self.seed()
        self.assertEqual(self.the_flow("FGA Authorization")["request"][1]["configuration"]["subjectPropertiesExpr"], WANTED_SUBJECT)


class SecondRun(Studios):

    def test_nothing_is_written_the_second_time(self):
        self.run_twice()
        self.assertEqual(self.changes(), [])

    def test_a_closed_plan_a_platform_lists_is_left_closed(self):
        self.seed()
        self.world.all_statuses = True
        self.again()
        self.assertEqual(self.changes(), [])

    def test_a_registration_plan_that_is_open_again_is_closed_again(self):
        self.seed()
        self.plan_named("Registration")["status"] = "PUBLISHED"
        self.again()
        self.assertEqual(self.changes(), [("POST", "/apis/studio-1/plans/plan-1/_close"), ("POST", "/apis/studio-1/deployments")])

    def test_one_deployment_when_the_api_says_it_waits_for_one(self):
        self.seed()
        self.the_api()["deploymentState"] = "NEED_REDEPLOY"
        self.again()
        self.assertEqual(self.changes(), [("POST", "/apis/studio-1/deployments")])

    def test_a_flow_someone_edited_is_written_again_without_turning_the_switch(self):
        self.seed()
        self.the_flow("FGA Authorization")["request"][1]["configuration"]["contextExpr"] = []
        self.again()
        self.assertEqual(self.changes(), [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])
        self.assertEqual(self.the_flow("FGA Authorization")["request"][1]["configuration"]["contextExpr"], WANTED_CONTEXT)

    def test_a_step_someone_removed_is_put_back_before_the_check(self):
        self.seed()
        steps = self.the_flow("FGA Authorization")["request"]
        del steps[0]
        self.again()
        self.assertEqual([s["policy"] for s in self.the_flow("FGA Authorization")["request"]], ["policy-assign-attributes", "authz-pep"])
        self.assertEqual(self.platform.sent("PUT", AIM + "/mcp-studios/studio-1/fga"), [])

    def test_a_step_someone_put_behind_the_check_is_put_before_it(self):
        self.seed()
        steps = self.the_flow("FGA Authorization")["request"]
        steps.reverse()
        self.again()
        self.assertEqual([s["policy"] for s in self.the_flow("FGA Authorization")["request"]], ["policy-assign-attributes", "authz-pep"])

    def test_a_step_someone_disabled_is_enabled_again(self):
        self.seed()
        self.the_flow("FGA Authorization")["request"][0]["enabled"] = False
        self.seed()
        self.assertTrue(self.the_flow("FGA Authorization")["request"][0]["enabled"])

    def test_a_hold_window_someone_changed_is_set_again(self):
        self.seed()
        self.the_flow("Human approval")["response"][0]["configuration"]["holdWindowMs"] = 1000
        self.seed()
        self.assertEqual(self.the_flow("Human approval")["response"][0]["configuration"]["holdWindowMs"], 60000)

    def test_a_switch_someone_turned_off_is_turned_on_again_and_its_flow_written_again(self):
        self.seed()
        self.platform.calls.clear()
        self.world.set_fga(SimpleNamespace(path=AIM + "/mcp-studios/studio-1/fga", json={"enabled": False}))
        self.seed()
        self.assertEqual(self.changes(), [("PUT", "/mcp-studios/studio-1/fga"), ("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])
        self.assertEqual([s["policy"] for s in self.the_flow("FGA Authorization")["request"]], ["policy-assign-attributes", "authz-pep"])

    def test_a_file_that_turns_the_check_off_turns_the_switch_off(self):
        self.seed()
        self.file(STUDIO.replace("authorization:\n  enabled: true", "authorization:\n  enabled: false"))
        self.again()
        self.assertEqual([c.json for c in self.platform.sent("PUT", AIM + "/mcp-studios/studio-1/fga")], [{"enabled": False}])
        self.assertNotIn("FGA Authorization", [f["name"] for f in self.the_api()["flows"]])

    def test_a_file_without_authorization_or_approval_leaves_the_switches_alone(self):
        self.file(STUDIO[:STUDIO.index("authorization:")])
        self.seed()
        self.assertEqual(self.platform.sent("PUT", AIM + "/mcp-studios/studio-1/fga"), [])
        self.assertEqual(self.platform.sent("PUT", AIM + "/mcp-proxies/studio-1/human-approval"), [])
        self.assertEqual(self.platform.sent("PUT", V2 + "/apis/studio-1"), [])
        self.assertEqual(self.changes()[-1], ("POST", "/apis/studio-1/deployments"))


class Replacement(Studios):

    def test_a_changed_alias_replaces_the_studio_and_its_record_follows(self):
        self.seed()
        self.file(STUDIO.replace("alias: get_customer", "alias: customer"))
        self.again()
        self.assertEqual(self.changes()[:2], [("DELETE", "/mcp-proxies/studio-1"), ("POST", "/mcp-studios")])
        self.assertEqual(list(self.world.studios), ["studio-2"])
        self.assertEqual([x["id"] for x in common.created() if x["kind"] == "studio"], ["studio-2"])
        self.assertEqual(self.plan_named("Agents")["status"], "PUBLISHED")
        self.assertEqual(self.plan_named("Registration")["status"], "CLOSED")
        self.assertEqual(self.platform.sent("PUT", AIM + "/mcp-studios/studio-2/fga")[0].json, {"enabled": True})

    def test_a_changed_key_replaces_the_studio(self):
        self.seed()
        self.env(ORCHID_TOOLS_KEY="another-key")
        self.seed()
        self.assertEqual(list(self.world.studios), ["studio-2"])

    def test_a_changed_catalog_source_replaces_the_studio(self):
        self.seed()
        self.world.apim["Orchid Orders API"] = "apim-orders-again"
        self.seed()
        self.assertEqual(list(self.world.studios), ["studio-2"])

    def test_a_changed_flow_or_plan_setting_edits_in_place(self):
        self.seed()
        self.file(STUDIO.replace("holdWindowMs: 60000", "holdWindowMs: 90000"))
        self.again()
        self.assertEqual(self.changes(), [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])
        self.assertEqual(self.the_flow("Human approval")["request"][0]["configuration"]["holdWindowMs"], 90000)

    def test_a_studio_replaced_whose_answer_was_lost_is_the_seeds_at_the_next_run(self):
        self.seed()
        self.file(STUDIO.replace("alias: get_customer", "alias: customer"))
        self.answer_lost(("POST", AIM + "/mcp-studios"), self.world.create)
        self.seed()
        self.assertEqual([x["id"] for x in common.created() if x["kind"] == "studio"], list(self.world.studios))

    def test_a_studio_deleted_to_be_made_again_loses_its_record_at_once(self):
        self.seed()
        self.file(STUDIO.replace("alias: get_customer", "alias: customer"))
        self.platform.add({("POST", AIM + "/mcp-studios"): (400, {"message": "refused"})})
        with self.assertRaises(common.SeedError):
            self.seed()
        self.assertEqual(self.world.studios, {})
        self.assertEqual([x for x in common.created() if x["kind"] == "studio"], [], "no record names the studio that is gone")


class AgentsPlan(Studios):

    def test_a_jwt_plan_that_differs_is_updated_in_place(self):
        self.seed()
        self.file(STUDIO.replace("clientIdClaim: client_id", "clientIdClaim: azp"))
        self.again()
        self.assertEqual(self.changes(), [("PUT", "/apis/studio-1/plans/plan-2"), ("POST", "/apis/studio-1/deployments")])
        [call] = self.platform.sent("PUT", V2 + "/apis/studio-1/plans/plan-2")
        self.assertEqual(call.json["security"]["configuration"]["clientIdClaim"], "azp")
        self.assertEqual((call.json["definitionVersion"], call.json["mode"], call.json["name"]), ("V4", "STANDARD", "Agents"))
        for key in READ_ONLY:
            self.assertNotIn(key, call.json)
        self.assertEqual(len([p for p in self.world.plans["studio-1"] if p["name"] == "Agents"]), 1)

    def test_a_default_the_platform_added_to_the_plan_is_no_change(self):
        self.seed()
        self.plan_named("Agents")["security"]["configuration"]["tokenCacheEnabled"] = False
        self.again()
        self.assertEqual(self.changes(), [])

    def test_the_registration_plan_is_not_closed_before_the_agents_plan_is_published(self):
        self.world.plan_status = lambda call, status: (500, {"message": "boom"})
        with self.assertRaisesRegex(common.SeedError, "HTTP 500"):
            self.seed()
        self.assertEqual(self.plan_named("Registration")["status"], "PUBLISHED")
        self.assertEqual(self.platform.sent("POST", V2 + "/apis/studio-1/plans/plan-1/_close"), [])


class Gateway(Studios):

    def setUp(self):
        super().setUp()
        self.env(SEED_WAIT_GATEWAY="1")   # what it tests is the wait for the gateway, which a seed does when asked

    def test_the_gateway_is_not_asked_unless_the_seed_is_asked_to_wait_for_it(self):
        self.env(SEED_WAIT_GATEWAY="0")
        self.seed()
        self.assertEqual(self.world.gateway_calls, [])
        self.assertEqual(self.clock.sleeps, [])

    def test_the_seed_waits_until_the_gateway_refuses_a_call_without_a_token(self):
        self.world.gateway_serves_after = 2
        self.seed()
        self.assertEqual(len(self.world.gateway_calls), 3)
        self.assertEqual(self.clock.sleeps, [0.5, 1])
        self.assertIn("✓ Customer desk on the gateway (/mcp/customer-desk) ready", self.output())

    def test_the_call_is_an_unauthenticated_initialize_of_the_protocol_version_of_the_file(self):
        self.seed()
        [call] = self.world.gateway_calls[:1]
        self.assertEqual((call.json["method"], call.json["params"]["protocolVersion"]), ("initialize", "2025-11-25"))
        self.assertNotIn("Authorization", call.headers)
        self.assertIn("text/event-stream", call.headers["Accept"])

    def test_a_gateway_that_never_serves_it_ends_in_one_line(self):
        self.world.gateway_serves_after = 10 ** 6
        with self.assertRaises(common.SeedError) as raised:
            self.seed()
        message = str(raised.exception)
        self.assertEqual(message, "Customer desk on the gateway (/mcp/customer-desk) not ready after 30 s: "
                                  "HTTP 404 without a token, 401 expected")
        self.assertNotIn("\n", message)

    def test_a_studio_that_lets_a_call_without_a_token_in_is_not_ready(self):
        self.world.gateway_status = 200
        with self.assertRaisesRegex(common.SeedError, "HTTP 200 without a token, 401 expected"):
            self.seed()

    def test_a_gateway_that_does_not_answer_ends_in_one_line(self):
        self.platform.add({("POST", "http://gateway" + PATH): requests.ConnectionError("Max retries exceeded\nwith url: /mcp")})
        with self.assertRaises(common.SeedError) as raised:
            self.seed()
        self.assertNotIn("\n", str(raised.exception))
        self.assertTrue(str(raised.exception).endswith("not ready after 30 s: the connection was cut"), str(raised.exception))
        self.assertNotIn("Max retries", self.output() + str(raised.exception), "what the library says is not for a reader")

    def test_a_seed_that_does_not_know_the_gateway_does_not_wait(self):
        self.env(GATEWAY_INTERNAL_URL=None)
        self.seed()
        self.assertEqual(self.world.gateway_calls, [])

    def test_the_second_run_asks_the_gateway_too(self):
        self.run_twice()
        self.assertEqual(len(self.world.gateway_calls), 2)


class WhatItNeeds(Studios):
    """check(): what a studio file asks that the version does not serve stops the seed before any change."""

    def test_a_release_has_no_human_approval_on_a_studio(self):
        self.version("4.13.5", versions.APIM)
        with self.assertRaises(common.SeedError) as stopped:
            aim_proxies.check()
        for words in ("Customer desk", "humanApproval", "the build 4.13.0-amp-demo-SNAPSHOT"):
            self.assertIn(words, str(stopped.exception))
        self.assertEqual(self.platform.calls, [])

    def test_a_release_takes_a_studio_without_it(self):
        self.version("4.13.5", versions.APIM)
        self.file(STUDIO.split("humanApproval:")[0])
        aim_proxies.check()

    def test_categories_that_are_no_list_of_keys_are_refused_before_any_change(self):
        self.version("4.13.5", versions.APIM)
        self.file(STUDIO.split("humanApproval:")[0] + "categories: orchid\n")
        with self.assertRaisesRegex(common.SeedError, "^MCP studio Customer desk: categories is a list of APIM category keys$"):
            aim_proxies.check()
        self.assertEqual(self.platform.calls, [])

    def test_the_amp_demo_build_refuses_a_list_of_versions_before_any_change(self):
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        self.file(STUDIO.replace('protocolVersion: "2025-11-25"', 'supportedProtocolVersions: ["2025-11-25", "2025-06-18"]'))
        with self.assertRaisesRegex(common.SeedError, "this platform takes one protocol version: write protocolVersion"):
            aim_proxies.check()
        self.assertEqual(self.platform.calls, [])

    def test_the_amp_demo_build_takes_the_studio_with_human_approval(self):
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        aim_proxies.check()

    def test_custom_flows_leave_the_generated_checks_to_their_switches(self):
        # Agent Management takes a flow with an authz-pep step for the check, which its switch deletes, in either shape
        unchecked = OLD_STUDIO.replace("fga: true", "fga: false")
        for (flows, message), base in itertools.product((
                ("[{name: FGA Authorization}]", "authorization and human approval"),
                ("[{name: Renamed, request: [{policy: human-approval}]}]", "authorization and human approval"),
                ("[{name: Tool authorization, request: [{policy: authz-pep, configuration: {denyMessage: Not yours}}]}]",
                 "authorization and human approval"),
                ("[{name: Guardrails, id: server-id}]", "without a platform id"),
                ("[{name: Guardrails}, {name: Guardrails}]", "names must be unique"),
                ("[{name: Guardrails, request: {policy: x}}]", "a list of mappings"),
                ("[{name: Guardrails, request: [x]}]", "a list of mappings")), (STUDIO, unchecked)):
            with self.subTest(flows=flows, shape="access" if base == STUDIO else "plan"):
                self.file(base + f"\nflows: {flows}\n")
                with self.assertRaisesRegex(common.SeedError, message):
                    aim_proxies.check()
                self.assertEqual(self.platform.calls, [])


class PlatformFlow(Studios):
    """4.14.0-alpha.1: human approval is switched and read through its own route, its step in a flow the API does not show."""

    def setUp(self):
        super().setUp()
        self.version("4.14.0-alpha.1", versions.APIM)
        self.world.platform_flow = True
        self.file(STUDIO.replace("  holdWindowMs: 60000\n", ""))

    def test_it_is_switched_once_and_read_from_its_route(self):
        self.file(STUDIO.replace("  holdWindowMs: 60000\n", "") + "\nflows: [{name: Guardrails}]\n")
        aim_proxies.check()
        self.seed()
        self.assertEqual([call.json for call in self.platform.calls
                          if call.method == "PUT" and call.path.endswith("/mcp-proxies/studio-1/human-approval")], [{"enabled": True}])
        self.assertEqual([flow["name"] for flow in self.the_api()["flows"]], ["FGA Authorization", "Guardrails"])
        self.assertTrue(self.world.studios[self.the_studio()]["approval"])
        self.again()
        self.assertEqual(self.changes(), [])

    def test_a_hold_window_stops_the_seed_before_any_change(self):
        self.file(STUDIO)
        with self.assertRaises(common.SeedError) as stopped:
            aim_proxies.check()
        for words in ("Customer desk", "holdWindowMs", "the build 4.13.0-amp-demo-SNAPSHOT"):
            self.assertIn(words, str(stopped.exception))
        self.assertEqual(self.platform.calls, [])


class Errors(Studios):

    def failing(self, pattern):
        with self.assertRaises(common.SeedError) as raised:
            self.seed()
        self.assertRegex(str(raised.exception), pattern)
        self.assertNotIn("\n", str(raised.exception))

    def test_a_tool_the_catalog_does_not_have_stops_the_seed_naming_it(self):
        del self.world.tools["mcp-tool.orchid-orders-api-createrefund"]
        self.failing("MCP studio: the tool mcp-tool.orchid-orders-api-createrefund is not in the catalog")
        self.assertEqual(self.world.studios, {})

    def test_an_api_that_has_a_namesake_is_not_mistaken_for_it(self):
        self.world.apim = {"Orchid Orders API v2": "apim-orders-2", "Orchid Customers API": "apim-customers"}
        self.failing("the API 'Orchid Orders API' has no tools in the catalog")
        self.assertEqual(self.world.studios, {})

    def test_an_access_that_cannot_be_made_is_named(self):
        for wrong, right, message in (
                ("    clientIdClaim: client_id\n", "", r"MCP studio Customer desk: access\.agents\.clientIdClaim is missing"),
                ("  registration:\n    name: Registration\n    type: OAUTH2_AM\n", "", r"MCP studio Customer desk: access\.registration is missing"),
                ("    type: JWT", "    type: OAUTH2_AM", "access.agents.type is OAUTH2_AM, only JWT keeps the subscription required")):
            with self.subTest(message=message):
                self.file(STUDIO.replace(wrong, right))
                self.failing(message)

    def test_a_switch_that_wrote_no_flow_is_named(self):
        self.platform.add({("PUT", re.compile(AIM + "/mcp-studios/[^/]+/fga")): lambda call: (200, {})})
        self.failing("the API has no flow 'FGA Authorization' although its switch is on")

    def test_an_approval_flow_without_a_step_of_the_policy_is_named(self):
        original = self.world.set_approval

        def without_steps(call):
            original(call)
            for flow in self.world.apis[ids(call)[0]]["flows"]:
                if flow["name"] == "Human approval":
                    flow["request"], flow["response"] = [], []
            return 200, {}

        self.platform.add({("PUT", re.compile(AIM + "/mcp-proxies/[^/]+/human-approval")): without_steps})
        self.failing("the flow 'Human approval' has no human-approval step")


class OldShape(Studios):

    def setUp(self):
        super().setUp()
        self.file(OLD_STUDIO, "customer-desk")

    def test_a_file_without_access_is_made_the_way_it_always_was(self):
        self.env(GATEWAY_INTERNAL_URL=None)
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual(call.json["supportedProtocolVersions"], ["2025-11-25"])
        self.assertEqual(call.json["plans"], [{"name": "Agents", "security": {"type": "OAUTH2_AM", "configuration": {"scopes": []}}}])
        self.assertEqual(call.json["specification"]["promptIds"], [])
        self.assertEqual(self.changes(), [("POST", "/mcp-studios"), ("PUT", "/mcp-studios/studio-1/fga"), ("POST", "/apis/studio-1/deployments")])
        self.assertEqual(self.world.gateway_calls, [])

    def test_a_file_with_one_version_is_created_with_it_as_the_amp_demo_build_asks(self):
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        self.file(OLD_STUDIO.replace('supportedProtocolVersions: ["2025-11-25"]', 'protocolVersion: "2025-11-25"'), "customer-desk")
        self.seed()
        [call] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertEqual(call.json["protocolVersion"], "2025-11-25")
        self.assertNotIn("supportedProtocolVersions", call.json)

    def test_one_deployment_when_the_api_says_it_waits_for_one(self):
        self.seed()
        self.the_api()["deploymentState"] = "NEED_REDEPLOY"
        self.again()
        self.assertEqual(self.changes(), [("POST", "/apis/studio-1/deployments")])
        self.again()
        self.assertEqual(self.changes(), [])

    def test_one_replaced_whose_answer_was_lost_is_the_seeds_at_the_next_run(self):
        self.seed()
        self.file(OLD_STUDIO.replace("tool: getCustomer", "tool: searchCustomers"))
        self.answer_lost(("POST", AIM + "/mcp-studios"), self.world.create)
        self.seed()
        self.assertEqual([x["id"] for x in common.created() if x["kind"] == "studio"], list(self.world.studios))


class CheckKeys(Studios):
    """The keys of `authorization` written on the check's own configuration (aim_proxies.CHECK_KEYS), in either shape: a file
    with `access`, and a file with `plan` whose `fga: true` turns the check on. authz-pep 3.0.2 puts the agent the token names
    in the context only with `agentIdentityResolution` on (off by default): a policy that reads `context.agent` needs it.
    `denyStatus` and `denyMessage` are what a refused call gets."""

    KEYS = "  agentIdentityResolution: true\n  denyStatus: 404\n  denyMessage: Not a tool of your team\n"
    WRITTEN = {"agentIdentityResolution": True, "denyStatus": 404, "denyMessage": "Not a tool of your team"}

    def with_keys(self, keys=KEYS, shape="access"):
        if shape == "access":
            self.file(STUDIO.replace("authorization:\n  enabled: true\n", f"authorization:\n  enabled: true\n{keys}"))
        else:   # with the subject of STUDIO: the rest of `authorization` is written as in a file with access
            subject = STUDIO[STUDIO.index("  subject:\n"):STUDIO.index("  context:\n")]
            self.file(OLD_STUDIO + f"authorization:\n{keys}{subject}")

    def check(self):
        return self.the_flow("FGA Authorization")["request"][-1]["configuration"]

    def test_the_check_takes_the_keys_the_file_gives(self):
        for shape in ("access", "plan"):
            with self.subTest(shape=shape):
                self.setUp()
                self.with_keys(shape=shape)
                self.seed()
                self.assertEqual({key: self.check()[key] for key in aim_proxies.CHECK_KEYS}, self.WRITTEN)
                self.assertEqual(self.check()["subjectPropertiesExpr"], WANTED_SUBJECT)
                self.assertEqual(self.check()["resourceType"], "MCPTool", "what the file does not say is kept")
                self.assertEqual(len(self.platform.sent("PUT", V2 + "/apis/studio-1")), 1, "written in the one update of the API")

    def test_a_file_that_says_nothing_leaves_the_check_as_the_platform_wrote_it(self):
        self.seed()
        self.assertNotIn("agentIdentityResolution", self.check())
        self.assertNotIn("denyMessage", self.check())
        self.assertEqual(self.check()["denyStatus"], 403)

    def test_a_second_run_writes_nothing_and_a_key_someone_changed_is_put_back(self):
        for shape in ("access", "plan"):
            with self.subTest(shape=shape):
                self.setUp()
                self.with_keys(shape=shape)
                self.run_twice()
                self.assertEqual(self.changes(), [])
                self.check().update(agentIdentityResolution=False, denyMessage="Forbidden")   # in the console
                self.again()
                self.assertEqual(self.changes(), [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])
                self.assertEqual({key: self.check()[key] for key in aim_proxies.CHECK_KEYS}, self.WRITTEN)

    def test_a_file_may_turn_the_resolution_off(self):
        self.with_keys("  agentIdentityResolution: false\n")
        self.seed()
        self.assertIs(self.check()["agentIdentityResolution"], False)

    def test_what_the_check_does_not_take_stops_the_seed_before_anything_is_made(self):
        for shape, keys, message in (
                ("access", "  agentIdentityResolution: 'yes'\n",
                 "^MCP studio Customer desk: authorization.agentIdentityResolution is true or false$"),
                ("access", "  denyStatus: 200\n", "^MCP studio Customer desk: authorization.denyStatus is an HTTP status from 400 to 499$"),
                ("access", "  denyStatus: true\n", "authorization.denyStatus is an HTTP status from 400 to 499$"),
                ("access", "  denyStatus: '403'\n", "authorization.denyStatus is an HTTP status from 400 to 499$"),
                ("access", "  denyMessage: 404\n", "^MCP studio Customer desk: authorization.denyMessage is read as int, not as text: quote it$"),
                # a file with plan switches its check with fga, and Agent Management with a flow of its own
                ("plan", "  enabled: true\n  denyStatus: 404\n",
                 "^MCP studio Old studio: a file with plan switches its check with fga: its authorization needs fga: true, and no enabled$")):
            with self.subTest(keys=keys):
                self.with_keys(keys, shape)
                with self.assertRaisesRegex(common.SeedError, message):
                    self.seed()
                self.assertEqual(self.world.studios, {})


class EditedTools(Studios):
    """A lesson adds tools with Edit tools in Gamma; Re-seed brings the studio back to its file, in place, then writes the flow
    of the check again, which the platform rebuilt when it saved the tools."""

    def edit_tools(self, tools):
        """What Edit tools does: the tools of the studio replaced, and the flow of the check written again as the switch writes it."""
        self.world.set_specification(SimpleNamespace(path=AIM + "/mcp-studios/studio-1/specification",
                                                     json={"specification": {"tools": tools}, "upstreamAuth": []}))

    def edited(self):
        self.seed()
        self.edit_tools([{"id": "tool-searchCustomers", "alias": "search_customers"}, {"id": "tool-getCustomer", "alias": "get_customer"},
                         {"id": "tool-createRefund", "alias": "create_refund"}, {"id": "tool-cancelOrder"}])
        self.platform.calls.clear()

    def test_a_tool_someone_added_is_taken_out_in_place_and_the_flow_of_the_check_written_again(self):
        self.edited()
        self.assertEqual(self.the_flow("FGA Authorization")["request"][0]["policy"], "authz-pep", "the platform lost the edits")
        self.seed()
        self.assertEqual(self.changes(), [("PUT", "/mcp-studios/studio-1/specification"), ("PUT", "/apis/studio-1"),
                                          ("POST", "/apis/studio-1/deployments")])
        [call] = self.platform.sent("PUT", AIM + "/mcp-studios/studio-1/specification")
        created = self.world.studios["studio-1"]["request"]
        self.assertEqual(call.json, {"specification": created["specification"], "upstreamAuth": created["upstreamAuth"]},
                         "the tools and the keys the studio was made with")
        self.assertEqual([t["id"] for t in self.world.studios["studio-1"]["tools"]],
                         ["tool-searchCustomers", "tool-getCustomer", "tool-createRefund"])
        steps = self.the_flow("FGA Authorization")["request"]
        self.assertEqual([s["policy"] for s in steps], ["policy-assign-attributes", "authz-pep"])
        self.assertEqual(steps[1]["configuration"]["subjectPropertiesExpr"], WANTED_SUBJECT)
        self.assertEqual(list(self.world.studios), ["studio-1"], "edited in place, not made again")
        self.assertIn("✓ Tools brought back to the file: 3 in Customer desk", self.output())

    def test_the_next_run_writes_nothing(self):
        self.edited()
        self.seed()
        self.again()
        self.assertEqual(self.changes(), [])

    def test_a_tool_someone_took_out_or_renamed_is_put_back(self):
        for tools in ([{"id": "tool-searchCustomers", "alias": "search_customers"}, {"id": "tool-getCustomer", "alias": "get_customer"}],
                      [{"id": "tool-searchCustomers", "alias": "find"}, {"id": "tool-getCustomer", "alias": "get_customer"},
                       {"id": "tool-createRefund", "alias": "create_refund"}]):
            with self.subTest(tools=tools):
                self.seed()
                self.edit_tools(tools)
                self.again()
                self.assertEqual(self.changes()[0], ("PUT", "/mcp-studios/studio-1/specification"))
                self.assertEqual([(t["id"], t["alias"]) for t in self.world.studios["studio-1"]["tools"]],
                                 [("tool-searchCustomers", "search_customers"), ("tool-getCustomer", "get_customer"),
                                  ("tool-createRefund", "create_refund")])

    def test_a_tool_the_platform_names_by_its_entity_id_is_the_same_tool(self):
        self.seed()
        for tool in self.world.studios["studio-1"]["tools"]:
            tool["id"] = tool.pop("entityId")
            del tool["alias"]   # a platform that says no alias compares the ids only
        self.again()
        self.assertEqual(self.changes(), [])

    def test_an_alias_that_is_the_tool_s_own_name_is_no_alias(self):
        self.file(STUDIO.replace(", alias: search_customers", ""))
        self.seed()
        tool = self.world.studios["studio-1"]["tools"][0]
        tool["alias"] = tool["name"]   # a platform that writes the name where no alias was given
        self.again()
        self.assertEqual(self.changes(), [])

    def test_a_studio_whose_tools_the_platform_does_not_show_is_left_alone(self):
        self.seed()
        self.world.studios["studio-1"]["tools"] = []
        self.again()
        self.assertEqual(self.changes(), [])

    def test_a_platform_that_cannot_write_the_tools_has_the_studio_made_again(self):
        self.edited()
        self.world.specification_status = 405
        self.seed()
        self.assertEqual(self.changes()[:3], [("PUT", "/mcp-studios/studio-1/specification"), ("DELETE", "/mcp-proxies/studio-1"),
                                              ("POST", "/mcp-studios")])
        self.assertEqual(list(self.world.studios), ["studio-2"])
        self.assertEqual([x["id"] for x in common.created() if x["kind"] == "studio"], ["studio-2"])

    def test_any_other_refusal_stops_the_seed_in_one_line(self):
        self.edited()
        self.world.specification_status = 400
        with self.assertRaisesRegex(common.SeedError, r"^PUT /mcp-studios/studio-1/specification: HTTP 400 "):
            self.seed()
        self.assertEqual(list(self.world.studios), ["studio-1"], "never deleted for a refusal")

    def test_a_studio_of_the_other_shape_is_brought_back_too(self):
        self.file(OLD_STUDIO)
        self.env(GATEWAY_INTERNAL_URL=None)
        self.seed()
        self.edit_tools([{"id": "tool-getCustomer"}, {"id": "tool-deleteCustomer"}])
        self.again()
        self.assertEqual(self.changes(), [("PUT", "/mcp-studios/studio-1/specification"), ("POST", "/apis/studio-1/deployments")])
        self.assertEqual([t["id"] for t in self.world.studios["studio-1"]["tools"]], ["tool-getCustomer"])
        self.again()
        self.assertEqual(self.changes(), [])


PLAIN = """\
name: Kazoo operations
description: Every operation of the APIs, one tool each
contextPath: /mcp/customer-desk
supportedProtocolVersions: ["2025-11-25", "2026-07-28"]
fga: false
plan:
  name: Copilots
  security:
    type: API_KEY
    configuration: {source: BEARER, enableCustomApiKeyHeader: false, propagateApiKey: false}
tools:
  - {api: Orchid Customers API, tool: searchCustomers}
  - {api: Orchid Customers API, tool: getCustomer}
subscriptions:
  - {application: Steward on 13 tools, apiKey: '${OPERATIONS_KEY}'}
"""


class Subscriptions(Studios):
    """`subscriptions` of a studio's file: an application of API Management subscribed to a plan of the studio, with the
    custom key a client of the playground holds, through the management API (a studio is an API)."""

    def setUp(self):
        super().setUp()
        self.env(OPERATIONS_KEY="operations-key-0013", GATEWAY_INTERNAL_URL=None)
        self.file(PLAIN)

    def subs(self, status=None):
        return [s for s in self.world.subscriptions.values() if status in (None, s["status"])]

    def test_the_application_is_subscribed_to_the_plan_with_its_key_once_the_studio_exists(self):
        self.seed()
        plan = self.plan_named("Copilots")
        [call] = self.platform.sent("POST", V2 + "/apis/studio-1/subscriptions")
        self.assertEqual(call.json, {"applicationId": "app-copilot", "planId": plan["id"], "customApiKey": "operations-key-0013"})
        self.assertEqual(self.changes()[0], ("POST", "/mcp-studios"))
        [record] = [x for x in common.created() if x["kind"] == "subscription"]
        self.assertEqual((record["product"], record["label"], record["name"], record["id"], record["api"]),
                         ("aim-proxies", "subscriptions to MCP studios", "Steward on 13 tools → Kazoo operations (Copilots)",
                          "sub-1", "studio-1"))
        self.assertIn("✓ Subscribed: Steward on 13 tools → Kazoo operations (Copilots)", self.output())
        self.assertNotIn("operations-key-0013", self.output())

    def test_a_second_run_writes_nothing(self):
        self.run_twice()
        self.assertEqual(self.changes(), [])
        self.assertIn("Subscription exists: Steward on 13 tools", self.output())

    def test_a_paused_subscription_holds_the_access_and_is_left_as_it_is(self):
        self.seed()
        self.subs()[0]["status"] = "PAUSED"
        self.again()
        self.assertEqual(self.changes(), [])

    def test_a_pending_subscription_is_accepted_with_its_key(self):
        self.world.subscriptions_wait = True
        self.seed()
        [sub] = self.subs()
        self.assertEqual((sub["status"], sub["customApiKey"]), ("ACCEPTED", "operations-key-0013"))

    def test_a_studio_made_again_is_subscribed_again_and_its_record_follows(self):
        self.seed()
        self.changed()
        self.seed()
        self.assertEqual(list(self.world.studios), ["studio-2"])
        self.assertEqual([(s["apiId"], s["status"]) for s in self.subs()], [("studio-1", "CLOSED"), ("studio-2", "ACCEPTED")])
        self.assertEqual([x["api"] for x in common.created() if x["kind"] == "subscription"], ["studio-2"])
        self.assertEqual([x["id"] for x in common.created() if x["kind"] == "studio"], ["studio-2"],
                         "the record of the studio deleted to be made again goes with it")

    def test_a_subscription_whose_answer_was_lost_is_the_seeds_at_the_next_run(self):
        self.answer_lost(("POST", re.compile(V2 + "/apis/[^/]+/subscriptions")), self.world.subscribe)
        self.assertEqual([x["name"] for x in common.notes("aim-proxies", "subscription")],
                         ["Steward on 13 tools → Kazoo operations (Copilots)"])
        self.seed()
        self.assertEqual(common.notes("aim-proxies", "subscription"), [])
        self.assertEqual([x["id"] for x in common.created() if x["kind"] == "subscription"], [s["id"] for s in self.subs()])
        self.assertEqual(len(self.platform.sent("POST", V2 + "/apis/studio-1/subscriptions")), 1, "the subscription is asked for once")

    def test_a_subscription_someone_made_is_left_as_it_is_and_never_recorded(self):
        self.seed()
        common.forget(*[x for x in common.created() if x["kind"] == "subscription"])
        self.again()
        self.assertEqual(self.changes(), [])
        self.assertEqual([x for x in common.created() if x["kind"] == "subscription"], [])

    def test_the_plan_is_found_by_its_name(self):
        self.file(PLAIN.replace("{application: Steward on 13 tools,", "{application: Steward on 13 tools, plan: Copilots,"))
        self.seed()
        self.assertEqual(len(self.subs("ACCEPTED")), 1)
        self.file(PLAIN.replace("{application: Steward on 13 tools,", "{application: Steward on 13 tools, plan: Agents,"))
        with self.assertRaisesRegex(common.SeedError, "^MCP studio Kazoo operations: no published plan is named 'Agents'$"):
            self.seed()

    def test_a_studio_built_in_steps_subscribes_to_the_plan_of_the_agents(self):
        self.file(STUDIO + "subscriptions:\n  - {application: Steward on 6 tools}\n")
        self.seed()
        [sub] = self.subs()
        self.assertEqual((sub["applicationId"], sub["planId"]), ("app-desk", self.plan_named("Agents")["id"]))
        self.assertNotIn("customApiKey", sub)

    def test_what_the_platform_would_refuse_stops_the_seed_naming_it(self):
        for text, message in (
                (PLAIN.replace("application: Steward on 13 tools", "application: Nobody"),
                 "no application is named 'Nobody': seed/apim/applications makes it"),
                (PLAIN.replace("type: API_KEY", "type: KEY_LESS"), "the plan Copilots is keyless, which takes no subscription"),
                (PLAIN + 'protocolVersion: "2025-11-25"\n', "supportedProtocolVersions or protocolVersion, one of the two"),
                (PLAIN.replace('supportedProtocolVersions: ["2025-11-25", "2026-07-28"]\n', ""), "supportedProtocolVersions or protocolVersion, one of the two"),
                (PLAIN.replace('["2025-11-25", "2026-07-28"]', "[2025-11-25]"), "a protocol version is text: quote it"),
                (PLAIN.replace("type: API_KEY", "type: JWT"), "has an apiKey, which needs a plan of API keys, and Copilots is JWT")):
            with self.subTest(message=message), self.assertRaisesRegex(common.SeedError, message):
                self.file(text)
                self.seed()

    def test_a_file_that_lists_them_wrongly_stops_the_seed_before_anything_is_made(self):
        for text, message in (
                ("subscriptions: {application: A}", "subscriptions is a list of"),
                ("subscriptions: [{plan: Copilots}]", "each names its application"),
                ("subscriptions: [{application: A, key: x}]", "key is not a key of a subscription"),
                ("subscriptions: [{application: A, apiKey: 1234}]", "the apiKey of A is read as int, not as text: quote the variable"),
                ("subscriptions: [{application: A, apiKey: ''}]", "the apiKey of A is empty"),
                ("subscriptions: [{application: A, plan: 3}]", "the plan of A is the name of a plan"),
                ("authorization: {agentIdentityResolution: true}",
                 "^MCP studio Kazoo operations: a file with plan switches its check with fga: its authorization needs fga: true"),
                ("responseTemplates: {GAPL_AUTHZ: {'*/*': {statusCode: 200}}}",
                 "^MCP studio Kazoo operations: responseTemplates is written for a studio built in steps")):
            with self.subTest(text=text), self.assertRaisesRegex(common.SeedError, message):
                self.file(PLAIN[:PLAIN.index("subscriptions:")] + text + "\n")
                self.seed()
            self.assertEqual(self.world.studios, {})

    def test_the_removal_closes_the_subscription_before_it_deletes_the_studio(self):
        self.seed()
        self.platform.calls.clear()
        aim_proxies.remove(common.created())
        self.assertEqual(self.changes(), [("POST", "/apis/studio-1/subscriptions/sub-1/_close"), ("DELETE", "/mcp-proxies/studio-1")])
        self.assertIn("✓ Closed subscription 'Steward on 13 tools → Kazoo operations (Copilots)'", self.output())
        self.assertEqual(common.created(), [], "a subscription closed is forgotten as soon as it is")

    def test_a_subscription_whose_studio_is_gone_is_no_error_to_remove(self):
        self.seed()
        self.platform.add({("POST", re.compile(V2 + "/apis/[^/]+/subscriptions/[^/]+/_close")): (404, {"message": "gone"})})
        aim_proxies.remove(common.created())

    def changed(self):   # another digest: the studio is dropped and made again
        self.file(PLAIN.replace("fga: false", "fga: false\ndescription: Another").replace(
            "description: Every operation of the APIs, one tool each\n", ""))

    def test_a_lost_answer_after_it_is_the_seeds_at_the_next_run(self):
        self.seed()
        self.changed()
        self.answer_lost(("POST", re.compile(V2 + "/apis/[^/]+/subscriptions")), self.world.subscribe)
        self.assertEqual([x["name"] for x in common.notes("aim-proxies", "subscription")],
                         ["Steward on 13 tools → Kazoo operations (Copilots)"], "a note before the request")
        self.seed()
        live = [s["id"] for s in self.world.subscriptions.values() if s["status"] == "ACCEPTED"]
        self.assertEqual([(x["id"], x["api"]) for x in common.created() if x["kind"] == "subscription"], [(live[0], "studio-2")])

    def test_the_studio_deleted_takes_the_records_of_its_subscriptions(self):
        self.seed()
        self.changed()
        self.platform.add({("POST", AIM + "/mcp-studios"): (400, {"message": "refused"})})
        with self.assertRaises(common.SeedError):
            self.seed()
        self.assertEqual(self.world.studios, {})
        self.assertEqual([x for x in common.created() if x["kind"] == "subscription"], [],
                         "no record names a subscription of the studio that is gone")

    def test_a_pending_subscription_the_seed_made_is_accepted_at_the_next_run(self):
        self.world.subscriptions_wait = True
        self.platform.add({("POST", re.compile(V2 + "/apis/[^/]+/subscriptions/[^/]+/_accept")): (502, {"message": "bad gateway"})})
        with self.assertRaises(common.SeedError):
            self.seed()
        self.platform.add({("POST", re.compile(V2 + "/apis/[^/]+/subscriptions/[^/]+/_accept")):
                           lambda call: self.world.settle(call, "ACCEPTED")})
        self.seed()
        [sub] = self.world.subscriptions.values()
        self.assertEqual(sub["status"], "ACCEPTED", "the key of the file works")
        self.assertIn("✓ Subscription accepted: Steward on 13 tools → Kazoo operations (Copilots)", self.output())


ANALYTICS = """\
analytics:
  logging:
    mode: {entrypoint: true, endpoint: true}
    phase: {request: true, response: true}
    content: {headers: false, payload: true}
  tracing: {enabled: true, verbose: true}
"""


class Analytics(Studios):
    """`analytics` of a studio's file: what the gateway records of each tool call (the arguments and the answer, and as
    traces), written on the studio's API over what the platform made, as an MCP proxy's is."""

    def setUp(self):
        super().setUp()
        self.file(STUDIO + ANALYTICS)

    def made_with_the_defaults(self):
        """The studio the platform makes records the calls, without their payloads and with no traces."""
        create = self.world.create

        def made(call):
            answer = create(call)
            self.world.apis[answer[1]["id"]]["analytics"] = {"enabled": True, "connectionEvents": []}
            return answer
        self.platform.add({("POST", AIM + "/mcp-studios"): made})

    def test_a_studio_built_in_steps_records_the_payloads_and_traces_in_the_update_of_its_flows(self):
        self.made_with_the_defaults()
        self.file(STUDIO + ANALYTICS + "\nflows: [{name: Guardrails, request: [{policy: request-content-limit}]}]\n")
        self.seed()
        analytics = self.the_api()["analytics"]
        self.assertEqual((analytics["enabled"], analytics["logging"]["content"], analytics["tracing"]),
                         (True, {"headers": False, "payload": True}, {"enabled": True, "verbose": True}))
        self.assertEqual(len(self.platform.sent("PUT", V2 + "/apis/studio-1")), 1, "one update with the flows")
        self.assertEqual(self.the_api()["deploymentState"], "DEPLOYED")
        self.assertEqual([flow["name"] for flow in self.the_api()["flows"]], ["FGA Authorization", "Human approval", "Guardrails"])
        self.the_flow("Guardrails")["id"] = "guardrails-server-id"
        self.again()
        self.assertEqual(self.changes(), [])

    def test_a_second_run_writes_nothing_and_what_someone_switched_off_is_put_back(self):
        self.made_with_the_defaults()
        self.run_twice()
        self.assertEqual(self.changes(), [])
        self.the_api()["analytics"]["logging"]["content"]["payload"] = False
        self.again()
        self.assertEqual(self.changes(), [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])
        self.assertIs(self.the_api()["analytics"]["logging"]["content"]["payload"], True)

    def test_a_studio_made_in_one_go_records_them_too_then_is_deployed(self):
        self.file(OLD_STUDIO + ANALYTICS)
        self.made_with_the_defaults()
        self.seed()
        self.assertEqual(self.the_api()["analytics"]["tracing"], {"enabled": True, "verbose": True})
        self.assertEqual(self.changes()[-2:], [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])
        self.again()
        self.assertEqual(self.changes(), [])

    def categories_round_trip(self, shape):
        self.platform.add({("GET", V1 + "/configuration/categories"):
                           (200, [{"id": "category-id", "key": "orchid"}, {"id": "other-id", "key": "other"}])})
        self.file(shape + ANALYTICS + "categories: [orchid, other]\n")
        self.seed()
        self.assertEqual(self.the_api()["categories"], ["orchid", "other"])
        [written] = self.platform.sent("PUT", V2 + "/apis/studio-1")
        self.assertEqual(written.json["analytics"]["tracing"], {"enabled": True, "verbose": True})
        self.the_api()["categories"].reverse()
        self.again()
        self.assertEqual(self.changes(), [])
        self.file(shape + ANALYTICS + "categories: []\n")
        self.again()
        self.assertEqual(self.the_api()["categories"], [])
        self.assertEqual(self.changes(), [("PUT", "/apis/studio-1"), ("POST", "/apis/studio-1/deployments")])

    def test_categories_of_a_studio_made_in_one_go_are_written_as_keys(self):
        self.categories_round_trip(OLD_STUDIO)

    def test_categories_of_a_studio_built_in_steps_are_written_as_keys(self):
        self.categories_round_trip(STUDIO)

    def test_an_unknown_category_key_fails_instead_of_writing_a_key_apim_drops(self):
        self.file(OLD_STUDIO + "categories: [category-id]\n")
        self.platform.add({("GET", V1 + "/configuration/categories"):
                           (200, [{"id": "category-id", "key": "orchid"}])})
        with self.assertRaisesRegex(common.SeedError, "unknown APIM category keys: category-id"):
            self.seed()
        self.assertEqual(self.platform.sent("PUT", V2 + "/apis/studio-1"), [])

    def test_analytics_that_are_no_mapping_stop_the_seed_before_anything_is_made(self):
        self.file(STUDIO + "analytics: [logging]\n")
        with self.assertRaisesRegex(common.SeedError, "^MCP studio Customer desk: analytics is a mapping"):
            self.seed()
        self.assertEqual(self.world.studios, {})

"""The MCP proxy of Acme Bakery and its studio, from their real seed files, against a platform that keeps what it is given:
the three steps of the proxy, a second run that writes nothing, what is put back when someone changed it, and removal."""

import copy
import itertools
import json
import re
from unittest import mock

import requests
import yaml

from lab_seeder import aim_proxies
from lab_seeder import common
from lab_seeder import versions
from lab_seeder.testkit import PLAYGROUNDS, Seed

from . import test_aim_studio as studio_test

AIM = "/gamma/organizations/DEFAULT/environments/DEFAULT/modules/aim"
AUTOMATION = "/automation/organizations/DEFAULT/environments/DEFAULT/aim/mcp-proxies"
V2 = "/management/v2/organizations/DEFAULT/environments/DEFAULT"
SEED = PLAYGROUNDS / "acme-bakery" / "seed" / "aim"
PROXY = (SEED / "mcp-proxies" / "acme-bakery-mcp.yaml").read_text(encoding="utf-8")
CONTROLS = (SEED.parent / "controls.yaml").read_text(encoding="utf-8")
STUDIO = (SEED / "studios" / "acme-bakery-toolkit.yaml").read_text(encoding="utf-8")
STUDIO_UNCHECKED = STUDIO.replace("fga: true", "fga: false")
SETTINGS = {"BAKERY_MCP_URL": "http://bakery-mcp:8000", "AM_GATEWAY_URL": "http://am-gateway:8092", "MCP_RESOURCE_SECRET": "mcp-secret",
            "TRAFFIC_CLIENT_SECRET": "traffic-secret", "BANK_DEMO_PASSWORD": "demo-password"}
TOKEN_URL = "http://am-gateway:8092/acme-bakery/oauth/token"
TOOLS = ["list_accounts", "get_balance", "list_transactions", "transfer_funds", "freeze_card", "get_exchange_rate",
         "simulate_loan", "find_branches"]
HRID = "acme-bakery-mcp-proxy"
ME = "/management/organizations/DEFAULT/user"   # the seed's login, with its roles


def ids(call):
    return tuple(re.findall(r"/(?:apis|plans|mcp-proxies|mcp-studios)/([^/]+)", call.path))


class World:
    """What the proxy and studio calls reach: the catalog, the Automation API, the APIM API behind it (which it writes
    through, as the real one does), Gamma's view of the proxies, Access Management's token endpoint and the gateway.
    Like the real ones it adds defaults, forgets what it does not give back (a secret) and says when an API waits for a
    deployment."""

    def __init__(self):
        self.next_id = itertools.count(1)
        self.flow_ids = itertools.count(1)
        self.servers = [{"id": "server-1", "entityId": "mcp-server.acme-bakery-mcp", "slug": "acme-bakery-mcp",
                         "definition": {"serverInfo": {"name": "Acme Bakery MCP"}}}]
        self.tools = {f"mcp-tool.acme-bakery-mcp.{t}": f"tool-{t}" for t in TOOLS}
        operations = ("listBranches", "getBranch", "listRates", "getRate")
        self.tools.update({f"mcp-tool.acme-bakery-open-api-{t.lower()}": f"tool-{t}" for t in operations})
        self.proxies = {}        # hrid -> what the Automation API gives back
        self.apis = {}           # api id -> the API, its plans and its deployment state
        self.studios = {}        # id -> the studio as it was created, with its authorization check
        self.gateway_calls, self.gateway_serves_after, self.tools_offered = [], 0, {"alice": 7, "tina": 8}

    def routes(self):
        return {
            ("GET", "/gamma/organizations/DEFAULT/modules"): (200, [{"id": "aim"}]),
            ("GET", AIM + "/mcp-proxies"): self.list_proxies,
            ("GET", re.compile(AIM + "/mcp-proxies/[^/]+")): self.detail,
            ("PUT", re.compile(AIM + "/mcp-proxies/[^/]+/protocol-versions")): self.set_versions,
            ("DELETE", re.compile(AIM + "/mcp-proxies/[^/]+")): self.delete_proxy,
            ("POST", AIM + "/mcp-studios"): self.create_studio,
            ("PUT", re.compile(AIM + "/mcp-studios/[^/]+/fga")): self.set_fga,
            ("GET", AIM + "/catalog/mcp-servers"): lambda call: self.paged(self.servers),
            ("GET", AIM + "/catalog/mcp-tools"): lambda call: self.paged([{"id": i, "entityId": e} for e, i in self.tools.items()]),
            ("GET", AIM + "/catalog/api-tools/sources"): lambda call: self.paged([{"id": "api-open", "name": "Acme Bakery Open API"}]),
            ("GET", AIM + "/catalog/sources"): lambda call: self.paged([{"id": "source-open", "definition": {"apiId": "api-open"}}]),
            ("GET", re.compile(AUTOMATION + "/[^/]+")): self.get_proxy,
            ("PUT", AUTOMATION): self.put_proxy,
            ("DELETE", re.compile(AUTOMATION + "/[^/]+")): self.delete_automation_proxy,
            ("GET", re.compile(V2 + "/apis/[^/]+")): lambda call: (200, self.apis[ids(call)[0]]),
            ("PUT", re.compile(V2 + "/apis/[^/]+")): self.put_api,
            ("GET", re.compile(V2 + "/apis/[^/]+/plans")): self.list_plans,
            ("PUT", re.compile(V2 + "/apis/[^/]+/plans/[^/]+")): self.put_plan,
            ("POST", re.compile(V2 + "/apis/[^/]+/deployments")): self.deployments,
            ("POST", TOKEN_URL): self.sign_in,
            ("POST", "http://gateway/acme-bakery/mcp"): self.gateway,
        }

    @staticmethod
    def paged(rows):
        return 200, {"data": rows, "pagination": {"totalCount": len(rows)}}

    # --- The Automation API and APIM --------------------------------------------------------

    def get_proxy(self, call):
        hrid = call.path.rsplit("/", 1)[1]
        return (200, self.proxies[hrid]) if hrid in self.proxies else (404, {"technicalCode": "hrid.notFound"})

    def put_proxy(self, call):
        spec = json.loads(json.dumps(call.json))
        api_id = f"api-{spec['hrid']}"
        for provider in spec["identityProviders"]:
            provider.pop("clientSecret")
        spec["proxy"].pop("upstreamAuth", None)
        for plan in spec["plans"]:
            plan["security"].setdefault("scopes", [])
        self.proxies[spec["hrid"]] = {**spec, "id": api_id, "environmentId": "DEFAULT"}
        if api_id not in self.apis:   # the platform makes the API with a plan that has no `extractPayload`
            self.apis[api_id] = {"id": api_id, "name": spec["name"], "contextPath": spec["contextPath"], "deploymentState": "DEPLOYED",
                                 "supported": ["2025-11-25"], "endpointSupported": ["2025-11-25"],
                                 "endpointGroups": [{"name": "default-group", "type": "mcp-proxy"}],
                                 "plans": [{"id": "plan-1", "apiId": api_id, "name": "Bank users", "status": "PUBLISHED", "order": 1,
                                            "security": {"type": "OAUTH2", "configuration": {"oauthResource": "acme-am"}}}]}
        else:
            self.apis[api_id]["deploymentState"] = "DEPLOYED"   # the Automation API deploys what it changes
        return 200, self.proxies[spec["hrid"]]

    def delete_automation_proxy(self, call):
        proxy = self.proxies.pop(call.path.rsplit("/", 1)[1], None)
        self.apis.pop(proxy and proxy["id"], None)
        return 204 if proxy else 404

    def put_api(self, call):
        api = self.apis[ids(call)[0]]
        api.update({k: v for k, v in call.json.items() if k in ("endpointGroups", "responseTemplates", "analytics")})
        if "flows" in call.json:
            api["flows"] = [{**flow, "id": flow.get("id") or f"flow-{next(self.flow_ids)}", "subscribe": flow.get("subscribe") or None}
                            for flow in call.json["flows"]]
        api["deploymentState"] = "NEED_REDEPLOY"
        return 200, api

    def list_plans(self, call):
        plans = self.apis[ids(call)[0]]["plans"]
        return 200, {"data": plans, "pagination": {"totalCount": len(plans)}}

    def put_plan(self, call):
        api = self.apis[ids(call)[0]]
        plan = next(p for p in api["plans"] if p["id"] == ids(call)[1])
        plan["security"] = call.json["security"]
        api["deploymentState"] = "NEED_REDEPLOY"
        return 200, plan

    def deployments(self, call):
        self.apis[ids(call)[0]]["deploymentState"] = "DEPLOYED"
        return 202

    # --- Gamma's view of the proxies and the studios ----------------------------------------

    def list_proxies(self, call):
        rows = [{"id": p["id"], "contextPath": p.get("contextPath"), "name": p["name"], "mode": "PROXY"} for p in self.proxies.values()]
        rows += [{"id": i, "contextPath": s["contextPath"], "name": s["name"], "mode": "STUDIO"} for i, s in self.studios.items()]
        return 200, {"content": rows, "totalElements": len(rows)}

    def detail(self, call):
        proxy_id = ids(call)[0]
        if proxy_id in self.studios:
            studio = self.studios[proxy_id]
            return 200, {"id": proxy_id, "fgaEnabled": studio["fgaEnabled"],
                         "humanApprovalEnabled": studio.get("humanApprovalEnabled", False)}
        api = self.apis[proxy_id]
        return 200, {"id": proxy_id, "supportedProtocolVersions": api["supported"], "endpointProtocolVersions": api["endpointSupported"],
                     "fgaEnabled": True}

    def set_versions(self, call):
        api = self.apis[ids(call)[0]]
        api["supported"], api["endpointSupported"] = call.json["supportedProtocolVersions"], call.json["endpointProtocolVersions"]
        api["deploymentState"] = "NEED_REDEPLOY"
        return 200, {}

    def delete_proxy(self, call):
        self.studios.pop(ids(call)[0], None)
        return 204

    def create_studio(self, call):
        studio_id = f"studio-{next(self.next_id)}"
        self.studios[studio_id] = {**call.json, "fgaEnabled": False}
        self.apis[studio_id] = {"id": studio_id, "deploymentState": "DEPLOYED"}
        return 201, {"id": studio_id, "name": call.json["name"], "contextPath": call.json["contextPath"], "mode": "STUDIO"}

    def set_fga(self, call):
        self.studios[ids(call)[0]]["fgaEnabled"] = call.json["enabled"]
        self.apis[ids(call)[0]]["deploymentState"] = "NEED_REDEPLOY"
        return 200, {}

    # --- Access Management and the gateway --------------------------------------------------

    def sign_in(self, call):
        assert call.auth == ("acme-bakery-traffic", "traffic-secret") and call.data["password"] == "demo-password", call
        return 200, {"access_token": "token-" + call.data["username"].split("@")[0]}

    def gateway(self, call):
        self.gateway_calls.append(call)
        if len(self.gateway_calls) <= self.gateway_serves_after:
            return 404, {"message": "No context-path matches the request URI."}
        who = call.headers["Authorization"].removeprefix("Bearer token-")
        message = {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": f"tool-{n}"} for n in range(self.tools_offered[who])]}}
        return 200, message


class Proxies(Seed):

    def setUp(self):
        super().setUp()
        self.world = World()
        self.platform.add(self.world.routes())
        self.env(**SETTINGS)
        self.seed_files({"aim/mcp-proxies/acme-bakery-mcp.yaml": PROXY})

    def seed(self):
        aim_proxies.seed()

    def the_proxy(self):
        return self.world.proxies[HRID]

    def the_api(self):
        return self.world.apis[self.the_proxy()["id"]]

    def flow(self, name):
        return next(f for f in self.the_proxy()["flows"] if f["name"] == name)

    def rate_limit(self):
        return next(step for step in self.flow("Rate limit")["request"] if step["policy"] == "rate-limit")

    def writes(self):
        """What was written to the platform: not what the readiness checks post to Access Management and the gateway."""
        return [change for change in self.platform.changes() if change[1] not in ("/acme-bakery/oauth/token", "/acme-bakery/mcp")]


class FirstRun(Proxies):

    def test_the_proxy_is_made_by_the_automation_api_in_proxy_mode_on_the_bare_origin_of_the_server(self):
        self.seed()
        proxy = self.the_proxy()
        self.assertEqual((proxy["mode"], proxy["contextPath"], proxy["state"]), ("PROXY", "/acme-bakery/mcp", "STARTED"))
        self.assertEqual(proxy["proxy"]["serverUrl"], "http://bakery-mcp:8000")
        [sent] = self.platform.sent("PUT", AUTOMATION)
        self.assertEqual(sent.json["identityProviders"][0]["clientSecret"], "mcp-secret")
        self.assertEqual(sent.json["identityProviders"][0]["issuerUrl"], "http://am-gateway:8092/acme-bakery")

    def test_the_plan_is_oauth2_with_the_tokens_claims_extracted(self):
        self.seed()
        self.assertEqual(self.the_proxy()["plans"][0]["name"], "Bank users")
        self.assertIs(self.the_api()["plans"][0]["security"]["configuration"]["extractPayload"], True)
        self.assertEqual(self.the_api()["plans"][0]["security"]["configuration"]["oauthResource"], "acme-am")

    def test_the_gateway_traces_the_proxy_in_detail(self):
        self.seed()
        analytics = self.the_api()["analytics"]
        self.assertEqual((analytics["tracing"], analytics["otelLogs"]), ({"enabled": True, "verbose": True}, {"enabled": True}))
        self.assertTrue(analytics["logging"]["content"]["payload"], "the payloads that go with the spans")
        self.assertEqual(self.the_api()["deploymentState"], "DEPLOYED")

    def test_the_authorization_names_the_tools_with_the_slug_the_catalog_gave_the_server(self):
        self.world.servers[0]["slug"] = "bank-tools"
        self.seed()
        configuration = self.flow("Authorization")["request"][1]["configuration"]
        self.assertIn("'bank-tools.' + #context.attributes['mcp_tool_name']", configuration["actionExpr"])
        self.assertEqual(configuration["resourceExpr"], configuration["actionExpr"])
        self.assertNotIn("<slug>", json.dumps(self.the_proxy()))

    def test_the_endpoint_waits_a_minute_for_the_server(self):
        self.seed()
        self.assertEqual([g["sharedConfiguration"]["http"]["readTimeout"] for g in self.the_api()["endpointGroups"]], [60000])

    def test_clients_speak_the_two_latest_revisions_and_the_gateway_the_older(self):
        self.seed()
        self.assertEqual((self.the_api()["supported"], self.the_api()["endpointSupported"]),
                         (["2025-11-25", "2026-07-28"], ["2025-11-25"]))

    def test_everything_written_after_the_automation_api_is_deployed_once(self):
        self.seed()
        self.assertEqual(self.the_api()["deploymentState"], "DEPLOYED")
        self.assertEqual(len(self.platform.sent("POST", re.compile(V2 + "/apis/[^/]+/deployments"))), 1)
        self.assertEqual(self.platform.changes()[-1][0], "POST")

    def test_the_proxy_is_recorded_with_its_hrid_and_a_plural_label(self):
        self.seed()
        [made] = common.created()
        self.assertEqual((made["product"], made["kind"], made["label"], made["name"], made["id"], made["hrid"]),
                         ("aim-proxies", "mcp-proxy", "MCP proxy APIs", "Acme Bakery MCP", "api-" + HRID, HRID))

    def test_a_server_the_catalog_does_not_have_stops_the_seed_with_what_to_do(self):
        self.world.servers.clear()
        with self.assertRaisesRegex(common.SeedError, "MCP server Acme Bakery MCP is not in the catalog"):
            self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_an_api_of_that_hrid_the_seed_did_not_create_is_never_adopted(self):
        self.world.proxies[HRID] = {"id": "theirs", "name": "Theirs"}
        with self.assertRaisesRegex(common.SeedError, "acme-bakery-mcp-proxy is the hrid of an API the seed did not create"):
            self.seed()
        self.assertEqual(self.platform.changes(), [])


class SecondRun(Proxies):

    def setUp(self):
        super().setUp()
        self.seed()
        self.before = json.dumps([self.world.proxies, self.world.apis], sort_keys=True)
        self.platform.calls.clear()

    def test_nothing_is_written(self):
        self.seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertEqual(json.dumps([self.world.proxies, self.world.apis], sort_keys=True), self.before)
        self.assertEqual(len(common.created()), 1)

    def test_a_flow_someone_removed_is_put_back_and_the_rest_stays(self):
        self.the_proxy()["flows"].pop(1)
        self.seed()
        self.assertEqual([f["name"] for f in self.the_proxy()["flows"]],
                         ["Only the MCP endpoint", "Rate limit", "Visible tools", "Authorization"])
        self.assertEqual(self.platform.changes(), [("PUT", AUTOMATION)])
        self.assertEqual(len(common.created()), 1)
        self.assertIs(self.the_api()["plans"][0]["security"]["configuration"]["extractPayload"], True)

    def test_a_rate_limit_someone_changed_in_the_console_is_put_back(self):
        self.rate_limit()["configuration"]["rate"]["limit"] = 1000
        self.seed()
        self.assertEqual(self.rate_limit()["configuration"]["rate"]["limit"], 30)

    def test_a_description_someone_changed_in_the_console_is_put_back(self):
        step = next(s for s in self.flow("Visible tools")["request"] if s["name"] == "Tools by role")
        step["description"] = ""
        self.seed()
        self.assertEqual(self.platform.changes(), [("PUT", AUTOMATION)])
        self.assertIn("freeze_card", next(s for s in self.flow("Visible tools")["request"] if s["name"] == "Tools by role")["description"])

    def test_the_tracing_someone_switched_off_is_switched_on_again_and_deployed_with_what_the_gateway_keeps(self):
        self.the_api()["analytics"] = {"enabled": True, "tracing": {"enabled": False, "verbose": False}, "connectionEvents": []}
        self.seed()
        analytics = self.the_api()["analytics"]
        self.assertEqual((analytics["enabled"], analytics["tracing"], analytics["connectionEvents"]),
                         (True, {"enabled": True, "verbose": True}, []), "what the gateway keeps stays")
        self.assertEqual(analytics["otelLogs"], {"enabled": True})
        self.assertEqual([m for m, _ in self.platform.changes()], ["PUT", "POST"])

    def test_a_plan_that_lost_its_claims_gets_them_back_and_is_deployed(self):
        self.the_api()["plans"][0]["security"]["configuration"].pop("extractPayload")
        self.seed()
        self.assertIs(self.the_api()["plans"][0]["security"]["configuration"]["extractPayload"], True)
        self.assertEqual([m for m, _ in self.platform.changes()], ["PUT", "POST"])
        self.assertEqual(self.the_api()["deploymentState"], "DEPLOYED")

    def test_a_missing_template_and_a_default_timeout_are_written_in_one_call_and_deployed(self):
        self.the_api().pop("responseTemplates")
        self.seed()
        self.assertIn("GAPL_AUTHZ", self.the_api()["responseTemplates"])
        self.assertEqual([m for m, _ in self.platform.changes()], ["PUT", "POST"])

    def test_the_versions_someone_changed_are_set_again_and_deployed(self):
        self.the_api()["supported"] = ["2025-11-25"]
        self.seed()
        self.assertEqual(self.the_api()["supported"], ["2025-11-25", "2026-07-28"])
        self.assertEqual([m for m, _ in self.platform.changes()], ["PUT", "POST"])

    def test_the_amp_demo_build_leaves_the_lists_of_versions_out_and_says_so(self):
        """amp-demo has no route for the protocol versions of an MCP proxy (versions.BUILDS, mcp-protocol-versions)."""
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        self.the_api()["supported"] = ["2025-11-25"]
        self.seed()
        self.assertEqual(self.platform.sent("PUT", re.compile(AIM + "/mcp-proxies/[^/]+/protocol-versions")), [])
        warning = next(line for line in self.output().splitlines() if "! MCP proxy Acme Bakery MCP" in line)
        self.assertIn("supportedProtocolVersions and endpointProtocolVersions", warning)

    def test_an_api_that_waits_for_a_deployment_is_deployed_and_nothing_else_is_written(self):
        self.the_api()["deploymentState"] = "NEED_REDEPLOY"
        self.seed()
        self.assertEqual([m for m, _ in self.platform.changes()], ["POST"])

    def test_a_change_of_the_file_is_an_update_of_the_same_proxy(self):
        renamed = PROXY.replace("30 calls a minute per user", "30 calls a minute for each person")
        self.seed_files({"aim/mcp-proxies/acme-bakery-mcp.yaml": renamed})
        self.seed()
        self.assertEqual(self.rate_limit()["name"], "30 calls a minute for each person")
        self.assertEqual(len(self.world.proxies), 1)
        self.assertIn("✓ MCP proxy updated: Acme Bakery MCP", self.output())


class Gateway(Proxies):

    def setUp(self):
        super().setUp()
        self.env(SEED_WAIT_GATEWAY="1")   # what it tests is the wait for the gateway, which a seed does when asked
        self.env(GATEWAY_INTERNAL_URL="http://gateway")

    def test_the_gateway_is_not_asked_when_the_seed_does_not_know_it_or_is_not_asked_to_wait(self):
        for setting in ({"GATEWAY_INTERNAL_URL": None}, {"SEED_WAIT_GATEWAY": "0"}):
            with self.subTest(setting=setting):
                self.setUp()
                self.env(**setting)
                self.seed()
                self.assertEqual(self.world.gateway_calls, [])
                self.assertEqual(self.platform.sent("POST", TOKEN_URL), [])

    def test_the_seed_waits_until_each_person_is_offered_the_tools_of_their_role(self):
        self.world.gateway_serves_after = 3
        self.seed()
        self.assertEqual(len(self.world.gateway_calls), 5)   # three refusals, then alice, then tina
        self.assertEqual([c.headers["Authorization"] for c in self.world.gateway_calls[-2:]], ["Bearer token-alice", "Bearer token-tina"])
        self.assertEqual(self.world.gateway_calls[-1].json["method"], "tools/list")
        self.assertIn("✓ Acme Bakery MCP on the gateway (/acme-bakery/mcp) ready", self.output())

    def test_a_token_that_carries_no_claims_is_a_proxy_that_is_not_ready(self):
        self.world.tools_offered["alice"] = 0
        self.env(GATEWAY_READY_TIMEOUT="20")
        with self.assertRaisesRegex(common.SeedError, r"Acme Bakery MCP on the gateway \(/acme-bakery/mcp\) not ready after 20 s: "
                                                       r"alice@acme-bakery.test: 0 tools offered, 7 expected"):
            self.seed()

    def test_an_answer_that_holds_no_tools_is_a_proxy_that_is_not_ready(self):
        self.env(GATEWAY_READY_TIMEOUT="20")
        for answer in ((200, {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "No such method"}}),
                       (200, "event: ping\n\n", {"Content-Type": "text/event-stream"})):
            with self.subTest(answer=answer):
                self.platform.add({("POST", "http://gateway/acme-bakery/mcp"): answer})
                with self.assertRaisesRegex(common.SeedError, "not ready after 20 s: alice@acme-bakery.test: 0 tools offered, 7 expected"):
                    self.seed()

    def test_a_refused_sign_in_stops_the_seed_with_one_line_naming_the_person_and_the_endpoint(self):
        """The Lab UI shows the last line of what the seed printed: an error body must not spread over many."""
        self.platform.add({("POST", TOKEN_URL): (400, '{\n  "error" : "invalid_grant",\n  "error_description" : "The credentials entered are invalid"\n}')})
        self.env(GATEWAY_READY_TIMEOUT="20")
        with self.assertRaises(common.SeedError) as raised:
            self.seed()
        self.assertEqual(str(raised.exception), "Acme Bakery MCP on the gateway (/acme-bakery/mcp) not ready after 20 s: alice@acme-bakery.test: "
                         f'POST {TOKEN_URL}: HTTP 400 {{ "error" : "invalid_grant", '
                         '"error_description" : "The credentials entered are invalid" }')

    def test_a_gateway_that_never_serves_it_stops_the_seed_with_the_last_answer(self):
        self.world.gateway_serves_after = 10_000
        self.env(GATEWAY_READY_TIMEOUT="20")
        with self.assertRaisesRegex(common.SeedError, "not ready after 20 s: alice@acme-bakery.test: POST /acme-bakery/mcp: HTTP 404"):
            self.seed()

    def test_a_proxy_that_is_already_serving_is_checked_and_nothing_is_written(self):
        self.seed()
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.writes(), [])
        self.assertEqual(len(self.world.gateway_calls), 4)


class Protections(Proxies):
    """The proxy with the controls of Acme Bakery: the tools of a role, and the authorization check."""

    SWITCHED = {("Visible tools", "Tools by role"), ("Authorization", "Fine-Grained Authorization")}

    def setUp(self):
        super().setUp()
        self.seed_files({"controls.yaml": CONTROLS})
        self.env(SEED_PROTECTIONS="off")
        self.world.tools_offered["alice"] = 8   # a customer is offered every tool while the tools of a role are not a control

    def steps(self):
        """{(flow, step): enabled} for every step of the proxy, as the Automation API gives it."""
        return {(flow["name"], step["name"]): step.get("enabled", True)
                for flow in self.the_proxy()["flows"] for phase in ("request", "response") for step in flow.get(phase, [])}

    def switch(self, flow, name, enabled):
        """What someone does in the console to a step of the proxy: save it, and deploy."""
        step = next(s for f in self.the_proxy()["flows"] if f["name"] == flow for s in f["request"] if s["name"] == name)
        step["enabled"] = enabled

    def written(self):
        """{(flow, step): enabled} as the Automation API was sent them."""
        [sent] = self.platform.sent("PUT", AUTOMATION)
        return {(f["name"], s["name"]): s.get("enabled") for f in sent.json["flows"] for s in f["request"]}


class FirstRunProtections(Protections):

    def test_off_the_two_steps_of_the_lessons_are_written_disabled_and_every_other_step_enabled(self):
        self.seed()
        steps = self.steps()
        self.assertEqual({key for key, enabled in steps.items() if not enabled}, self.SWITCHED)
        self.assertEqual(len(steps), 6)
        self.assertEqual({key: enabled for key, enabled in self.written().items() if enabled is False},
                         {key: False for key in self.SWITCHED})
        self.assertEqual(self.the_api()["deploymentState"], "DEPLOYED")
        self.assertIn("Controls of Acme Bakery MCP are off: tools, pep", self.output())

    def test_a_step_that_is_not_a_control_is_written_without_a_switch_of_its_own(self):
        self.seed()
        [sent] = self.platform.sent("PUT", AUTOMATION)
        step = next(s for f in sent.json["flows"] for s in f["request"] if s["name"] == "30 calls a minute per user")
        self.assertNotIn("enabled", step)

    def test_a_step_a_control_names_that_the_file_lacks_stops_the_seed_before_the_proxy_is_written(self):
        self.seed_files({"controls.yaml": CONTROLS.replace("Fine-Grained Authorization", "Fine Grained Authorization")})
        with self.assertRaisesRegex(common.SeedError, "control pep: no request step named 'Fine Grained Authorization' in flow "
                                                       "'Authorization' of mcp-proxy 'Acme Bakery MCP'"):
            self.seed()
        self.assertEqual(self.platform.changes(), [])


class StartingTheLessonsOverProtections(Protections):

    def setUp(self):
        super().setUp()
        self.seed()
        self.platform.calls.clear()

    def test_a_second_run_writes_nothing(self):
        self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_step_someone_switched_on_is_switched_off_again_and_deployed(self):
        self.switch("Authorization", "Fine-Grained Authorization", True)
        self.switch("Visible tools", "Tools by role", True)
        self.seed()
        self.assertEqual({key for key, enabled in self.steps().items() if not enabled}, self.SWITCHED)
        self.assertEqual(self.platform.changes(), [("PUT", AUTOMATION)], "the Automation API deploys what it changes")
        self.assertEqual(self.the_api()["deploymentState"], "DEPLOYED")
        self.assertEqual(len(common.created()), 1, "the same proxy")

    def test_the_other_mode_switches_both_back_on_and_the_next_run_writes_nothing(self):
        self.env(SEED_PROTECTIONS="on")
        self.world.tools_offered["alice"] = 7
        self.seed()
        self.assertEqual(self.steps(), {key: True for key in self.steps()})
        self.assertEqual(self.platform.changes(), [("PUT", AUTOMATION)])
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_step_someone_switched_off_is_switched_on_again_in_the_mode_on(self):
        self.env(SEED_PROTECTIONS="on")
        self.world.tools_offered["alice"] = 7
        self.seed()
        self.switch("Authorization", "Fine-Grained Authorization", False)
        self.platform.calls.clear()
        self.seed()
        self.assertIs(self.steps()[("Authorization", "Fine-Grained Authorization")], True)
        self.assertEqual(self.platform.changes(), [("PUT", AUTOMATION)])

    def test_a_step_no_control_names_is_put_back_as_the_file_says_as_it_always_was(self):
        """The controls take the mode, not the rest of the proxy, which the manifest owns."""
        self.rate_limit()["configuration"]["rate"]["limit"] = 1000
        self.seed()
        self.assertEqual(self.rate_limit()["configuration"]["rate"]["limit"], 30)
        self.assertEqual({key for key, enabled in self.steps().items() if not enabled}, self.SWITCHED)


class ReadyProtections(Protections):
    """The seed waits for each person to be offered the tools the mode lets their role see."""

    def setUp(self):
        super().setUp()
        self.env(SEED_WAIT_GATEWAY="1")   # what it tests is the wait for the gateway, which a seed does when asked
        self.env(GATEWAY_INTERNAL_URL="http://gateway", GATEWAY_READY_TIMEOUT="20")

    def test_off_a_gateway_that_still_hides_a_tool_has_not_taken_the_change(self):
        self.world.tools_offered["alice"] = 7
        with self.assertRaisesRegex(common.SeedError, r"alice@acme-bakery.test: 7 tools offered, 8 expected"):
            self.seed()

    def test_on_a_customer_is_expected_not_to_see_the_card_freeze(self):
        self.env(SEED_PROTECTIONS="on")
        self.world.tools_offered["alice"] = 8
        with self.assertRaisesRegex(common.SeedError, r"alice@acme-bakery.test: 8 tools offered, 7 expected"):
            self.seed()

    def test_a_teller_is_expected_to_see_all_eight_in_both_modes(self):
        self.world.tools_offered["tina"] = 7
        with self.assertRaisesRegex(common.SeedError, r"tina@acme-bakery.test: 7 tools offered, 8 expected"):
            self.seed()


class WithStudio(Proxies):

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO})

    def the_studio(self):
        [studio] = self.world.studios.values()
        return studio

    def with_the_check_off(self):
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO_UNCHECKED})


class Studios(WithStudio):

    def test_a_plain_studio_switches_approval_and_reseeds_without_writes(self):
        self.version("4.14.0-alpha.1", versions.APIM)
        path = "aim/studios/acme-bakery-toolkit.yaml"
        switch = AIM + "/mcp-proxies/studio-1/human-approval"

        def set_approval(call):
            self.the_studio()["humanApprovalEnabled"] = call.json["enabled"]
            return 204

        self.platform.add({("GET", switch): lambda _: (200, {"enabled": self.the_studio().get("humanApprovalEnabled", False)}),
                           ("PUT", switch): set_approval})
        for enabled in (True, False):
            self.seed_files({path: STUDIO_UNCHECKED + f"\nhumanApproval: {{enabled: {str(enabled).lower()}}}\n"})
            self.platform.calls.clear()
            self.seed()
            self.assertEqual(self.the_studio()["humanApprovalEnabled"], enabled)
            self.assertEqual(self.platform.changes()[-2:], [("PUT", switch), ("POST", V2 + "/apis/studio-1/deployments")])
            self.platform.calls.clear()
            self.seed()
            self.assertEqual(self.platform.changes(), [])

    def amp_demo_studio(self, **more):
        """The studio's file on amp-demo, where the switches add their flows to the studio's API."""
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        spec = yaml.safe_load(STUDIO_UNCHECKED)
        spec["protocolVersion"] = spec.pop("supportedProtocolVersions")[0]
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": yaml.safe_dump({**spec, **more})})
        switch = AIM + "/mcp-proxies/studio-1/human-approval"

        def set_approval(call):
            self.the_studio()["humanApprovalEnabled"] = call.json["enabled"]
            self.world.apis["studio-1"].setdefault("flows", []).append(
                {"name": aim_proxies.APPROVAL_FLOW, "request": [{"policy": aim_proxies.APPROVAL, "configuration": {}}]})
            return 204

        def set_fga(call):
            self.world.set_fga(call)
            self.world.apis["studio-1"].setdefault("flows", []).append({"name": aim_proxies.FGA_FLOW, "request": []})
            return 200, {}

        self.platform.add({("PUT", switch): set_approval, ("PUT", AIM + "/mcp-studios/studio-1/fga"): set_fga})

    def test_a_plain_studio_applies_the_hold_window_where_the_platform_exposes_its_flow(self):
        self.amp_demo_studio(humanApproval={"holdWindowMs": 8000})
        aim_proxies.check()
        self.seed()
        flow = self.world.apis["studio-1"]["flows"][0]
        self.assertEqual(flow["request"][0]["configuration"]["holdWindowMs"], 8000)
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_plain_studio_writes_its_analytics_and_its_hold_window_in_one_update(self):
        self.amp_demo_studio(humanApproval={"holdWindowMs": 8000}, analytics={"tracing": {"enabled": True}})
        self.seed()
        self.assertEqual(len(self.platform.sent("PUT", V2 + "/apis/studio-1")), 1)
        api = self.world.apis["studio-1"]
        self.assertEqual((api["analytics"]["tracing"]["enabled"], api["flows"][0]["request"][0]["configuration"]["holdWindowMs"]),
                         (True, 8000))

    def test_a_plain_studio_writes_its_analytics_its_hold_window_and_its_custom_flows_in_one_update(self):
        self.amp_demo_studio(humanApproval={"holdWindowMs": 8000}, analytics={"tracing": {"enabled": True}},
                             flows=[{"name": "Guardrails", "request": [{"policy": "request-content-limit"}]}])
        self.seed()
        self.assertEqual(len(self.platform.sent("PUT", V2 + "/apis/studio-1")), 1)
        api = self.world.apis["studio-1"]
        self.assertEqual((api["analytics"]["tracing"]["enabled"], api["flows"][0]["request"][0]["configuration"]["holdWindowMs"]),
                         (True, 8000))
        self.assertEqual([f["name"] for f in api["flows"]], [aim_proxies.APPROVAL_FLOW, "Guardrails"])
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_plain_studio_that_turns_its_authorization_check_on_judges_a_call_before_it_waits_for_a_person(self):
        self.amp_demo_studio(humanApproval={"holdWindowMs": 8000})
        self.seed()
        spec = yaml.safe_load(STUDIO)
        spec["protocolVersion"] = spec.pop("supportedProtocolVersions")[0]
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": yaml.safe_dump({**spec, "humanApproval": {"holdWindowMs": 8000}})})
        self.seed()
        self.assertEqual([f["name"] for f in self.world.apis["studio-1"]["flows"]], [aim_proxies.FGA_FLOW, aim_proxies.APPROVAL_FLOW])
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_the_studio_is_made_from_the_catalog_tools_with_their_aliases_and_ships_with_its_authorization_check_on(self):
        self.seed()
        studio = self.the_studio()
        self.assertEqual((studio["name"], studio["contextPath"], studio["fgaEnabled"]), ("Acme Bakery Toolkit", "/acme-bakery/toolkit", True))
        self.assertEqual(studio["specification"], {"promptIds": [], "resourceIds": [], "tools": [
            {"id": "tool-get_exchange_rate"}, {"id": "tool-simulate_loan"}, {"id": "tool-find_branches"},
            {"id": "tool-listBranches", "alias": "list_branches"}, {"id": "tool-getBranch", "alias": "get_branch"},
            {"id": "tool-listRates", "alias": "list_rates"}, {"id": "tool-getRate", "alias": "get_rate"}]})
        self.assertEqual(studio["plans"][0]["security"]["type"], "OAUTH2_GENERIC")
        self.assertEqual(studio["plans"][0]["security"]["configuration"]["clientSecret"], "mcp-secret")
        self.assertIn("2026-07-28", studio["supportedProtocolVersions"])

    def test_a_studio_made_in_one_go_sends_each_api_the_key_its_file_lists(self):
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO_UNCHECKED + (
            "\nupstreamAuth:\n  - {api: Acme Bakery Open API, type: api-key, apiKeyHeader: X-Gravitee-Api-Key, apiKey: tool-key}\n")})
        self.seed()
        self.assertEqual(self.the_studio()["upstreamAuth"], [{"catalogSourceId": "source-open", "upstreamAuth": {
            "type": "api-key", "apiKeyHeader": "X-Gravitee-Api-Key", "apiKey": "tool-key"}}])

    def test_upstream_auth_leaves_types_and_repeated_apis_to_the_platform(self):
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO_UNCHECKED + (
            "\nupstreamAuth:\n"
            "  - {api: Acme Bakery Open API, type: bearer, token: tool-token}\n"
            "  - {api: Acme Bakery Open API, type: elicitation-oauth, scopes: [read]}\n")})
        self.assertEqual(self.main(), 0, self.output())
        self.assertEqual(self.the_studio()["upstreamAuth"], [
            {"catalogSourceId": "source-open", "upstreamAuth": {"type": "bearer", "token": "tool-token"}},
            {"catalogSourceId": "source-open", "upstreamAuth": {"type": "elicitation-oauth", "scopes": ["read"]}},
        ])

    def test_malformed_upstream_auth_stops_before_a_studio_can_be_replaced(self):
        self.seed()
        before = list(self.world.studios)
        self.platform.calls.clear()
        auth = {"api": "Acme Bakery Open API", "type": "api-key", "apiKeyHeader": "X-Api-Key", "apiKey": "private-demo-key"}
        for value in ({}, [None], [{"api": auth["api"], "apiKey": auth["apiKey"]}], [{**auth, "apiKey": " "}],
                      [{**auth, "apiKey": 123}], [{**auth, "apiKey": False}]):
            with self.subTest(value=value):
                self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO + "\nupstreamAuth: " + json.dumps(value) + "\n"})
                self.assertEqual(self.main(), 1, self.output())
                self.assertIn("upstreamAuth", self.output().splitlines()[-1])
                self.assertNotIn("private-demo-key", self.output())
        self.assertEqual((list(self.world.studios), self.platform.changes()), (before, []))

    def test_a_tool_is_found_by_the_id_the_catalog_gives_it_accents_dropped(self):
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO_UNCHECKED.replace(
            "{api: Acme Bakery Open API, tool: getRate", "{api: Acmé Bakery Open API, tool: getRate")})
        self.seed()
        self.assertIn({"id": "tool-getRate", "alias": "get_rate"}, self.the_studio()["specification"]["tools"])

    def test_a_check_that_stays_off_is_not_written(self):
        self.with_the_check_off()
        self.seed()
        changes = [(m, p.rsplit("/", 1)[1]) for m, p in self.platform.changes() if "studio" in p]
        self.assertEqual(changes, [("POST", "mcp-studios")])

    def test_the_check_is_deployed_after_it_is_switched_on(self):
        self.seed()
        self.assertIs(self.the_studio()["fgaEnabled"], True)
        changes = [(m, p.rsplit("/", 1)[1]) for m, p in self.platform.changes() if "studio" in p]
        self.assertEqual(changes, [("POST", "mcp-studios"), ("PUT", "fga"), ("POST", "deployments")])

    def test_the_studio_is_recorded_with_what_it_was_made_from(self):
        self.seed()
        studio = next(x for x in common.created() if x["kind"] == "studio")
        self.assertEqual((studio["product"], studio["label"], studio["name"]), ("aim-proxies", "MCP studios", "Acme Bakery Toolkit"))
        self.assertEqual(len(studio["digest"]), 64)

    def test_a_second_run_writes_nothing(self):
        for text in (STUDIO, STUDIO_UNCHECKED):
            self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": text})
            self.seed()
            self.platform.calls.clear()
            self.seed()
            self.assertEqual(self.platform.changes(), [])
            aim_proxies.remove(common.created())

    def test_a_named_flow_keeps_its_id_and_the_authorization_flow_on_reseed(self):
        self.version("4.14.0", versions.APIM)
        self.seed()
        [studio_id] = self.world.studios
        api = self.world.apis[studio_id]
        authorization = {"id": "authz-flow", "name": "FGA Authorization", "request": [{"policy": "authz-pep"}], "subscribe": None}
        api["flows"] = [authorization]
        file = "aim/studios/acme-bakery-toolkit.yaml"
        flow = ("\nflows:\n  - name: Guardrails\n    subscribe: []\n    request:\n"
                "      - policy: request-content-limit\n        configuration: {limit: 32768}\n")
        condition = "        condition: '{#request.method == \"POST\"}'\n"
        self.seed_files({file: STUDIO + flow + condition})
        self.platform.calls.clear()
        self.seed()
        update = f"{V2}/apis/{studio_id}"
        deployment = f"{update}/deployments"
        self.assertEqual(self.platform.changes(), [("PUT", update), ("POST", deployment)])
        self.assertEqual([f["id"] for f in api["flows"]], ["authz-flow", "flow-1"])
        self.assertEqual(api["flows"][0], authorization)
        self.assertEqual(api["flows"][1]["request"][0]["condition"], '{#request.method == "POST"}')
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [])

        self.seed_files({file: STUDIO + flow.replace("32768", "65536") + condition})
        self.seed()
        self.assertEqual(self.platform.changes(), [("PUT", update), ("POST", deployment)])
        self.assertEqual(api["flows"][1]["id"], "flow-1")
        self.assertEqual(api["flows"][1]["request"][0]["configuration"], {"limit": 65536})
        self.assertEqual(api["flows"][0], authorization)

        self.platform.calls.clear()
        self.seed_files({file: STUDIO + flow.replace("32768", "65536")})
        self.seed()
        self.assertEqual(self.platform.changes(), [("PUT", update), ("POST", deployment)])
        self.assertEqual(api["flows"][1]["id"], "flow-1")
        self.assertIsNone(api["flows"][1]["request"][0].get("condition"))
        self.assertEqual(api["flows"][0], authorization)

        self.platform.calls.clear()
        api["flows"][1]["request"][0]["condition"] = ""
        self.seed()
        self.assertEqual(self.platform.changes(), [])

        api["flows"][1]["request"][0]["configuration"]["limit"] = 1   # someone changed it in the console
        self.seed()
        self.assertEqual(self.platform.changes(), [("PUT", update), ("POST", deployment)])
        self.assertEqual(api["flows"][1]["request"][0]["configuration"], {"limit": 65536})

        self.platform.calls.clear()
        api["deploymentState"] = "NEED_REDEPLOY"
        self.seed()
        self.assertEqual(self.platform.changes(), [("POST", deployment)])

    def custom_flows(self, flows, base=STUDIO):
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": base + "\nflows:\n" + flows})

    def test_what_the_file_drops_from_a_flow_is_dropped_from_the_api(self):
        def guardrails(drop=lambda flow: None):
            flow = {"name": "Guardrails", "enabled": False, "tags": ["lab"],
                    "request": [{"policy": "transform-headers", "description": "No debug headers",
                                 "configuration": {"scope": "REQUEST", "removeHeaders": ["X-Debug"], "addHeaders": []}}],
                    "response": [{"policy": "transform-headers"}]}
            drop(flow)
            self.custom_flows(yaml.safe_dump([flow]))

        update = V2 + "/apis/studio-1"
        for what, drop, dropped in (
                ("a phase", lambda f: f.pop("response"), lambda f: f["response"] == []),
                ("a key of a step's configuration", lambda f: f["request"][0]["configuration"].pop("removeHeaders"),
                 lambda f: "removeHeaders" not in f["request"][0]["configuration"]),
                ("a step's description", lambda f: f["request"][0].pop("description"), lambda f: "description" not in f["request"][0]),
                ("the tags of the flow", lambda f: f.pop("tags"), lambda f: "tags" not in f),
                ("enabled: false", lambda f: f.pop("enabled"), lambda f: f["enabled"] is True)):
            with self.subTest(what):
                guardrails()
                self.seed()
                guardrails(drop)
                self.platform.calls.clear()
                self.seed()
                self.assertEqual(self.platform.changes(), [("PUT", update), ("POST", update + "/deployments")])
                [flow] = [f for f in self.world.apis["studio-1"]["flows"] if f["name"] == "Guardrails"]
                self.assertTrue(dropped(flow), flow)
                self.platform.calls.clear()
                self.seed()
                self.assertEqual(self.platform.changes(), [])

    def test_a_flow_renamed_or_removed_in_the_file_is_removed_and_the_flows_the_seed_did_not_write_stay(self):
        self.custom_flows("  - {name: Guardrails, request: [{policy: request-content-limit}]}\n")
        self.seed()
        api = self.world.apis["studio-1"]
        api["flows"][:0] = [{"id": "authz-flow", "name": aim_proxies.FGA_FLOW, "request": [{"policy": aim_proxies.PEP}]},
                            {"id": "someone", "name": "Added by someone", "request": [{"policy": "transform-headers"}]}]
        self.custom_flows("  - {name: Limits, request: [{policy: request-content-limit}]}\n")
        self.seed()
        self.assertEqual([f["name"] for f in api["flows"]], [aim_proxies.FGA_FLOW, "Added by someone", "Limits"])
        self.assertEqual(list(next(x for x in common.created() if x["kind"] == "studio")["flows"]), ["Limits"])
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO + "\nflows: []\n"})
        self.seed()
        self.assertEqual([f["name"] for f in api["flows"]], [aim_proxies.FGA_FLOW, "Added by someone"])
        self.platform.calls.clear()
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO})
        self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_flow_of_that_name_the_seed_did_not_write_stops_the_seed_before_the_api_is_written(self):
        self.seed()
        self.world.apis["studio-1"]["flows"] = [{"id": "someone", "name": "Guardrails", "request": []}]
        self.custom_flows("  - {name: Guardrails, request: [{policy: request-content-limit}]}\n")
        self.platform.calls.clear()
        with self.assertRaisesRegex(common.SeedError, "a flow 'Guardrails' the seed did not write"):
            self.seed()
        self.assertEqual(self.platform.sent("PUT", V2 + "/apis/studio-1"), [])

    def test_flows_written_whose_answer_was_lost_are_the_seeds_at_the_next_run(self):
        self.custom_flows("  - {name: Guardrails, request: [{policy: request-content-limit}]}\n")
        update = ("PUT", V2 + "/apis/studio-1")

        def lost(call):
            self.world.put_api(call)
            raise requests.ReadTimeout("slow")

        self.platform.add({update: lost})
        with self.assertRaises(common.SeedError):
            self.seed()
        self.platform.add({update: self.world.put_api})
        self.custom_flows("  - {name: Limits, request: [{policy: request-content-limit}]}\n")
        self.seed()
        self.assertEqual([f["name"] for f in self.world.apis["studio-1"]["flows"]], ["Limits"])
        # a rename whose answer is lost: the next run finds the API as the file says, writes nothing, and the record follows
        self.platform.add({update: lost})
        self.custom_flows("  - {name: Guardrails, request: [{policy: request-content-limit}]}\n")
        with self.assertRaises(common.SeedError):
            self.seed()
        self.platform.add({update: self.world.put_api})
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [("POST", update[1] + "/deployments")])
        self.assertEqual(list(next(x for x in common.created() if x["kind"] == "studio")["flows"]), ["Guardrails"])
        # a change whose update never reached the API: the next run writes it, although the API holds the flow it drops from
        self.custom_flows("  - {name: Guardrails, request: [{policy: request-content-limit, configuration: {limit: 1}}]}\n")
        self.seed()
        api, before = self.world.apis["studio-1"], copy.deepcopy(self.world.apis["studio-1"]["flows"])
        self.platform.add({update: requests.ConnectionError("refused")})
        self.custom_flows("  - {name: Guardrails, request: [{policy: request-content-limit}]}\n")
        with self.assertRaises(common.SeedError):
            self.seed()
        api["flows"] = before   # the fake hands the seed its own object: the API as the update left it, untouched
        self.platform.add({update: self.world.put_api})
        self.seed()
        self.assertNotIn("configuration", self.world.apis["studio-1"]["flows"][0]["request"][0])

    def test_a_studio_made_again_starts_with_no_flows_of_the_seed(self):
        self.custom_flows("  - {name: Guardrails, request: [{policy: request-content-limit}]}\n")
        self.seed()
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO.replace("Acme Bakery Toolkit", "Acme Bakery Tools")})
        self.seed()
        self.assertEqual(list(self.world.studios), ["studio-2"])
        self.assertNotIn("flows", next(x for x in common.created() if x["kind"] == "studio"))

    def test_a_studio_whose_file_changed_is_replaced_and_its_record_follows(self):
        self.seed()
        old = next(iter(self.world.studios))
        self.seed_files({"aim/studios/acme-bakery-toolkit.yaml": STUDIO.replace("alias: get_rate", "alias: rate")})
        self.seed()
        self.assertNotIn(old, self.world.studios)
        self.assertEqual(len(self.world.studios), 1)
        self.assertEqual([x["id"] for x in common.created() if x["kind"] == "studio"], list(self.world.studios))

    def test_a_check_someone_switched_off_is_switched_on_again_when_the_file_says_on(self):
        self.seed()
        self.the_studio()["fgaEnabled"] = False
        self.seed()
        self.assertIs(self.the_studio()["fgaEnabled"], True)

    def test_a_check_someone_switched_on_is_switched_off_again_when_the_file_says_off(self):
        self.with_the_check_off()
        self.seed()
        self.the_studio()["fgaEnabled"] = True
        self.seed()
        self.assertIs(self.the_studio()["fgaEnabled"], False)

    def test_a_studio_at_that_path_the_seed_did_not_create_is_never_adopted(self):
        self.world.studios["theirs"] = {"name": "Theirs", "contextPath": "/acme-bakery/toolkit", "fgaEnabled": False}
        with self.assertRaisesRegex(common.SeedError, "/acme-bakery/toolkit is the path of 'Theirs', which the seed did not create"):
            self.seed()
        self.assertEqual(self.platform.sent("DELETE", re.compile(AIM + "/mcp-proxies/.*")), [])


class Removal(WithStudio):

    def setUp(self):
        super().setUp()
        self.seed()
        self.platform.calls.clear()

    def test_the_proxy_goes_through_the_automation_api_and_the_studio_through_gamma(self):
        aim_proxies.remove(common.created())
        self.assertEqual(self.world.proxies, {})
        self.assertEqual(self.world.studios, {})
        self.assertEqual(self.platform.changes(), [("DELETE", f"{AUTOMATION}/{HRID}"), ("DELETE", AIM + "/mcp-proxies/studio-1")])
        self.assertIn("✓ Deleted MCP proxy 'Acme Bakery MCP'", self.output())
        self.assertIn("✓ Deleted MCP studio 'Acme Bakery Toolkit'", self.output())

    def test_a_proxy_that_is_gone_is_not_an_error(self):
        self.world.proxies.clear()
        aim_proxies.remove(common.created())


V1 = "/management/organizations/DEFAULT/environments/DEFAULT"
SUBSCRIBED = PROXY + "\nsubscriptions:\n  - {application: Bakery agent}\n"
KILL_SWITCH = "kill: {subscription: [{application: Bakery agent, api: Acme Bakery MCP, plan: Bank users}]}\n"


class ProxySubscriptions(Proxies):
    """`subscriptions` of an MCP proxy file: an application subscribed to the proxy's plan once the proxy is deployed, the
    way a plan with `requireSubscription` lets its token in, and paused or resumed by a control (the kill switch of an
    agent, which reaches its tools too)."""

    def setUp(self):
        super().setUp()
        self.seed_files({"aim/mcp-proxies/acme-bakery-mcp.yaml": SUBSCRIBED})
        self.subscriptions, self.next_sub = {}, itertools.count(1)
        every = re.compile
        self.platform.add({
            ("GET", V1 + "/applications"): lambda call: (200, [{"id": "app-agent", "name": "Bakery agent"}]),
            ("GET", every(V2 + "/apis/[^/]+/subscriptions")): self.list_subscriptions,
            ("POST", every(V2 + "/apis/[^/]+/subscriptions")): self.subscribe,
            ("POST", every(V2 + "/apis/[^/]+/subscriptions/[^/]+/_accept")): lambda call: self.settle(call, "ACCEPTED"),
            ("POST", every(V2 + "/apis/[^/]+/subscriptions/[^/]+/_pause")): lambda call: self.settle(call, "PAUSED"),
            ("POST", every(V2 + "/apis/[^/]+/subscriptions/[^/]+/_resume")): lambda call: self.settle(call, "ACCEPTED"),
            ("POST", every(V2 + "/apis/[^/]+/subscriptions/[^/]+/_close")): lambda call: self.settle(call, "CLOSED"),
        })

    def list_subscriptions(self, call):
        statuses = call.params["statuses"].split(",")
        rows = [dict(s) for s in self.subscriptions.values() if s["apiId"] == ids(call)[0] and s["planId"] == call.params["planIds"]
                and s["applicationId"] == call.params["applicationIds"] and s["status"] in statuses]
        return 200, {"data": rows}

    def subscribe(self, call):   # the plan of an MCP proxy validates by hand: the subscription waits to be accepted
        sub = {"id": f"sub-{next(self.next_sub)}", "apiId": ids(call)[0], "status": "PENDING", **call.json}
        self.subscriptions[sub["id"]] = sub
        return 201, dict(sub)

    def settle(self, call, status):
        sub = self.subscriptions[call.path.split("/")[-2]]
        sub["status"] = status
        return 200, dict(sub)

    def statuses(self):
        return [s["status"] for s in self.subscriptions.values()]

    def test_the_application_is_subscribed_to_the_plan_once_the_proxy_is_deployed_and_accepted(self):
        self.seed()
        [call] = self.platform.sent("POST", V2 + f"/apis/{self.the_proxy()['id']}/subscriptions")
        self.assertEqual(call.json, {"applicationId": "app-agent", "planId": "plan-1"})
        self.assertEqual(self.statuses(), ["ACCEPTED"])
        writes = [path for _, path in self.writes()]
        self.assertLess(max(i for i, p in enumerate(writes) if p.endswith("/deployments")),
                        writes.index(V2 + f"/apis/{self.the_proxy()['id']}/subscriptions"), "the subscription follows the deployment")
        [record] = [x for x in common.created() if x["kind"] == "subscription"]
        self.assertEqual((record["product"], record["label"], record["name"], record["api"]),
                         ("aim-proxies", "subscriptions to MCP proxies", "Bakery agent → Acme Bakery MCP (Bank users)",
                          self.the_proxy()["id"]))
        self.assertIn("✓ Subscribed: Bakery agent → Acme Bakery MCP (Bank users)", self.output())

    def test_a_second_run_writes_nothing(self):
        self.seed()
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.writes(), [])
        self.assertIn("Subscription exists: Bakery agent → Acme Bakery MCP (Bank users)", self.output())

    def test_a_control_pauses_it_while_on_and_resumes_it_while_off(self):
        self.seed_files({"controls.yaml": KILL_SWITCH})
        self.seed()
        self.assertEqual(self.statuses(), ["PAUSED"], "the default mode is on")
        self.assertIn("✓ Controls of Bakery agent → Acme Bakery MCP (Bank users) put back, on: kill (subscription paused)", self.output())
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.writes(), [], "paused already")
        self.env(SEED_PROTECTIONS="off")
        self.seed()
        self.assertEqual(self.statuses(), ["ACCEPTED"])

    def test_a_subscription_someone_made_is_never_paused(self):
        self.seed()
        common.forget(*[x for x in common.created() if x["kind"] == "subscription"])
        self.seed_files({"controls.yaml": KILL_SWITCH})
        self.seed()
        self.assertEqual(self.statuses(), ["ACCEPTED"])
        self.assertIn("! Subscription Bakery agent → Acme Bakery MCP (Bank users) is not one the seed made", self.output())

    def test_a_file_that_lists_them_wrongly_stops_the_seed_before_the_proxy_is_made(self):
        self.seed_files({"aim/mcp-proxies/acme-bakery-mcp.yaml": PROXY + "\nsubscriptions: [{plan: Bank users}]\n"})
        with self.assertRaisesRegex(common.SeedError, "^MCP proxy Acme Bakery MCP: subscriptions: each names its application$"):
            self.seed()
        self.assertEqual(self.world.proxies, {})

    def test_the_removal_closes_the_subscription_before_it_deletes_the_proxy(self):
        self.seed()
        self.platform.calls.clear()
        aim_proxies.remove(common.created())
        api_id = f"api-{HRID}"
        self.assertEqual(self.platform.changes(), [("POST", V2 + f"/apis/{api_id}/subscriptions/sub-1/_close"),
                                                   ("DELETE", f"{AUTOMATION}/{HRID}")])


class StudioOwnerCases:
    """The primary owner a studio file names, `{user: NAME}` as an agent's sponsor, in both shapes of studio."""
    OWNER = {"user": "api1"}
    USERS = "/management/organizations/DEFAULT/users"

    def owner_routes(self):
        def transfer(call):
            self.world.apis[ids(call)[0]]["primaryOwner"] = {"id": call.json["userId"]}
            return 204
        self.answer({("GET", ME): (200, {"id": "seeder", "roles": [{"scope": "ORGANIZATION", "name": "ADMIN"}]}),
                     ("GET", self.USERS): lambda call: (200, {"data": [
            {"id": "archived", "source": "memory", "sourceId": "api1", "status": "ARCHIVED"},
            {"id": "owner-" + call.params["q"], "source": "memory", "sourceId": call.params["q"]}]}),
                     ("POST", re.compile(V2 + "/apis/[^/]+/_transfer-ownership")): transfer})

    def owner_file(self, owner=OWNER, text=None):
        self.seed_files({self.owner_path: (self.owner_text if text is None else text) + "\nprimaryOwner: " + json.dumps(owner) + "\n"})

    def transfers(self):
        return [c for c in self.platform.calls if c.path.endswith("/_transfer-ownership")]

    def test_a_created_studio_transfers_once_without_sending_or_recording_the_instruction(self):
        self.owner_file()
        self.seed()
        [call] = self.transfers()
        [api_id] = self.world.studios
        self.assertEqual((call.path, call.json), (V2 + f"/apis/{api_id}/_transfer-ownership",
                                                {"userId": "owner-api1", "userType": "USER"}))
        [created] = self.platform.sent("POST", AIM + "/mcp-studios")
        self.assertNotIn("primaryOwner", created.json)
        self.assertNotIn("primaryOwner", next(x for x in common.created() if x["kind"] == "studio"))
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.transfers(), [])
        self.assertEqual(self.platform.changes(), [])
        aim_proxies.remove(common.created())
        self.assertEqual(self.transfers(), [])

    def test_a_changed_owner_transfers_without_replacing_the_studio_or_changing_its_digest(self):
        self.owner_file()
        self.seed()
        [api_id] = self.world.studios
        digest = next(x["digest"] for x in common.created() if x["kind"] == "studio")
        self.owner_file({"user": "api2", "source": "memory"})
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [("POST", V2 + f"/apis/{api_id}/_transfer-ownership")])
        self.assertEqual(next(x["digest"] for x in common.created() if x["kind"] == "studio"), digest)
        self.seed_files({self.owner_path: self.owner_text})
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertEqual(self.world.apis[api_id]["primaryOwner"]["id"], "owner-api2")

    def test_a_matching_live_owner_needs_no_transfer(self):
        self.seed()
        [api_id] = self.world.studios
        self.world.apis[api_id]["primaryOwner"] = {"id": "owner-api1"}
        self.owner_file()
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_replaced_studio_transfers_the_new_api_id(self):
        self.owner_file()
        self.seed()
        [old_id] = self.world.studios
        self.owner_file(text=self.owner_text.replace("description: ", "description: Changed ", 1))
        self.platform.calls.clear()
        self.seed()
        [new_id] = self.world.studios
        self.assertNotEqual(old_id, new_id)
        self.assertEqual([c.path for c in self.transfers()], [V2 + f"/apis/{new_id}/_transfer-ownership"])
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.transfers(), [])

    def test_an_omitted_owner_does_no_lookup_or_transfer(self):
        self.seed()
        self.assertEqual(self.transfers(), [])
        self.assertEqual(self.platform.sent("GET", self.USERS), [])

    def test_a_missing_or_archived_owner_stops_before_the_first_change_of_the_module(self):
        """Looked up before the MCP proxy, which comes first, is written, and before an existing studio is replaced."""
        for users, existing in (([], False), ([{"id": "archived", "source": "memory", "sourceId": "api1", "status": "ARCHIVED"}], False),
                                ([], True)):
            with self.subTest(users=users, existing=existing):
                if existing:
                    self.seed_files({self.owner_path: self.owner_text})
                    self.seed()
                    self.owner_file(text=self.owner_text.replace("description: ", "description: Changed ", 1))
                else:
                    self.owner_file()
                before = dict(self.world.studios)
                self.platform.add({("GET", self.USERS): (200, {"data": users})})
                self.platform.calls.clear()
                with self.assertRaisesRegex(common.SeedError, "The user 'api1' is not known to API Management: it signs in once "
                                            "first, or seed/apim/users.yaml makes it"):
                    self.seed()
                self.assertEqual(self.platform.changes(), [])
                self.assertEqual(self.world.studios, before)

    def test_a_user_of_two_sources_is_named_with_its_source(self):
        self.platform.add({("GET", self.USERS): (200, {"data": [{"id": "m", "source": "memory", "sourceId": "api1"},
                                                                {"id": "g", "source": "gravitee", "sourceId": "api1"}]})})
        self.owner_file()
        with self.assertRaisesRegex(common.SeedError, r"in more than one source \(gravitee, memory\)"):
            self.seed()
        self.assertEqual(self.platform.changes(), [])
        self.owner_file({"user": "api1", "source": "gravitee"})
        self.seed()
        self.assertEqual(self.transfers()[0].json["userId"], "g")

    def test_a_later_update_transfers_nothing_again(self):
        self.owner_file()
        self.seed()
        changed = self.owner_text.replace("fga: true", "fga: false").replace("  enabled: true", "  enabled: false")
        self.owner_file(text=changed)
        self.platform.calls.clear()
        self.seed()
        self.assertEqual(self.transfers(), [])

    def test_a_login_that_is_no_administrator_of_the_organization_is_refused_before_the_first_change_of_the_module(self):
        """A transfer leaves the login the API's default role, which reads the API only: only an administrator of the
        organization would still update and delete the studio's API."""
        self.platform.add({("GET", ME): (200, {"id": "seeder", "roles": [{"scope": "ENVIRONMENT", "name": "ADMIN"}]})})
        self.owner_file()
        with self.assertRaisesRegex(common.SeedError, r"^MCP studios: a studio file names a primary owner, and the seed's login "
                                                      r"is no administrator of the organization"):
            self.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_an_owner_that_names_no_user_is_refused_before_any_change(self):
        """As a sponsor: {user: NAME} with its source where two sources have that name, and nothing else."""
        for owner in (None, {}, "api1", {"user": ""}, {"user": 1}, {"source": "memory", "sourceId": "api1"},
                      {"user": "api1", "id": "machine-id"}, {"user": "api1", "source": None}):
            with self.subTest(owner=owner):
                self.owner_file(owner)
                with self.assertRaisesRegex(common.SeedError, r"its primaryOwner is \{user: NAME\} or \{user: NAME, source: SOURCE\}"):
                    aim_proxies.check()
                self.assertEqual(self.platform.calls, [])

    def test_the_seed_reads_each_studio_file_once(self):
        """seed.py has run check() before: the seed checks no file again."""
        self.owner_file()
        with mock.patch.object(aim_proxies, "load", wraps=common.load) as load:
            self.seed()
        read = [str(call.args[0]) for call in load.call_args_list]
        self.assertEqual(read.count(str(common.SEED_DIR / self.owner_path)), 1)


class PlainStudioOwners(StudioOwnerCases, WithStudio):
    def setUp(self):
        super().setUp()
        self.owner_path, self.owner_text = "aim/studios/acme-bakery-toolkit.yaml", STUDIO
        self.owner_routes()


class AgentsStudioOwners(StudioOwnerCases, studio_test.Studios):
    def setUp(self):
        super().setUp()
        self.owner_path, self.owner_text = "aim/studios/customer-desk.yaml", studio_test.STUDIO
        self.owner_routes()

"""Reusable Guardrails (Secure > Guardrails) from seed/aim/guardrails/: created with their policies, deployed, and
turned on for the LLM proxies the file names."""

import itertools
import re
from unittest.mock import patch

from requests.exceptions import ReadTimeout

from lab_seeder import aim_guardrails
from lab_seeder import common
from lab_seeder import seed
from lab_seeder.testkit import Seed

GAMMA = "/gamma/organizations/DEFAULT/environments/DEFAULT"
AIM = GAMMA + "/modules/aim"
GUARDRAILS = GAMMA + "/guardrails"
MODULES = "/gamma/organizations/DEFAULT/modules"
FILE_PATH = "aim/guardrails/hotels-prompt-check.yaml"
API_PATH = "apim/apis/hotels-llm.json"

FILE = """\
name: Hotels prompt check
description: Blocks credential-shaped strings
phase: REQUEST
apiTypes: [llm-proxy]
policies:
  - name: Block AWS access keys
    policy: guardrail-llm-rule
    enabled: true
    configuration: {pattern: "AKIA[0-9A-Z]{16}", action: BLOCK}
proxies:
  - ACME Hotels LLMs
"""


class World:
    def __init__(self):
        self.next_id = itertools.count(1)
        self.guardrails = {}
        self.sequences = {"api-llm": {"request": [], "response": []}}

    def routes(self):
        return {
            ("GET", GUARDRAILS): lambda call: (200, {"data": list(self.guardrails.values()),
                                                     "pagination": {"page": 1, "perPage": 200,
                                                                    "totalCount": len(self.guardrails)}}),
            ("POST", GUARDRAILS): self.create,
            ("GET", re.compile(GUARDRAILS + "/[^/]+$")): self.read,
            ("PUT", re.compile(GUARDRAILS + "/[^/]+$")): self.replace,
            ("DELETE", re.compile(GUARDRAILS + "/[^/]+$")): self.delete,
            ("POST", re.compile(GUARDRAILS + "/[^/]+/_deploy")): self.deploy,
            ("POST", re.compile(GUARDRAILS + "/[^/]+/_undeploy")): self.undeploy,
            ("GET", re.compile(AIM + "/llm-proxies/[^/]+/guardrails")): self.sequence,
            ("PUT", re.compile(AIM + "/llm-proxies/[^/]+/guardrails")): self.save_sequence,
        }

    def create(self, call):
        if any(found["name"].casefold() == call.json["name"].casefold() for found in self.guardrails.values()):
            return 400, {"message": "A guardrail already has this name"}
        body = {**call.json, "id": f"g-{next(self.next_id)}", "lifecycleState": "UNDEPLOYED", "version": 1}
        self.guardrails[body["id"]] = body
        return 201, body, {"ETag": '"1"'}

    def read(self, call):
        found = self.guardrails.get(call.path.rsplit("/", 1)[-1])
        if found is None:
            return 404, {}
        return 200, found, {"ETag": f'"{found["version"]}"'}

    def replace(self, call):
        gid = call.path.rsplit("/", 1)[-1]
        found = self.guardrails[gid]
        if call.headers.get("If-Match") != f'"{found["version"]}"':
            return 412, {}
        if call.json["phase"] != found["phase"] and self.referenced(gid):
            return 409, {"message": "Cannot change the phase of a Guardrail in use"}
        found.update(call.json)
        found["version"] = found.get("version", 1) + 1
        if found["lifecycleState"] == "DEPLOYED":   # the draft no longer matches what the gateways run
            found["lifecycleState"] = "PENDING"
        return 200, found, {"ETag": f'"{found["version"]}"'}

    def delete(self, call):
        gid = call.path.rsplit("/", 1)[-1]
        if self.referenced(gid):
            return 409, {"message": "Guardrail still attached"}
        if self.guardrails[gid]["lifecycleState"] != "UNDEPLOYED":
            return 400, {"message": "Guardrail is deployed"}
        self.guardrails.pop(gid)
        return 204, None

    def deploy(self, call):
        gid = call.path.rstrip("/").rsplit("/", 2)[-2]
        found = self.guardrails[gid]
        found["lifecycleState"] = "DEPLOYED"
        return 200, found

    def undeploy(self, call):
        gid = call.path.rstrip("/").rsplit("/", 2)[-2]
        found = self.guardrails.get(gid)
        if found:
            found["lifecycleState"] = "UNDEPLOYED"
        return 200, found or {}

    def sequence(self, call):
        proxy = call.path.split("/")[-2]
        return (200, self.sequences[proxy]) if proxy in self.sequences else (404, {})

    def referenced(self, gid):
        return any(ref["guardrailId"] == gid for sequence in self.sequences.values()
                   for phase in sequence.values() for ref in phase)

    def save_sequence(self, call):
        proxy = call.path.split("/")[-2]
        body = call.json
        self.sequences[proxy] = {
            "request": [{"guardrailId": i} for i in body.get("request") or []],
            "response": [{"guardrailId": i} for i in body.get("response") or []],
        }
        return 200, self.sequences[proxy]


class Guardrails(Seed):
    def setUp(self):
        super().setUp()
        self.world = World()
        self.platform.add(self.world.routes())
        self.platform.add({("GET", MODULES): (200, [{"id": "aim"}])})
        common.record("apim", "api", "APIs", "ACME Hotels LLMs", "api-llm")
        self.seed_files({FILE_PATH: FILE, API_PATH: '{"api":{"name":"ACME Hotels LLMs","type":"LLM_PROXY"}}'})
        self.version("4.14.0")

    def test_a_guardrail_is_created_deployed_and_turned_on(self):
        aim_guardrails.seed()
        [gid] = list(self.world.guardrails)
        found = self.world.guardrails[gid]
        self.assertEqual(found["name"], "Hotels prompt check")
        self.assertEqual(found["policies"][0]["policy"], "guardrail-llm-rule")
        self.assertEqual(found["lifecycleState"], "DEPLOYED")
        self.assertEqual(self.world.sequences["api-llm"]["request"], [{"guardrailId": gid}])

    def test_a_second_run_writes_nothing(self):
        aim_guardrails.seed()
        self.platform.calls.clear()
        aim_guardrails.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_an_update_rewrites_and_redeploys(self):
        aim_guardrails.seed()
        self.seed_files({"aim/guardrails/hotels-prompt-check.yaml": FILE.replace("AKIA[0-9A-Z]{16}", "ghp_[A-Za-z0-9]{36}")})
        self.platform.calls.clear()
        aim_guardrails.seed()
        [gid] = list(self.world.guardrails)
        self.assertEqual(self.world.guardrails[gid]["policies"][0]["configuration"]["pattern"], "ghp_[A-Za-z0-9]{36}")
        self.assertEqual(self.world.guardrails[gid]["lifecycleState"], "DEPLOYED")

    def test_a_removal_turns_it_off_and_deletes_it(self):
        aim_guardrails.seed()
        aim_guardrails.remove(common.created())
        self.assertEqual(self.world.guardrails, {})
        self.assertEqual(self.world.sequences["api-llm"]["request"], [])

    def test_a_file_without_policies_stops_before_any_call(self):
        self.seed_files({FILE_PATH: "name: Empty\nphase: REQUEST\npolicies: []\n"})
        with self.assertRaisesRegex(common.SeedError, "policies lists at least one"):
            aim_guardrails.seed()
        self.assertEqual(self.world.guardrails, {})

    def test_preflight_rejects_unsupported_versions_and_bad_proxy_references_before_seed_modules(self):
        cases = (("4.13.4", FILE, "Guardrails need API Management 4.14.0"),
                 ("4.14.0", FILE.replace("ACME Hotels LLMs", "missing"), "must name one LLM proxy"))
        for version, content, message in cases:
            with self.subTest(message=message), patch.object(seed.apim, "seed") as apim:
                self.version(version)
                self.seed_files({FILE_PATH: content})
                self.assertEqual(self.main(), 1, self.output())
                self.assertIn(message, self.output())
                apim.assert_not_called()
                self.assertEqual(self.platform.changes(), [])

    def test_missing_needs_skips_guardrails(self):
        self.seed_files({FILE_PATH: "needs: GUARDRAILS_ENABLED\n" + FILE})
        self.env(GUARDRAILS_ENABLED=None)
        aim_guardrails.check()
        aim_guardrails.seed()
        self.assertEqual(self.platform.calls, [])

    def test_a_refused_create_records_nothing_and_the_next_run_creates_it(self):
        self.platform.add({("POST", GUARDRAILS): [(400, {"message": "policy rejected"}), self.world.create]})
        with self.assertRaises(common.HttpError):
            aim_guardrails.seed()
        self.assertFalse(any(row["kind"] == "guardrail" for row in common.created()))
        aim_guardrails.seed()
        self.assertEqual(set(self.world.guardrails), {"g-1"})
        self.assertEqual(self.world.guardrails["g-1"]["lifecycleState"], "DEPLOYED")

    def test_a_guardrail_of_the_same_name_in_another_case_is_not_taken(self):
        self.world.guardrails["theirs"] = {"id": "theirs", "name": "HOTELS PROMPT CHECK", "lifecycleState": "UNDEPLOYED",
                                           "version": 1}
        with self.assertRaisesRegex(common.SeedError, "was not created by this playground"):
            aim_guardrails.seed()
        self.seed_files({FILE_PATH: FILE.replace("Hotels prompt check", "Other"),
                         "aim/guardrails/second.yaml": FILE.replace("Hotels prompt check", "OTHER")})
        with self.assertRaisesRegex(common.SeedError, "another guardrail has the name"):
            aim_guardrails.seed()

    def test_a_lost_create_reply_recovers_and_the_recovered_attachment_is_removed(self):
        def lost(call):
            self.world.create(call)
            raise ReadTimeout()

        self.platform.add({("POST", GUARDRAILS): lost})
        with self.assertRaises(common.SeedError):
            aim_guardrails.seed()
        aim_guardrails.seed()
        aim_guardrails.remove(common.created())
        self.assertEqual(self.world.guardrails, {})
        self.assertEqual(self.world.sequences["api-llm"]["request"], [])

    def test_an_update_whose_deploy_failed_is_deployed_by_the_next_run(self):
        aim_guardrails.seed()
        self.seed_files({FILE_PATH: FILE.replace("action: BLOCK", "action: REDACT")})
        self.platform.add({("POST", GUARDRAILS + "/g-1/_deploy"): [(500, {}), self.world.deploy]})
        with self.assertRaises(common.HttpError):
            aim_guardrails.seed()
        self.assertEqual(self.world.guardrails["g-1"]["lifecycleState"], "PENDING")
        self.platform.calls.clear()
        aim_guardrails.seed()
        self.assertEqual(self.platform.changes(), [("POST", GUARDRAILS + "/g-1/_deploy")])

    def test_reseed_changes_proxies_while_preserving_other_guardrails(self):
        self.world.sequences["api-llm"]["request"] = [{"guardrailId": "external"}]
        aim_guardrails.seed()
        common.record("apim", "api", "APIs", "Second LLM", "second")
        self.world.sequences["second"] = {"request": [{"guardrailId": "other"}], "response": []}
        self.seed_files({FILE_PATH: FILE.replace("ACME Hotels LLMs", "Second LLM")})
        aim_guardrails.seed()
        self.assertEqual(self.world.sequences["api-llm"]["request"], [{"guardrailId": "external"}])
        self.assertEqual(self.world.sequences["second"]["request"], [{"guardrailId": "other"}, {"guardrailId": "g-1"}])
        aim_guardrails.remove(common.created())
        self.assertEqual(self.world.sequences["second"]["request"], [{"guardrailId": "other"}])
        self.assertEqual(self.world.guardrails, {})

    def test_phase_changes_only_after_detaching_the_guardrail(self):
        aim_guardrails.seed()
        self.seed_files({FILE_PATH: FILE.replace("REQUEST", "RESPONSE")})
        with self.assertRaises(common.HttpError) as rejected:
            aim_guardrails.seed()
        self.assertEqual(rejected.exception.status, 409)
        self.assertEqual(self.world.sequences["api-llm"]["request"], [{"guardrailId": "g-1"}])
        self.seed_files({FILE_PATH: FILE.replace("proxies:\n  - ACME Hotels LLMs", "proxies: []")})
        aim_guardrails.seed()
        self.assertEqual(self.world.sequences["api-llm"]["request"], [])
        self.seed_files({FILE_PATH: FILE.replace("REQUEST", "RESPONSE")})
        aim_guardrails.seed()
        self.assertEqual(self.world.sequences["api-llm"], {"request": [], "response": [{"guardrailId": "g-1"}]})

    def test_removal_finds_a_new_attachment_after_the_put_reply_is_lost(self):
        aim_guardrails.seed()
        common.record("apim", "api", "APIs", "Second LLM", "second")
        self.world.sequences["second"] = {"request": [], "response": []}
        self.seed_files({FILE_PATH: FILE + "  - Second LLM\n"})

        def lost(call):
            self.world.save_sequence(call)
            raise ReadTimeout()

        path = AIM + "/llm-proxies/second/guardrails"
        self.platform.add({("PUT", path): lost})
        with self.assertRaises(common.SeedError):
            aim_guardrails.seed()
        self.platform.add({("PUT", path): self.world.save_sequence})
        aim_guardrails.remove(common.created())
        self.assertEqual(self.world.sequences["second"]["request"], [])
        self.assertEqual(self.world.guardrails, {})

    def test_removal_skips_a_gone_proxy(self):
        aim_guardrails.seed()
        self.world.sequences.pop("api-llm")
        aim_guardrails.remove(common.created())
        self.assertEqual(self.world.guardrails, {})
        self.assertFalse(any(row["kind"] == "guardrail" for row in common.created()))

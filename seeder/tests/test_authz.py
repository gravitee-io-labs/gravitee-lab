"""Authorization Management: the files of Acme Bakery's seed are read as they are, and what they say is made in a platform
that keeps what it is given. A second seed saves nothing, what someone changed is put back, what is not the seed's is
never touched."""

import itertools
import re
from unittest import mock

from lab_seeder import authz
from lab_seeder import common
from lab_seeder import controls
from lab_seeder import versions
from lab_seeder.testkit import PLAYGROUNDS, Seed

ACME_SEED = PLAYGROUNDS / "acme-bakery" / "seed"
GAMMA = "/gamma/organizations/DEFAULT/environments/DEFAULT/modules"
AUTHZ, AIM = GAMMA + "/authz", GAMMA + "/aim"
SLUG = "acme-bakery-mcp"
POLICIES = ["Customers read their own accounts", "Customers move their own money", "Tellers help every customer",
            "Public tools for everyone signed in", "No transfer above 10,000", "Agents move at most EUR 500",
            "No zero or negative transfer", "Tellers may refund (draft)", "Open API tools for everyone signed in",
            "Customers see only their own accounts"]
DRAFT_POLICY = "Tellers may refund (draft)"
CAP_POLICY = "Agents move at most EUR 500"
CATALOG = {"data": [{"id": "s0", "slug": "elsewhere", "definition": {"serverInfo": {"name": "Another server"}}},
                    {"id": "s1", "slug": SLUG, "definition": {"serverInfo": {"name": "Acme Bakery MCP"}}}],
           "pagination": {"totalCount": 2}}


def policy_files():
    return [common.load(path) for path in sorted((ACME_SEED / "authz" / "policies").iterdir())]


class Files(Seed):
    """What the engine makes of the names and the entities of the files, before anything runs."""

    def test_a_policy_name_makes_the_entity_id_the_platform_gives_it(self):
        self.assertEqual([authz.slugify(name) for name in POLICIES[4:6] + POLICIES[7:]],
                         ["no-transfer-above-10-000", "agents-move-at-most-eur-500", "tellers-may-refund-draft",
                          "open-api-tools-for-everyone-signed-in", "customers-see-only-their-own-accounts"])

    def test_the_entities_are_made_of_the_slug_with_a_parent_before_what_names_it(self):
        made = authz.entities(common.load(ACME_SEED / "authz" / "entities.yaml"), SLUG)
        ids = [(x["entityType"], x["entityId"]) for x in made]
        self.assertEqual(len(made), 15)
        self.assertEqual(ids[:2], [("MCPServer", SLUG), ("MCPTool", f"{SLUG}.list_accounts")])
        self.assertIn(("User", "alice"), ids)
        self.assertIn(("AgentIdentity", authz.agent_id("ace-agent")), ids)
        seen = set()
        for x in made:
            self.assertTrue({(p["entityType"], p["entityId"]) for p in x["parents"]} <= seen, x["entityId"])
            seen.add((x["entityType"], x["entityId"]))
        alice = next(x for x in made if x["entityId"] == "alice")
        self.assertEqual(alice["attributes"]["accounts"], ["ACC-1001", "ACC-1002"])
        self.assertEqual(alice["parents"], [{"entityType": "Group", "entityId": "customers"}])
        tina = next(x for x in made if x["entityId"] == "tina")
        self.assertNotIn("accounts", tina["attributes"])


class Sync(Seed):
    """`sync: access-management`: the sync the Entities page sends, waited for until its job ends, the principals of what
    seed/am made recorded groups first and those of another domain left alone, and a group named in a policy by the id
    Access Management gave it."""

    AM_USERS = "/management/organizations/DEFAULT/environments/DEFAULT/domains/d-1/users"
    OTHER = {"entityType": "User", "entityId": "u-of-another-domain", "attributes": {"name": "someone else"}}

    def setUp(self):
        super().setUp()
        self.seed_files({"am/applications/desk.yaml": "name: Desk agent\ntype: AGENT\nclientId: desk-agent\n"})
        common.record("am", "group", "groups", "Support", "g-1", domain="d-1")
        common.record("am", "user", "users", "claire", "am-user-1", domain="d-1")
        common.record("am", "agent", "AM agents", "Desk agent", "am-agent-1", domain="d-1")
        self.claire = authz.agent_id("idp-1:ext-1")   # the sub of a user: the name UUID of sourceId:externalId
        self.held = [self.principal("Group", "g-1", "Support"), self.principal("User", self.claire),
                     self.principal("AgentIdentity", authz.agent_id("desk-agent")), self.OTHER]
        self.jobs = [(202, {"jobId": "job-1", "status": "PENDING"})]
        self.statuses = [{"jobId": "job-1", "status": "PENDING"}, {"jobId": "job-1", "status": "SUCCESS"}]
        self.platform.add({
            ("POST", AUTHZ + "/users/sync"): lambda call: self.jobs.pop(0),
            ("GET", AUTHZ + "/users/sync"): lambda call: (200, self.statuses.pop(0)),
            ("GET", AUTHZ + "/entities"): lambda call: (200, {"data": self.held, "total": len(self.held)}),
            ("POST", "/management/auth/token"): (200, {"access_token": "t"}),
            ("GET", "/management/organizations/DEFAULT/environments/DEFAULT/domains"): (200, []),
            # Access Management answers the name of the identity provider as `source`, its id as `sourceId`
            ("GET", self.AM_USERS + "/am-user-1"): (200, {"id": "am-user-1", "source": "Company directory", "sourceId": "idp-1",
                                                       "externalId": "ext-1"})})

    @staticmethod
    def principal(kind, entity_id, name=None):
        return {"entityType": kind, "entityId": entity_id, "attributes": {"name": name} if name else {}}

    def synced(self):
        return authz.synced_groups(authz.Gamma().authz, "access-management")

    def recorded(self):
        return next((x["ids"] for x in common.created() if (x["product"], x["kind"], x["name"]) == ("authz", "entities", "gravitee_am")), [])

    def test_no_sync_asks_nothing(self):
        self.assertEqual(authz.synced_groups(authz.Gamma().authz, None), {})
        self.assertEqual(self.platform.calls, [])

    def test_the_sync_is_waited_for_and_the_principals_of_what_seed_am_made_are_recorded_groups_first(self):
        self.assertEqual(self.synced(), {"Support": "g-1"})
        self.assertEqual(len(self.platform.sent("POST", AUTHZ + "/users/sync")), 1)
        self.assertEqual((self.recorded()[0], set(self.recorded())), ("g-1", {"g-1", self.claire, authz.agent_id("desk-agent")}))
        self.assertNotIn("u-of-another-domain", self.recorded())

    def test_a_principal_of_what_seed_am_made_that_the_sync_did_not_bring_is_said(self):
        self.held.remove(self.principal("User", self.claire))
        self.synced()
        self.assertIn(f"1 not synced: {self.claire}", self.output())

    def test_a_group_of_another_domain_is_named_by_its_name_when_one_group_has_it(self):
        self.held += [self.principal("Group", "g-x", "Auditors"), self.principal("Group", "g-y", "Ops"),
                      self.principal("Group", "g-z", "Ops")]
        self.assertEqual(self.synced(), {"Support": "g-1", "Auditors": "g-x"})

    def test_a_sync_that_runs_already_is_waited_for_then_this_one_starts(self):
        self.jobs = [(409, {"message": "SyncAlreadyRunning"}), (202, {"jobId": "job-2", "status": "PENDING"})]
        self.statuses = [{"jobId": "job-1", "status": "PENDING"}, {"jobId": "job-1", "status": "SUCCESS"},
                         {"jobId": "job-2", "status": "SUCCESS"}]
        self.assertEqual(self.synced(), {"Support": "g-1"})
        self.assertEqual(len(self.platform.sent("POST", AUTHZ + "/users/sync")), 2)

    def test_a_platform_whose_gamma_is_not_linked_to_access_management_stops_the_seed(self):
        self.jobs = [(503, {"message": "am_not_configured"})]
        with self.assertRaisesRegex(common.SeedError, "seed/am/gamma-link.yaml links Gamma to the domain"):
            self.synced()

    def test_a_sync_that_ends_in_error_still_records_the_principals_it_upserted(self):
        self.statuses = [{"jobId": "job-1", "status": "ERROR", "error": "AM unreachable"}]
        with self.assertRaisesRegex(common.SeedError, "ended as ERROR"):
            self.synced()
        self.assertEqual(self.recorded()[0], "g-1")
        self.assertNotIn("u-of-another-domain", self.recorded())

    def test_another_sync_that_fails_lets_this_one_start(self):
        self.jobs = [(409, {"message": "SyncAlreadyRunning"}), (202, {"jobId": "job-2", "status": "PENDING"})]
        self.statuses = [{"jobId": "job-1", "status": "ERROR"}, {"jobId": "job-2", "status": "SUCCESS"}]
        self.assertEqual(self.synced(), {"Support": "g-1"})
        self.assertEqual(len(self.platform.sent("POST", AUTHZ + "/users/sync")), 2)

    def test_a_sync_that_runs_again_after_the_one_awaited_stops_the_seed(self):
        self.jobs = [(409, {"message": "SyncAlreadyRunning"}), (409, {"message": "SyncAlreadyRunning"})]
        self.statuses = [{"jobId": "job-1", "status": "SUCCESS"}, {"jobId": "job-3", "status": "SUCCESS"}]
        with self.assertRaisesRegex(common.SeedError, "another one kept running"):
            self.synced()

    def test_the_seeds_own_sync_that_fails_stops_it_even_when_the_platform_gives_no_job_id(self):
        self.jobs = [(202, {"status": "PENDING"})]
        self.statuses = [{"status": "ERROR", "error": "AM unreachable"}]
        with self.assertRaisesRegex(common.SeedError, "ended as ERROR: AM unreachable"):
            self.synced()

    def test_a_user_deleted_in_access_management_is_left_out(self):
        self.platform.add({("GET", self.AM_USERS + "/am-user-1"): (404, {"message": "User not found"})})
        self.synced()
        self.assertNotIn(self.claire, self.recorded())
        self.assertEqual(self.recorded()[0], "g-1")

    def test_a_user_with_no_source_or_external_id_is_known_by_its_own_id(self):
        self.platform.add({("GET", self.AM_USERS + "/am-user-1"): (200, {"id": "am-user-1"})})
        self.held.append(self.principal("User", "am-user-1"))
        self.synced()
        self.assertIn("am-user-1", self.recorded())

    def test_a_sync_that_ends_in_error_or_timeout_stops_the_seed_with_its_reason(self):
        for status in ("ERROR", "TIMEOUT"):
            with self.subTest(status=status):
                self.jobs = [(202, {"jobId": "job-1", "status": "PENDING"})]
                self.statuses = [{"jobId": "job-1", "status": status, "error": "AM unreachable"}]
                with self.assertRaisesRegex(common.SeedError, f"ended as {status}: AM unreachable"):
                    self.synced()

    def test_the_status_of_an_earlier_sync_is_not_taken_for_this_one(self):
        self.statuses = [{"jobId": "job-0", "status": "SUCCESS"}, {"jobId": "job-1", "status": "PENDING"},
                         {"jobId": "job-1", "status": "SUCCESS"}]
        self.assertEqual(self.synced(), {"Support": "g-1"})
        self.assertEqual(self.statuses, [], "asked until this sync ended")

    def test_a_sync_still_running_after_its_wait_stops_the_seed(self):
        self.statuses = [{"jobId": "job-1", "status": "PENDING"}] * 200
        with self.assertRaisesRegex(common.SeedError, "the sync of Access Management not ready .*the sync is PENDING"):
            self.synced()

    def test_another_directory_stops_the_seed(self):
        with self.assertRaisesRegex(common.SeedError, "sync is one of access-management"):
            authz.synced_groups(authz.Gamma().authz, "ldap")

    def test_a_policy_names_a_group_by_the_id_access_management_gave_it(self):
        text = authz.fill('principal in Group::"<group:Support>"', None, "Policy 'p'", {"Support": "g-1"})
        self.assertEqual(text, 'principal in Group::"g-1"')

    def test_a_group_the_sync_did_not_bring_stops_the_seed(self):
        with self.assertRaisesRegex(common.SeedError, "names the group 'Support'"):
            authz.fill('principal in Group::"<group:Support>"', None, "Policy 'p'", {})

class World:
    """Authorization Management and the AI catalog, keeping what they are given and answering from it."""

    def __init__(self, servers=CATALOG):
        self.ids = itertools.count(1)
        self.entities, self.policies, self.schemas = {}, {}, {}
        self.servers = servers
        self.schema_refused = None

    def routes(self):
        return {
            ("GET", AIM + "/catalog/mcp-servers"): lambda call: (200, self.servers),
            ("GET", AUTHZ + "/policies"): lambda call: (200, {"data": list(self.policies.values()),
                                                              "total": len(self.policies)}),
            ("POST", AUTHZ + "/policies"): self.create_policy,
            ("PUT", re.compile(AUTHZ + "/policies/[^/]+")): self.change_policy,
            ("POST", re.compile(AUTHZ + "/policies/[^/]+/deploy")): self.set_status("DEPLOYED"),
            ("POST", re.compile(AUTHZ + "/policies/[^/]+/disable")): self.set_status("DISABLED"),
            ("DELETE", re.compile(AUTHZ + "/policies/[^/]+")): self.deleting(self.policies),
            ("GET", re.compile(AUTHZ + "/entities/[^/]+")): self.get_entity,
            ("POST", AUTHZ + "/entities"): self.save_entity,
            ("DELETE", re.compile(AUTHZ + "/entities/[^/]+")): self.deleting(self.entities),
            ("GET", AUTHZ + "/schemas"): lambda call: (200, list(self.schemas.values())),
            ("POST", AUTHZ + "/schemas"): self.create_schema,
            ("DELETE", re.compile(AUTHZ + "/schemas/[^/]+")): self.deleting(self.schemas),
        }

    @staticmethod
    def last(call):
        return call.path.rsplit("/", 1)[1]

    def deleting(self, collection):
        def delete(call):
            return 204 if collection.pop(self.last(call), None) else 404
        return delete

    # Policies
    def create_policy(self, call):
        made = {"id": f"policy-{next(self.ids)}", "entityId": "policy." + authz.slugify(call.json["name"]),
                "status": "DRAFT", **{k: call.json[k] for k in ("name", "kind", "policyType", "policyText", "targets")}}
        self.policies[made["id"]] = made
        return 201, made

    def change_policy(self, call):
        policy = self.policies[self.last(call)]
        policy.update(name=call.json["name"], policyText=call.json["policyText"])
        return 200, policy

    def set_status(self, status):
        def change(call):
            policy = self.policies[call.path.split("/")[-2]]
            policy["status"] = status
            return 200, policy
        return change

    # Entities: saving one replaces the one with that id
    def get_entity(self, call):
        entity = self.entities.get(self.last(call))
        return (200, entity) if entity else (404, {"message": "EntityNotFound"})

    def save_entity(self, call):
        existed = call.json["entityId"] in self.entities
        self.entities[call.json["entityId"]] = {"id": f"entity-{next(self.ids)}", "active": True, **call.json}
        return (200 if existed else 201), self.entities[call.json["entityId"]]

    # Schemas
    def create_schema(self, call):
        if self.schema_refused:
            return 400, {"message": self.schema_refused}
        made = {"id": f"schema-{next(self.ids)}", **call.json}
        self.schemas[made["id"]] = made
        return 201, made


class Case(Seed):

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(common, "SEED_DIR", ACME_SEED)
        patch.start()
        self.addCleanup(patch.stop)
        self.world = World()
        self.platform.add(self.world.routes())

    def seeded(self):
        authz.seed()
        self.platform.calls.clear()

    def by_name(self, name):
        return next(p for p in self.world.policies.values() if p["name"] == name)


class Authorization(Case):

    def test_the_seed_makes_the_schema_the_entities_and_the_policies_and_records_them(self):
        authz.seed()
        self.assertEqual((len(self.world.schemas), len(self.world.entities), len(self.world.policies)), (1, 15, 10))
        self.assertEqual({x["label"] for x in common.created()}, {"access schemas", "access subjects", "access rules"})
        self.assertEqual({x["product"] for x in common.created()}, {"authz"})
        self.assertEqual(len(common.created()), 26)
        self.assertEqual(sorted(p["name"] for p in self.world.policies.values()), sorted(POLICIES))

    def test_the_ids_are_made_of_the_slug_the_catalog_gave_the_server(self):
        authz.seed()
        self.assertIn(f"{SLUG}.transfer_funds", self.world.entities)
        self.assertEqual(self.world.entities[f"{SLUG}.transfer_funds"]["parents"],
                         [{"entityType": "MCPServer", "entityId": SLUG}])
        self.assertIn(f'Action::"{SLUG}.freeze_card"', self.by_name("Tellers help every customer")["policyText"])
        self.assertIn(f'action "{SLUG}.get_balance"', next(iter(self.world.schemas.values()))["schema"])
        self.assertTrue(all(authz.SERVER not in p["policyText"] for p in self.world.policies.values()))

    def test_another_slug_is_followed(self):
        self.world.servers = {"data": [{"id": "s", "slug": "bank-2", "definition": {"serverInfo": {"name": "Acme Bakery MCP"}}}],
                              "pagination": {"totalCount": 1}}
        authz.seed()
        self.assertIn("bank-2.get_balance", self.world.entities)
        self.assertNotIn(SLUG, str(self.world.entities.keys()))

    def test_a_server_is_found_by_the_slug_the_catalog_makes_of_its_name_when_the_list_does_not_carry_its_name(self):
        self.world.servers = {"data": [{"id": "s", "slug": SLUG}], "pagination": {"totalCount": 1}}
        authz.seed()
        self.assertIn(f"{SLUG}.get_balance", self.world.entities)

    def test_nine_policies_are_deployed_and_the_draft_is_left_alone(self):
        authz.seed()
        self.assertEqual(sorted(p["status"] for p in self.world.policies.values()), ["DEPLOYED"] * 9 + ["DRAFT"])
        self.assertEqual(self.by_name(DRAFT_POLICY)["status"], "DRAFT")
        self.assertEqual(len(self.platform.sent("POST", re.compile(AUTHZ + "/policies/[^/]+/deploy"))), 9)

    def test_a_policy_is_made_for_the_mcp_tools_and_aimed_at_no_target(self):
        authz.seed()
        sent = self.platform.sent("POST", AUTHZ + "/policies")[0].json
        self.assertEqual((sent["kind"], sent["policyType"], sent["targets"]), ("RESOURCE", "MCP", []))

    def test_a_second_seed_saves_nothing(self):
        self.seeded()
        authz.seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertEqual(len(common.created()), 26)

    def test_a_policy_someone_edited_is_put_back_and_stays_deployed(self):
        self.seeded()
        policy = self.by_name("No transfer above 10,000")
        policy["policyText"] = policy["policyText"].replace("10000", "1000000")
        authz.seed()
        self.assertEqual(self.platform.changes(), [("PUT", f"{AUTHZ}/policies/{policy['id']}")])
        self.assertIn("> 10000", policy["policyText"])
        self.assertEqual(policy["status"], "DEPLOYED")

    def test_a_policy_whose_kind_changed_is_made_again_since_an_update_keeps_the_old_one(self):
        self.seeded()
        old = self.by_name("No transfer above 10,000")
        old["kind"] = "GLOBAL"
        authz.seed()
        made = self.by_name("No transfer above 10,000")
        self.assertNotIn(old["id"], self.world.policies)
        self.assertEqual((made["kind"], made["status"]), ("RESOURCE", "DEPLOYED"))
        self.assertEqual([x["id"] for x in common.created() if (x["kind"], x["name"]) == ("policy", made["name"])], [made["id"]])

    def test_a_policy_of_another_type_is_made_with_it_so_that_its_page_lists_it(self):
        spec = {"name": "Everyone uses the small model", "type": "MODEL",
                "policy": 'permit (principal, action == Action::"invoke", resource in Model::"small");'}
        authz.policy(authz.Gamma().authz, spec, None, {})
        self.assertEqual(self.platform.sent("POST", AUTHZ + "/policies")[0].json["policyType"], "MODEL")
        authz.policy(authz.Gamma().authz, spec, None, {p["entityId"]: p for p in self.world.policies.values()})
        self.assertEqual(len(self.world.policies), 1, "the same type: kept")

    def test_a_policy_whose_type_changed_is_made_again_since_an_update_keeps_the_old_one(self):
        self.seeded()
        old = self.by_name("No transfer above 10,000")
        old["policyType"] = "MODEL"
        authz.seed()
        made = self.by_name("No transfer above 10,000")
        self.assertNotIn(old["id"], self.world.policies)
        self.assertEqual((made["policyType"], made["status"]), ("MCP", "DEPLOYED"))
        self.assertIn("is RESOURCE MODEL, its file says RESOURCE MCP: made again", self.output())

    def test_a_policy_the_platform_gives_no_type_is_taken_as_the_one_of_its_file(self):
        self.seeded()
        for policy in self.world.policies.values():
            del policy["policyType"]
        authz.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_type_the_platform_does_not_have_stops_the_seed_before_the_policy_is_touched(self):
        api = mock.Mock()
        with self.assertRaisesRegex(common.SeedError, "Policy 'p': type is one of MCP, MODEL, API, AGENT, CUSTOM, not 'TOOL'"):
            authz.policy(api, {"name": "p", "type": "TOOL", "policy": "permit (principal, action, resource);"}, None, {})
        self.assertEqual(api.mock_calls, [])

    def test_a_kind_or_a_status_the_platform_does_not_have_stops_the_seed_before_the_policy_is_touched(self):
        for field, value, why in (("kind", "TOOL", "kind is RESOURCE or GLOBAL, not 'TOOL'"),
                                  ("status", "deployed", "status is DEPLOYED or DRAFT, not 'deployed'")):
            with self.subTest(field=field):
                api = mock.Mock()
                with self.assertRaisesRegex(common.SeedError, f"Policy 'p': {why}"):
                    authz.policy(api, {"name": "p", field: value, "policy": "permit (principal, action, resource);"}, None, {})
                self.assertEqual(api.mock_calls, [])

    def test_policies_with_slug_ids_get_the_readable_ids_back_and_keep_their_status(self):
        self.seeded()
        for policy in self.world.policies.values():
            policy["policyText"] = re.sub(r'@id\("([^"]+)"\)', lambda m: f'@id("{authz.slugify(m.group(1))}")', policy["policyText"])
        authz.seed()
        changes = self.platform.changes()
        self.assertEqual(sorted(changes), sorted(("PUT", f"{AUTHZ}/policies/{p['id']}") for p in self.world.policies.values()))
        for spec in policy_files():
            self.assertEqual(self.by_name(spec["name"])["policyText"].strip(), spec["policy"].replace(authz.SERVER, SLUG).strip())
        self.assertEqual(sorted(p["status"] for p in self.world.policies.values()), ["DEPLOYED"] * 9 + ["DRAFT"])

    def test_a_policy_someone_undeployed_is_deployed_again(self):
        self.seeded()
        policy = self.by_name("Agents move at most EUR 500")
        policy["status"] = "DISABLED"
        authz.seed()
        self.assertEqual(self.platform.changes(), [("POST", f"{AUTHZ}/policies/{policy['id']}/deploy")])

    def test_the_draft_someone_deployed_is_taken_out_of_service(self):
        self.seeded()
        policy = self.by_name(DRAFT_POLICY)
        policy["status"] = "DEPLOYED"
        authz.seed()
        self.assertEqual(self.platform.changes(), [("POST", f"{AUTHZ}/policies/{policy['id']}/disable")])
        authz.seed()
        self.assertEqual(len(self.platform.changes()), 1, "a draft that is out of service stays so")

    def test_a_policy_that_was_deleted_is_made_again(self):
        self.seeded()
        gone = self.by_name("Public tools for everyone signed in")
        del self.world.policies[gone["id"]]
        authz.seed()
        self.assertEqual([c for c in self.platform.changes() if c[0] == "POST"][0], ("POST", AUTHZ + "/policies"))
        self.assertEqual(len(self.world.policies), 10)

    def test_a_policy_the_seed_made_that_no_file_names_any_more_is_deleted_and_only_it(self):
        self.seeded()
        for id, name in (("old", "Public tools for all"), ("theirs", "Someone's own")):
            self.world.policies[id] = {"id": id, "name": name, "status": "DEPLOYED", "entityId": "policy." + authz.slugify(name),
                                       "policyText": "permit (principal, action, resource);"}
        common.record("authz", "policy", "access rules", "Public tools for all", "old")
        controls.reset()
        authz.seed()
        self.assertEqual(self.platform.changes(), [("DELETE", f"{AUTHZ}/policies/old")])
        self.assertTrue(controls._changed, "the gateway has the removal to pick up")
        self.assertEqual(sorted(p["name"] for p in self.world.policies.values()), sorted([*POLICIES, "Someone's own"]))
        self.assertEqual(sorted(x["name"] for x in common.created() if x["kind"] == "policy"), sorted(POLICIES))
        self.assertIn("✓ Deleted policy 'Public tools for all': the seed no longer names it", self.output())

    def test_a_policy_recorded_under_a_name_its_file_spells_otherwise_is_the_files_and_is_kept(self):
        self.seeded()
        policy = self.by_name("Public tools for everyone signed in")
        common.forget(*[x for x in common.created() if x["id"] == policy["id"]])
        common.record("authz", "policy", "access rules", "Public tools for Everyone signed in", policy["id"])
        authz.seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertIn(policy["id"], self.world.policies)

    def test_an_entity_whose_attributes_changed_is_put_back_and_a_deleted_one_is_made_again(self):
        self.seeded()
        self.world.entities["alice"]["attributes"]["accounts"] = ["ACC-9999"]
        del self.world.entities["bob"]
        authz.seed()
        self.assertEqual(self.platform.changes(), [("POST", AUTHZ + "/entities")] * 2)
        self.assertEqual(self.world.entities["alice"]["attributes"]["accounts"], ["ACC-1001", "ACC-1002"])
        self.assertIn("bob", self.world.entities)

    def test_an_entity_the_seed_did_not_create_is_never_overwritten(self):
        self.world.entities["alice"] = {"id": "x", "entityId": "alice", "entityType": "User", "kind": "PRINCIPAL",
                                        "attributes": {"mine": True}, "parents": [], "active": True}
        with self.assertRaisesRegex(common.SeedError, "User 'alice' exists in Authorization Management and the seed did not create it"):
            authz.seed()
        self.assertEqual(self.world.entities["alice"]["attributes"], {"mine": True})
        saved = [call.json["entityId"] for call in self.platform.sent("POST", AUTHZ + "/entities")]
        self.assertNotIn("alice", saved)

    def test_a_policy_the_seed_did_not_create_is_never_changed(self):
        self.world.policies["p"] = {"id": "p", "name": "Customers read their own accounts", "status": "DEPLOYED",
                                    "entityId": "policy.customers-read-their-own-accounts", "policyText": "permit (principal, action, resource);"}
        with self.assertRaisesRegex(common.SeedError, "Policy 'Customers read their own accounts' exists"):
            authz.seed()
        self.assertEqual(self.platform.sent("PUT", re.compile(".*")), [])
        self.assertEqual(self.world.policies["p"]["policyText"], "permit (principal, action, resource);")

    def test_a_server_that_is_not_in_the_catalog_stops_the_seed_before_it_makes_anything(self):
        self.world.servers = {"data": [], "pagination": {"totalCount": 0}}
        with self.assertRaisesRegex(common.SeedError, "The MCP server 'Acme Bakery MCP' is not in the AI catalog"):
            authz.seed()
        self.assertEqual(self.platform.changes(), [])

    def test_a_schema_that_cannot_be_saved_is_a_warning_and_the_rest_is_made(self):
        self.world.schema_refused = "line 1: nope"
        authz.seed()
        self.assertIn("! Schema 'Acme Bakery' skipped", self.output())
        self.assertEqual((len(self.world.entities), len(self.world.policies)), (15, 10))
        self.assertEqual([x["kind"] for x in common.created() if x["kind"] == "schema"], [])

    def test_the_amp_demo_build_keeps_one_schema_and_the_named_documents_are_skipped_without_a_call(self):
        self.version("4.13.0-amp-demo-SNAPSHOT", versions.APIM)
        authz.seed()
        self.assertIn("schema documents of seed/authz/schemas skipped: this platform keeps one", self.output())
        self.assertEqual((self.platform.sent("GET", AUTHZ + "/schemas"), self.world.schemas), ([], {}))
        self.assertEqual((len(self.world.entities), len(self.world.policies)), (15, 10))

    def test_a_schema_of_that_name_the_seed_did_not_create_is_left_alone(self):
        self.world.schemas["m"] = {"id": "m", "name": "Acme Bakery", "schema": "entity Mine {};", "targets": []}
        authz.seed()
        self.assertIn("exists and the seed did not create it", self.output())
        self.assertEqual(self.world.schemas["m"]["schema"], "entity Mine {};")

    def test_a_removal_deletes_what_the_seed_made_rules_first_and_a_tool_before_its_server(self):
        self.seeded()
        self.assertEqual(self.main("--remove"), 0, self.output())
        deleted = [path.rsplit("/", 2)[1:] for method, path in self.platform.changes() if method == "DELETE"]
        kinds = [kind for kind, _ in deleted]
        self.assertEqual(kinds, ["policies"] * 10 + ["entities"] * 15 + ["schemas"])
        entities = [entity for kind, entity in deleted if kind == "entities"]
        self.assertEqual(entities[-1], SLUG)
        self.assertLess(entities.index(f"{SLUG}.get_balance"), entities.index(SLUG))
        self.assertLess(entities.index("alice"), entities.index("customers"))
        self.assertEqual((self.world.policies, self.world.entities, self.world.schemas), ({}, {}, {}))

    def test_a_removal_leaves_what_the_seed_did_not_make(self):
        self.world.entities["mine"] = {"id": "m", "entityId": "mine"}
        authz.seed()
        authz.remove(common.created())
        self.assertIn("mine", self.world.entities)


class Protections(Case):
    """The cap on what an agent moves is a control: deployed while the mode protects, a draft while it does not."""

    def deploys(self):
        return len(self.platform.sent("POST", re.compile(AUTHZ + "/policies/[^/]+/deploy")))

    def statuses(self):
        return {p["name"]: p["status"] for p in self.world.policies.values()}

    def test_off_the_cap_is_made_a_draft_with_the_other_draft_and_the_other_eight_are_deployed(self):
        self.env(SEED_PROTECTIONS="off")
        authz.seed()
        self.assertEqual(sorted(name for name, status in self.statuses().items() if status == "DRAFT"), [CAP_POLICY, DRAFT_POLICY])
        self.assertEqual(self.deploys(), 8)
        self.assertEqual(self.by_name(CAP_POLICY)["policyText"].count("context.amount > 500"), 1, "its text is there to be read")

    def test_a_second_seed_in_the_same_mode_saves_nothing(self):
        for mode in ("off", "on"):
            with self.subTest(mode=mode):
                self.env(SEED_PROTECTIONS=mode)
                authz.seed()
                self.platform.calls.clear()
                authz.seed()
                self.assertEqual(self.platform.changes(), [])

    def test_a_cap_someone_deployed_is_taken_out_again_and_nothing_else_changes(self):
        self.env(SEED_PROTECTIONS="off")
        self.seeded()
        policy = self.by_name(CAP_POLICY)
        text = policy["policyText"]
        policy["status"] = "DEPLOYED"
        authz.seed()
        self.assertEqual(self.platform.changes(), [("POST", f"{AUTHZ}/policies/{policy['id']}/disable")])
        self.assertEqual((policy["status"], policy["policyText"]), ("DISABLED", text))
        line = next(line for line in self.output().splitlines() if "Taken out of service" in line)
        self.assertEqual(line, "[authz]   ✓ Taken out of service: the console shows it Disabled", "the word the person reads")

    def test_the_other_mode_deploys_or_takes_out_the_cap_and_only_it(self):
        self.env(SEED_PROTECTIONS="off")
        authz.seed()
        self.platform.calls.clear()
        self.env(SEED_PROTECTIONS="on")
        authz.seed()
        self.assertEqual(self.platform.changes(), [("POST", f"{AUTHZ}/policies/{self.by_name(CAP_POLICY)['id']}/deploy")])
        self.platform.calls.clear()
        self.env(SEED_PROTECTIONS="off")
        authz.seed()
        self.assertEqual(self.platform.changes(), [("POST", f"{AUTHZ}/policies/{self.by_name(CAP_POLICY)['id']}/disable")])

    def test_a_cap_someone_edited_is_put_back_and_stays_a_draft_off(self):
        self.env(SEED_PROTECTIONS="off")
        self.seeded()
        policy = self.by_name(CAP_POLICY)
        policy["policyText"] = policy["policyText"].replace("500", "5000000")
        authz.seed()
        self.assertEqual(self.platform.changes(), [("PUT", f"{AUTHZ}/policies/{policy['id']}")])
        self.assertIn("context.amount > 500", policy["policyText"])
        self.assertEqual(policy["status"], "DRAFT")

    def test_the_deployment_of_a_control_is_waited_for(self):
        self.env(SEED_WAIT_GATEWAY="1")
        self.env(SEED_PROTECTIONS="off", GATEWAY_SYNC_SECONDS="5")
        self.seeded()
        self.by_name(CAP_POLICY)["status"] = "DEPLOYED"
        controls.reset()
        authz.seed()
        controls.settle()
        self.assertAlmostEqual(self.clock.elapsed, 11, delta=1)

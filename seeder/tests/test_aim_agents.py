"""The identity and the access of an agent of the catalog, from the keys `identity` and `access` of its file: the application
that acts for it, the AM application attached to that one as its identity, and a subscription to the plan of a studio. Against
a platform that keeps what it is given: made once, left alone by a second run (no write at all), repaired when a step is
missing, never taking over what the seed did not make, and removed with only what it made."""

import itertools
import os
import re
from unittest import mock

import requests

from lab_seeder import aim_agents
from lab_seeder import common
from lab_seeder import controls
from lab_seeder import seed
from lab_seeder import versions
from lab_seeder.testkit import Seed

AIM = "/gamma/organizations/DEFAULT/environments/DEFAULT/modules/aim"
ENV = "/management/organizations/DEFAULT/environments/DEFAULT"
AM = "http://am" + ENV
AMP_DEMO = "4.13.0-amp-demo-SNAPSHOT"
AGENTS = AIM + "/catalog/agents"
APPLICATION = AGENTS + "/agent-1/application"
IDENTITY = APPLICATION + "/identity"
SUBSCRIPTIONS = AIM + "/mcp-proxies/studio-1/subscriptions"
V2 = ENV.replace("/management/", "/management/v2/")
# A control that pauses the agent's subscription to the studio, the kill switch of a lesson
KILL = "kill: {subscription: {application: Desk copilot, api: Customer desk, plan: Agents}}\n"

AGENT = """\
entityId: desk-copilot
source: Orchid
url: ${DESK_COPILOT_CARD_URL}
metadata:
  riskClassification: limited
identity:
  clientId: desk-copilot
access:
  - {studio: Customer desk, plan: Agents}
"""
SECOND = """\
entityId: second-agent
identity:
  clientId: second
access:
  - {studio: Customer desk, plan: Agents}
"""
LINK = """\
domain: orchid
serviceAccount: gamma-service-account
"""
SETTINGS = {"DESK_COPILOT_CARD_URL": "http://orchid-copilot:8000"}
APPLICATION_ID, AM_APPLICATION_ID = "app-1", "am-app-1"
APPLICATIONS = {"agent-1": APPLICATION_ID, "agent-2": "app-2"}
NOT_FOUND = (404, {"code": "agent.application.not_found", "message": "No application acts for this agent"})


def page(rows):
    """What a list of Agent Management answers when the platform pages it itself: the rows and their count."""
    return 200, {"content": rows, "pageNumber": 0, "pageElements": len(rows), "totalElements": len(rows)}


def agent_of(call):
    return re.search(r"/catalog/agents/([^/]+)/", call.path).group(1)


class World:
    """Agent Management (the agents of the catalog and the application that acts for each, the studios with their plans and
    subscriptions), the applications of API Management and Access Management's domain. Like the real ones it refuses a second
    application for an agent and an identity over an identity, it deletes the identity it detaches, and a subscription keeps
    the id of the APIM plan behind the plan of the studio."""

    def __init__(self, validation="AUTO"):
        self.next_id = itertools.count(1)
        self.agents = [{"id": "agent-1", "entityId": "agent.desk-copilot", "state": "ACTIVE",
                        "definition": {"name": "Desk copilot"}},
                       {"id": "agent-2", "entityId": "agent.second-agent", "state": "ACTIVE",
                        "definition": {"name": "Second agent"}}]
        self.applications = {}      # agent id -> the application that acts for it
        self.studios = [{"id": "studio-1", "name": "Customer desk", "mode": "STUDIO", "contextPath": "/mcp/customer-desk"}]
        self.plans = {"studio-1": [
            {"id": "plan-registration", "apimPlanId": "apim-registration", "name": "Registration", "status": "PUBLISHED"},
            {"id": "plan-agents", "apimPlanId": "apim-agents", "name": "Agents", "status": "PUBLISHED"}]}
        self.subscriptions = []
        self.validation = validation
        self.domains = [{"id": "dom-1", "name": "Orchid", "hrid": "orchid"}]
        self.am_applications = {AM_APPLICATION_ID: self.identity(AM_APPLICATION_ID, "desk-copilot"),
                                "am-app-2": self.identity("am-app-2", "second")}
        self.deleted_applications = []
        self.detach_answer = None   # what detaching an identity answers, in place of detaching it
        self.restore_error = None   # why restoring an agent's access reaches no subscription
        self.blind = False          # the first look at an application finds nothing, whatever is there
        self.race = False           # someone makes the application between the seed's look and its creation

    @staticmethod
    def identity(id, client_id):
        return {"id": id, "name": client_id, "type": "AGENT", "settings": {"oauth": {"clientId": client_id}}}

    def routes(self):
        agent = AGENTS + "/[^/]+/application"
        return {
            ("GET", AGENTS): lambda call: (200, {"data": self.agents, "pagination": {"totalCount": len(self.agents)}}),
            ("GET", re.compile(agent)): self.read_application,
            ("POST", re.compile(agent)): self.create_application,
            ("PUT", re.compile(agent + "/identity")): self.attach,
            ("DELETE", re.compile(agent + "/identity")): self.detach,
            ("GET", re.compile(AGENTS + "/[^/]+/access")): self.read_access,
            ("POST", re.compile(AGENTS + "/[^/]+/access/_restore")): self.restore_access,
            ("GET", AIM + "/mcp-proxies"): lambda call: page(self.studios),
            ("GET", re.compile(AIM + "/mcp-proxies/[^/]+/plans")): lambda call: (200, self.plans[call.path.split("/")[-2]]),
            ("GET", SUBSCRIPTIONS): self.list_subscriptions,
            ("POST", SUBSCRIPTIONS): self.subscribe,
            ("POST", re.compile(SUBSCRIPTIONS + "/[^/]+/_accept")): lambda call: self.settle(call, "ACCEPTED"),
            ("POST", re.compile(SUBSCRIPTIONS + "/[^/]+/_close")): lambda call: self.settle(call, "CLOSED"),
            ("DELETE", re.compile(ENV + "/applications/[^/]+")): self.delete_application,
            ("POST", "http://am/management/auth/token"): (200, {"access_token": "am-session"}),
            ("GET", AM + "/domains"): lambda call: (200, {"data": self.domains}),
            ("GET", AM + "/domains/dom-1/applications"): lambda call: (200, {"data": [
                {"id": a["id"], "name": a["name"]} for a in self.am_applications.values() if call.params["q"] in str(a)]}),
            ("GET", re.compile(ENV + "/domains/dom-1/applications/[^/]+")):
                lambda call: (200, self.am_applications[call.path.split("/")[-1]]),
        }

    # --- Agent Management -------------------------------------------------------------------

    def read_application(self, call):
        found = self.applications.get(agent_of(call))
        if self.blind:
            self.blind = False
            return NOT_FOUND
        return (200, found) if found else NOT_FOUND

    def create_application(self, call):
        agent = agent_of(call)
        if self.race:
            self.applications[agent] = {"applicationId": "app-by-hand", "name": "Desk copilot"}
        if agent in self.applications:
            return 409, {"code": "agent.application.already_exists", "message": "An application already acts for this agent"}
        name = next(a["definition"]["name"] for a in self.agents if a["id"] == agent)
        self.applications[agent] = {"applicationId": APPLICATIONS[agent], "name": name}
        return 200, self.applications[agent]

    def attach(self, call):
        application = self.applications.get(agent_of(call))
        if not application:
            return 409, {"code": "agent.application.missing", "message": "No application acts for this agent"}
        if application.get("identityId"):
            return 409, {"code": "agent.identity.already_attached", "message": "An identity is already attached"}
        identity = self.am_applications[call.json["identityId"]]
        application.update(identityId=identity["id"], clientId=identity["settings"]["oauth"]["clientId"])
        return 200, application

    def detach(self, call):
        if self.detach_answer:
            return self.detach_answer
        application = self.applications.get(agent_of(call))
        if not application or not application.get("identityId"):
            return 409, {"code": "agent.identity.not_attached", "message": "No identity is attached"}
        identity = application.pop("identityId")
        application.pop("clientId", None)
        self.am_applications.pop(identity, None)
        return 200, {"applicationId": application["applicationId"], "identityId": identity, "result": "DETACHED"}

    def agent(self, id):
        return next(a for a in self.agents if a["id"] == id)

    def read_access(self, call):
        return 200, {"state": self.agent(agent_of(call))["state"], "levers": ["SUBSCRIPTION"],
                     "applicationId": APPLICATIONS[agent_of(call)]}

    def revoke(self, agent="agent-1"):
        """What the kill switch does: the agent is inactive and the subscriptions of its application are paused."""
        self.agent(agent)["state"] = "INACTIVE"
        for subscription in self.subscriptions:
            if subscription["applicationId"] == APPLICATIONS[agent] and subscription["status"] == "ACCEPTED":
                subscription["status"] = "PAUSED"

    def restore_access(self, call):
        agent = self.agent(agent_of(call))
        outcomes = []
        for subscription in self.subscriptions:
            if subscription["applicationId"] == APPLICATIONS[agent["id"]] and subscription["status"] == "PAUSED":
                failed = bool(self.restore_error)
                subscription["status"] = "PAUSED" if failed else "ACCEPTED"
                outcomes.append({"lever": "SUBSCRIPTION", "target": "studio-1", "detail": subscription["id"],
                                 "succeeded": not failed, **({"error": self.restore_error} if failed else {})})
        agent["state"] = "INACTIVE" if self.restore_error else "ACTIVE"
        return 200, {"result": "PARTIAL" if self.restore_error else "RESTORED", "outcomes": outcomes}

    def list_subscriptions(self, call):
        application = call.params.get("applicationId")
        return page([s for s in self.subscriptions if application in (None, s["applicationId"])])

    def subscribe(self, call):
        plan = next(p for p in self.plans["studio-1"] if p["id"] == call.json["planId"])
        made = {"id": f"sub-{next(self.next_id)}", "applicationId": call.json["applicationId"], "planId": plan["apimPlanId"],
                "status": "ACCEPTED" if self.validation == "AUTO" else "PENDING"}
        self.subscriptions.append(made)
        return 201, made

    def settle(self, call, status):
        found = next((s for s in self.subscriptions if s["id"] == call.path.split("/")[-2]), None)
        if found is None:
            return 404, {"code": "subscription.not_found", "message": "No such subscription"}
        found["status"] = status
        return 200, found

    # --- API Management ---------------------------------------------------------------------

    def delete_application(self, call):
        gone = call.path.rsplit("/", 1)[1]
        self.deleted_applications.append(gone)
        self.applications = {agent: app for agent, app in self.applications.items() if app["applicationId"] != gone}
        return 204


class Agents(Seed):
    def setUp(self):
        super().setUp()
        self.version(AMP_DEMO, versions.APIM)   # the build that serves an agent's application (versions.RELEASES)
        self.env(**SETTINGS)
        self.world = World()
        self.platform.add(self.world.routes())
        self.seed_files({"aim/agents/desk-copilot.yaml": AGENT, "am/gamma-link.yaml": LINK})

    def records(self, kind=None):
        return [x for x in common.created() if x["product"] == aim_agents.SECTION and kind in (None, x["kind"])]

    def made(self):
        """What a first run leaves, and a platform that has not been asked anything since."""
        aim_agents.seed()
        self.platform.calls.clear()

    def changed(self):
        """What was written, which is not signing in to Access Management."""
        return [change for change in self.platform.changes() if change != ("POST", "/management/auth/token")]

    def fails(self, problem):
        with self.assertRaises(common.SeedError) as stopped:
            aim_agents.seed()
        self.assertEqual(str(stopped.exception), problem)


class FirstRun(Agents):
    def test_it_makes_the_application_attaches_the_identity_and_subscribes_in_that_order(self):
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", APPLICATION), ("PUT", IDENTITY), ("POST", SUBSCRIPTIONS)])

    def test_it_sends_what_the_platform_reads(self):
        aim_agents.seed()
        sent = {(call.method, call.path): call.json for call in self.platform.calls if call.method != "GET"}
        self.assertEqual(sent[("POST", APPLICATION)], {})
        self.assertEqual(sent[("PUT", IDENTITY)], {"identityId": AM_APPLICATION_ID})
        self.assertEqual(sent[("POST", SUBSCRIPTIONS)], {"applicationId": APPLICATION_ID, "planId": "plan-agents"})

    def test_the_agent_is_the_one_of_the_entity_id_in_the_catalog(self):
        self.world.agents.insert(0, {"id": "agent-0", "entityId": "agent.other", "definition": {"name": "Other"}})
        aim_agents.seed()
        self.assertEqual(self.world.applications["agent-1"]["identityId"], AM_APPLICATION_ID)
        self.assertNotIn("agent-0", self.world.applications)

    def test_the_identity_is_the_application_of_that_exact_client_id_in_the_domain_of_the_link(self):
        self.world.am_applications["am-app-0"] = self.world.identity("am-app-0", "desk-copilot-old")
        aim_agents.seed()
        self.assertEqual(self.world.applications["agent-1"]["identityId"], AM_APPLICATION_ID)
        searched = self.platform.sent("GET", AM + "/domains/dom-1/applications")
        self.assertEqual(searched[0].params["q"], "desk-copilot")

    def test_the_domain_may_be_named_by_its_name_or_by_its_hrid(self):
        for name in ("Orchid", "orchid"):
            with self.subTest(domain=name):
                self.seed_files({"am/gamma-link.yaml": f"domain: {name}\n"})
                self.world.applications.clear()
                aim_agents.seed()
                self.assertEqual(self.world.applications["agent-1"]["identityId"], AM_APPLICATION_ID)

    def test_it_records_what_it_made_and_nothing_else(self):
        aim_agents.seed()
        application, subscription = self.records("agent-application"), self.records("subscription")
        self.assertEqual([(x["name"], x["id"], x["label"]) for x in application],
                         [("Desk copilot", APPLICATION_ID, "agent applications")])
        self.assertEqual((application[0]["agent"], application[0]["identity"]), ("agent-1", AM_APPLICATION_ID))
        self.assertEqual([(x["name"], x["label"], x["api"], x["application"]) for x in subscription],
                         [("Desk copilot → Customer desk (Agents)", "agent subscriptions", "studio-1", APPLICATION_ID)])
        self.assertEqual(subscription[0]["id"], self.world.subscriptions[0]["id"])
        self.assertEqual(len(self.records()), 2)
        self.assertEqual(len(common.created()), 2)

    def test_it_says_what_it_did(self):
        aim_agents.seed()
        self.assertIn("[aim-agents] ✓ Agent application created: Desk copilot", self.output())
        self.assertIn("[aim-agents]   ✓ Identity attached: desk-copilot", self.output())
        self.assertIn("[aim-agents]   ✓ Subscribed: Desk copilot → Customer desk (Agents)", self.output())

    def test_a_plan_that_asks_for_a_person_is_accepted_by_the_seed(self):
        self.world.validation = "MANUAL"
        aim_agents.seed()
        self.assertEqual(self.changed()[-2:], [("POST", SUBSCRIPTIONS), ("POST", SUBSCRIPTIONS + "/sub-1/_accept")])
        self.assertEqual(self.world.subscriptions[0]["status"], "ACCEPTED")

    def test_an_agent_without_identity_gets_its_application_and_access_and_asks_nothing_of_access_management(self):
        self.seed_files({"aim/agents/desk-copilot.yaml": AGENT.replace("identity:\n  clientId: desk-copilot\n", "")})
        (common.SEED_DIR / "am" / "gamma-link.yaml").unlink()
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", APPLICATION), ("POST", SUBSCRIPTIONS)])
        self.assertEqual([call for call in self.platform.calls if call.url.startswith("http://am")], [])

    def test_an_agent_without_access_gets_its_application_and_identity(self):
        without_access = AGENT.replace("access:\n  - {studio: Customer desk, plan: Agents}\n", "")
        self.seed_files({"aim/agents/desk-copilot.yaml": without_access})
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", APPLICATION), ("PUT", IDENTITY)])

    def test_every_agent_of_the_folder_that_asks_is_served(self):
        self.seed_files({"aim/agents/second-agent.yaml": SECOND})
        aim_agents.seed()
        second = AGENTS + "/agent-2/application"
        self.assertEqual(self.changed(), [("POST", APPLICATION), ("PUT", IDENTITY), ("POST", SUBSCRIPTIONS),
                                          ("POST", second), ("PUT", second + "/identity"), ("POST", SUBSCRIPTIONS)])
        self.assertEqual(self.world.applications["agent-2"]["identityId"], "am-app-2")
        self.assertEqual([s["applicationId"] for s in self.world.subscriptions], [APPLICATION_ID, "app-2"])
        self.assertEqual(len(self.records()), 4)
        self.assertEqual(len(self.platform.sent("POST", "http://am/management/auth/token")), 1, "one login for all the agents")
        self.platform.calls.clear()
        aim_agents.seed()
        self.assertEqual(self.changed(), [])


class SecondRun(Agents):
    def test_it_changes_nothing(self):
        self.made()
        aim_agents.seed()
        self.assertEqual(self.changed(), [])
        self.assertEqual(len(self.records()), 2)

    def test_it_says_that_everything_is_in_place(self):
        aim_agents.seed()
        aim_agents.seed()
        self.assertIn("[aim-agents] Agent application exists: Desk copilot", self.output())
        self.assertIn("[aim-agents]   Identity attached: desk-copilot", self.output())
        self.assertIn("[aim-agents]   Subscription exists: Desk copilot → Customer desk (Agents)", self.output())

    def test_a_subscription_that_was_paused_by_hand_on_an_agent_in_service_stays_paused(self):
        self.made()
        self.world.subscriptions[0]["status"] = "PAUSED"
        aim_agents.seed()
        self.assertEqual(self.changed(), [])
        self.assertEqual(self.world.subscriptions[0]["status"], "PAUSED")

    def test_a_subscription_that_was_closed_or_rejected_is_made_again(self):
        for status in ("CLOSED", "REJECTED"):
            with self.subTest(status=status):
                self.world.subscriptions.clear()
                self.made()
                self.world.subscriptions[0]["status"] = status
                aim_agents.seed()
                self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS)])
                self.assertEqual([s["status"] for s in self.world.subscriptions], [status, "ACCEPTED"])

    def test_a_subscription_the_seed_made_and_left_pending_is_accepted(self):
        self.world.validation = "MANUAL"
        self.made()
        self.world.subscriptions[0]["status"] = "PENDING"   # the run stopped before it accepted it
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS + "/sub-1/_accept")])
        self.assertEqual(self.world.subscriptions[0]["status"], "ACCEPTED")

    def test_a_pending_subscription_that_a_person_made_is_left_to_the_person(self):
        self.made()
        common.save_created([x for x in common.created() if x["kind"] != "subscription"])
        self.world.subscriptions[0]["status"] = "PENDING"
        aim_agents.seed()
        self.assertEqual(self.changed(), [])
        self.assertEqual(self.world.subscriptions[0]["status"], "PENDING")

    def test_the_subscription_of_another_application_or_to_another_plan_is_none_of_the_agents(self):
        self.made()
        self.world.subscriptions[0]["status"] = "CLOSED"
        self.world.subscriptions += [
            {"id": "sub-x", "applicationId": "somebody", "planId": "apim-agents", "status": "ACCEPTED"},
            {"id": "sub-y", "applicationId": APPLICATION_ID, "planId": "apim-registration", "status": "ACCEPTED"}]
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS)])

    def test_a_subscription_may_carry_the_id_of_the_plan_of_the_studio_as_well_as_the_apim_id_behind_it(self):
        self.made()
        self.world.subscriptions[0]["planId"] = "plan-agents"
        aim_agents.seed()
        self.assertEqual(self.changed(), [])

    def test_a_missing_subscription_is_made_without_redoing_the_other_steps(self):
        self.made()
        self.world.subscriptions.clear()
        common.save_created([x for x in common.created() if x["kind"] != "subscription"])
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS)])

    def test_an_identity_that_was_detached_is_attached_again(self):
        self.made()
        self.world.applications["agent-1"].pop("identityId")
        aim_agents.seed()
        self.assertEqual(self.changed(), [("PUT", IDENTITY)])

    def test_an_application_that_is_gone_is_made_again_and_the_record_follows_it(self):
        self.made()
        self.world.applications.clear()
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", APPLICATION), ("PUT", IDENTITY)])
        self.assertEqual(len(self.records("agent-application")), 1)


class KillSwitch(Agents):
    """The last lesson revokes the access of the agent. Re-seed starts the lessons over."""

    RESTORE = AGENTS + "/agent-1/access/_restore"

    def test_an_agent_in_service_is_looked_at_and_not_restored(self):
        self.made()
        aim_agents.seed()
        self.assertEqual(len(self.platform.sent("GET", AGENTS + "/agent-1/access")), 1)
        self.assertEqual(self.platform.sent("POST", self.RESTORE), [])

    def test_an_agent_whose_access_was_revoked_is_restored_with_what_revoking_paused(self):
        self.made()
        self.world.revoke()
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", self.RESTORE)])
        self.assertEqual((self.world.agents[0]["state"], self.world.subscriptions[0]["status"]), ("ACTIVE", "ACCEPTED"))
        self.assertIn("[aim-agents]   ✓ Access restored: Desk copilot", self.output())
        self.platform.calls.clear()
        aim_agents.seed()
        self.assertEqual(self.changed(), [])

    def test_an_agent_whose_access_cannot_be_restored_stops_the_seed_with_the_reason_the_platform_gives(self):
        self.made()
        self.world.revoke()
        self.world.restore_error = "The subscription could not be resumed"
        self.fails("The access of the agent 'Desk copilot' could not be restored: The "
                   "subscription could not be resumed")
        self.assertEqual(self.world.agents[0]["state"], "INACTIVE")

    def test_the_restore_is_for_the_agent_that_is_revoked_and_no_other(self):
        self.seed_files({"aim/agents/second-agent.yaml": SECOND})
        self.made()
        self.world.revoke("agent-2")
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", AGENTS + "/agent-2/access/_restore")])
        self.assertEqual([s["status"] for s in self.world.subscriptions], ["ACCEPTED", "ACCEPTED"])

    def controlled(self):
        """A control names the subscription, and the platform pauses and resumes it as the Console asks."""
        self.seed_files({"controls.yaml": KILL})
        self.platform.add({("POST", re.compile(V2 + "/apis/[^/]+/subscriptions/[^/]+/_(pause|resume)")):
                           lambda call: self.world.settle(call, "PAUSED" if call.path.endswith("_pause") else "ACCEPTED")})

    def test_a_control_pauses_the_subscription_while_on_and_resumes_it_while_off(self):
        self.controlled()
        aim_agents.seed()
        self.assertEqual(self.world.subscriptions[0]["status"], "PAUSED", "the default mode is on")
        self.assertIn(("POST", f"{V2}/apis/studio-1/subscriptions/sub-1/_pause"), self.changed())
        self.assertTrue(controls._changed, "the gateway has the pause to pick up")
        self.platform.calls.clear()
        aim_agents.seed()
        self.assertEqual(self.changed(), [], "paused already")
        self.env(SEED_PROTECTIONS="off")
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", f"{V2}/apis/studio-1/subscriptions/sub-1/_resume")])
        self.assertEqual(self.world.subscriptions[0]["status"], "ACCEPTED")

    def test_a_subscription_the_seed_did_not_make_is_left_as_it_is_by_its_control(self):
        self.made()
        common.save_created([x for x in common.created() if x["kind"] != "subscription"])
        self.controlled()
        aim_agents.seed()
        self.assertEqual(self.changed(), [])
        self.assertIn("[aim-agents] ! Subscription Desk copilot → Customer desk (Agents) is not one the seed made: "
                      "control kill leaves it as it is", self.output())

    def test_a_revoked_agent_whose_application_is_not_the_seeds_is_not_restored(self):
        self.world.applications["agent-1"] = {"applicationId": "app-by-hand", "name": "Desk copilot"}
        self.world.agents[0]["state"] = "INACTIVE"
        with self.assertRaises(common.SeedError):
            aim_agents.seed()
        self.assertEqual(self.platform.sent("GET", AGENTS + "/agent-1/access"), [])
        self.assertEqual(self.changed(), [])


class WhatItDidNotMake(Agents):
    def test_an_application_that_acts_for_the_agent_and_was_not_made_by_the_seed_stops_it(self):
        self.world.applications["agent-1"] = {"applicationId": "app-by-hand", "name": "Desk copilot"}
        self.fails("An application already acts for the agent 'Desk copilot' and was not created "
                   "by this playground: delete it, the seed leaves it alone")
        self.assertEqual(self.changed(), [])
        self.assertEqual(self.records(), [])

    def test_an_application_made_by_someone_since_the_look_is_met_by_the_conflict_and_is_still_not_the_seeds(self):
        self.world.race = True
        with self.assertRaisesRegex(common.SeedError, "was not created by this playground"):
            aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", APPLICATION)])
        self.assertEqual(self.records(), [])

    def test_an_application_the_seed_made_is_read_when_the_platform_says_it_exists(self):
        self.made()
        self.world.blind = True   # the first look finds nothing, the creation is refused: it is there
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", APPLICATION)])   # refused, so written nowhere
        self.assertEqual(len(self.world.applications), 1)
        self.assertIn("Agent application exists: Desk copilot", self.output())
        self.assertEqual([x["id"] for x in self.records("agent-application")], [APPLICATION_ID])

    def test_a_conflict_with_nothing_to_read_is_reported_whole(self):
        self.platform.add({("GET", APPLICATION): NOT_FOUND,
                           ("POST", APPLICATION): (409, {"code": "agent.application.already_exists", "message": "exists"})})
        with self.assertRaisesRegex(common.SeedError, "agent.application.already_exists"):
            aim_agents.seed()
        self.assertEqual(self.records(), [])

    def test_an_identity_of_another_client_id_attached_to_the_application_stops_it(self):
        self.made()
        self.world.applications["agent-1"]["identityId"] = "am-app-9"
        self.fails("The application of the agent 'Desk copilot' presents another identity "
                   "than the client id 'desk-copilot': detach it in Agent Identity, the "
                   "seed leaves it alone")
        self.assertEqual(self.changed(), [])

    def test_an_identity_that_a_person_attached_is_accepted_and_not_recorded(self):
        self.world.applications["agent-1"] = {"applicationId": "app-by-hand", "name": "Desk copilot",
                                              "identityId": AM_APPLICATION_ID}
        common.save_created([{"product": "aim-agents", "kind": "agent-application", "label": "agent applications",
                              "name": "Desk copilot", "id": "app-by-hand", "agent": "agent-1"}])
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS)])
        self.assertNotIn("identity", self.records("agent-application")[0])


class WhatItNeeds(Agents):
    def test_a_release_stops_the_seed_before_any_call_saying_which_build_the_keys_need(self):
        """No release serves /catalog/agents/{id}/application (versions.RELEASES, agent-application): the seed says so in one
        line, before it asks anything."""
        self.version("4.13.5", versions.APIM)
        with self.assertRaises(common.SeedError) as stopped:
            aim_agents.check()
        message = str(stopped.exception)
        self.assertTrue(message.startswith("The agent 'desk-copilot': this platform has no application for an agent of the "
                                           "catalog (/catalog/agents/{id}/application, or its identity)"), message)
        for words in ("the build 4.13.0-amp-demo-SNAPSHOT", "the build 4.14.0-alpha.1"):
            self.assertIn(words, message)
        self.assertEqual(self.platform.calls, [])

    def test_a_build_said_to_serve_it_that_answers_404_stops_the_seed_saying_which_build_the_keys_need(self):
        """A build of versions.BUILDS that does not serve the route after all answers 404 to the read and the creation alike,
        and the seed says so in one line instead of an HTTP error."""
        self.platform.add({("POST", re.compile(AGENTS + "/[^/]+/application")): (404, {"message": "HTTP 404 Not Found"})})
        with self.assertRaises(common.SeedError) as stopped:
            aim_agents.seed()
        message = str(stopped.exception)
        self.assertTrue(message.startswith("The agent 'Desk copilot': this platform has no application for an agent of the "
                                           "catalog (/catalog/agents/{id}/application, or its identity)"), message)
        for words in ("identity and access", "the build 4.13.0-amp-demo-SNAPSHOT", "the build 4.14.0-alpha.1", "client_id"):
            self.assertIn(words, message)
        self.assertNotIn("\n", message)
        self.assertEqual(self.records(), [])
        self.assertEqual(common.notes(aim_agents.SECTION, "agent-application"), [], "nothing was made, so no note is left")
        self.assertEqual([c for c in self.changed() if c[0] != "POST"], [])

    def test_an_agent_that_is_not_in_the_catalog_stops_the_seed_before_it_writes(self):
        self.world.agents.clear()
        self.fails("The agent 'agent.desk-copilot' is not in the catalog: aim_catalog registers "
                   "it from the same file")
        self.assertEqual(self.changed(), [])

    def test_an_identity_that_access_management_does_not_have_stops_it_naming_the_domain(self):
        self.world.am_applications.clear()
        self.fails("No application of the AM domain 'orchid' has the client id 'desk-copilot': "
                   "seed/am/applications makes it before the agent takes it as its identity")
        self.assertEqual(self.changed(), [("POST", APPLICATION)])   # the application is there for the next run

    def test_a_domain_that_is_not_there_stops_it(self):
        self.world.domains.clear()
        self.fails("AM domain 'orchid' not found")

    def test_an_identity_without_the_link_that_names_the_domain_stops_it_before_any_call(self):
        (common.SEED_DIR / "am" / "gamma-link.yaml").unlink()
        with self.assertRaisesRegex(common.SeedError, "seed/am/gamma-link.yaml names the domain that holds it"):
            aim_agents.seed()
        self.assertEqual(self.platform.calls, [])

    def test_a_link_without_a_domain_stops_it(self):
        self.seed_files({"am/gamma-link.yaml": "serviceAccount: x\n"})
        self.fails("seed/am/gamma-link.yaml: domain missing")

    def test_a_studio_that_is_not_there_stops_it(self):
        self.world.studios.clear()
        self.fails("The MCP studio 'Customer desk' is not there: aim/studios makes it before the "
                   "agent subscribes")

    def test_a_proxy_of_that_name_is_not_a_studio(self):
        self.world.studios[0]["mode"] = "PROXY"
        with self.assertRaisesRegex(common.SeedError, "The MCP studio 'Customer desk' is not there"):
            aim_agents.seed()

    def test_an_mcp_proxy_is_named_as_one_and_subscribed_as_a_studio_is(self):
        self.world.studios[0]["mode"] = "PROXY"
        self.seed_files({"aim/agents/desk-copilot.yaml": AGENT.replace("{studio: Customer desk", "{mcpProxy: Customer desk")})
        aim_agents.seed()
        self.assertEqual(self.changed()[-1], ("POST", SUBSCRIPTIONS))
        self.assertIn("[aim-agents]   ✓ Subscribed: Desk copilot → Customer desk (Agents)", self.output())

    def test_a_studio_of_that_name_is_not_an_mcp_proxy(self):
        self.seed_files({"aim/agents/desk-copilot.yaml": AGENT.replace("{studio: Customer desk", "{mcpProxy: Customer desk")})
        self.fails("The MCP proxy 'Customer desk' is not there: aim/mcp-proxies makes it before the agent subscribes")

    def test_two_studios_of_that_name_are_not_chosen_between(self):
        self.world.studios.append({**self.world.studios[0], "id": "studio-2"})
        self.fails("2 MCP studios are named 'Customer desk': the agent cannot tell which one to "
                   "subscribe to")

    def test_a_plan_that_is_not_published_is_not_there(self):
        self.world.plans["studio-1"][1]["status"] = "STAGING"
        self.fails("The MCP studio 'Customer desk' has no published plan 'Agents'")

    def test_an_agent_file_is_checked_before_any_call(self):
        access = "desk-copilot.yaml: access is a list of {studio, plan}, {mcpProxy, plan} or {api, plan, apiKey}"
        for text, problem in ((AGENT.replace("entityId: desk-copilot\n", ""), "desk-copilot.yaml: entityId missing"),
                              (AGENT.replace("clientId: desk-copilot", "clientIds: x"),
                               "desk-copilot.yaml: identity needs a clientId"),
                              (AGENT.replace("clientId: desk-copilot", "clientId: true"),
                               "desk-copilot.yaml: identity: the clientId is read as bool, not as text: "
                               "quote the variable in the file, '${NAME}'"),
                              (AGENT.replace("clientId: desk-copilot", "clientId: 1234"),
                               "desk-copilot.yaml: identity: the clientId is read as int, not as text: "
                               "quote the variable in the file, '${NAME}'"),
                              (AGENT.replace("- {studio: Customer desk, plan: Agents}", "- Customer desk"), access),
                              (AGENT.replace(", plan: Agents", ""), access),
                              (AGENT.replace("plan: Agents}", "plan: 42}"), access),
                              (AGENT.replace("{studio: Customer desk,", "{studio: Customer desk, api: Orchid models,"), access),
                              (AGENT.replace("{studio: Customer desk,", "{studio: Customer desk, mcpProxy: Helpdesk,"), access),
                              (AGENT.replace("{studio: Customer desk,", "{mcpProxy: Customer desk, apiKey: k,"), access),
                              (AGENT.replace("{studio: Customer desk,", "{api: Orchid models, apiKye: k,"),
                               "desk-copilot.yaml: access: unknown keys apiKye"),
                              (AGENT.replace("{studio: Customer desk,", "{api: Orchid models, apiKey: 123,"),
                               "desk-copilot.yaml: access: the apiKey is read as int, not as text: "
                               "quote the variable in the file, '${NAME}'"),
                              (AGENT.replace("plan: Agents}", "plan: Agents, apiKey: k}"), access)):
            with self.subTest(problem=problem):
                self.seed_files({"aim/agents/desk-copilot.yaml": text})
                self.fails(problem)
                self.assertEqual(self.platform.calls, [])


MODELS_API, MODELS_PLANS = "api-models", ENV.replace("/management/", "/management/v2/") + "/apis/api-models/plans"
MODELS_SUBSCRIPTIONS = ENV.replace("/management/", "/management/v2/") + "/apis/api-models/subscriptions"
TO_THE_MODEL = AGENT.replace("  - {studio: Customer desk, plan: Agents}\n",
                             "  - {studio: Customer desk, plan: Agents}\n"
                             "  - {api: Orchid models, plan: Agents, apiKey: \"${ORCHID_LLM_KEY}\"}\n")


class AccessToAnApi(Agents):
    """The access to a plan of an API of seed/apim (an LLM proxy the agent asks its model through), with its key: made in
    the step that makes the agent's application, after the API, so that the agent's calls through it are its own."""

    def setUp(self):
        super().setUp()
        self.env(ORCHID_LLM_KEY="orchid-llm-key")
        self.seed_files({"aim/agents/desk-copilot.yaml": TO_THE_MODEL})
        common.record("apim", "api", "APIs", "Orchid models", MODELS_API)   # what seed/apim made before
        self.api_plans = [{"id": "plan-llm-agents", "name": "Agents", "status": "PUBLISHED", "security": {"type": "API_KEY"}},
                          {"id": "plan-llm-old", "name": "Agents", "status": "CLOSED", "security": {"type": "API_KEY"}}]
        self.api_subscriptions = []
        self.platform.add({
            ("GET", MODELS_PLANS): lambda call: (200, {"data": self.api_plans, "pagination": {"totalCount": len(self.api_plans)}}),
            ("GET", MODELS_SUBSCRIPTIONS): lambda call: (200, {"data": [
                s for s in self.api_subscriptions if s["application"] == call.params["applicationIds"]
                and s["plan"] == call.params["planIds"] and s["status"] in call.params["statuses"].split(",")]}),
            ("POST", MODELS_SUBSCRIPTIONS): self.subscribe,
            ("POST", re.compile(MODELS_SUBSCRIPTIONS + "/[^/]+/_(close|pause|resume)")): self.settle,
        })

    def subscribe(self, call):
        made = {"id": f"llm-sub-{len(self.api_subscriptions) + 1}", "application": call.json["applicationId"],
                "plan": call.json["planId"], "status": "ACCEPTED", "key": call.json.get("customApiKey")}
        self.api_subscriptions.append(made)
        return 201, made

    def settle(self, call):
        found = next(s for s in self.api_subscriptions if s["id"] == call.path.split("/")[-2])
        found["status"] = {"_close": "CLOSED", "_pause": "PAUSED", "_resume": "ACCEPTED"}[call.path.rsplit("/", 1)[1]]
        return 200, found

    def test_the_application_of_the_agent_is_subscribed_to_the_published_plan_with_the_key_of_the_file(self):
        aim_agents.seed()
        self.assertEqual(self.api_subscriptions, [{"id": "llm-sub-1", "application": APPLICATION_ID, "plan": "plan-llm-agents",
                                                   "status": "ACCEPTED", "key": "orchid-llm-key"}])
        self.assertIn("[aim-agents]   ✓ Subscribed: Desk copilot → Orchid models (Agents)", self.output())

    def test_a_second_run_writes_nothing(self):
        self.made()
        aim_agents.seed()
        self.assertEqual(self.changed(), [])

    def test_a_subscription_that_was_closed_is_made_again(self):
        self.made()
        self.api_subscriptions[0]["status"] = "CLOSED"
        aim_agents.seed()
        self.assertEqual([s["status"] for s in self.api_subscriptions], ["CLOSED", "ACCEPTED"])

    def test_a_control_pauses_the_access_to_the_api_through_api_management_by_the_id_of_the_api(self):
        self.seed_files({"controls.yaml": KILL.replace("api: Customer desk", "api: Orchid models")})
        aim_agents.seed()
        self.assertIn(("POST", MODELS_SUBSCRIPTIONS + "/llm-sub-1/_pause"), self.changed())
        self.assertEqual(self.api_subscriptions[0]["status"], "PAUSED")
        self.assertEqual(self.world.subscriptions[0]["status"], "ACCEPTED", "the control names the API's alone")

    def test_an_api_that_the_seed_did_not_make_stops_it(self):
        common.save_created([x for x in common.created() if x["product"] != "apim"])
        with self.assertRaisesRegex(common.SeedError, "The API 'Orchid models' was not made by this playground"):
            aim_agents.seed()
        self.assertEqual(self.api_subscriptions, [])

    def test_a_plan_that_is_not_published_is_not_there(self):
        self.api_plans[0]["status"] = "STAGING"
        with self.assertRaisesRegex(common.SeedError, "The API 'Orchid models' has no published plan 'Agents'"):
            aim_agents.seed()

    def test_a_key_needs_a_plan_of_api_keys(self):
        self.api_plans[0]["security"] = {"type": "JWT"}
        with self.assertRaisesRegex(common.SeedError, "has an apiKey, which needs a plan of API keys, and Agents is JWT"):
            aim_agents.seed()

    def test_removal_closes_it_through_api_management_and_the_studio_one_through_agent_management(self):
        self.made()
        aim_agents.remove(common.created())
        self.assertIn(("POST", MODELS_SUBSCRIPTIONS + "/llm-sub-1/_close"), self.changed())
        self.assertIn(("POST", SUBSCRIPTIONS + "/sub-1/_close"), self.changed())
        self.assertEqual(self.api_subscriptions[0]["status"], "CLOSED")


class WhatItLeavesAlone(Agents):
    CARD_ONLY = "entityId: acme-bakery-ace\nsource: Acme Bakery\nurl: http://bakery-agent:8000\n"

    def test_a_file_with_neither_key_is_aim_catalogs_alone(self):
        self.seed_files({"aim/agents/desk-copilot.yaml": self.CARD_ONLY})
        with mock.patch.dict(os.environ, {}, clear=True):
            aim_agents.seed()
        self.assertEqual(self.platform.calls, [])

    def test_the_agents_that_ask_are_served_beside_those_that_do_not(self):
        self.seed_files({"aim/agents/acme.yaml": self.CARD_ONLY})
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", APPLICATION), ("PUT", IDENTITY), ("POST", SUBSCRIPTIONS)])


class Removal(Agents):
    def setUp(self):
        super().setUp()
        aim_agents.seed()
        self.platform.calls.clear()

    def remove(self, with_am_agent=True):
        """A removal as seed.py runs it: with the whole record, in which seed/am has recorded the identity it made."""
        am_agent = {"label": "AM agents", "product": "am", "kind": "agent", "name": "Desk copilot", "id": AM_APPLICATION_ID}
        aim_agents.remove(common.created() + ([am_agent] if with_am_agent else []))

    def test_it_closes_the_subscription_detaches_the_identity_and_deletes_the_application_in_that_order(self):
        self.remove()
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS + "/sub-1/_close"), ("DELETE", IDENTITY),
                                          ("DELETE", ENV + f"/applications/{APPLICATION_ID}")])
        self.assertEqual(self.world.subscriptions[0]["status"], "CLOSED")
        self.assertEqual(self.world.deleted_applications, [APPLICATION_ID])
        self.assertIn("[aim-agents] ✓ Closed subscription 'Desk copilot → Customer desk (Agents)'", self.output())
        self.assertIn("[aim-agents] ✓ Deleted agent application 'Desk copilot'", self.output())

    def test_an_identity_that_seed_am_did_not_make_is_not_detached_because_detaching_deletes_it(self):
        self.remove(with_am_agent=False)
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS + "/sub-1/_close"),
                                          ("DELETE", ENV + f"/applications/{APPLICATION_ID}")])
        self.assertIn(AM_APPLICATION_ID, self.world.am_applications)

    def test_an_identity_that_a_person_attached_is_not_detached(self):
        common.save_created([{k: v for k, v in x.items() if k != "identity"} for x in common.created()])
        self.remove()
        self.assertEqual(self.platform.sent("DELETE", IDENTITY), [])
        self.assertEqual(self.world.deleted_applications, [APPLICATION_ID])

    def test_what_is_gone_is_no_error(self):
        self.world.subscriptions.clear()   # the studio is gone with its subscriptions
        self.platform.add({("POST", re.compile(SUBSCRIPTIONS + "/[^/]+/_close")): 404,
                           ("DELETE", IDENTITY): (409, {"code": "agent.identity.not_attached", "message": "none"}),
                           ("DELETE", ENV + f"/applications/{APPLICATION_ID}"): 404})
        self.remove()
        self.assertIn("✓ Deleted agent application 'Desk copilot'", self.output())

    def test_a_subscription_that_is_closed_already_is_no_error(self):
        self.platform.add({("POST", re.compile(SUBSCRIPTIONS + "/[^/]+/_close")):
                           (400, {"code": "subscription.closed", "message": "closed"})})
        self.remove()
        self.assertEqual(self.world.deleted_applications, [APPLICATION_ID])

    def test_an_agent_that_is_gone_answers_404_to_the_detaching_and_that_is_no_error(self):
        self.platform.add({("DELETE", IDENTITY): (404, {"code": "agent.not_found", "message": "none"})})
        self.remove()
        self.assertEqual(self.world.deleted_applications, [APPLICATION_ID])

    def test_access_management_out_of_reach_does_not_stop_the_removal(self):
        self.world.detach_answer = (502, {"code": "identity.unreachable", "message": "Access Management did not answer"})
        self.remove()
        self.assertEqual(self.world.deleted_applications, [APPLICATION_ID])
        self.assertIn("! Access Management did not answer: the identity of 'Desk copilot' stays attached", self.output())

    def test_an_identity_that_stays_in_access_management_is_said(self):
        self.world.detach_answer = (200, {"applicationId": APPLICATION_ID, "identityId": AM_APPLICATION_ID, "result": "PARTIAL",
                                          "error": "The identity service refused the deletion"})
        self.remove()
        self.assertIn("! The identity of 'Desk copilot' is detached and stays in Access Management: The identity service "
                      "refused the deletion", self.output())

    def test_a_refusal_that_is_not_about_what_is_gone_is_an_error(self):
        self.platform.add({("DELETE", ENV + f"/applications/{APPLICATION_ID}"): (403, {"message": "forbidden"})})
        with self.assertRaises(common.SeedError):
            self.remove()

    def test_a_removal_through_the_seed_empties_the_record(self):
        with mock.patch.object(seed, "MODULES", (aim_agents,)):
            self.assertEqual(self.main("--remove"), 0, self.output())
        self.assertEqual(self.world.deleted_applications, [APPLICATION_ID])
        self.assertEqual(common.created(), [])


class LinkedIdentity(Agents):
    """A platform where an agent gets its application with its identity (agent-application: identity): the seed links the AM
    application of its client id, which makes the application; Re-seed resumes what the kill switch (Pause) paused; a
    removal deletes the identity, which archives the application, and leaves the AM application to seed/am."""

    PATH = AGENTS + "/agent-1/identity"

    def setUp(self):
        super().setUp()
        self.version("4.14.0-alpha.1", versions.APIM)
        self.identities = {}   # agent id -> its identity, as the platform answers it
        self.platform.add({
            ("GET", re.compile(AGENTS + "/[^/]+/identity")): self.read_identity,
            ("POST", re.compile(AGENTS + "/[^/]+/identity/access-management/_link")): self.link,
            ("DELETE", re.compile(AGENTS + "/[^/]+/identity")): self.unlink,
            ("POST", re.compile(V2 + "/apis/[^/]+/subscriptions/[^/]+/_resume")):
                lambda call: self.world.settle(call, "ACCEPTED"),
        })

    def read_identity(self, call):
        found = self.identities.get(agent_of(call))
        return (200, found) if found else 204

    def link(self, call):
        agent = agent_of(call)
        if agent in self.identities:
            return 409, {"code": "agent.identity.exists", "message": "The agent already has an identity"}
        client = self.world.am_applications[call.json["identityId"]]["settings"]["oauth"]["clientId"]
        self.identities[agent] = {"source": "ACCESS_MANAGEMENT", "accessManagementClient": "LINKED", "clientId": client,
                                  "application": {"id": APPLICATIONS[agent], "name": "Desk copilot"}}
        return 200, self.identities[agent]

    def unlink(self, call):
        gone = self.identities.pop(agent_of(call), None)
        if gone:   # its application is archived, which closes its subscriptions
            for subscription in self.world.subscriptions:
                if subscription["applicationId"] == gone["application"]["id"]:
                    subscription["status"] = "CLOSED"
        return 204 if gone else 404

    def test_it_links_the_identity_which_makes_the_application_then_subscribes_it(self):
        aim_agents.check()
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", self.PATH + "/access-management/_link"), ("POST", SUBSCRIPTIONS)])
        self.assertEqual(self.platform.sent("POST", self.PATH + "/access-management/_link")[0].json,
                         {"identityId": AM_APPLICATION_ID})
        self.assertEqual(self.world.subscriptions[0]["applicationId"], APPLICATION_ID)
        self.assertIn("[aim-agents] ✓ Identity linked: Desk copilot signs in as desk-copilot", self.output())
        self.assertEqual(self.platform.sent("POST", APPLICATION), [])

    def test_a_second_run_writes_nothing(self):
        self.made()
        aim_agents.seed()
        self.assertEqual(self.changed(), [])

    def test_a_subscription_the_kill_switch_paused_is_resumed(self):
        self.made()
        self.world.subscriptions[0]["status"] = "PAUSED"
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", f"{V2}/apis/studio-1/subscriptions/sub-1/_resume")])
        self.assertEqual(self.world.subscriptions[0]["status"], "ACCEPTED")
        self.assertIn("[aim-agents]   ✓ Subscription resumed: Desk copilot → Customer desk (Agents)", self.output())
        self.assertTrue(controls._changed, "the gateway has the resume to pick up")

    def test_a_paused_subscription_the_seed_did_not_make_is_left_as_it_is(self):
        self.made()
        common.save_created([x for x in common.created() if x["kind"] != "subscription"])
        self.world.subscriptions[0]["status"] = "PAUSED"
        aim_agents.seed()
        self.assertEqual(self.changed(), [])
        self.assertIn("[aim-agents] ! Subscription Desk copilot → Customer desk (Agents) is not one the seed made: it is "
                      "left as it is", self.output())

    def test_a_link_whose_answer_was_lost_is_adopted_as_linked_and_its_removal_deletes_the_identity(self):
        def made(call):
            self.link(call)
            raise requests.ReadTimeout("slow")
        self.platform.add({("POST", re.compile(AGENTS + "/[^/]+/identity/access-management/_link")): made})
        with self.assertRaises(common.SeedError):
            aim_agents.seed()
        aim_agents.seed()
        [application] = self.records("agent-application")
        self.assertEqual((application["id"], application.get("linked")), (APPLICATION_ID, True))
        self.platform.calls.clear()
        aim_agents.remove(common.created())
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS + "/sub-1/_close"), ("DELETE", self.PATH)])
        self.assertEqual(self.world.deleted_applications, [])

    def test_a_control_pauses_the_agents_subscription_while_on_and_resumes_it_while_off(self):
        self.platform.add({("POST", re.compile(V2 + "/apis/[^/]+/subscriptions/[^/]+/_pause")):
                           lambda call: self.world.settle(call, "PAUSED")})
        self.seed_files({"controls.yaml": "kill: {subscription: [{application: Desk copilot, api: Customer desk, plan: Agents}]}\n"})
        aim_agents.seed()
        self.assertEqual(self.world.subscriptions[0]["status"], "PAUSED", "the default mode is on")
        self.assertIn("[aim-agents]   ✓ Controls of Desk copilot → Customer desk (Agents) put back, on: kill (subscription paused)",
                      self.output())
        self.platform.calls.clear()
        aim_agents.seed()
        self.assertEqual(self.changed(), [], "paused already")
        self.env(SEED_PROTECTIONS="off")
        aim_agents.seed()
        self.assertEqual(self.world.subscriptions[0]["status"], "ACCEPTED")

    def test_an_identity_of_another_client_id_stops_it(self):
        self.identities["agent-1"] = {"clientId": "someone-else", "application": {"id": "app-x", "name": "x"}}
        self.fails("The agent 'Desk copilot' has another identity than the client id 'desk-copilot': delete it in Agent "
                   "Identity, the seed leaves it alone")

    def test_an_identity_the_seed_did_not_give_stops_it(self):
        self.identities["agent-1"] = {"clientId": "desk-copilot", "application": {"id": "app-x", "name": "x"}}
        self.fails("The agent 'Desk copilot' has an identity this playground did not give it: delete it in Agent Identity, "
                   "the seed leaves it alone")

    def test_access_without_an_identity_stops_the_seed_before_any_call(self):
        self.seed_files({"aim/agents/desk-copilot.yaml": AGENT.replace("identity:\n  clientId: desk-copilot\n", "")})
        with self.assertRaises(common.SeedError) as stopped:
            aim_agents.check()
        self.assertIn("an agent gets its application with its identity", str(stopped.exception))
        self.assertEqual(self.platform.calls, [])

    def test_a_removal_closes_the_subscription_then_deletes_the_identity_and_leaves_the_am_application(self):
        self.made()
        am_agent = {"label": "AM agents", "product": "am", "kind": "agent", "name": "Desk copilot", "id": AM_APPLICATION_ID}
        aim_agents.remove(common.created() + [am_agent])
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS + "/sub-1/_close"), ("DELETE", self.PATH)])
        self.assertEqual(self.identities, {})
        self.assertIn(AM_APPLICATION_ID, self.world.am_applications)
        self.assertEqual([x for x in common.created() if x["product"] == aim_agents.SECTION], [])


PROVIDERS = AGENTS.replace("/catalog/agents", "/catalog/agent-identity-providers")
FROM_A_PROVIDER = AGENT.replace("identity:\n  clientId: desk-copilot\n",
                                "identity:\n  provider: Company SSO\n  clientId: desk-copilot\n")
PROVIDER = "name: Company SSO\nissuerUrl: https://sso.orchid.test/oidc\n"


class ExternalProvider(Agents):
    """The identity variant, with an identity that is the client id of an Agent Identity Provider: the seed registers the
    provider, then associates the client id with the agent, which makes its application, and asks Access Management
    nothing. The platform refuses a client id that an active application holds, so an application an earlier seed made with
    it is deleted first; a removal deletes the identity, then the provider."""

    PATH = AGENTS + "/agent-1/identity"

    def setUp(self):
        super().setUp()
        self.version("4.14.0-alpha.1", versions.APIM)
        self.seed_files({"aim/agents/desk-copilot.yaml": FROM_A_PROVIDER,
                         "aim/agent-identity-providers/company-sso.yaml": PROVIDER})
        self.identities, self.providers = {}, []
        self.apim_applications = {}   # id -> an application of API Management that seed/apim made
        self.platform.add({
            ("GET", re.compile(AGENTS + "/[^/]+/identity")): self.read_identity,
            ("POST", re.compile(AGENTS + "/[^/]+/identity")): self.associate,
            ("DELETE", re.compile(AGENTS + "/[^/]+/identity")): self.unlink,
            ("GET", PROVIDERS): lambda call: (200, {"data": self.providers, "pagination": {"totalCount": len(self.providers)}}),
            ("POST", PROVIDERS): self.register,
            ("PUT", re.compile(PROVIDERS + "/[^/]+")): self.update_provider,
            ("DELETE", re.compile(PROVIDERS + "/[^/]+")): self.unregister,
            ("GET", re.compile(ENV + "/applications/[^/]+")):
                lambda call: (200, self.apim_applications[call.path.rsplit("/", 1)[1]]),
            ("GET", re.compile(ENV + "/applications/[^/]+/subscriptions")): self.subscriptions_of_application,
            ("DELETE", re.compile(ENV + "/applications/[^/]+")): self.archive,
        })

    read_identity = LinkedIdentity.read_identity
    unlink = LinkedIdentity.unlink

    @staticmethod
    def subscriptions_of_application(call):
        """Those of the statuses asked, accepted ones alone by default, as APIM's v1 route answers."""
        statuses = call.params.get("status", "ACCEPTED").split(",")
        found = [s for s in ({"id": "old-sub", "status": "ACCEPTED"}, {"id": "paused-sub", "status": "PAUSED"})
                 if s["status"] in statuses]
        return 200, {"data": found, "page": {"total_elements": len(found)}}

    def associate(self, call):
        agent = agent_of(call)
        if agent in self.identities:
            return 409, {"code": "agent.identity.exists", "message": "This agent already has an identity"}
        if any(a["status"] == "ACTIVE" and a["settings"]["app"]["client_id"] == call.json["clientId"]
               for a in self.apim_applications.values()):
            return 409, {"code": "agent.identity.client_id.duplicate", "message": "This client id is already used"}
        provider = next(p for p in self.providers if p["id"] == call.json["providerId"])
        self.identities[agent] = {"source": "EXTERNAL_PROVIDER", "clientId": call.json["clientId"],
                                  "provider": {k: provider[k] for k in ("id", "name", "issuerUrl")},
                                  "application": {"id": APPLICATIONS[agent], "name": "Desk copilot"}}
        return 201, self.identities[agent]

    def register(self, call):
        if any(aim_agents.same_issuer(p["issuerUrl"], call.json["issuerUrl"]) for p in self.providers):
            return 409, {"code": "agent_identity_provider.issuer.duplicate", "message": "A provider has this issuer"}
        made = {"id": f"idp-{len(self.providers) + 1}", "agentCount": 0, **call.json}
        self.providers.append(made)
        return 201, made

    def update_provider(self, call):
        found = next(p for p in self.providers if p["id"] == call.path.rsplit("/", 1)[1])
        found.update(call.json)
        return 200, found

    def unregister(self, call):
        id = call.path.rsplit("/", 1)[1]
        if any(i["provider"]["id"] == id for i in self.identities.values()):
            return 409, {"code": "agent_identity_provider.in_use", "message": "Agents have an identity from it"}
        self.providers = [p for p in self.providers if p["id"] != id]
        return 204

    def archive(self, call):
        self.apim_applications[call.path.rsplit("/", 1)[1]]["status"] = "ARCHIVED"
        return 204

    def test_it_registers_the_provider_then_associates_its_client_id_and_subscribes_the_application(self):
        aim_agents.check()
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", PROVIDERS), ("POST", self.PATH), ("POST", SUBSCRIPTIONS)])
        self.assertEqual(self.platform.sent("POST", PROVIDERS)[0].json,
                         {"name": "Company SSO", "issuerUrl": "https://sso.orchid.test/oidc"})
        self.assertEqual(self.platform.sent("POST", self.PATH)[0].json, {"providerId": "idp-1", "clientId": "desk-copilot"})
        self.assertEqual(self.world.subscriptions[0]["applicationId"], APPLICATION_ID)
        self.assertEqual([c for c in self.platform.calls if c.path.startswith("http://am")], [], "no Access Management")
        self.assertIn("[aim-agents] ✓ Identity linked: Desk copilot is the client desk-copilot of Company SSO", self.output())

    def test_a_second_run_writes_nothing(self):
        self.made()
        aim_agents.seed()
        self.assertEqual(self.changed(), [])

    def test_a_provider_whose_issuer_changed_in_its_file_is_updated(self):
        self.made()
        self.seed_files({"aim/agent-identity-providers/company-sso.yaml": PROVIDER.replace("sso.orchid", "login.orchid")})
        aim_agents.seed()
        self.assertEqual(self.changed(), [("PUT", PROVIDERS + "/idp-1")])
        self.assertEqual(self.providers[0]["issuerUrl"], "https://login.orchid.test/oidc")

    def test_a_provider_whose_name_changed_in_its_file_is_renamed_and_keeps_its_agents(self):
        self.made()
        self.seed_files({"aim/agent-identity-providers/company-sso.yaml": PROVIDER.replace("Company SSO", "Orchid SSO"),
                         "aim/agents/desk-copilot.yaml": FROM_A_PROVIDER.replace("Company SSO", "Orchid SSO")})
        aim_agents.seed()
        self.assertEqual(self.changed(), [("PUT", PROVIDERS + "/idp-1")])
        self.assertEqual([p["name"] for p in self.providers], ["Orchid SSO"])
        self.assertEqual([(x["name"], x["id"]) for x in common.created() if x["kind"] == "identity-provider"],
                         [("Orchid SSO", "idp-1")])
        self.assertIn("[aim-agents] ✓ Agent Identity Provider renamed: Company SSO → Orchid SSO", self.output())
        self.platform.calls.clear()
        aim_agents.seed()
        self.assertEqual(self.changed(), [], "a second run writes nothing")

    def test_the_platform_holds_an_issuer_as_one_whatever_its_trailing_slash_or_the_case_of_its_host(self):
        self.assertTrue(aim_agents.same_issuer("https://SSO.orchid.test/oidc/", "HTTPS://sso.orchid.test/oidc"))
        self.assertFalse(aim_agents.same_issuer("https://sso.orchid.test/OIDC", "https://sso.orchid.test/oidc"))

    def test_a_provider_the_seed_did_not_register_stops_it(self):
        self.providers.append({"id": "idp-by-hand", "name": "Company SSO", "issuerUrl": "https://sso.orchid.test/oidc"})
        self.fails("An Agent Identity Provider named 'Company SSO' was not registered by this playground: delete it, the "
                   "seed leaves it alone")

    def test_a_provider_no_file_registers_and_the_environment_lacks_stops_it(self):
        self.seed_files({"aim/agents/desk-copilot.yaml": FROM_A_PROVIDER.replace("Company SSO", "Okta")})
        self.fails("The agent 'Desk copilot': no Agent Identity Provider is named 'Okta': seed/aim/agent-identity-providers "
                   "registers it")

    def test_an_identity_from_another_provider_stops_it(self):
        self.identities["agent-1"] = {"source": "EXTERNAL_PROVIDER", "clientId": "desk-copilot",
                                      "provider": {"id": "idp-other", "name": "Okta", "issuerUrl": "https://okta.test"},
                                      "application": {"id": APPLICATION_ID, "name": "Desk copilot"}}
        self.fails("The agent 'Desk copilot' has another identity than the client id 'desk-copilot' of Company SSO: "
                   "delete it in Agent Identity, the seed leaves it alone")

    def test_the_application_an_earlier_seed_made_with_the_client_id_is_deleted_with_its_subscriptions_first(self):
        self.apim_applications = {
            "apim-old": {"id": "apim-old", "status": "ACTIVE", "settings": {"app": {"type": "SIMPLE", "client_id": "desk-copilot"}}},
            "apim-other": {"id": "apim-other", "status": "ACTIVE", "settings": {"app": {"type": "SIMPLE", "client_id": "other"}}}}
        common.record("apim", "application", "applications", "Desk copilot app", "apim-old")
        common.record("apim", "application", "applications", "Other app", "apim-other")
        common.record("aim-proxies", "subscription", "subscriptions", "Desk copilot app → Customer desk (Agents)", "old-sub")
        common.record("apim", "subscription", "subscriptions", "Desk copilot app → Orders (paused)", "paused-sub")
        aim_agents.seed()
        self.assertEqual(self.changed(), [("POST", PROVIDERS), ("DELETE", ENV + "/applications/apim-old"), ("POST", self.PATH),
                                          ("POST", SUBSCRIPTIONS)])
        self.assertEqual([x["id"] for x in common.created() if x["product"] in ("apim", "aim-proxies")], ["apim-other"])
        self.assertIn("[aim-agents] ✓ Application deleted: Desk copilot app, whose client id desk-copilot the agent "
                      "'Desk copilot' takes", self.output())

    def test_an_application_of_seed_apim_that_gives_the_client_id_stops_the_seed_before_any_call(self):
        self.seed_files({"apim/applications/desk.yaml": "name: Desk app\nsettings:\n  app:\n    client_id: desk-copilot\n"})
        with self.assertRaises(common.SeedError) as stopped:
            aim_agents.check()
        self.assertEqual(str(stopped.exception), "The agent 'desk-copilot' takes the client id desk-copilot, which the "
                         "application Desk app of seed/apim/applications gives: a client id is the identity of one "
                         "application, so remove it from that file")
        self.assertEqual(self.platform.calls, [])

    def test_a_provider_on_a_platform_that_does_not_associate_one_stops_the_seed_before_any_call(self):
        self.version(AMP_DEMO, versions.APIM)
        with self.assertRaisesRegex(common.SeedError, r"^An Agent Identity Provider .* is served on .*4\.14\.0-alpha\.1"):
            aim_agents.check()
        self.assertEqual(self.platform.calls, [])

    def test_a_removal_closes_the_subscription_deletes_the_identity_then_the_provider(self):
        self.made()
        aim_agents.remove(common.created())
        self.assertEqual(self.changed(), [("POST", SUBSCRIPTIONS + "/sub-1/_close"), ("DELETE", self.PATH),
                                          ("DELETE", PROVIDERS + "/idp-1")])
        self.assertEqual((self.identities, self.providers), ({}, []))
        self.assertEqual(self.records(), [])

    def test_a_provider_an_agent_still_takes_its_identity_from_is_kept_with_its_record(self):
        self.made()
        aim_agents.remove([x for x in common.created() if x["kind"] == "identity-provider"])
        self.assertEqual({x["kind"] for x in self.records()}, {"subscription", "agent-application", "identity-provider"})
        self.assertIn("[aim-agents] ! Agent Identity Provider 'Company SSO' kept: an agent's identity comes from it",
                      self.output())

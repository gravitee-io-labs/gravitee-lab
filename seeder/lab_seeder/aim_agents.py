"""What an agent of the catalog needs to sign in and to call an MCP server or an API, from the keys `identity` and `access` of
seed/aim/agents/*.yaml. The card and the `metadata` of the same file are aim_catalog's, which registered the agent
before; a file with neither key is left to it.

    identity:
      clientId: desk-copilot                       # the AM application the agent signs in with
    access:
      - {studio: Customer desk, plan: Agents}      # a subscription to a plan of an MCP studio (aim/studios)
      - {mcpProxy: Helpdesk MCP, plan: Agents}     # or of an MCP proxy (aim/mcp-proxies)
      - {api: Orchid models, plan: Agents, apiKey: "${ORCHID_LLM_KEY}"}   # to a plan of an API of seed/apim/apis

    identity:
      provider: Company SSO                        # or the client of an Agent Identity Provider of the environment
      clientId: ai-assistant

The Agent Identity Providers are seed/aim/agent-identity-providers/*.yaml, each a `name` and the `issuerUrl` its tokens
carry, registered before the agents. The platform calls no provider: it takes the client id as it is given.

Three steps for each agent, each writing only what is missing:

    1. The application of API Management that acts for the agent (type AGENT). The gateway attributes the agent's
       traffic to it, and its subscriptions are the access the agent holds: pausing them is the kill switch of Agent
       Management.
    2. The identity: the AM application with that client id, in the domain of seed/am/gamma-link.yaml, attached to the
       application, whose client id becomes the identity's. A JWT plan matches a token to its subscription by that
       client id. Gamma attaches it through its link to Access Management, which am_link sets up before this module
       runs.
    3. The access: a subscription of the application to the plan of each studio, or of each API that seed/apim made (an
       LLM proxy the agent asks its model through), with the `apiKey` of the file on a plan of API keys, accepted when
       the plan asks for it. The agent's calls through that API are then its own traffic, and revoking it pauses them
       too. The step that makes the application makes its subscriptions: apim, which made the API, ran before.

The seed records the application and the subscriptions it makes, and changes nothing else. An application that acts for
the agent and was not made by it stops the seed, as does an identity of another client id attached to the application.
The AM application is seed/am's, which makes it.

On a platform where an agent gets its application with its identity (versions.RELEASES, agent-application: identity),
steps 1 and 2 are one: the AM application of that client id is linked to the agent (Agent Identity, "Link an existing
client"), which makes the application, and a removal deletes the identity, which archives the application and leaves the
AM application to seed/am. There a file that gives `access` gives an `identity` too, or the seed stops before any
change. The kill switch is the Pause of a subscription, and Re-seed resumes what is paused. An identity with a `provider`
is the client id of that provider associated with the agent (Agent Identity, "Associate OAuth client"), which makes the
application too; only that variant serves the providers.

A client id is the identity of one application of the environment, so the platform refuses an agent the client id of an
application that is still active. An agent file that takes the client id of an application of seed/apim/applications stops
the seed before any change. On the identity variant, an application that an earlier seed made with that client id, and that its files no longer
give, is deleted (archived, which closes its subscriptions) right before the agent takes the client id, and forgotten with
its subscriptions: an application that becomes an agent.

The keys need a platform that serves an agent's application in the catalog (`/catalog/agents/{id}/application`, or its
identity): versions.RELEASES says which do (agent-application). On another the seed stops before any call, with a line
that says so, and the agent reaches the gateway through an application of seed/apim/applications that carries its client
ID.

Re-seed starts the lessons over, and the last of them is the kill switch: an agent whose access was revoked is put back
in service before its subscriptions are looked at, with the platform's own restore, which resumes what revoking
paused. A subscription that exists, whatever its status, is otherwise left as it is. A subscription that a control of
seed/controls.yaml names (`subscription: {application: <agent>, api: <studio, proxy or API>, plan: <plan>}`) is paused
while the control is on and resumed while it is off, on every run: the kill switch a lesson teaches.
"""

from urllib.parse import urlsplit

from . import am, controls, versions
from .common import (SeedError, adopted, created, excerpt, files, forget, has_seed, items, load, log, making, owned, record, recorded,
                     seed_file, unmade)
from . import apim
from .gamma import CATALOG, LISTS, WORKSPACES, Gamma

SECTION = "aim-agents"
# The folders of the seed it reads: aim_catalog reads aim/agents too, for the card of each agent
FOLDERS = ("aim/agents", "aim/agent-identity-providers")
# The Gamma modules it fills: seed.py checks that the platform serves them before it changes anything
GAMMA = ("aim",)
# What it records, dependents first
ORDER = ["subscription", "agent-application", "identity-provider"]
# What the Lab UI calls each kind when it asks whether to delete them: plural, ending in an s
LABELS = {"subscription": "agent subscriptions", "agent-application": "agent applications",
          "identity-provider": "agent identity providers"}
PROVIDERS = "/catalog/agent-identity-providers"
# The statuses of a subscription that holds the access: a closed or a rejected one is none
HELD = ("PENDING", "ACCEPTED", "PAUSED")
# What the seed says on a platform that does not serve an agent's application (versions.RELEASES, agent-application): a
# release links an agent to the gateway by its client ID instead
UNSERVED = ("The agent '{name}': this platform has no application for an agent of the catalog "
            "(/catalog/agents/{{id}}/application, or its identity), which the keys identity and access of "
            "seed/aim/agents need: they work on {served}. Here, give the agent an application of "
            "seed/apim/applications whose client_id is its client ID in Access Management, and subscribe it to the "
            "plan of the studio")
# What detaching an identity answers when there is nothing to do or to reach: no identity attached (409), the agent or
# its application gone (404), Access Management out of reach (502)
DETACHED = (200, 404, 409, 502)
# What deleting a provider answers: gone already (404), or still the provider of an agent's identity (409), which keeps it
UNREGISTERED = (204, 404, 409)


def unserved(name):
    """UNSERVED for that agent, with every build or release that serves the keys, in either variant."""
    served = ", ".join(versions.where("agent-application", variant) for variant in ("served", "identity"))
    return UNSERVED.format(name=name, served=served)


# --- What the files ask ---------------------------------------------------------------------

def agent_fields(spec, where):
    """The identity and access of an agent, checked without connecting to either platform."""
    if not {"identity", "access"} & spec.keys():
        return None
    if not spec.get("entityId"):
        raise SeedError(f"{where}: entityId missing")
    if "identity" in spec:
        identity = spec["identity"]
        client_id = identity.get("clientId") if isinstance(identity, dict) else None
        if client_id in (None, ""):
            raise SeedError(f"{where}: identity needs a clientId")
        if not isinstance(client_id, str):
            raise SeedError(f"{where}: identity: the clientId is read as {type(client_id).__name__}, not as text: quote the "
                            "variable in the file, '${NAME}'")
        if not isinstance(identity.get("provider", ""), str):
            raise SeedError(f"{where}: the provider of the identity is the name of an Agent Identity Provider")
    access = spec.get("access") or []
    if not isinstance(access, list) or not all(_access(entry, where) for entry in access):
        raise SeedError(f"{where}: access is a list of {{studio, plan}}, {{mcpProxy, plan}} or {{api, plan, apiKey}}")
    return {**spec, "access": access}


def wanted():
    """The agent files that give an identity or access, checked before any call. The other files of the folder are
    aim_catalog's alone."""
    found = []
    for path in files("aim", "agents"):
        spec = agent_fields(load(path), path.name)
        if spec is not None:
            found.append(spec)
    if any("identity" in spec and not spec["identity"].get("provider") for spec in found) \
            and not seed_file("am", "gamma-link.yaml"):
        raise SeedError("An agent's identity is an application of Access Management: seed/am/gamma-link.yaml names the "
                        "domain that holds it")
    return found


def providers():
    """The Agent Identity Providers of seed/aim/agent-identity-providers, checked before any call."""
    found = []
    for path in files("aim", "agent-identity-providers"):
        spec = load(path)
        if not (isinstance(spec.get("name"), str) and spec["name"] and isinstance(spec.get("issuerUrl"), str)
                and spec["issuerUrl"]):
            raise SeedError(f"{path.name}: an Agent Identity Provider is a name and an issuerUrl")
        if any(spec["name"] == other["name"] for other in found):
            raise SeedError(f"seed/aim/agent-identity-providers: two providers are named {spec['name']}")
        found.append(spec)
    return found


def same_issuer(one, other):
    """Whether the platform holds two issuer URLs as one: it tells them apart but for a trailing / and the case of the
    scheme and the host."""
    def key(url):
        parts = urlsplit(url.rstrip("/"))
        return parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query
    return key(one) == key(other)


def taken(asked):
    """The agent of `asked` that takes the client id of an application of seed/apim/applications, and that application's
    name: the platform gives a client id to one application of the environment. None for none."""
    given = {}
    for path in files("apim", "applications"):
        spec = load(path)
        given[((spec.get("settings") or {}).get("app") or {}).get("client_id")] = spec.get("name")
    return next(((spec, given[spec["identity"]["clientId"]]) for spec in asked
                 if "identity" in spec and spec["identity"]["clientId"] in given), None)


# What an entry of `access` subscribes to: a studio and an MCP proxy are both MCP proxies of Gamma, by their mode
TARGETS = {"studio": "STUDIO", "mcpProxy": "PROXY", "api": None}


def _access(entry, where):
    """Whether an entry of `access` names a plan of a studio, of an MCP proxy, or of an API with an optional key: one of
    them."""
    if not isinstance(entry, dict):
        return False
    unknown = set(entry) - {*TARGETS, "plan", "apiKey"}
    if unknown:
        names = excerpt(", ".join(sorted(map(str, unknown))), 120)
        raise SeedError(f"{where}: access: unknown keys {names}")
    if "apiKey" in entry and not isinstance(entry["apiKey"], str):
        raise SeedError(f"{where}: access: the apiKey is read as {type(entry['apiKey']).__name__}, not as text: "
                        "quote the variable in the file, '${NAME}'")
    if not isinstance(entry.get("plan"), str) or not entry["plan"] or sum(bool(entry.get(key)) for key in TARGETS) != 1:
        return False
    return "apiKey" not in entry or bool(entry.get("api"))


# --- Access Management ----------------------------------------------------------------------

class Identities:
    """The applications of the AM domain of the playground (seed/am/gamma-link.yaml), where an agent's identity is."""

    def __init__(self):
        domain = load(seed_file("am", "gamma-link.yaml")).get("domain")
        if not domain:
            raise SeedError("seed/am/gamma-link.yaml: domain missing")
        self.access = am.AccessManagement()
        self.access.connect()
        found = self.access.find_domain(domain)
        self.domain = found.get("hrid") or found["name"]
        self.access.domain_url = f"{self.access.env_url}/domains/{found['id']}"

    def find(self, client_id):
        """The id of the application with this client id, which is the identity the catalog attaches. None for none."""
        found = self.access._find_application(client_id)
        return found["id"] if found else None


# --- The agents -----------------------------------------------------------------------------

def note(agent, name, application_id, **extra):
    """Records the application of an agent: with the identity too once it is attached, which a removal detaches."""
    record(SECTION, "agent-application", LABELS["agent-application"], name, application_id, agent=agent["id"], **extra)


class Agents:
    def __init__(self):
        self.g = Gamma()
        self.aim = self.g.aim
        self.identities = None   # connected when the first agent asks for an identity
        self.providers = {}      # name -> id of the Agent Identity Providers seen in this run

    def connect(self):
        self.g.connect(SECTION, lambda: self.aim.get("/catalog/agents", params={"perPage": 1}), "Agents")

    def apply(self, spec):
        agent = self.agent(spec)
        name = agent["definition"]["name"]
        if versions.variant("agent-application") == "identity":
            application = self.link(agent, name, spec["identity"])
        else:
            application = self.application(agent, name)
            if "identity" in spec:
                application = self.identity(agent, name, application, spec["identity"]["clientId"])
            self.restore(agent, name)
        for access in spec["access"]:
            if "api" in access:
                self.subscribe_api(name, application, access)
            else:
                self.subscribe(name, application, access)

    def agent(self, spec):
        wanted_id = f"agent.{spec['entityId']}"
        found = next((a for a in self.aim.rows("/catalog/agents", CATALOG) if a["entityId"] == wanted_id), None)
        if found is None:
            raise SeedError(f"The agent '{wanted_id}' is not in the catalog: aim_catalog registers it from the same "
                            "file")
        return found

    # --- Step 1: the application that acts for the agent ----------------------------------

    def read_application(self, agent_id):
        answer = self.aim.get(f"/catalog/agents/{agent_id}/application", expect=(200, 404))
        return answer.json() if answer.status_code == 200 else None

    def application(self, agent, name):
        """The application of the agent, made when there is none. One that exists was made by the seed or it stops it:
        the subscriptions it will hold and the identity it presents are not the seed's to take over."""
        found = self.read_application(agent["id"])
        if found is None:
            with making(SECTION, "agent-application", LABELS["agent-application"], name, missing=True, agent=agent["id"]):
                answer = self.aim.post(f"/catalog/agents/{agent['id']}/application", json={}, expect=(200, 201, 404, 409))
                if answer.status_code not in (404, 409):
                    made = answer.json()
                    note(agent, name, made["applicationId"])
                    log(SECTION, f"✓ Agent application created: {name}")
                    return made
                unmade(SECTION, "agent-application", name)
            if answer.status_code == 404:   # the agent is in the catalog, so the route is what the platform lacks
                raise SeedError(unserved(name))
            found = self.read_application(agent["id"])   # one appeared since the first look
            if found is None:
                raise SeedError(f"The application of the agent '{name}': HTTP 409 {excerpt(answer.text)}")
        if not recorded(SECTION, "agent-application", found["applicationId"]) and \
                not adopted(SECTION, "agent-application", name, found["applicationId"], agent=agent["id"]):
            raise SeedError(f"An application already acts for the agent '{name}' and was not created by this "
                            "playground: delete it, the seed leaves it alone")
        log(SECTION, f"Agent application exists: {name}")
        return found

    # --- Step 2: the identity -------------------------------------------------------------

    def identity_of(self, client_id):
        """The id of the AM application of that client id, which the agent takes as its identity."""
        if self.identities is None:
            self.identities = Identities()
        identity_id = self.identities.find(client_id)
        if identity_id is None:
            raise SeedError(f"No application of the AM domain '{self.identities.domain}' has the client id "
                            f"'{client_id}': seed/am/applications makes it before the agent takes it as its identity")
        return identity_id

    def identity(self, agent, name, application, client_id):
        """Attaches the AM application of that client id. An application that presents it already is left as it is."""
        identity_id = self.identity_of(client_id)
        presented = application.get("identityId")
        if presented == identity_id:
            log(SECTION, f"  Identity attached: {client_id}")
            return application
        if presented:
            raise SeedError(f"The application of the agent '{name}' presents another identity than the client id "
                            f"'{client_id}': detach it in Agent Identity, the seed leaves it alone")
        attached = self.aim.put(f"/catalog/agents/{agent['id']}/application/identity",
                                json={"identityId": identity_id}).json()
        note(agent, name, application["applicationId"], identity=identity_id)
        log(SECTION, f"  ✓ Identity attached: {client_id}")
        return {**application, **attached}

    def link(self, agent, name, identity):
        """The identity variant: links the AM application of the client id to the agent, or associates the client id of
        an Agent Identity Provider with it, which makes its application. An identity that exists is the seed's, or it
        stops it."""
        client_id, provider = identity["clientId"], identity.get("provider")
        path = f"/catalog/agents/{agent['id']}/identity"
        if provider:
            provider_id = self.provider_id(provider, name)
            route, body, said = path, {"providerId": provider_id, "clientId": client_id}, \
                f"{name} is the client {client_id} of {provider}"
        else:
            provider_id = None
            route, body, said = f"{path}/access-management/_link", {"identityId": self.identity_of(client_id)}, \
                f"{name} signs in as {client_id}"
        answer = self.aim.get(path, expect=(200, 204))
        found = answer.json() if answer.status_code == 200 else None
        if found is None:
            self.release(client_id, name)
            # The note carries what a removal reads, so that the application of a link whose answer is lost is adopted
            # as linked
            with making(SECTION, "agent-application", LABELS["agent-application"], name, missing=True,
                        agent=agent["id"], linked=True):
                found = self.aim.post(route, json=body).json()
                note(agent, name, found["application"]["id"], linked=True)
            log(SECTION, f"✓ Identity linked: {said}")
        else:
            application = found["application"]["id"]
            if found.get("clientId") != client_id or (found.get("provider") or {}).get("id") != provider_id:
                raise SeedError(f"The agent '{name}' has another identity than the client id '{client_id}'"
                                + (f" of {provider}" if provider else "") + ": delete it in Agent Identity, the seed "
                                "leaves it alone")
            if not recorded(SECTION, "agent-application", application) and \
                    not adopted(SECTION, "agent-application", name, application, agent=agent["id"], linked=True):
                raise SeedError(f"The agent '{name}' has an identity this playground did not give it: delete it in "
                                "Agent Identity, the seed leaves it alone")
            log(SECTION, f"Identity linked: {said}")
        return {"applicationId": found["application"]["id"], "linked": True}

    def release(self, client_id, agent_name):
        """Deletes the active application of API Management that an earlier seed made with this client id, which its files
        no longer give (check() stops on one they give), and forgets it with its subscriptions: the platform gives a
        client id to one application of the environment, and deleting one archives it, which closes its subscriptions."""
        for x in [x for x in created() if (x["product"], x["kind"]) == (apim.SECTION, "application") and not x.get("env")]:
            answer = self.g.v1.get(f"/applications/{x['id']}", expect=(200, 404))
            found = answer.json() if answer.status_code == 200 else {}
            if found.get("status") != "ACTIVE" or ((found.get("settings") or {}).get("app") or {}).get("client_id") != client_id:
                continue
            # Every status that archiving ends, on APIM's largest page: the route lists accepted ones alone by default
            held = {s["id"] for s in items(self.g.v1.get(f"/applications/{x['id']}/subscriptions",
                                                         params={"status": ",".join(HELD), "size": 200}).json())}
            self.g.v1.delete(f"/applications/{x['id']}")
            forget(x, *[r for r in created() if r["kind"] == "subscription" and r["id"] in held])
            log(SECTION, f"✓ Application deleted: {x['name']}, whose client id {client_id} the agent '{agent_name}' takes")

    # --- The Agent Identity Providers ----------------------------------------------------

    def registered(self, name):
        """The provider of the environment with that name, None for none."""
        found = [p for p in self.aim.rows(PROVIDERS, CATALOG) if p.get("name") == name]
        if len(found) > 1:
            raise SeedError(f"{len(found)} Agent Identity Providers are named '{name}': the seed cannot tell which one")
        return found[0] if found else None

    def provider(self, spec):
        """Registers the provider, or brings the issuer of the one it registered to the file's. The platform holds one
        provider per issuer: a file that renames the one it registered renames it."""
        name, issuer = spec["name"], spec["issuerUrl"]
        found = self.registered(name)
        renamed = found is None and next((p for p in self.aim.rows(PROVIDERS, CATALOG) if recorded(
            SECTION, "identity-provider", p["id"]) and same_issuer(p.get("issuerUrl") or "", issuer)), None)
        if renamed:
            old = [x for x in created() if x["kind"] == "identity-provider" and x["id"] == renamed["id"]]
            was = renamed.get("name")
            found = self.aim.put(f"{PROVIDERS}/{renamed['id']}", json={"name": name, "issuerUrl": issuer}).json()
            record(SECTION, "identity-provider", LABELS["identity-provider"], name, found["id"])
            forget(*[x for x in old if x["name"] != name])
            log(SECTION, f"✓ Agent Identity Provider renamed: {was} → {name}")
        elif found is None:
            with making(SECTION, "identity-provider", LABELS["identity-provider"], name, missing=True):
                found = self.aim.post(PROVIDERS, json={"name": name, "issuerUrl": issuer}).json()
                record(SECTION, "identity-provider", LABELS["identity-provider"], name, found["id"])
            log(SECTION, f"✓ Agent Identity Provider registered: {name} ({issuer})")
        elif not recorded(SECTION, "identity-provider", found["id"]) and \
                not adopted(SECTION, "identity-provider", name, found["id"]):
            raise SeedError(f"An Agent Identity Provider named '{name}' was not registered by this playground: delete it, "
                            "the seed leaves it alone")
        elif found.get("issuerUrl") != issuer:
            found = self.aim.put(f"{PROVIDERS}/{found['id']}", json={"name": name, "issuerUrl": issuer}).json()
            log(SECTION, f"✓ Agent Identity Provider updated: {name} ({issuer})")
        else:
            log(SECTION, f"Agent Identity Provider exists: {name}")
        self.providers[name] = found["id"]

    def provider_id(self, name, agent_name):
        if name not in self.providers:
            found = self.registered(name)
            if found is None:
                raise SeedError(f"The agent '{agent_name}': no Agent Identity Provider is named '{name}': "
                                "seed/aim/agent-identity-providers registers it")
            self.providers[name] = found["id"]
        return self.providers[name]

    # --- Step 3: the access ---------------------------------------------------------------

    def paused_as_mode_says(self, api_id, sub, found, label, application):
        """Pauses the subscription while its controls are on, and resumes it while they are off, with the routes the
        Console calls, as apim does. On the identity variant, one no control names that someone paused (the kill switch
        of a lesson) is resumed, as Re-seed starts the lessons over. Only one the seed made is changed."""
        route = controls.align_subscription(sub.get("status"), found)
        if not found and application.get("linked") and sub.get("status") == "PAUSED":
            route = "_resume"
        state = "on" if controls.protected() else "off"
        if found and not route:
            log(SECTION, f"  Controls of {label} are {state}: {controls.named(found)}")
        if not route:
            return
        if not recorded(SECTION, "subscription", sub["id"]):
            log(SECTION, f"! Subscription {label} is not one the seed made: "
                         + (f"control {controls.named(found)} leaves it as it is" if found else "it is left as it is"))
            return
        self.g.v2.post(f"/apis/{api_id}/subscriptions/{sub['id']}/{route}", what=f"Subscription {label}")
        controls.touched()
        if found:
            log(SECTION, f"  ✓ Controls of {label} put back, {state}: {controls.named(found)} "
                         f"(subscription {'paused' if route == '_pause' else 'resumed'})")
        else:
            log(SECTION, f"  ✓ Subscription resumed: {label}")

    def restore(self, agent, name):
        """Puts an agent whose access was revoked back in service. Revoking marks the agent inactive and pauses the
        subscriptions of its application, and restoring undoes both. It is asked only for an agent the catalog says is
        inactive, and only after the application was found to be the seed's."""
        if self.aim.get(f"/catalog/agents/{agent['id']}/access").json().get("state") != "INACTIVE":
            return
        outcomes = self.aim.post(f"/catalog/agents/{agent['id']}/access/_restore").json().get("outcomes") or []
        failed = [o.get("error") or o.get("target") for o in outcomes if not o.get("succeeded")]
        if failed:
            raise SeedError(f"The access of the agent '{name}' could not be restored: {excerpt(failed[0], 200)}")
        log(SECTION, f"  ✓ Access restored: {name}")

    def mcp(self, access):
        """The studio or the MCP proxy an entry of `access` names, with what the messages call it."""
        key = "studio" if access.get("studio") else "mcpProxy"
        name, what, folder = access[key], "MCP studio" if key == "studio" else "MCP proxy", \
            "aim/studios" if key == "studio" else "aim/mcp-proxies"
        found = [p for p in self.aim.rows("/mcp-proxies", WORKSPACES)
                 if p.get("mode") == TARGETS[key] and p["name"] == name]
        if not found:
            raise SeedError(f"The {what} '{name}' is not there: {folder} makes it before the agent subscribes")
        if len(found) > 1:
            raise SeedError(f"{len(found)} {what}s are named '{name}': the agent cannot tell which one to subscribe to")
        return found[0], what

    def plan(self, proxy, what, name):
        plans = items(self.aim.get(f"/mcp-proxies/{proxy['id']}/plans").json())
        found = next((p for p in plans if p["name"] == name and p.get("status") == "PUBLISHED"), None)
        if found is None:
            raise SeedError(f"The {what} '{proxy['name']}' has no published plan '{name}'")
        return found

    def subscribe(self, agent_name, application, access):
        """Subscribes the application to the plan of the studio or the MCP proxy unless it holds a subscription to it.
        One the seed made and left pending, because the plan asks for a person to accept it, is accepted."""
        studio, what = self.mcp(access)
        plan = self.plan(studio, what, access["plan"])
        label = f"{agent_name} → {studio['name']} ({plan['name']})"
        found = controls.of("subscription", label)
        path, app = f"/mcp-proxies/{studio['id']}/subscriptions", application["applicationId"]
        # A subscription names the plan by the id of the APIM plan behind the studio's
        plan_ids = {i for i in (plan["id"], plan.get("apimPlanId")) if i}
        held = [s for s in self.aim.rows(path, WORKSPACES, applicationId=app)
                if s["applicationId"] == app and s["planId"] in plan_ids and s["status"] in HELD]
        if held:
            if not recorded(SECTION, "subscription", held[0]["id"]):   # one an earlier seed made and lost the answer of, if any
                adopted(SECTION, "subscription", label, held[0]["id"], api=studio["id"], application=app)
            if held[0]["status"] == "PENDING" and recorded(SECTION, "subscription", held[0]["id"]):
                self.aim.post(f"{path}/{held[0]['id']}/_accept", json={})
                log(SECTION, f"  ✓ Subscription accepted: {label}")
                held[0]["status"] = "ACCEPTED"
            else:
                log(SECTION, f"  Subscription exists: {label}")
            self.paused_as_mode_says(studio["id"], held[0], found, label, application)
            return
        with making(SECTION, "subscription", LABELS["subscription"], label, missing=True, api=studio["id"], application=app):
            made = self.aim.post(path, json={"applicationId": app, "planId": plan["id"]}).json()
            record(SECTION, "subscription", LABELS["subscription"], label, made["id"], api=studio["id"], application=app)
        if made.get("status") == "PENDING":
            self.aim.post(f"{path}/{made['id']}/_accept", json={})
        log(SECTION, f"  ✓ Subscribed: {label}")
        self.paused_as_mode_says(studio["id"], {**made, "status": "ACCEPTED"}, found, label, application)

    def subscribe_api(self, agent_name, application, access):
        """Subscribes the application to the plan of an API that seed/apim made, with the key of the file on a plan of
        API keys, unless it holds a subscription to it. One the seed made and left pending is accepted."""
        made = apim.made_under(access["api"])
        if made is None:
            raise SeedError(f"The API '{access['api']}' was not made by this playground: seed/apim/apis makes it before the "
                            "agent subscribes")
        api_id, key = made["id"], access.get("apiKey")
        plans = [p for p in self.g.v2.rows(f"/apis/{api_id}/plans", LISTS) if p.get("status") == "PUBLISHED"]
        plan = next((p for p in plans if p["name"] == access["plan"]), None)
        if plan is None:
            raise SeedError(f"The API '{access['api']}' has no published plan '{access['plan']}'")
        kind = (plan.get("security") or {}).get("type")
        if kind == "KEY_LESS":
            raise SeedError(f"The API '{access['api']}': the plan {plan['name']} is keyless, which takes no subscription")
        if key and kind != "API_KEY":
            raise SeedError(f"The API '{access['api']}': the access of {agent_name} has an apiKey, which needs a plan of API "
                            f"keys, and {plan['name']} is {kind}")
        label = f"{agent_name} → {access['api']} ({plan['name']})"
        found = controls.of("subscription", label)
        app = application["applicationId"]
        held = apim.held_subscription(self.g.v2, "", api_id, app, plan["id"])
        if held:
            if not recorded(SECTION, "subscription", held["id"]):   # one an earlier seed made and lost the answer of, if any
                adopted(SECTION, "subscription", label, held["id"], api=api_id, application=app, via=apim.SECTION)
            if held.get("status") == "PENDING" and recorded(SECTION, "subscription", held["id"]):
                apim.accept(self.g.v2, "", api_id, held["id"], key)
                log(SECTION, f"  ✓ Subscription accepted: {label}")
                held["status"] = "ACCEPTED"
            else:
                log(SECTION, f"  Subscription exists: {label}")
            self.paused_as_mode_says(api_id, held, found, label, application)
            return
        with making(SECTION, "subscription", LABELS["subscription"], label, missing=True, api=api_id, application=app,
                    via=apim.SECTION):
            subscription = apim.subscribe(self.g.v2, "", api_id, app, plan["id"], key)
            record(SECTION, "subscription", LABELS["subscription"], label, subscription["id"], api=api_id, application=app,
                   via=apim.SECTION)
        if subscription.get("status") == "PENDING":
            apim.accept(self.g.v2, "", api_id, subscription["id"], key)
        log(SECTION, f"  ✓ Subscribed: {label}")
        self.paused_as_mode_says(api_id, {**subscription, "status": "ACCEPTED"}, found, label, application)

    # --- Removal --------------------------------------------------------------------------

    def detach(self, x, records):
        """Detaches the identity that the record `x` of an application says the seed attached, when the AM application
        is one that seed/am made: the platform deletes the identity it detaches, which no module but seed/am may
        delete. An identity that existed before stays attached to an application that is deleted next, which ends the
        link too."""
        identity = x.get("identity")
        made = any((r["product"], r["kind"], r["id"]) == (am.SECTION, "agent", identity) for r in records)
        if not (identity and made):
            return
        answer = self.aim.call("DELETE", f"/catalog/agents/{x['agent']}/application/identity", expect=DETACHED)
        if answer.status_code == 502:
            log(SECTION, f"! Access Management did not answer: the identity of '{x['name']}' stays attached until its "
                         "application is deleted")
        elif answer.status_code == 200 and answer.json().get("result") == "PARTIAL":
            log(SECTION, f"! The identity of '{x['name']}' is detached and stays in Access Management: "
                         f"{excerpt(answer.json().get('error', ''), 200)}")


def check():
    """An agent file that gives an identity or access, on a platform with no application for an agent; a provider, on a
    platform that does not associate one's client id; a client id that an application of seed/apim/applications gives."""
    if not has_seed(*FOLDERS):
        return
    asked, registry = wanted(), providers()
    chosen = versions.variant("agent-application") if asked or registry else None
    if chosen == "absent" and asked:
        raise SeedError(unserved(asked[0].get("name") or asked[0]["entityId"]))
    if chosen not in (None, "identity") and (registry or any((s.get("identity") or {}).get("provider") for s in asked)):
        raise SeedError("An Agent Identity Provider (seed/aim/agent-identity-providers, the provider of an identity) is "
                        f"served on {versions.where('agent-application', 'identity')}: not on this platform")
    clash = taken(asked)
    if clash:
        raise SeedError(f"The agent '{clash[0]['entityId']}' takes the client id {clash[0]['identity']['clientId']}, which "
                        f"the application {clash[1]} of seed/apim/applications gives: a client id is the identity of one "
                        "application, so remove it from that file")
    lacking = [spec["entityId"] for spec in asked if chosen == "identity" and "identity" not in spec]
    if lacking:
        raise SeedError(f"The agent '{lacking[0]}': on this platform an agent gets its application with its identity, "
                        "so a file that gives access gives an identity too")


def seed():
    if not has_seed(*FOLDERS):
        return   # before any setting is read or any connection made: a playground that does not seed this is untouched
    registry, asked = providers(), wanted()
    if not (registry or asked):
        return   # the agents of the folder are aim_catalog's alone
    agents = Agents()
    agents.connect()
    for spec in registry:
        agents.provider(spec)
    for spec in asked:
        agents.apply(spec)


def remove(records):
    """Closes the subscriptions the seed made, then detaches the identity it attached when it can, then deletes the
    application: deleting it is what ends the link to an identity that stays. On the identity variant (a record
    `linked`) it deletes the identity, which archives the application, and deletes no application itself. Then the Agent
    Identity Providers it registered: one that an agent's identity still comes from is kept, with its record. What is
    gone is no error."""
    mine = owned(records, SECTION, ORDER)
    if not mine:
        return
    agents = Agents()
    agents.connect()
    for x in mine:
        if x["kind"] == "subscription":
            if x.get("via") == apim.SECTION:   # to an API of seed/apim, closed where it was made
                agents.g.v2.post(f"/apis/{x['api']}/subscriptions/{x['id']}/_close", expect=apim.ENDED, idempotent=True)
            else:
                agents.aim.post(f"/mcp-proxies/{x['api']}/subscriptions/{x['id']}/_close", expect=apim.ENDED, idempotent=True)
            forget(x)
            log(SECTION, f"✓ Closed subscription '{x['name']}'")
        elif x["kind"] == "identity-provider":
            if agents.aim.call("DELETE", f"{PROVIDERS}/{x['id']}", expect=UNREGISTERED).status_code == 409:
                log(SECTION, f"! Agent Identity Provider '{x['name']}' kept: an agent's identity comes from it")
                continue
            forget(x)
            log(SECTION, f"✓ Deleted Agent Identity Provider '{x['name']}'")
        else:
            if x.get("linked"):   # the identity variant: deleting the identity archives the application, the AM one stays
                agents.aim.delete(f"/catalog/agents/{x['agent']}/identity")
            else:
                agents.detach(x, records)
                agents.g.v1.delete(f"/applications/{x['id']}")
            forget(x)
            log(SECTION, f"✓ Deleted agent application '{x['name']}'")

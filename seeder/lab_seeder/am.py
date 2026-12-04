"""Access Management: one security domain and what it holds, from seed/am/.

    seed/am/domain.yaml                 name, description, settings (sent as is to PATCH /domains/{id}),
                                        scopes ({key, name, description}: what a person is asked to allow, made before
                                        the applications that name them), users, groups, authorizationEngines
    seed/am/applications/*.yaml         one application each (OAuth settings, redirect URIs, scopes, claims, and
                                        `skipConsent: true` for a first-party app, whose sign-in then has no consent page);
                                        `type: AGENT` with a `kind` is an agent, the ones Agent Identity lists
    seed/am/protected-resources/*.yaml  MCP servers and their tools

Everything is found by name or client ID before being created, so re-running is safe, and what already says what the
file says is not saved again: AM reloads a domain or an application on every save. A user with `additionalInformation`
(what the tokens carry) is found first and kept as the file says, next to the fields AM adds at the first sign-in.
An authorization engine marked `optional: true` only warns when it fails (a feature the license does not include).
An application is given the response types of the flows it is granted (`authorization_code`, `implicit`), unless its
file names them, and they are compared as a set: AM keeps them in an order of its own.

With AM_GATEWAY_URL set, the seed ends once the gateway serves the domain and signs in each application that has a
`clientSecret`, so that a service that starts after it and signs in at once finds them there.

An agent keeps what its kind gives it (grant types, response types, validities): the file adds its `scopes` (the ones it
may ask a person for; `scopes: []` takes away any it holds), its claims and its redirect URIs. A hosted or autonomous
agent starts with a key pair to sign in with: `oauth.tokenEndpointAuthMethod: private_key_jwt` with `oauth.jwksUri`
(where AM fetches the agent's public keys) or `oauth.jwks` (the keys themselves) registers it, as Gamma's Agent
Identity does in JWKS mode. When the file gives it a `clientSecret` and no method, it signs in with that secret. The
secret is the file's: it is never generated, read back or logged. An application that signs in with a key is not
signed in at the end of the seed: only its own key can.
"""

import json
import os

from .common import (REFUSED, Api, SeedError, adopted, contains, files, forget, items, load, log, making, owned, record, recorded,
                     seed_file, setting, wait_until)

SECTION = "am"
# What it records, dependents first
ORDER = ["authorization-engine", "protected-resource", "agent", "application", "group", "user", "scope", "domain"]
# Where each kind lives under its domain; the domain itself lives under the environment
PATHS = {"authorization-engine": "authorization-engines", "protected-resource": "protected-resources",
         "agent": "applications", "application": "applications", "group": "groups", "user": "users", "scope": "scopes"}
# AM keeps a person's approval of a scope for this long, so that signing in again soon asks nothing more
SCOPE_APPROVAL_SECONDS = 300
# The kinds of agent that AM starts with `private_key_jwt`; a file that gives one a secret has it sign in with it
KEYED_KINDS = ("HOSTED_DELEGATED", "AUTONOMOUS")
SCOPES_PER_PAGE = 50   # AM answers no more, whatever the request asks
# The fields of a user that AM's update sets from its body, besides the profile
USER_FIELDS = ("email", "firstName", "lastName", "displayName", "externalId", "client", "enabled", "preferredLanguage",
               "forceResetPassword")
# The response types of each flow that has them, all of which AM gives a web, browser or native application granted the
# flow with none of them. On every save AM takes from such an application the response types of a flow it is not
# granted, then grants any application the flow of a response type it holds, and takes away a flow it holds none of
FLOWS = {"authorization_code": ["code", "code id_token token", "code id_token", "code token"],
         "implicit": ["token", "id_token", "id_token token"]}


def same_scopes(actual, wanted):
    """Whether the scopes of an application are those the file lists, whatever order AM keeps them in."""
    held = {entry.get("scope"): entry for entry in actual or [] if isinstance(entry, dict)}
    return len(held) == len(wanted) and all(w["scope"] in held and contains(held[w["scope"]], w) for w in wanted)


def scope_settings(scopes):
    """The scopes an application may ask for, as AM keeps them."""
    return [{"scope": scope, "defaultScope": False, "scopeApproval": SCOPE_APPROVAL_SECONDS}
            for scope in dict.fromkeys(scopes)]


def holds(key, actual, wanted):
    """Whether the OAuth setting `key` of an application already says what the file says. AM keeps the response types of
    a web, browser or native application as a set, in an order of its own."""
    if key == "scopeSettings":
        return same_scopes(actual, wanted)
    if key == "responseTypes":
        return isinstance(actual, list) and set(actual) == set(wanted)
    return contains(actual, wanted)


class AmApi(Api):
    """The AM management API. A token from a login lasts about a minute, so a request it refuses is sent again after
    logging in once more."""

    def __init__(self, base_url, section):
        super().__init__(base_url, section)
        self.credentials = None   # none with a token (AM_TOKEN): there is nothing to log in with

    def login(self):
        r = self.post("/management/auth/token", auth=self.credentials, headers={"Content-Type": None}, idempotent=True)
        self.session.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    def send(self, method, path, **kwargs):
        answer = super().send(method, path, **kwargs)
        if answer.status_code == 401 and self.credentials and "auth" not in kwargs:
            self.login()
            answer = super().send(method, path, **kwargs)
        return answer


class AccessManagement:
    def __init__(self):
        self.api = AmApi(setting("AM_MANAGEMENT_URL"), SECTION)
        self.org, self.env = setting("AM_ORG", "DEFAULT"), setting("AM_ENV", "DEFAULT")
        self.org_url = f"/management/organizations/{self.org}"
        self.env_url = f"{self.org_url}/environments/{self.env}"
        self.domain_id = self.domain_url = None

    # --- Connection -----------------------------------------------------------------------

    def connect(self):
        token = os.getenv("AM_TOKEN")
        if token:
            self.api.session.headers["Authorization"] = f"Bearer {token}"
            wait_until(SECTION, "Access Management", lambda: self.api.get(f"{self.env_url}/domains"), final=REFUSED)
            return
        self.api.credentials = (setting("AM_USERNAME"), setting("AM_PASSWORD"))
        wait_until(SECTION, "Access Management", self.api.login, final=REFUSED)

    # --- Domain ---------------------------------------------------------------------------

    def domains(self):
        return items(self.api.get(f"{self.env_url}/domains", params={"size": 200}).json())

    def find_domain(self, name):
        """The domain with this name or hrid, which the calls that follow then work in: a domain that is not there is an
        error."""
        found = next((d for d in self.domains() if name in (d["name"], d.get("hrid"))), None)
        if not found:
            raise SeedError(f"AM domain '{name}' not found")
        self.select(found["id"])
        return found

    def select(self, domain_id):
        """The domain the calls that follow work in."""
        self.domain_id = domain_id
        self.domain_url = f"{self.env_url}/domains/{domain_id}"

    def domain(self, spec):
        name = spec["name"]
        found = next((d for d in self.domains() if d["name"] == name), None)
        if found:
            domain_id = found["id"]
            adopted(SECTION, "domain", name, domain_id)
            log(SECTION, f"Domain '{name}' exists")
        else:
            with making(SECTION, "domain", "domains", name, missing=True):
                domain_id = self.api.post(f"{self.env_url}/domains", json={
                    "name": name, "description": spec.get("description", ""), "dataPlaneId": spec.get("dataPlaneId", "default"),
                }).json()["id"]
                record(SECTION, "domain", "domains", name, domain_id)
            log(SECTION, f"✓ Domain '{name}' created")
        self.select(domain_id)
        body = {"enabled": True, **spec.get("settings", {})}
        if contains(self.api.get(self.domain_url).json(), body):
            log(SECTION, "  Settings as the file says")
            return
        self.api.patch(self.domain_url, json=body)
        log(SECTION, "  ✓ Enabled and configured")

    # --- Scopes ---------------------------------------------------------------------------

    def _scopes(self):
        """Every scope of the domain: AM answers its list by pages, of SCOPES_PER_PAGE at most."""
        found, page = [], 0
        while True:
            body = self.api.get(f"{self.domain_url}/scopes", params={"page": page, "size": SCOPES_PER_PAGE}).json()
            rows = items(body)
            found += rows
            total = body.get("totalCount") if isinstance(body, dict) else None
            if not rows or (len(found) >= total if total is not None else len(rows) < SCOPES_PER_PAGE):
                return found
            page += 1

    def scopes(self, wanted):
        """The scopes of the file, made in the domain when it lacks them: an application can only name a scope that
        exists. One that is there is left as it is, unless the seed made it, which then follows the file."""
        if not wanted:
            return
        url = f"{self.domain_url}/scopes"
        held = {scope["key"]: scope for scope in self._scopes()}
        made = changed = 0
        for spec in wanted:
            spec = {"key": spec} if isinstance(spec, str) else spec
            if not spec.get("key"):
                raise SeedError("seed/am/domain.yaml: a scope needs a key")
            if any(char.isspace() for char in str(spec["key"])):   # AM would keep it with `_` and not find it again
                raise SeedError(f"seed/am/domain.yaml: the scope '{spec['key']}' holds a space, which a scope key cannot")
            key, current = spec["key"], held.get(spec["key"])
            said = {"name": spec.get("name", key), "description": spec.get("description", spec.get("name", key))}
            if not current:
                with making(SECTION, "scope", "scopes", key, missing=True, domain=self.domain_id):
                    held[key] = self.api.post(url, json={"key": key, **said}).json()
                    record(SECTION, "scope", "scopes", key, held[key]["id"], domain=self.domain_id)
                made += 1
            elif (recorded(SECTION, "scope", current["id"]) or adopted(SECTION, "scope", key, current["id"], domain=self.domain_id)) \
                    and not contains(current, said):
                self.api.patch(f"{url}/{current['id']}", json=said)
                changed += 1
        done = ([f"{made} created"] if made else []) + ([f"{changed} put back"] if changed else [])
        log(SECTION, f"✓ Scopes: {', '.join(done)}" if done else f"{len(wanted)} scopes as the file says")

    # --- Applications ---------------------------------------------------------------------

    def application(self, spec):
        name, client_id = spec["name"], spec["clientId"]
        found = self.find_application(client_id)
        kind, label = ("agent", "AM agents") if spec.get("type") == "AGENT" else ("application", "applications")
        if found:
            app_id = found["id"]
            adopted(SECTION, kind, name, app_id, domain=self.domain_id)
            log(SECTION, f"Application '{name}' exists")
        else:
            payload = {k: spec[k] for k in ("name", "type", "kind", "clientId", "clientSecret", "redirectUris", "description", "agentCardUrl") if k in spec}
            payload.setdefault("type", "BROWSER")
            with making(SECTION, kind, label, name, missing=True, domain=self.domain_id):
                app_id = self.api.post(f"{self.domain_url}/applications", json=payload).json()["id"]
                record(SECTION, kind, label, name, app_id, domain=self.domain_id)
            log(SECTION, f"✓ Application '{name}' created")
            # What AM made of it, which the file is compared with: a kind of agent brings settings of its own
            found = self.api.get(f"{self.domain_url}/applications/{app_id}").json()
        current, patched, settings = found, False, {}
        wanted = self._oauth(spec) if spec.get("oauth") or spec.get("kind") else {}
        if wanted:
            held = (current.get("settings") or {}).get("oauth") or {}
            if spec.get("kind"):
                # An agent is saved only where it differs: what its kind gives it is not the file's to say
                wanted = {key: value for key, value in wanted.items() if not holds(key, held.get(key), value)}
            elif all(holds(key, held.get(key), value) for key, value in wanted.items()):
                wanted = {}
            if wanted:
                settings["oauth"] = wanted
        if "skipConsent" in spec:
            advanced = {"skipConsent": spec["skipConsent"]}
            if not contains((current.get("settings") or {}).get("advanced"), advanced):
                settings["advanced"] = advanced
        if settings:
            self.api.patch(f"{self.domain_url}/applications/{app_id}", json={"settings": settings})
            patched = True
        # Users of the domain sign in with its default identity provider
        system = next((i for i in self.api.get(f"{self.domain_url}/identities").json() if i.get("system")), None)
        if system:
            providers = [{"identity": system["id"], "selectionRule": "", "priority": 0}]
            if not contains(current.get("identityProviders"), providers):
                self.api.patch(f"{self.domain_url}/applications/{app_id}", json={"identityProviders": providers})
                patched = True
        log(SECTION, "  ✓ OAuth settings and identity provider" if patched else "  OAuth settings and identity provider as the file says")

    def find_application(self, client_id):
        for app in items(self.api.get(f"{self.domain_url}/applications", params={"q": client_id, "size": 200}).json()):
            detail = self.api.get(f"{self.domain_url}/applications/{app['id']}").json()
            if detail.get("settings", {}).get("oauth", {}).get("clientId") == client_id:
                return detail
        return None

    @staticmethod
    def _oauth(spec):
        """The friendly `oauth` block of an application file, as the AM API expects it."""
        oauth = spec.get("oauth") or {}
        validity = oauth.get("tokenValidity", {})
        claims = [{"tokenType": c.get("tokenType", "access_token"), "claimName": c["claimName"], "claimValue": c["claimValue"]}
                  for c in oauth.get("tokenCustomClaims", [])]
        # Where the application's public keys are, for `private_key_jwt`: the address AM fetches them from, or the keys
        keys = {key: oauth[key] for key in ("jwksUri", "jwks") if oauth.get(key)}
        if spec.get("kind"):
            # An agent keeps what its kind gives it (grant types, response types, validity): the file adds what it may
            # ask a person for, what its tokens say, where it is sent back to and how it proves who it is
            settings = {}
            if spec.get("oauth"):
                settings["tokenCustomClaims"] = claims
            if spec.get("scopes") is not None:
                settings["scopeSettings"] = scope_settings(spec["scopes"])
            if spec.get("redirectUris") and spec["kind"] != "AUTONOMOUS":   # it has no one to send back
                settings["redirectUris"] = spec["redirectUris"]
            method = oauth.get("tokenEndpointAuthMethod")
            if not method and spec.get("clientSecret") and spec["kind"] in KEYED_KINDS:
                method = "client_secret_basic"
            if method:
                settings["tokenEndpointAuthMethod"] = method
            return {**settings, **keys}
        grants = oauth.get("grantTypes") or []
        # Those of the flows it is granted, none for the password or client credentials grant alone: AM would take away
        # those of a flow it is not granted, or grant that flow, on every save
        granted = [response for grant, responses in FLOWS.items() if grant in grants for response in responses]
        settings = {
            "grantTypes": grants,
            "responseTypes": oauth.get("responseTypes") or granted,
            "redirectUris": spec.get("redirectUris", []),
            "tokenEndpointAuthMethod": oauth.get("tokenEndpointAuthMethod", "client_secret_basic"),
            "forcePKCE": oauth.get("pkce", False),
            "forceS256CodeChallengeMethod": oauth.get("pkce", False),
            "accessTokenValiditySeconds": validity.get("accessToken", 7200),
            "refreshTokenValiditySeconds": validity.get("refreshToken", 14400),
            "idTokenValiditySeconds": validity.get("idToken", 14400),
            "scopeSettings": scope_settings(spec.get("scopes", [])),
            "tokenCustomClaims": claims,
            **keys,
        }
        if oauth.get("tokenExchange"):
            settings["tokenExchangeOAuthSettings"] = {"inherited": oauth["tokenExchange"].get("inherited", True),
                                                      "scopeHandling": oauth["tokenExchange"].get("scopeHandling", "downscoping")}
        return settings

    # --- Users ----------------------------------------------------------------------------

    def user(self, spec):
        """A user, created when missing, then its profile (`additionalInformation`, which the tokens carry) made to hold what the
        file says. AM adds fields of its own to it at the first sign-in, which are kept."""
        username, profile = spec["username"], spec.get("additionalInformation")
        user = self._find_user(username)
        if user:
            adopted(SECTION, "user", username, user["id"], domain=self.domain_id)
            log(SECTION, f"User exists: {username}")
        else:
            body = {k: v for k, v in spec.items() if k != "additionalInformation"}
            with making(SECTION, "user", "users", username, missing=True, domain=self.domain_id):
                user = self.api.post(f"{self.domain_url}/users", json={
                    "forceResetPassword": False, "preRegistration": False, **body}).json()
                record(SECTION, "user", "users", username, user["id"], domain=self.domain_id)
            log(SECTION, f"✓ User created: {username}")
        if profile is None:
            return
        live = self.api.get(f"{self.domain_url}/users/{user['id']}").json()
        current = live.get("additionalInformation") or {}
        if not contains(current, profile):
            # AM's PUT replaces the user (a field left out is cleared, `enabled` turns true): what it holds is sent back,
            # with what the file says on top
            body = {k: spec.get(k, live.get(k)) for k in USER_FIELDS}
            self.api.put(f"{self.domain_url}/users/{user['id']}",
                         json={**body, "additionalInformation": {**current, **profile}})
            log(SECTION, f"  ✓ Profile of {username}")

    def _find_user(self, username):
        users = items(self.api.get(f"{self.domain_url}/users", params={"q": username, "size": 50}).json())
        return next((u for u in users if u["username"] == username), None)

    # --- Groups ---------------------------------------------------------------------------

    def group(self, spec):
        name, url = spec["name"], f"{self.domain_url}/groups"
        found = next((g for g in items(self.api.get(url, params={"size": 200}).json()) if g["name"] == name), None)
        if found:
            group = self.api.get(f"{url}/{found['id']}").json()
            adopted(SECTION, "group", name, found["id"], domain=self.domain_id)
            log(SECTION, f"Group '{name}' exists")
        else:
            with making(SECTION, "group", "groups", name, missing=True, domain=self.domain_id):
                group = self.api.post(url, json={"name": name, "description": spec.get("description", name)}).json()
                record(SECTION, "group", "groups", name, group["id"], domain=self.domain_id)
            log(SECTION, f"✓ Group '{name}' created")
        for username in spec.get("members", []):
            user = self._find_user(username)
            if not user:
                raise SeedError(f"Group '{name}': user '{username}' is not in the domain")
            if user["id"] not in (group.get("members") or []):
                # The member is in the path: a POST with a body on /members is refused (405)
                self.api.post(f"{url}/{group['id']}/members/{user['id']}")
                log(SECTION, f"  ✓ {username} joined '{name}'")

    # --- Protected resources (MCP servers) ------------------------------------------------

    def protected_resource(self, spec):
        kind = spec.get("type", "MCP_SERVER")
        existing = items(self.api.get(f"{self.domain_url}/protected-resources", params={"type": kind, "size": 200}).json())
        held = next((r for r in existing if r.get("clientId") == spec["clientId"]), None)
        if held:
            adopted(SECTION, "protected-resource", spec["name"], held["id"], domain=self.domain_id)
            log(SECTION, f"Protected resource '{spec['name']}' exists")
            return
        with making(SECTION, "protected-resource", "MCP servers", spec["name"], missing=True, domain=self.domain_id):
            created_resource = self.api.post(f"{self.domain_url}/protected-resources", json={
                "name": spec["name"], "description": spec.get("description", ""), "type": kind,
                "resourceIdentifiers": spec.get("resourceIdentifiers", []),
                "clientId": spec["clientId"], "clientSecret": spec.get("clientSecret"),
                "features": [{"key": t["key"], "description": t.get("description", ""), "type": t.get("type", "MCP_TOOL"),
                              "scopes": t.get("scopes", [])} for t in spec.get("tools", [])],
            }).json()
            record(SECTION, "protected-resource", "MCP servers", spec["name"], created_resource["id"], domain=self.domain_id)
        log(SECTION, f"✓ Protected resource '{spec['name']}' created ({len(spec.get('tools', []))} tools)")

    # --- Authorization engines ------------------------------------------------------------

    def authorization_engine(self, spec, stores):
        """An engine of that type is the one. The seed's own follows the seed: an OpenFGA model gets a new id when it
        changes, a store when it is made again."""
        configuration = {"connectionUri": spec["connectionUri"]}
        if spec.get("store"):
            store = stores.get(spec["store"])
            if not store:
                raise SeedError(f"OpenFGA store '{spec['store']}' is not in seed/openfga")
            configuration.update(storeId=store["id"], authorizationModelId=store["model_id"])
        url = f"{self.domain_url}/authorization-engines"
        engine = next((e for e in self.api.get(url).json() if e.get("type") == spec["type"]), None)
        if engine:
            current = json.loads(engine.get("configuration") or "{}")
            if {key: current.get(key) for key in configuration} == configuration:
                log(SECTION, f"Authorization engine '{spec['name']}' exists")
            elif not recorded(SECTION, "authorization-engine", engine["id"]) and \
                    not adopted(SECTION, "authorization-engine", spec["name"], engine["id"], domain=self.domain_id):
                raise SeedError(f"Authorization engine '{engine.get('name')}' has another configuration, "
                                "and the seed did not create it")
            else:
                self.api.put(f"{url}/{engine['id']}", json={"name": spec["name"], "configuration": json.dumps(configuration)})
                log(SECTION, f"✓ Authorization engine '{spec['name']}' updated")
            return
        with making(SECTION, "authorization-engine", "authorization engines", spec["name"], missing=True,
                    domain=self.domain_id):
            engine = self.api.post(url, json={"type": spec["type"], "name": spec["name"], "configuration": json.dumps(configuration)}).json()
            record(SECTION, "authorization-engine", "authorization engines", spec["name"], engine["id"], domain=self.domain_id)
        log(SECTION, f"✓ Authorization engine '{spec['name']}' created")

    # --- The gateway ----------------------------------------------------------------------

    def wait_served(self, applications):
        """Waits until the gateway of AM_GATEWAY_URL serves the domain and knows each of `applications` with its secret.
        A service that starts once the seed has ended signs in at once, and the gateway takes a new domain or application
        only at its next synchronization. Without AM_GATEWAY_URL it does not wait."""
        url = os.getenv("AM_GATEWAY_URL")
        if not url:
            return
        domain = self.api.get(self.domain_url).json()
        gateway = Api(url.rstrip("/") + (domain.get("path") or "/" + (domain.get("hrid") or domain["name"])))
        wait_until(SECTION, f"Domain '{domain['name']}' on the gateway",
                   lambda: gateway.get("/oidc/.well-known/openid-configuration", timeout=10))
        for spec in applications:
            method = self._oauth(spec).get("tokenEndpointAuthMethod", "client_secret_basic")
            if method in ("client_secret_basic", "client_secret_post"):
                wait_until(SECTION, f"Application '{spec['name']}' on the gateway", lambda: signs_in(gateway, spec, method))


def signs_in(gateway, spec, method):
    """Asks for a token as the application: the gateway knows it and its secret unless it answers 404 (no such domain)
    or 401 (no such client). Any other answer will do, a grant the application may not use among them."""
    form = {"grant_type": "client_credentials"}
    if method == "client_secret_post":
        form.update(client_id=spec["clientId"], client_secret=spec["clientSecret"])
        auth = None
    else:
        auth = (spec["clientId"], spec["clientSecret"])
    gateway.call("POST", "/oauth/token", expect=[s for s in range(200, 500) if s not in (401, 404)], timeout=10, data=form,
                 auth=auth, headers={"Content-Type": None})


def seed(stores):
    domain_file = seed_file("am", "domain.yaml")
    if not domain_file:
        return
    domain = load(domain_file)
    am = AccessManagement()
    am.connect()
    am.domain(domain)
    am.scopes(domain.get("scopes", []))
    with_secret = []
    for path in files("am", "applications"):
        spec = load(path)
        am.application(spec)
        if spec.get("clientSecret"):
            with_secret.append(spec)
    for spec in domain.get("users", []):
        am.user(spec)
    for spec in domain.get("groups", []):
        am.group(spec)
    for path in files("am", "protected-resources"):
        am.protected_resource(load(path))
    for spec in domain.get("authorizationEngines", []):
        try:
            am.authorization_engine(spec, stores)
        except SeedError as e:
            if not spec.get("optional"):
                raise
            log(SECTION, f"! Skipped '{spec['name']}': {e}")
    am.wait_served(with_secret)


def remove(records):
    mine = owned(records, SECTION, ORDER)
    if not mine:
        return
    am = AccessManagement()
    am.connect()
    for x in mine:
        path = f"{am.env_url}/domains/{x['id']}" if x["kind"] == "domain" else f"{am.env_url}/domains/{x['domain']}/{PATHS[x['kind']]}/{x['id']}"
        # AM 4.12 answers 500 to the deletion of a protected resource that does not say its type (the seed makes MCP servers)
        am.api.delete(path, **({"params": {"type": "MCP_SERVER"}} if x["kind"] == "protected-resource" else {}))
        forget(x)
        log(SECTION, f"✓ Deleted {x['kind'].replace('-', ' ')} '{x['name']}'")

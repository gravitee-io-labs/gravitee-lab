"""Edge's shared configuration is saved in the target environment and restored only while the seed's write still holds."""

import copy
import json

from lab_seeder import common, edge, gamma
from lab_seeder.testkit import Seed

PATH = "/gamma/organizations/DEFAULT/environments/DEFAULT/modules/edge/configuration"
URLS = {"gatewayUrl": "https://gateway.example", "reactorUrl": "https://reactor.example"}
PROXY = {"dnsDomains": [{"name": "api.example"}], "routes": [
    {"pathPrefix": "/v1/messages", "apiPath": "/interception/claude", "provider": "anthropic"},
    {"pathPrefix": "/", "apiPath": "/interception/passthrough"}]}
CONFIGURATION = {**URLS, "proxy": PROXY, "shadowAi": {"domains": [{"name": "api.example"}], "reportInterval": "PT2M"}}


class Configuration(Seed):
    def setUp(self):
        super().setUp()
        self.live, self.unserved = None, 0   # unserved: how many reads answer 404 before Gamma serves the route
        self.answer({("GET", PATH): self.read, ("PUT", PATH): self.save})

    def read(self, call):
        if self.unserved:
            self.unserved -= 1
            return 404, {}
        return (404, {}) if self.live is None else (200, copy.deepcopy(self.live))

    def save(self, call):
        self.live = copy.deepcopy(call.json)
        return 200, self.live

    def spec(self, wanted):
        self.seed_files({"edge/configuration.yaml": json.dumps(wanted)})

    def test_create_sends_the_product_document(self):
        self.spec(CONFIGURATION)
        edge.seed()
        self.assertEqual(self.platform.changes(), [("PUT", PATH)])
        self.assertEqual(self.live, CONFIGURATION)
        [saved] = common.created()
        self.assertIsNone(saved["before"])
        self.assertEqual(saved["wrote"], self.live)
        self.assertGreaterEqual(self.clock.elapsed, gamma.UNSERVED, "a 404 is no configuration only once it lasts")

    def test_a_route_not_served_yet_is_waited_for_and_its_configuration_kept(self):
        self.live, self.unserved = copy.deepcopy(CONFIGURATION), 3
        self.spec({"reactorUrl": "https://seed.example"})
        edge.seed()
        self.assertEqual(self.live, {**CONFIGURATION, "reactorUrl": "https://seed.example"})
        self.assertEqual(common.created()[0]["before"], CONFIGURATION)

    def test_a_platform_without_edge_stops_the_seed_at_once(self):
        self.answer({("GET", PATH): (503, {"code": "not_configured"})})
        self.spec(CONFIGURATION)
        with self.assertRaisesRegex(common.Gone, "Edge Management is not available on this platform"):
            edge.seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertLess(self.clock.elapsed, gamma.UNSERVED)

    def test_update_keeps_omitted_fields_and_updates_urls_and_routes(self):
        self.live = copy.deepcopy(CONFIGURATION)
        wanted = {"gatewayUrl": "https://other.example", "proxy": {"routes": list(reversed(PROXY["routes"]))}}
        self.spec(wanted)
        edge.seed()
        self.assertEqual(self.live, {**CONFIGURATION, "gatewayUrl": wanted["gatewayUrl"],
                                    "proxy": {**PROXY, **wanted["proxy"]}})

    def test_second_run_reads_once_and_writes_nothing(self):
        self.spec(CONFIGURATION)
        edge.seed()
        self.platform.calls.clear()
        edge.seed()
        self.assertEqual([(call.method, call.path) for call in self.platform.calls], [("GET", PATH)])

    def test_equivalent_reporting_intervals_compare_in_java_duration_form(self):
        self.live = copy.deepcopy(CONFIGURATION)
        self.spec({"shadowAi": {"reportInterval": "PT120S"}})
        edge.seed()
        self.assertEqual(self.platform.changes(), [])
        self.assertEqual(common.created(), [])

    def test_use_the_configured_environment_endpoint_and_seed_login(self):
        path = PATH.replace("DEFAULT/environments/DEFAULT", "acme/environments/preview")
        self.env(APIM_ORG="acme", APIM_ENV="preview", AIM_GAMMA_URL="https://gamma.example")
        self.answer({("GET", path): self.read, ("PUT", path): self.save})
        self.spec(CONFIGURATION)
        edge.seed()
        [write] = self.platform.sent("PUT", path)
        self.assertEqual(write.url, "https://gamma.example" + path)
        self.assertEqual(write.auth, ("admin", "admin"))

    def test_removal_restores_the_original_even_after_another_seed_update(self):
        self.live = copy.deepcopy(CONFIGURATION)
        for url in ("https://first.example", "https://second.example"):
            self.spec({"reactorUrl": url})
            edge.seed()
        self.platform.calls.clear()
        edge.remove(common.created())
        self.assertEqual(self.platform.changes(), [("PUT", PATH)])
        self.assertEqual(self.live, CONFIGURATION)
        self.assertEqual(common.created(), [])

    def test_removal_leaves_a_changed_or_new_configuration_in_place(self):
        for existed in (True, False):
            with self.subTest(existed=existed):
                self.live = copy.deepcopy(CONFIGURATION) if existed else None
                self.spec({**CONFIGURATION, "gatewayUrl": "https://seed.example"})
                edge.seed()
                if existed:
                    self.live["proxy"]["dnsDomains"].append({"name": "console.example"})
                before = copy.deepcopy(self.live)
                self.platform.calls.clear()
                edge.remove(common.created())
                self.assertEqual(self.platform.changes(), [])
                self.assertEqual(self.live, before)
                self.assertEqual(common.created(), [])
        self.assertIn("! Edge configuration changed", self.output())
        self.assertIn("! Edge configuration stays in place: interception still points at the playground's APIs", self.output())

    def seeded_over(self, original):
        self.live = copy.deepcopy(original)
        self.spec({"reactorUrl": "https://seed.example"})
        edge.seed()
        self.platform.calls.clear()

    def test_removal_waits_for_the_route_of_a_platform_that_has_just_started(self):
        self.seeded_over(CONFIGURATION)
        self.unserved = 3
        edge.remove(common.created())
        self.assertEqual(self.platform.changes(), [("PUT", PATH)])
        self.assertEqual(self.live, CONFIGURATION)
        self.assertEqual(common.created(), [])
        self.assertEqual(self.output().count("✓ Edge Management ready"), 2, "the seed's wait, then the removal's")

    def test_removal_stops_like_every_gamma_module_while_the_route_is_not_served_and_restores_later(self):
        self.seeded_over(CONFIGURATION)
        self.unserved = 1000
        with self.assertRaisesRegex(common.Gone, "Edge Management is not available on this platform"):
            edge.remove(common.created())
        self.assertEqual(self.platform.changes(), [])
        self.assertGreaterEqual(self.clock.elapsed, gamma.UNSERVED)
        self.assertEqual(len(common.created()), 1)
        self.assertNotIn("kept in the record", self.output())
        self.unserved = 0
        edge.remove(common.created())
        self.assertEqual(self.live, CONFIGURATION)
        self.assertEqual(common.created(), [])

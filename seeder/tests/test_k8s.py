"""Kubernetes: the manifests of seed/k8s applied to a cluster, waited for, recorded, and deleted in the operator's order."""

import base64
import re
import tempfile
from pathlib import Path

import yaml

from lab_seeder import common
from lab_seeder import k8s
from lab_seeder.testkit import Seed
from tests import doubling

SERVER = "https://k8s:6443"
KUBECONFIG = """
apiVersion: v1
clusters: [{name: lab, cluster: {server: "%s", insecure-skip-tls-verify: true}}]
users: [{name: lab, user: {token: secret-token}}]
"""
CORE = {"resources": [{"name": "namespaces", "kind": "Namespace", "namespaced": False},
                      {"name": "secrets", "kind": "Secret", "namespaced": True}]}
GRAVITEE = {"resources": [{"name": "managementcontexts", "kind": "ManagementContext", "namespaced": True, "verbs": ["list"]},
                          {"name": "apiv4definitions", "kind": "ApiV4Definition", "namespaced": True, "verbs": ["list"]},
                          {"name": "applications", "kind": "Application", "namespaced": True, "verbs": ["list"]},
                          {"name": "subscriptions", "kind": "Subscription", "namespaced": True, "verbs": ["list"]},
                          {"name": "apiv4definitions/status", "kind": "ApiV4Definition", "namespaced": True, "verbs": []}]}
NAMESPACE = SERVER + "/api/v1/namespaces/acme"
SECRET = SERVER + "/api/v1/namespaces/acme/secrets/lab-credentials"
CONTEXT = SERVER + "/apis/gravitee.io/v1alpha1/namespaces/acme/managementcontexts/lab"
FILES = {"k8s/01-namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata: {name: acme}\n",
         "k8s/02-credentials.yaml": """
apiVersion: v1
kind: Secret
metadata: {name: lab-credentials, namespace: acme}
stringData: {username: "${APIM_USERNAME}", password: "${APIM_PASSWORD}"}
""",
         "k8s/03-context.yaml": """
apiVersion: gravitee.io/v1alpha1
kind: ManagementContext
metadata: {name: lab, namespace: acme}
spec: {baseUrl: "${APIM_MANAGEMENT_URL}"}
"""}
ACCEPTED = {"status": {"conditions": [{"type": "Accepted", "status": "True"}]}}


def route(url):
    return re.sub(r"^https://k8s:6443", "", url)


class Cluster(Seed):

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        kubeconfig = Path(folder.name) / "kubeconfig.yaml"
        kubeconfig.write_text(KUBECONFIG % SERVER, encoding="utf-8")
        self.env(KUBECONFIG=str(kubeconfig))
        self.cluster = {("GET", SERVER + "/readyz"): (200, "ok"),
                        ("GET", SERVER + "/api/v1"): (200, CORE),
                        ("GET", SERVER + "/apis/gravitee.io/v1alpha1"): (200, GRAVITEE),
                        ("PATCH", NAMESPACE): (200, {}), ("PATCH", SECRET): (200, {}), ("PATCH", CONTEXT): (200, {}),
                        ("GET", NAMESPACE): (404, {}), ("GET", SECRET): (404, {}), ("GET", CONTEXT): [(404, {}), (200, ACCEPTED)]}


class Manifests(Cluster):

    def test_a_manifest_that_asks_the_loader_for_a_bomb_of_pairs_is_refused_before_anything_is_built(self):
        self.seed_files({"k8s/01-bomb.yaml": doubling(40)})
        with self.assertRaises(common.MergeError):
            k8s.manifests()

    def test_a_file_of_two_manifests_stops_the_seed_with_its_name_and_line(self):
        self.seed_files({"k8s/01.yaml": "a: 1\n---\nb: 2\n"})
        with self.assertRaisesRegex(common.SeedError, r"01\.yaml: it is not valid YAML .*\(line 2\)"):
            k8s.manifests()

    def test_manifests_are_applied_in_order_with_their_variables_and_recorded(self):
        self.seed_files(FILES)
        self.answer(self.cluster)
        k8s.seed()
        self.assertEqual([call.path for call in self.platform.calls if call.method == "PATCH"],
                         ["/api/v1/namespaces/acme", "/api/v1/namespaces/acme/secrets/lab-credentials",
                          "/apis/gravitee.io/v1alpha1/namespaces/acme/managementcontexts/lab"])
        secret = self.platform.sent("PATCH", SECRET)[0]
        self.assertEqual(secret.params, {"fieldManager": "gravitee-lab", "force": "true"})
        self.assertEqual(secret.headers["Content-Type"], "application/apply-patch+yaml")
        self.assertEqual(secret.headers["Authorization"], "Bearer secret-token")
        self.assertIn("password: admin", secret.data)
        self.assertEqual([(x["kind"], x["name"]) for x in common.created()],
                         [("namespace", "acme"), ("resource", "Secret acme/lab-credentials"),
                          ("resource", "ManagementContext acme/lab")])

    def test_what_was_there_before_the_seed_is_applied_and_not_recorded_and_a_second_run_keeps_the_record(self):
        self.seed_files(FILES)
        self.answer({**self.cluster, ("GET", NAMESPACE): (200, {})})
        k8s.seed()
        self.assertEqual(len(self.platform.sent("PATCH", NAMESPACE)), 1)
        made = [x["name"] for x in common.created()]
        self.assertEqual(made, ["Secret acme/lab-credentials", "ManagementContext acme/lab"])
        self.platform.add({("GET", SECRET): (200, {}), ("GET", CONTEXT): (200, ACCEPTED)})
        k8s.seed()
        self.assertEqual([x["name"] for x in common.created()], made)

    def test_a_namespace_still_being_deleted_is_waited_for_then_made_again_and_recorded(self):
        self.seed_files(FILES)
        deleting = (200, {"metadata": {"name": "acme", "deletionTimestamp": "2026-11-07T22:39:00Z"}})
        self.answer({**self.cluster, ("GET", NAMESPACE): [deleting, deleting, (404, {})]})
        k8s.seed()
        self.assertEqual((len(self.platform.sent("GET", NAMESPACE)), len(self.platform.sent("PATCH", NAMESPACE))), (3, 1))
        self.assertIn(("namespace", "acme"), [(x["kind"], x["name"]) for x in common.created()])
        self.assertIn("[k8s] ✓ Namespace acme to be deleted ready", self.output())

    def test_a_resource_of_the_operator_is_waited_for_until_it_is_accepted(self):
        self.seed_files(FILES)
        self.answer({**self.cluster, ("GET", CONTEXT): [(404, {}), (200, {}), (200, ACCEPTED)]})
        k8s.seed()
        self.assertEqual(len(self.platform.sent("GET", CONTEXT)), 3)

    def test_a_resource_the_operator_refuses_stops_the_seed_with_its_message(self):
        self.seed_files(FILES)
        refused = {"status": {"conditions": [{"type": "Accepted", "status": "False", "reason": "ControlPlaneError",
                                              "message": "401 unauthorized"}]}}
        self.answer({**self.cluster, ("GET", CONTEXT): [(404, {}), (200, refused)]})
        with self.assertRaisesRegex(common.SeedError, "ControlPlaneError: 401 unauthorized"):
            k8s.seed()
        self.assertIn("ManagementContext acme/lab", [x["name"] for x in common.created()], "the next run finds it there, so it is recorded now")

    def test_a_webhook_refusal_stops_the_seed_at_once(self):
        self.seed_files(FILES)
        self.answer({**self.cluster, ("PATCH", CONTEXT): (403, {"message": "denied the request: Path [/x] already exists"})})
        with self.assertRaisesRegex(common.SeedError, "denied the request"):
            k8s.seed()
        self.assertEqual(len(self.platform.sent("PATCH", CONTEXT)), 1)

    def test_a_webhook_that_is_not_up_yet_is_asked_again(self):
        self.seed_files(FILES)
        self.answer({**self.cluster, ("PATCH", CONTEXT): [(500, {"message": "failed calling webhook"}), (200, {})]})
        k8s.seed()
        self.assertEqual(len(self.platform.sent("PATCH", CONTEXT)), 2)

    def test_a_cluster_without_the_operator_is_an_error_that_says_so(self):
        self.seed_files(FILES)
        self.answer({**self.cluster, ("GET", SERVER + "/apis/gravitee.io/v1alpha1"): (404, {})})
        with self.assertRaisesRegex(common.SeedError, "is the operator installed"):
            k8s.seed()

    def test_a_namespaced_manifest_needs_its_namespace(self):
        for meta in ("{name: lab-credentials}", "{name: lab-credentials, annotations: {gravitee-lab/generate: key}}"):
            with self.subTest(meta):
                self.seed_files({"k8s/01.yaml": f"apiVersion: v1\nkind: Secret\nmetadata: {meta}\n"})
                self.answer(self.cluster)
                with self.assertRaisesRegex(common.SeedError, "Secret lab-credentials: a Secret needs metadata.namespace"):
                    k8s.seed()

    def test_a_manifest_needs_api_version_kind_and_a_name(self):
        for text in ("apiVersion: v1\nkind: Secret\nmetadata:\n", "apiVersion: v1\nkind: Secret\nmetadata: lab\n", "[a, b]\n"):
            with self.subTest(text):
                self.seed_files({"k8s/01.yaml": text})
                with self.assertRaisesRegex(common.SeedError, "01.yaml: a manifest needs apiVersion, kind and metadata.name"):
                    k8s.manifests()


class Removal(Cluster):

    def records(self):
        return [{"product": "k8s", "kind": "namespace", "label": "namespaces", "name": "acme", "id": "acme"},
                {"product": "k8s", "kind": "resource", "label": "Kubernetes resources", "name": "Secret acme/lab-credentials",
                 "id": "lab-credentials", "apiVersion": "v1", "kind_name": "Secret", "namespace": "acme"},
                {"product": "k8s", "kind": "resource", "label": "Kubernetes resources", "name": "ManagementContext acme/lab",
                 "id": "lab", "apiVersion": "gravitee.io/v1alpha1", "kind_name": "ManagementContext", "namespace": "acme"}]

    def lists(self):
        base = SERVER + "/apis/gravitee.io/v1alpha1/namespaces/acme/"
        items = {"managementcontexts": ["lab"], "apiv4definitions": ["orders"], "applications": ["shop"],
                 "subscriptions": ["shop-orders"]}
        routes = {("GET", SERVER + "/apis"): (200, {"groups": [{"name": "gravitee.io", "preferredVersion":
                                                              {"groupVersion": "gravitee.io/v1alpha1"}}]})}
        for plural, names in items.items():
            routes[("GET", base + plural)] = (200, {"items": [{"metadata": {"name": n}} for n in names]})
            for n in names:
                routes[("DELETE", base + f"{plural}/{n}")] = (200, {})
                routes[("GET", base + f"{plural}/{n}")] = [(200, {}), (404, {})]
        routes[("DELETE", SECRET)] = (200, {})
        routes[("GET", SECRET)] = (404, {})
        routes[("DELETE", NAMESPACE)] = (200, {})
        return routes

    def test_what_the_operator_manages_in_a_namespace_goes_in_dependency_order_then_the_rest(self):
        self.answer({**self.cluster, **self.lists()})
        k8s.remove(self.records())
        deleted = [route(call.url).rsplit("/", 2)[-2:] for call in self.platform.calls if call.method == "DELETE"]
        self.assertEqual(deleted, [["subscriptions", "shop-orders"], ["applications", "shop"],
                                   ["apiv4definitions", "orders"], ["managementcontexts", "lab"],
                                   ["secrets", "lab-credentials"], ["namespaces", "acme"]])

    def test_a_deletion_the_webhook_refuses_is_asked_again(self):
        base = SERVER + "/apis/gravitee.io/v1alpha1/namespaces/acme/"
        self.answer({**self.cluster, **self.lists(),
                     ("DELETE", base + "applications/shop"): [(403, {"message": "referenced in 1 subscriptions"}), (200, {})]})
        k8s.remove(self.records())
        self.assertEqual(len(self.platform.sent("DELETE", base + "applications/shop")), 2)

    def test_a_cluster_that_does_not_answer_leaves_what_it_holds_and_its_records(self):
        for case, kubeconfig in (("down", None), ("no kubeconfig", "/nowhere/kubeconfig.yaml")):
            with self.subTest(case):
                if kubeconfig:
                    self.env(KUBECONFIG=kubeconfig)
                self.answer({("GET", SERVER + "/readyz"): (503, "down")})
                common.save_created(self.records())
                k8s.remove(self.records())
                self.assertEqual(self.platform.changes(), [])
                self.assertEqual(common.created(), self.records())
                self.assertIn("The cluster does not answer", self.output())

    def test_a_kind_the_cluster_no_longer_knows_keeps_its_record_and_the_rest_goes(self):
        no_operator = {("GET", SERVER + "/apis"): (200, {"groups": []}),
                       ("GET", SERVER + "/apis/gravitee.io/v1alpha1"): (404, {})}
        self.answer({**self.cluster, **self.lists(), **no_operator})
        common.save_created(self.records())
        k8s.remove(self.records())
        self.assertEqual([route(call.url) for call in self.platform.calls if call.method == "DELETE"],
                         ["/api/v1/namespaces/acme/secrets/lab-credentials", "/api/v1/namespaces/acme"])
        self.assertEqual([x["name"] for x in common.created()], ["ManagementContext acme/lab"])
        self.assertIn("ManagementContext acme/lab: the cluster has no ManagementContext", self.output())


class Generated(Cluster):
    SECRET = "k8s/01-key.yaml"
    FILE = """
apiVersion: v1
kind: Secret
metadata:
  name: desk-key
  namespace: acme
  annotations: {gravitee-lab/generate: "key", other: kept}
stringData: {label: desk}
"""
    PATH = SERVER + "/api/v1/namespaces/acme/secrets/desk-key"

    def applied(self):
        return [yaml.safe_load(call.data) for call in self.platform.sent("PATCH", self.PATH)]

    def test_a_generated_key_gets_a_random_value_the_first_time(self):
        self.seed_files({self.SECRET: self.FILE})
        self.answer({**self.cluster, ("GET", self.PATH): (404, {}), ("PATCH", self.PATH): (200, {})})
        k8s.seed()
        secret = self.applied()[0]
        self.assertRegex(secret["stringData"]["key"], r"^[0-9a-f]{32}$")
        self.assertEqual(secret["stringData"]["label"], "desk")
        self.assertEqual(secret["metadata"]["annotations"], {"other": "kept"})

    def test_a_key_the_cluster_holds_is_kept(self):
        self.seed_files({self.SECRET: self.FILE})
        held = {"data": {"key": base64.b64encode(b"held-value").decode()}}
        self.answer({**self.cluster, ("GET", self.PATH): (200, held), ("PATCH", self.PATH): (200, {})})
        k8s.seed()
        self.assertEqual(self.applied()[0]["stringData"]["key"], "held-value")

    def test_a_secret_without_the_annotation_is_applied_as_written(self):
        self.seed_files({self.SECRET: self.FILE.replace("gravitee-lab/generate", "other-note")})
        self.answer({**self.cluster, ("GET", self.PATH): (404, {}), ("PATCH", self.PATH): (200, {})})
        k8s.seed()
        self.assertEqual(self.applied()[0]["stringData"], {"label": "desk"})

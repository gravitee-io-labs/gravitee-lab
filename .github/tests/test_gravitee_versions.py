"""The check of the Gravitee releases newer than the defaults of the core (.github/scripts/gravitee_versions.py): what it reads
of the compose file and of the tags, without the network."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import gravitee_versions  # noqa: E402

COMPOSE = """
  api:
    image: ${APIM_REGISTRY:-graviteeio}/apim-management-api:${APIM_VERSION:-4.13.1}
  ui:
    image: ${APIM_REGISTRY:-graviteeio}/apim-management-ui:${APIM_VERSION:-4.13.1}
  gateway:
    image: ${APIM_GATEWAY_REGISTRY:-${APIM_REGISTRY:-graviteeio}}/apim-gateway:${APIM_GATEWAY_VERSION:-${APIM_VERSION:-4.13.1}-debian}
  am:
    image: ${AM_REGISTRY:-graviteeio}/am-management-api:${AM_VERSION:-4.12.7}
  am-ui:
    image: ${AM_REGISTRY:-graviteeio}/am-management-ui:${AM_VERSION:-4.12.7}
  mongodb:
    image: mongo:${MONGODB_VERSION:-8.0.34}
"""


class GraviteeVersions(unittest.TestCase):
    def test_a_default_is_the_version_of_an_image_of_gravitee_with_the_repositories_of_the_images_that_run_it(self):
        """The gateway runs APIM_VERSION with a suffix when its own variable is not set."""
        self.assertEqual(gravitee_versions.defaults(COMPOSE),
                         {"APIM_VERSION": ("4.13.1", [("apim-management-api", ""), ("apim-management-ui", ""),
                                                      ("apim-gateway", "-debian")]),
                          "AM_VERSION": ("4.12.7", [("am-management-api", ""), ("am-management-ui", "")])})

    def test_the_newest_is_the_highest_release_and_never_a_pre_release_a_line_or_a_system(self):
        self.assertEqual(gravitee_versions.newest(["4.13.1-debian", "4.13", "4.12.10", "4.14.0-alpha.1", "latest", "4.9.30"]),
                         "4.12.10")
        self.assertIsNone(gravitee_versions.newest(["latest", "4.14.0-alpha.1"]))

    def test_only_a_default_that_a_newer_release_passes_is_said(self):
        tags = {"apim-management-api": ["4.13.1", "4.13.0"], "am-management-api": ["4.13.1", "4.12.10", "4.12.7"]}
        self.assertEqual(gravitee_versions.newer(gravitee_versions.defaults(COMPOSE), lambda found: tags[found[0][0]]),
                         [("AM_VERSION", "4.12.7", "4.13.1")])

    def test_the_tags_are_those_the_images_page_offers_each_graviteeio_repository_of_a_variable_has_on_docker_hub(self):
        hub = {"graviteeio/am-management-api": ["4.14.1", "4.14.1-debian", "4.14.0", "4.14.0-debian"],
               "graviteeio/am-gateway": ["4.14.1", "4.14.0"],
               "graviteeio/am-management-ui": ["4.14.0"],   # a release whose images are not all out yet
               "graviteeio/apim-management-api": ["4.14.4", "4.14.3"],
               "graviteeio/apim-gateway": ["4.14.4", "4.14.3-debian", "4.14.3"]}   # the -debian the core runs comes later
        read = {repository: [{"name": name, "updated": "2026-12-04"} for name in names] for repository, names in hub.items()}
        with mock.patch.object(gravitee_versions.images, "_hub_tags", side_effect=read.get) as asked:
            self.assertEqual(gravitee_versions.tags([("am-management-api", ""), ("am-gateway", ""), ("am-management-ui", "")]),
                             ["4.14.0"])
            self.assertEqual(gravitee_versions.tags([("am-management-api", "")]),
                             ["4.14.1", "4.14.1-debian", "4.14.0", "4.14.0-debian"])
            self.assertEqual(gravitee_versions.tags([("apim-management-api", ""), ("apim-gateway", "-debian")]), ["4.14.3"])
        self.assertEqual([call.args for call in asked.call_args_list],
                         [("graviteeio/am-management-api",), ("graviteeio/am-gateway",), ("graviteeio/am-management-ui",),
                          ("graviteeio/am-management-api",), ("graviteeio/apim-management-api",), ("graviteeio/apim-gateway",)])


if __name__ == "__main__":
    unittest.main()

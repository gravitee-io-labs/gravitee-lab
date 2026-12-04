"""resolve: the closure of a unit, its reach in a loaded project and its name, who claims a name first and who loses a
clash, the audience, what a unit needs from other catalogs, the add-on that runs the gateway of a platform, and the same
item twice."""

import unittest

from lab_ui.catalogs import resolve

from .. import Case


def unit(name, tier="other", services=(), containers=(), volumes=(), **more):
    """The record of collisions(): what a unit holds, and who it is."""
    return dict({"name": name, "tier": tier, "services": list(services), "containers": list(containers),
                 "volumes": list(volumes)}, **more)


class Targets(Case):

    def test_a_unit_file_is_read_by_where_it_sits(self):
        for path, found in ((".lab/catalogs/gravitee/addons/kazoo/compose.yml", ("gravitee", "addon", "kazoo")),
                            (".lab/catalogs/acme-hub/playgrounds/bank/compose.yml", ("acme-hub", "playground", "bank")),
                            (".lab/catalogs/local/setups/mine.yml", ("local", "setup", "mine")),
                            (".lab/catalogs/ab/addons/x/compose.yml", ("ab", "addon", "x"))):
            with self.subTest(path=path):
                self.assertEqual(resolve.target_of(path), found)

    def test_anything_else_is_no_unit(self):
        for path in (None, "", 7, "addons/kazoo/compose.yml", ".lab/catalogs/.stage-acme/addons/x/compose.yml",
                     ".lab/catalogs/acme/addons/x/certs/compose.yml", ".lab/catalogs/acme/addons/x/compose.yml/y",
                     ".lab/catalogs/acme/addons/x.yml", ".lab/catalogs/acme/setups/x/compose.yml", ".lab/catalogs/acme/setups/x.yml/y",
                     ".lab/catalogs/a/addons/x/compose.yml", ".lab/catalogs/Acme/addons/x/compose.yml",
                     ".lab/catalogs/acme/addons/X/compose.yml", ".lab/catalogs/acme/addons/../x/compose.yml",
                     ".lab/catalogs/acme-/addons/x/compose.yml", ".lab/catalogs/acme/other/x/compose.yml",
                     "/.lab/catalogs/acme/addons/x/compose.yml", ".lab/catalogs/acme/addons/x/compose.yml\n"):
            with self.subTest(path=path):
                self.assertIsNone(resolve.target_of(path))


class Closure(Case):

    def test_a_unit_then_its_setups_then_its_add_ons_sorted(self):
        units = {"playground": {"bank": {"setups": ["pair"], "includes": ["kazoo", "jade"]}},
                 "setup": {"pair": {"includes": ["malt", "kazoo"]}},
                 "addon": {"kazoo": {"needs": ["base"]}, "jade": {}, "malt": {}, "base": {}}}
        self.assertEqual(resolve.closure(units, "playground", "bank"),
                         [("playground", "bank"), ("setup", "pair"), ("addon", "base"), ("addon", "jade"), ("addon", "kazoo"),
                          ("addon", "malt")])
        self.assertEqual(resolve.closure(units, "setup", "pair"), [("setup", "pair"), ("addon", "base"), ("addon", "kazoo"), ("addon", "malt")])
        self.assertEqual(resolve.closure(units, "addon", "malt"), [("addon", "malt")])

    def test_a_cycle_ends_the_walk(self):
        units = {"addon": {"a": {"needs": ["b"]}, "b": {"needs": ["c"]}, "c": {"needs": ["a", "b"]}}}
        self.assertEqual(resolve.closure(units, "addon", "a"), [("addon", "a"), ("addon", "b"), ("addon", "c")])

    def test_an_include_the_project_does_not_know_is_listed_and_not_followed(self):
        self.assertEqual(resolve.closure({"addon": {"a": {"needs": ["gone"]}}}, "addon", "a"), [("addon", "a"), ("addon", "gone")])
        self.assertEqual(resolve.closure({}, "addon", "x"), [("addon", "x")])

    def test_ids_of_two_kinds_are_two_units(self):
        units = {"playground": {"bank": {"includes": ["bank"]}}, "addon": {"bank": {}}}
        self.assertEqual(resolve.closure(units, "playground", "bank"), [("playground", "bank"), ("addon", "bank")])

    def test_the_reach_of_a_loaded_project_is_the_item_first_and_only_the_units_it_has(self):
        found = {"playgrounds": {"@acme/bank": {"includes": ["kazoo", "gone"], "setups": ["pair"]}},
                 "setups": {"pair": {}}, "addons": {"kazoo": {}}}
        self.assertEqual(resolve.reach(found, "playground", "@acme/bank"),
                         [("playground", "@acme/bank"), ("setup", "pair"), ("addon", "kazoo")])

    def test_a_unit_is_named_by_its_name_else_by_the_last_part_of_its_id(self):
        units = resolve.units({"addons": {"@acme/kazoo": {"name": "Kazoo"}, "@acme/jade": {}}, "setups": {}, "playgrounds": {}})
        self.assertEqual([resolve.name_of(units, ("addon", one)) for one in ("@acme/kazoo", "@acme/jade", "@acme/gone")],
                         ["Kazoo", "jade", "gone"])


class Precedence(Case):

    def test_the_default_catalog_then_personal_then_the_others_as_added(self):
        units = {"gravitee": [("addon", "kazoo"), ("addon", "jade")], "local": [("addon", "mine")],
                 "acme-hub": [("addon", "z"), ("addon", "a")], "partner": [("addon", "p")]}
        self.assertEqual(resolve.precedence_order(units, ["gravitee", "local", "partner", "acme-hub"]),
                         [("addon", "jade"), ("addon", "kazoo"), ("addon", "mine"), ("addon", "p"), ("addon", "a"), ("addon", "z")])

    def test_a_catalog_the_list_does_not_name_claims_last(self):
        units = {"gravitee": [("addon", "a")], "zeta": [("addon", "z")], "alpha": [("addon", "y")]}
        self.assertEqual(resolve.precedence_order(units, ["gravitee"]), [("addon", "a"), ("addon", "y"), ("addon", "z")])
        self.assertEqual(resolve.precedence_order({}, ["gravitee"]), [])
        self.assertEqual(resolve.precedence_order({"x": []}, []), [])

    def test_within_a_catalog_an_add_on_comes_before_a_playground_of_the_same_name(self):
        units = {"acme": [("playground", "bank"), ("addon", "bank")]}
        self.assertEqual(resolve.precedence_order(units, ["acme"]), [("addon", "bank"), ("playground", "bank")])


class Collisions(Case):

    ORDER = [("addon", "echo"), ("addon", "mine"), ("addon", "a-one"), ("addon", "b-two"), ("playground", "c-three")]

    def owned(self, changes=None):
        found = {("addon", "echo"): unit("Echo", "default", ["echo"], ["gio-echo"], ["data-echo"]),
                 ("addon", "mine"): unit("Mine", "local", ["mine"]),
                 ("addon", "a-one"): unit("One", "other", ["one"], ["gio-one"], ["data-one"]),
                 ("addon", "b-two"): unit("Two", "other", ["two"]),
                 ("playground", "c-three"): unit("Three", "other", ["three"])}
        found.update(changes or {})
        return found

    def test_without_a_clash_nobody_is_blocked(self):
        self.assertEqual(resolve.collisions(self.ORDER, self.owned(), {}), {})

    def test_a_unit_of_another_catalog_that_defines_a_service_an_earlier_unit_holds_is_blocked(self):
        owned = self.owned({("addon", "a-one"): unit("One", "other", ["echo"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {("addon", "a-one"): "Same name as Echo"})

    def test_a_container_and_a_volume_clash_too(self):
        owned = self.owned({("addon", "a-one"): unit("One", "other", ["one"], ["gio-echo"]),
                              ("addon", "b-two"): unit("Two", "other", ["two"], [], ["data-echo"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}),
                         {("addon", "a-one"): "Same name as Echo", ("addon", "b-two"): "Same name as Echo"})

    def test_only_the_first_clash_is_said_and_it_names_the_owner(self):
        owned = self.owned({("addon", "b-two"): unit("Two", "other", ["echo", "one"], ["gio-one"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {("addon", "b-two"): "Same name as Echo"})
        owned = self.owned({("addon", "b-two"): unit("Two", "other", ["one", "echo"], ["gio-echo"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {("addon", "b-two"): "Same name as One"})

    def test_the_default_catalog_and_personal_units_are_never_blocked(self):
        owned = self.owned({("addon", "mine"): unit("Mine", "local", ["echo"]),
                              ("addon", "echo"): unit("Echo", "default", ["echo"], [], [])})
        order = [("addon", "mine"), ("addon", "echo")]
        self.assertEqual(resolve.collisions(order, owned, {}), {})

    def test_a_unit_that_brings_the_one_that_holds_the_name_is_not_in_a_clash(self):
        owned = self.owned({("playground", "c-three"): unit("Three", "other", ["three", "one"])})
        closures = {("playground", "c-three"): [("playground", "c-three"), ("addon", "a-one")]}
        self.assertEqual(resolve.collisions(self.ORDER, owned, closures), {})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {("playground", "c-three"): "Same name as One"})

    def test_a_unit_blocked_already_claims_nothing(self):
        owned = self.owned({("addon", "a-one"): unit("One", "other", ["shared"]), ("addon", "b-two"): unit("Two", "other", ["shared"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {("addon", "b-two"): "Same name as One"})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}, blocked=[("addon", "a-one")]), {})

    def test_a_unit_that_is_blocked_is_not_judged_again(self):
        owned = self.owned({("addon", "a-one"): unit("One", "other", ["echo"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}, blocked=[("addon", "a-one")]), {})

    def test_the_personal_twin_of_a_unit_is_not_a_clash(self):
        mine = unit("Bank", "local", ["bakery-api"], id="local/bank", kind="playground")
        theirs = unit("Bank", "other", ["bakery-api"], id="@acme/bank", kind="playground")
        order = [("playground", "local/bank"), ("playground", "@acme/bank")]
        owned = {order[0]: mine, order[1]: theirs}
        self.assertEqual(resolve.collisions(order, owned, {}), {})
        other = unit("Bank", "other", ["bakery-api", "bakery-web"], id="@acme/bank", kind="playground")
        self.assertEqual(resolve.collisions(order, {order[0]: mine, order[1]: other}, {}), {order[1]: "Same name as Bank"})

    def test_a_unit_with_no_name_is_said_by_its_id(self):
        order = [("addon", "echo"), ("addon", "x")]
        self.assertEqual(resolve.collisions(order, {order[0]: {"tier": "default", "services": ["echo"]}, order[1]: {"services": ["echo"]}}, {}),
                         {order[1]: "Same name as echo"})

    def test_a_unit_with_no_record_holds_nothing(self):
        self.assertEqual(resolve.collisions([("addon", "unknown")], {}, {}), {})
        self.assertEqual(resolve.collisions([], {}, {}), {})

    def test_the_names_of_a_unit_come_from_its_resolved_configuration(self):
        config = {"services": {"a": {"container_name": "gio-a"}, "b": {}, "core-one": {"container_name": "gio-core"}, "c": 3},
                  "volumes": {"data-a": {}, "data-core": {}, "data-theirs": {}}}
        core = {"volumes": {"data-core": {}}}
        found = resolve.owned_names(config, core, ["a", "b", "missing", "c"], [{"volumes": {"data-theirs": {}}}, None])
        self.assertEqual(found, {"services": ["a", "b", "c"], "containers": ["gio-a"], "volumes": ["data-a"]})
        self.assertEqual(resolve.owned_names(None, None, ["a"]), {"services": [], "containers": [], "volumes": []})

    def test_the_aliases_a_service_takes_are_names_it_answers_to(self):
        config = {"services": {"a": {"container_name": "gio-a", "networks": {"internal": {"aliases": ["db", "gio-a", 7, None]}, "default": None}},
                               "b": {"networks": ["internal"]}, "c": {"networks": {"x": {"aliases": "db"}, "y": None}},
                               "core-one": {"networks": {"internal": {"aliases": ["theirs"]}}}}}
        found = resolve.owned_names(config, {}, ["a", "b", "c"])
        self.assertEqual(found["containers"], ["gio-a", "db"])
        self.assertEqual(found["services"], ["a", "b", "c"])

    def test_a_service_and_a_container_are_one_namespace_with_the_aliases(self):
        """All three are names that the lab network answers to: a unit that takes the name of another's service as a container
        name or as an alias would answer for it."""
        owned = self.owned({("addon", "a-one"): unit("One", "other", ["one"], ["echo"]),
                            ("addon", "b-two"): unit("Two", "other", ["two"], ["one"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {("addon", "a-one"): "Same name as Echo"})
        owned = self.owned({("addon", "a-one"): unit("One", "other", ["gio-echo"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {("addon", "a-one"): "Same name as Echo"})
        owned = self.owned({("addon", "b-two"): unit("Two", "other", ["two"], ["one"])})
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {("addon", "b-two"): "Same name as One"})
        owned = self.owned({("addon", "b-two"): unit("Two", "other", ["two"], [], ["one", "gio-one"])})   # a volume is another kind of name
        self.assertEqual(resolve.collisions(self.ORDER, owned, {}), {})

    def test_the_name_of_the_owner_is_cut(self):
        long = "x" * 100000
        owned = self.owned({("addon", "echo"): unit(long + "\n\x00", "default", ["echo"]), ("addon", "a-one"): unit("One", "other", ["echo"])})
        found = resolve.collisions(self.ORDER, owned, {})[("addon", "a-one")]
        self.assertLess(len(found), 100)
        self.assertTrue(found.startswith("Same name as xxx") and found.endswith("\u2026"))
        self.assertEqual(resolve.shown("  a\tb\n\x00c "), "a b c")
        self.assertEqual(resolve.shown("abcdef", 4), "abc\u2026")
        self.assertEqual(resolve.shown(None), "None")


class Audience(Case):

    def test_a_rank_for_each_audience_and_any_doubt_is_private(self):
        self.assertEqual([resolve.rank(audience) for audience in ("public", "private", "folder", None, "", 3)], [0, 1, 1, 1, 1, 1])

    def test_a_unit_depends_on_its_own_rank_or_a_lower_one(self):
        for unit_rank, dependency, blocked in ((0, 0, False), (0, 1, True), (1, 0, False), (1, 1, False)):
            with self.subTest(unit=unit_rank, dependency=dependency):
                self.assertEqual(resolve.audience_blocked(unit_rank, dependency), blocked)


class Needs(Case):

    CATALOGS = {"hub": {"name": "Hub", "version": "1.0.0", "state": "uptodate",
                        "requires_catalogs": {"partner": {"name": "Partner Bank", "url": "https://example.invalid/p.git", "min": "2.0.0"},
                                              "gravitee": {"name": "Gravitee public", "url": "https://example.invalid/g.git", "min": "1.0.0"}}}}
    INCLUDE = ".lab/catalogs/partner/addons/ledger/compose.yml"
    ENTRY = {"id": "partner", "name": "Partner Bank", "url": "https://example.invalid/p.git", "min": "2.0.0"}

    def needs(self, catalogs=None, includes=None, missing=(), ns="hub"):
        return resolve.catalog_needs({"ns": ns, "includes": includes if includes is not None else [self.INCLUDE]},
                                     dict(self.CATALOGS, **(catalogs or {})), list(missing))

    def test_a_catalog_that_is_not_added_is_missing(self):
        self.assertEqual(self.needs(missing=[self.INCLUDE]), [dict(self.ENTRY, have=None, reason="missing")])

    def test_a_missing_version_says_there_is_no_copy(self):
        """A catalog that was added and never downloaded has no version, and it is `failed` (Try again), never `old` (Update)."""
        for state, error, reason in (("downloading", None, "downloading"), ("downloading", "unreachable", "downloading"),
                                     ("unreachable", "unreachable", "failed"), ("noaccess", None, "failed"),
                                     ("needs_git", None, "failed"), ("wrong_catalog", "no catalog.yml", "failed"), ("checking", None, "downloading"),
                                     ("added", None, "downloading")):
            for version in (None, "", 0):
                catalogs = {"partner": {"name": "Partner", "version": version, "state": state, "error": error}}
                with self.subTest(state=state, version=version):
                    found = self.needs(catalogs, missing=[self.INCLUDE])
                    self.assertEqual([(item["reason"], item["have"]) for item in found], [(reason, version)])
                    self.assertEqual(found[0]["name"], "Partner Bank")
                    self.assertEqual([item["reason"] for item in self.needs(catalogs)], [reason])

    def test_a_catalog_that_has_a_copy_is_old_or_fine_whatever_its_state_says(self):
        for state in ("uptodate", "unreachable", "noaccess", "checking"):
            catalogs = {"partner": {"name": "Partner", "version": "1.0.0", "state": state, "error": "x" if state == "unreachable" else None}}
            with self.subTest(state=state):
                self.assertEqual([item["reason"] for item in self.needs(catalogs)], ["old"])
                catalogs["partner"]["version"] = "2.0.0"
                self.assertEqual(self.needs(catalogs), [])

    def test_a_catalog_added_that_lost_the_file_is_gone(self):
        catalogs = {"partner": {"name": "Partner", "version": "2.1.0", "state": "uptodate"}}
        found = self.needs(catalogs, missing=[self.INCLUDE])
        self.assertEqual(found, [dict(self.ENTRY, have="2.1.0", reason="gone", unit="ledger")])

    def test_a_catalog_older_than_the_floor_is_old(self):
        catalogs = {"partner": {"name": "Partner", "version": "1.9.9", "state": "uptodate"}}
        self.assertEqual(self.needs(catalogs), [dict(self.ENTRY, have="1.9.9", reason="old")])
        catalogs["partner"]["version"] = "2.0.0"
        self.assertEqual(self.needs(catalogs), [])
        catalogs["partner"]["version"] = "10.0.0"
        self.assertEqual(self.needs(catalogs), [])
        catalogs["partner"]["version"] = "not a version"
        self.assertEqual([item["reason"] for item in self.needs(catalogs)], ["old"])

    def test_the_catalog_of_the_unit_itself_is_never_needed(self):
        self.assertEqual(self.needs(includes=[".lab/catalogs/hub/addons/x/compose.yml"], missing=[".lab/catalogs/hub/addons/x/compose.yml"]), [])

    def test_a_catalog_it_does_not_declare_gives_nothing_to_add(self):
        self.assertEqual(self.needs(includes=[".lab/catalogs/stranger/addons/x/compose.yml"],
                                    missing=[".lab/catalogs/stranger/addons/x/compose.yml"]), [])

    def test_a_personal_unit_declares_nothing_and_is_described_by_the_catalog_alone(self):
        found = resolve.catalog_needs({"ns": "local", "includes": [".lab/catalogs/gravitee/addons/kazoo/compose.yml"]},
                                      {"gravitee": {"name": "Gravitee public", "version": "1.2.0", "state": "uptodate"}},
                                      [".lab/catalogs/gravitee/addons/kazoo/compose.yml"])
        self.assertEqual(found, [{"id": "gravitee", "name": "Gravitee public", "url": None, "min": None, "have": "1.2.0",
                                  "reason": "gone", "unit": "kazoo"}])
        missing = resolve.catalog_needs({"ns": "local", "includes": [".lab/catalogs/gravitee/addons/kazoo/compose.yml"]}, {},
                                        [".lab/catalogs/gravitee/addons/kazoo/compose.yml"])
        self.assertEqual([(item["id"], item["reason"]) for item in missing], [("gravitee", "missing")])

    def test_each_catalog_once_in_the_order_of_its_namespace(self):
        includes = [".lab/catalogs/partner/addons/a/compose.yml", ".lab/catalogs/gravitee/addons/b/compose.yml",
                    ".lab/catalogs/partner/addons/c/compose.yml"]
        found = self.needs(includes=includes, missing=includes)
        self.assertEqual([item["id"] for item in found], ["gravitee", "partner"])

    def test_a_target_that_is_not_a_unit_file_still_names_its_catalog(self):
        found = self.needs(includes=[".lab/catalogs/partner/addons/ledger/odd/compose.yml"],
                           missing=[".lab/catalogs/partner/addons/ledger/odd/compose.yml"])
        self.assertEqual([item["reason"] for item in found], ["missing"])

    def test_what_is_not_a_path_is_skipped(self):
        self.assertEqual(self.needs(includes=[None, 7, "", "../x"], missing=[None, 3]), [])
        self.assertEqual(resolve.catalog_needs({}, {}, []), [])


class Gateway(Case):

    def addon(self, platform="cloud", **more):
        return dict({"gateway": {"platform": platform, "service": "gw", "token": "T"}}, **more)

    def test_the_first_in_the_precedence_that_can_run_wins(self):
        units = {"alpha": self.addon(), "hyssop": self.addon(), "zeta": self.addon()}
        self.assertEqual(resolve.gateway_addon(units, "cloud", list(units)), "alpha")
        self.assertEqual(resolve.gateway_addon(units, "cloud", order=["zeta", "alpha", "hyssop"]), "zeta")

    def test_a_unit_that_cannot_run_is_not_a_candidate(self):
        for more in ({"blocked": {"reasons": ["x"]}}, {"verdict": {"state": "blocked"}}, {"compat": "new"}, {"compat": "old"},
                     {"needs_catalogs": [{"id": "x"}]}):
            units = {"first": self.addon(**more), "second": self.addon()}
            with self.subTest(more=more):
                self.assertEqual(resolve.gateway_addon(units, "cloud", list(units)), "second")
        self.assertEqual(resolve.gateway_addon({"first": self.addon(blocked=None, compat="ok", needs_catalogs=[],
                                                                    verdict={"state": "ok"})}, "cloud", ["first"]), "first")

    def test_none_when_nothing_runs_the_gateway_of_that_kind(self):
        self.assertIsNone(resolve.gateway_addon({}, "cloud", []))
        self.assertIsNone(resolve.gateway_addon({"a": self.addon("other")}, "cloud", ["a"]))
        self.assertIsNone(resolve.gateway_addon({"a": {"gateway": None}, "b": {}, "c": None, "d": {"gateway": "cloud"}}, "cloud", "abcd"))

    def test_an_id_the_order_names_and_the_units_lack_is_skipped(self):
        self.assertEqual(resolve.gateway_addon({"a": self.addon()}, "cloud", order=["ghost", "a"]), "a")


class SameItem(Case):

    MINE = {"id": "local/bank", "kind": "playground", "name": "Bank", "services": ["bakery-api", "bakery-web"]}
    NAMELESS = {"id": "local/x", "name": "", "services": []}
    EMPTY = {"id": "local/x", "kind": "setup", "name": "Pair", "services": []}

    def test_the_same_kind_name_and_services_under_another_id_is_the_same_item(self):
        for changes, same in (({}, True), ({"services": ["bakery-web", "bakery-api"]}, True), ({"name": "  Bank "}, True),
                              ({"name": "Bank 2"}, False), ({"name": "bank"}, False), ({"services": ["bakery-api"]}, False),
                              ({"services": ["bakery-api", "bakery-web", "bank-db"]}, False), ({"kind": "addon"}, False)):
            with self.subTest(changes=changes):
                self.assertEqual(resolve.same_item(self.MINE, dict(self.MINE, id="@acme/bank", **changes)), same)

    def test_what_is_not_a_twin(self):
        for one, other in ((self.MINE, self.MINE), (self.NAMELESS, dict(self.NAMELESS, id="@a/x")),
                           (dict(self.NAMELESS, name=None), dict(self.NAMELESS, id="@a/x", name=None)), (None, {}), ({}, "x")):
            with self.subTest(one=one, other=other):
                self.assertFalse(resolve.same_item(one, other))

    def test_the_twin_of_a_unit_with_no_services_is_a_unit_with_none(self):
        self.assertTrue(resolve.same_item(self.EMPTY, dict(self.EMPTY, id="@a/x", services=None)))


if __name__ == "__main__":
    unittest.main()

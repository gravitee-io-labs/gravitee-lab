"""starred: what is starred on this machine, and how a star follows its item when it is renamed, becomes a catalog's or is
deleted, in the temporary project folder of test_personal. No Docker."""

import json
import threading
import unittest

from lab_ui import paths
from lab_ui.library import personal, starred

from .test_personal import Folder


class Stars(Folder):

    def setUp(self):
        super().setUp()
        self.own()

    def saved(self):
        return json.loads(self.text(starred.FILE))

    def test_starred_and_unstarred(self):
        self.assertEqual(starred.read(), {"addon": set(), "setup": set(), "playground": set()})
        self.assertEqual(starred.star(self.project, "addon", "kazoo", True), {})
        starred.star(self.project, "addon", "local/whoami", True)
        starred.star(self.project, "playground", "welcome", True)
        starred.star(self.project, "addon", "kazoo", True)   # twice is once
        self.assertEqual(self.saved(), {"addon": ["kazoo", "local/whoami"], "playground": ["welcome"]})
        starred.star(self.project, "playground", "welcome", False)
        starred.star(self.project, "setup", "overlook", False)   # not starred: nothing changes
        self.assertEqual(self.saved(), {"addon": ["kazoo", "local/whoami"]})

    def test_two_stars_at_once_are_both_kept(self):
        # the server answers each request in its own thread: two stars sent together each read the file, then write it
        def star(kind, uid):
            together.wait()
            starred.star(self.project, kind, uid, True)

        for _ in range(20):
            (self.root / starred.FILE).unlink(missing_ok=True)
            together = threading.Barrier(2)
            threads = [threading.Thread(target=star, args=one) for one in (("addon", "kazoo"), ("playground", "welcome"))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(self.saved(), {"addon": ["kazoo"], "playground": ["welcome"]})

    def test_the_state_says_it_of_every_item(self):
        starred.star(self.project, "setup", "overlook", True)
        state = {kind + "s": [{"id": uid} for uid in self.project[kind + "s"]] for kind in paths.KINDS}
        starred.mark(state)
        self.assertEqual({x["id"] for x in state["setups"] if x["starred"]}, {"overlook"})
        self.assertFalse(any(x["starred"] for x in state["addons"] + state["playgrounds"]))

    def test_only_what_the_project_has(self):
        with self.assertRaisesRegex(paths.NotFound, "No add-on nope"):
            starred.star(self.project, "addon", "nope", True)
        self.assertFalse((self.root / starred.FILE).exists())

    def test_a_file_cut_short_is_kept_aside_before_a_star_replaces_it(self):
        cut = '{"addon": ["kazoo", "local/whoami"], "playground": ["wel'
        self.write(starred.FILE, cut)
        starred.star(self.project, "playground", "welcome", True)
        self.assertEqual(self.saved(), {"playground": ["welcome"]})
        self.assertEqual([one.read_text(encoding="utf-8") for one in (self.root / ".lab").glob("starred.json.bad-*")], [cut])

    def test_a_file_that_does_not_read_stars_nothing(self):
        empty = {"addon": set(), "setup": set(), "playground": set()}
        for text, found in (("{", empty), ("[]", empty), ('{"addon": "kazoo", "setup": [1, "overlook"]}',
                                                          {**empty, "setup": {"overlook"}})):
            self.write(starred.FILE, text)
            self.assertEqual(starred.read(), found, text)

    def test_renamed_it_keeps_its_star(self):
        starred.star(self.project, "setup", "local/mine", True)
        personal.save_setup(self.project, "Other name", "", ["kiosk"], sid="local/mine")
        self.assertEqual(self.saved(), {"setup": ["local/other-name"]})

    def test_become_a_catalogs_it_keeps_its_star_under_the_new_id(self):
        starred.star(self.project, "addon", "local/whoami", True)
        starred.star(self.project, "addon", "kazoo", True)
        starred.moved("addon", "local/whoami", "@acme-hub/whoami")
        self.assertEqual(self.saved(), {"addon": ["@acme-hub/whoami", "kazoo"]})
        starred.moved("addon", "local/whoami", "@acme-hub/whoami")   # again: nothing left to move
        self.assertEqual(self.saved(), {"addon": ["@acme-hub/whoami", "kazoo"]})

    def test_where_the_new_id_is_starred_already_the_two_are_one(self):
        starred.star(self.project, "addon", "local/whoami", True)
        self.write(starred.FILE, json.dumps({"addon": ["local/whoami", "whoami"]}))
        starred.moved("addon", "local/whoami", "whoami")
        self.assertEqual(self.saved(), {"addon": ["whoami"]})

    def test_a_star_of_another_kind_is_not_moved(self):
        starred.star(self.project, "setup", "local/mine", True)
        starred.moved("addon", "local/mine", "mine")
        self.assertEqual(self.saved(), {"setup": ["local/mine"]})

    def test_nothing_starred_nothing_written(self):
        starred.moved("addon", "local/whoami", "whoami")
        starred.moved("addon", "local/whoami")
        self.assertFalse((self.root / starred.FILE).exists())

    def test_the_file_is_replaced_whole_and_a_file_that_does_not_read_is_left(self):
        starred.star(self.project, "addon", "local/whoami", True)
        self.assertEqual([p.name for p in (self.root / ".lab").iterdir() if p.name.endswith(".tmp")], [])
        self.write(starred.FILE, "not json")
        starred.moved("addon", "local/whoami", "whoami")   # what it cannot read it does not replace
        self.assertEqual(self.text(starred.FILE), "not json")


if __name__ == "__main__":
    unittest.main()

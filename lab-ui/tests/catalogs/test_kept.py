"""catalogs/kept.py: the person's settings that no item holds any more, kept in a folder of the Lab's own, shown, and deleted only
at the person's word."""

from unittest import mock

from lab_ui import paths
from lab_ui.catalogs import kept

from .. import Case


class Kept(Case):

    def setUp(self):
        self.folder(paths)

    def made(self, key, item="playgrounds/evil", text="EVIL_LEVEL=debug\n", name=None):
        source = self.root / "old" / item
        (source / "secrets").mkdir(parents=True, exist_ok=True)
        (source / ".env").write_text(text)
        (source / "secrets/key").write_text("k\n")
        return kept.keep(key, "abc", [(source / ".env", f"{item}/.env"), (source / "secrets", f"{item}/secrets")],
                         {item: name} if name else None)

    def made_file(self, name):
        file = self.root / "loose" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("A=1\n")
        return file

    def test_what_is_kept_is_listed_where_it_came_from_and_goes_at_the_persons_word(self):
        reads = []
        self.patch(kept.paths, "read_record", lambda path, real=kept.paths.read_record: reads.append(path) or real(path))
        self.assertEqual((kept.listed(), reads), ([], []), "nothing kept: the record is not read")
        where, failed = self.made("evil")
        self.made(kept.LOCAL, "addons/echo-tool", name="Echo Tool")
        self.assertEqual(failed, [])
        reads.clear()
        rows = kept.listed()
        self.assertEqual(len(reads), 1, "the record is read once, not once for each folder")
        self.assertEqual(sorted((row["from"], row["items"]) for row in rows),
                         [("Personal", [{"name": "Echo Tool", "kinds": ["Settings", "Secrets"]}]),
                          ("evil", [{"name": "evil", "kinds": ["Settings", "Secrets"]}])], "by the name recorded when it was kept")
        self.assertEqual(sorted(row["personal"] for row in rows), [False, True])
        named, _ = kept.keep("kiosk-demo", "abc", [(self.made_file("x"), "playgrounds/bank/.env")], {"playgrounds/bank": "Bank"},
                             "Kiosk demo")
        self.assertEqual(next(row["from"] for row in kept.listed() if row["folder"] == named.rsplit("/", 1)[-1]), "Kiosk demo",
                         "the imported playground's name, not its id")
        name = where.rsplit("/", 1)[-1]
        self.assertEqual(kept.remove(name), {})
        self.assertFalse((self.root / where).exists())
        self.assertNotIn("evil", kept.record()["kept"], "its line goes with it")
        for bad in ("../x", "evil", "", None, "evil-0a1b2c3d/../.."):
            with self.subTest(bad=bad), self.assertRaises(paths.NotFound):
                kept.remove(bad)

    def test_a_setting_never_goes_over_one_that_is_there_and_a_place_it_cannot_take_never_raises(self):
        source = self.root / "a" / "secrets"
        source.mkdir(parents=True)
        (source / "tls").write_text("a file\n")
        (self.root / "b").mkdir()
        (self.root / "b" / "secrets").write_text("a file where a folder must be\n")
        self.assertFalse(kept.carry(source / "tls", self.root / "b" / "secrets" / "tls", self.root / "b"))
        self.assertTrue((source / "tls").is_file(), "it stays where it is")
        (self.root / "c").mkdir()
        (self.root / "c" / "tls").write_text("theirs\n")
        self.assertFalse(kept.carry(source / "tls", self.root / "c" / "tls", self.root / "c"))
        self.assertEqual((self.root / "c" / "tls").read_text(), "theirs\n")

    def test_a_setting_never_goes_through_a_link_on_its_way(self):
        source = self.root / "a" / "secrets"
        source.mkdir(parents=True)
        (source / "tls").write_text("a file\n")
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.root / "item").mkdir()
        (self.root / "item" / "secrets").symlink_to(elsewhere)
        self.assertFalse(kept.carry(source / "tls", self.root / "item" / "secrets" / "tls", self.root / "item"))
        self.assertEqual(list(elsewhere.iterdir()), [], "nothing lands where the link leads")
        self.assertTrue((source / "tls").is_file(), "it stays where it is")
        (self.root / "linked").symlink_to(elsewhere)
        self.assertFalse(kept.carry(source / "tls", self.root / "linked" / "tls", self.root / "linked"), "the folder itself is no link")
        self.assertTrue(kept.carry(source / "tls", self.root / "item" / "own" / "tls", self.root / "item"))

    def test_a_copy_where_a_rename_is_refused_keeps_links_as_links(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "big").write_text("not the person's\n")
        state = self.root / "item" / ".state"
        state.mkdir(parents=True)
        (state / "created.json").write_text("[]\n")
        (state / "far").symlink_to(outside)
        (state / "gone").symlink_to(self.root / "nowhere")
        (self.root / "item" / "link").symlink_to(outside / "big")
        with mock.patch.object(kept.os, "rename", side_effect=PermissionError):
            self.assertTrue(kept.carry(state, self.root / "k" / ".state", self.root / "k"), "a dangling link fails nothing")
            self.assertTrue(kept.carry(self.root / "item" / "link", self.root / "k" / "link", self.root / "k"))
        self.assertEqual((self.root / "k" / ".state" / "created.json").read_text(), "[]\n")
        for rel in (".state/far", ".state/gone", "link"):
            self.assertTrue((self.root / "k" / rel).is_symlink(), f"{rel}: the link, not what it leads to")
        self.assertTrue((outside / "big").is_file(), "what a link leads to is untouched")

    def test_the_list_is_answered_whatever_goes_or_breaks_while_it_is_read(self):
        self.made("evil")
        base = self.root / kept.KEPT_DIR
        (base / "gone-0a1b2c3d").symlink_to(self.root / "nowhere")
        listed = kept.listed()
        self.assertEqual([row["from"] for row in listed], ["evil"])

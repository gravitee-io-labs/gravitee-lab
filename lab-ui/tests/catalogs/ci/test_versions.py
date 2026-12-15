"""`catalog.py ci versions-plan`, `versions-record` and `versions-release`: the steps of the module versions.yml. Only what the plan
asked is recorded, in the record of the playground of the catalog given (results.json), what works in its file too, and the release
raises the patch number."""

import datetime
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab_ui.catalogs.ci import versions
from tests import Case

SET = {"APIM_VERSION": "4.12.25", "APIM_REGISTRY": "graviteeio"}
JOB = {"item": "playground:shop", "versions": json.dumps(SET, sort_keys=True), "name": "Shop on APIM_VERSION 4.12.25"}
FILE = """x-gravitee:
  kind: playground
  name: Shop
  tested:
    - APIM_VERSION: "4.13.1"
      APIM_REGISTRY: graviteeio
  consoles: [shop]
"""
BUILT = {"playgrounds": {"shop": {"name": "Shop", "catalog": "acme", "tested": [{"APIM_VERSION": "4.13.1", "APIM_REGISTRY": "graviteeio"}],
                                  "requires": {"images": {"APIM_VERSION": "4.12"}}}}}


class Steps(Case):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        self.catalog = self.folder / "catalog"
        (self.catalog / "playgrounds" / "shop").mkdir(parents=True)
        self.compose = self.catalog / "playgrounds" / "shop" / "compose.yml"
        self.compose.write_text(FILE, encoding="utf-8")
        self.patch(versions, "_catalog", side_effect=lambda path: (Path(path).resolve(), "acme"))

    def result(self, name, item=JOB["item"], found=SET, code=0):
        path = self.folder / name
        path.write_text(json.dumps({"item": item, "versions": json.dumps(found), "code": code}), encoding="utf-8")
        return str(path)

    def run_step(self, main, *argv, **seams):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), stdout=out, stderr=err, **seams)
        return code, out.getvalue(), err.getvalue()

    def test_the_plan_names_each_job(self):
        tags = {"APIM_VERSION": ["4.13.1", "4.12.25", "4.11.31"]}
        code, out, _ = self.run_step(versions.plan_main, str(self.catalog), project=BUILT, tags=lambda built, key, registry: tags[key])
        self.assertEqual((code, out), (0, "Shop on APIM_VERSION 4.12.25\nShop on APIM_VERSION 4.13.1\n"),
                         "4.11 is below what it requires; its own set is tried again on its files")

    def test_only_a_job_of_the_plan_with_the_exit_code_of_a_run_counts(self):
        err = io.StringIO()
        found = versions.outcomes([JOB], [self.result("ok.json"), self.result("failed.json", code=1),
                                          self.result("other.json", item="playground:bank"),
                                          self.result("more.json", found={**SET, "PATH": "/tmp"}), self.result("odd.json", code=137)], err)
        self.assertEqual([code for _, code in found], [0, 1])
        self.assertEqual(err.getvalue().count("Not a job of the plan"), 2)
        self.assertEqual(err.getvalue().count("Not an exit code of a run"), 1)

    def record(self, reload):
        plan = self.folder / "plan.json"
        plan.write_text(json.dumps({"include": [JOB]}), encoding="utf-8")
        (self.folder / "results").mkdir(exist_ok=True)
        self.result("results/ok.json")
        return self.run_step(versions.record_main, str(self.catalog), "--plan", str(plan), "--results", str(self.folder / "results"),
                             project=BUILT, reload=reload)

    def test_the_record_writes_the_file_of_the_playground_in_the_catalog_given_and_reads_it_again(self):
        after = {"playgrounds": {"shop": {**BUILT["playgrounds"]["shop"], "tested": [SET, BUILT["playgrounds"]["shop"]["tested"][0]]}}}
        code, out, err = self.record(lambda: after)
        self.assertEqual((code, out, err), (0, "Shop: tested on APIM_VERSION 4.12.25\n", ""))
        self.assertEqual(self.compose.read_text(encoding="utf-8"), FILE.replace("  tested:\n", '''  tested:
    - APIM_VERSION: "4.12.25"
      APIM_REGISTRY: graviteeio
'''))

    def test_a_file_that_does_not_read_as_meant_is_put_back_and_nothing_is_pushed(self):
        for after in ({"playgrounds": {"shop": BUILT["playgrounds"]["shop"]}},
                      {"playgrounds": {"shop": {**BUILT["playgrounds"]["shop"], "name": "Shop 2", "tested": [SET, BUILT["playgrounds"]["shop"]["tested"][0]]}}}):
            with self.subTest(after=after):
                code, out, err = self.record(lambda after=after: after)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("nothing is written", err)
                self.assertEqual(self.compose.read_text(encoding="utf-8"), FILE)

    def test_a_file_written_another_way_is_left_out_and_said_and_the_others_are_recorded(self):
        self.compose.write_bytes(FILE.replace("\n", "\r\n").encode("utf-8"))
        target = self.folder / "output"
        target.write_text("", encoding="utf-8")
        with mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(target)}):
            code, out, err = self.record(lambda: BUILT)
        self.assertEqual((code, out), (0, "Results recorded\n"), "what ran is in the record all the same")
        self.assertIn("playgrounds/shop/compose.yml is left out: its line ends are not LF", err)
        self.assertIn("left_out=1\n", target.read_text(encoding="utf-8"))

    def outputs(self, results, reload=None):
        """Records `results` [(set, code)] of a plan of those sets, with the GitHub run around it: (code, out, err, {output: value}).
        A code None is a job that wrote no result."""
        jobs = [{"item": JOB["item"], "versions": json.dumps(found, sort_keys=True),
                 "name": f"Shop on APIM_VERSION {found['APIM_VERSION']}"} for found, _ in results]
        plan = self.folder / "plan.json"
        plan.write_text(json.dumps({"include": jobs}), encoding="utf-8")
        folder = self.folder / "results"
        folder.mkdir(exist_ok=True)
        for index, (found, code) in enumerate(results):
            if code is not None:
                self.result(f"results/{index}.json", found=found, code=code)
        target = self.folder / "output"
        target.write_text("", encoding="utf-8")
        run = {"GITHUB_OUTPUT": str(target), "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "acme/catalog",
               "GITHUB_RUN_ID": "7"}
        with mock.patch.dict("os.environ", run):
            code, out, err = self.run_step(versions.record_main, str(self.catalog), "--plan", str(plan), "--results", str(folder),
                                         project=BUILT, reload=reload or (lambda: BUILT), lab="abc")
        said = dict(line.split("=", 1) for line in target.read_text(encoding="utf-8").splitlines())
        return code, out, err, said

    def recorded(self):
        return json.loads((self.compose.parent / "results.json").read_text(encoding="utf-8"))["results"]

    def test_a_set_that_fails_goes_in_the_record_and_its_page_opens_an_issue_of_its_minor_version_and_releases_the_catalog(self):
        failing = {"APIM_VERSION": "4.14.0", "APIM_REGISTRY": "graviteeio"}
        code, out, _, said = self.outputs([(failing, 1), ({**SET, "APIM_VERSION": "4.12.26"}, 2)])
        self.assertEqual((code, out), (0, "Shop: does not work on APIM_VERSION 4.14.0\n"))
        self.assertEqual(json.loads(said["failing"]), [{"title": "Shop does not work on Gravitee 4.14",
                                                       "body": "Shop does not work on APIM_VERSION 4.14.0: https://github.com/acme/catalog/actions/runs/7"}])
        self.assertEqual(said["tested"], "true", "a Lab now says it fails on these versions")
        self.assertEqual([(one["versions"]["APIM_VERSION"], one["result"], one["lab"]) for one in self.recorded()],
                         [("4.14.0", "fails", "abc"), ("4.12.26", "not tried", "abc")])
        page = (self.catalog / "docs" / "compatibility.md").read_text(encoding="utf-8")
        self.assertIn("| APIM_VERSION 4.14.0 | Fails ([run](https://github.com/acme/catalog/actions/runs/7)) |", page)
        self.assertIn("| APIM_VERSION 4.12.26 | Not tried ([run](https://github.com/acme/catalog/actions/runs/7)) |", page)

    def test_the_same_result_again_and_a_run_not_tried_are_recorded_without_a_release(self):
        self.outputs([(SET, 1)])
        code, out, _, said = self.outputs([(SET, 1), ({**SET, "APIM_VERSION": "4.12.26"}, 2)])
        self.assertEqual((code, said.get("tested")), (0, None))
        self.assertEqual(len(self.recorded()), 2, "one result for each set: the newest")

    def test_a_set_that_works_closes_the_issue_of_its_minor_version_and_releases_the_catalog(self):
        after = {"playgrounds": {"shop": {**BUILT["playgrounds"]["shop"], "tested": [SET, BUILT["playgrounds"]["shop"]["tested"][0]]}}}
        code, out, _, said = self.outputs([(SET, 0)], reload=lambda: after)
        self.assertEqual((code, out), (0, "Shop: tested on APIM_VERSION 4.12.25\n"))
        self.assertEqual((said["tested"], json.loads(said["fixed"])[0]["title"]), ("true", "Shop does not work on Gravitee 4.12"))
        self.assertIn("| APIM_VERSION 4.12.25 | Works ([run](https://github.com/acme/catalog/actions/runs/7)) |",
                      (self.catalog / "docs" / "compatibility.md").read_text(encoding="utf-8"))
        self.assertEqual(self.recorded()[0]["run"], "https://github.com/acme/catalog/actions/runs/7", "a pass keeps its run too")

    def test_a_set_of_its_file_that_now_fails_goes_and_the_newest_of_its_line_that_works_takes_its_place(self):
        older = {**SET, "APIM_VERSION": "4.13.0"}
        (self.compose.parent / "results.json").write_text(json.dumps({"results": [
            {"versions": older, "result": "works", "date": "2026-12-01"},
            {"versions": BUILT["playgrounds"]["shop"]["tested"][0], "result": "works", "date": "2026-12-02"}]}), encoding="utf-8")
        after = {"playgrounds": {"shop": {**BUILT["playgrounds"]["shop"], "tested": [older]}}}
        jobs = [{"item": JOB["item"], "versions": json.dumps(BUILT["playgrounds"]["shop"]["tested"][0], sort_keys=True),
                 "name": "Shop on APIM_VERSION 4.13.1"}]
        plan = self.folder / "plan.json"
        plan.write_text(json.dumps({"include": jobs}), encoding="utf-8")
        (self.folder / "results").mkdir()
        self.result("results/0.json", found=BUILT["playgrounds"]["shop"]["tested"][0], code=1)
        code, out, _ = self.run_step(versions.record_main, str(self.catalog), "--plan", str(plan), "--results", str(self.folder / "results"),
                                     project=BUILT, reload=lambda: after, lab="abc")
        self.assertEqual(code, 0)
        self.assertIn('- APIM_VERSION: "4.13.0"', self.compose.read_text(encoding="utf-8"))
        self.assertNotIn('"4.13.1"', self.compose.read_text(encoding="utf-8"))
        self.assertEqual({one["versions"]["APIM_VERSION"]: one["result"] for one in self.recorded()}, {"4.13.1": "fails", "4.13.0": "works"})

    def test_a_job_that_wrote_no_result_is_said_and_the_others_are_recorded(self):
        after = {"playgrounds": {"shop": {**BUILT["playgrounds"]["shop"], "tested": [SET, BUILT["playgrounds"]["shop"]["tested"][0]]}}}
        code, out, err, said = self.outputs([(SET, 0), ({**SET, "APIM_VERSION": "4.14.0"}, None)], reload=lambda: after)
        self.assertEqual((code, out, err), (0, "Shop: tested on APIM_VERSION 4.12.25\n", "No result: Shop on APIM_VERSION 4.14.0\n"))
        self.assertEqual((said["missing"], said["tested"]), ("1", "true"))

    def test_the_commit_of_the_lab_is_empty_when_git_cannot_say_it(self):
        for answer, commit in (((0, "abc"), "abc"), ((128, "fatal: not a git repository"), ""), ((None, ""), "")):
            with self.subTest(answer=answer), mock.patch.object(versions.updates, "_git", return_value=answer):
                self.assertEqual(versions.lab_commit(), commit)

    def test_a_set_is_tried_again_once_the_playground_or_the_lab_changed_and_not_before(self):
        tags = {"APIM_VERSION": ["4.13.1", "4.12.25"]}
        def plan(lab):
            return self.run_step(versions.plan_main, str(self.catalog), project=BUILT, lab=lab,
                                 tags=lambda built, key, registry: tags[key])[1]

        both = "Shop on APIM_VERSION 4.12.25\nShop on APIM_VERSION 4.13.1\n"
        self.outputs([(SET, 1), (BUILT["playgrounds"]["shop"]["tested"][0], 0)])
        self.assertEqual(plan("abc"), "Every playground is tested on the newest versions\n")
        self.compose.write_text(self.compose.read_text(encoding="utf-8").replace('"4.13.1"', '"4.13.0"'), encoding="utf-8")
        self.assertEqual(plan("abc"), "Every playground is tested on the newest versions\n", "its tested is the record's own")
        (self.compose.parent / "results.json").write_text((self.compose.parent / "results.json").read_text(encoding="utf-8") + "\n",
                                                          encoding="utf-8")
        self.assertEqual(plan("abc"), "Every playground is tested on the newest versions\n", "and so is its record")
        self.assertEqual(plan("def"), both, "another Lab")
        (self.compose.parent / "seed.yaml").write_text("fixed: true\n", encoding="utf-8")
        self.assertEqual(plan("abc"), both, "a file of the playground changed")

    def test_a_run_not_tried_keeps_the_result_of_its_set_and_is_tried_again_the_next_day(self):
        other = {**SET, "APIM_VERSION": "4.13.1"}
        self.outputs([(SET, 0), (other, 2)])
        self.outputs([(SET, 2), (other, 2)])
        self.assertEqual({one["versions"]["APIM_VERSION"]: one["result"] for one in self.recorded()},
                         {"4.12.25": "works", "4.13.1": "not tried"}, "an image that could not be built says nothing of the versions")
        def plan(night):
            return self.run_step(versions.plan_main, str(self.catalog), project=BUILT, lab="abc", night=night,
                                 tags=lambda built, key, registry: ["4.13.1", "4.12.25"])[1]

        today = datetime.date.today().toordinal()
        self.assertNotIn("4.13.1", plan(today))
        self.assertIn("Shop on APIM_VERSION 4.13.1\n", plan(today + 1))

    def git(self, *command):
        subprocess.run(["git", "-C", str(self.catalog), *command], check=True, capture_output=True)

    def test_the_release_raises_the_patch_number_past_the_newest_tag(self):
        (self.catalog / "catalog.yml").write_text("x-gravitee-catalog:\n  id: acme\n  version: 1.2.2\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x")
        code, out, _ = self.run_step(versions.release_main, str(self.catalog))
        self.assertEqual((code, out), (0, ""), "a catalog with no release is followed commit by commit: no tag")
        self.git("tag", "v1.2.2")
        code, out, _ = self.run_step(versions.release_main, str(self.catalog))
        self.assertEqual((code, out), (0, "1.2.3\n"))
        self.assertIn("version: 1.2.3", (self.catalog / "catalog.yml").read_text(encoding="utf-8"))

    def test_the_release_keeps_the_line_ends_of_catalog_yml(self):
        (self.catalog / "catalog.yml").write_bytes(b"x-gravitee-catalog:\r\n  id: acme\r\n  schema: 1\r\n  version: 1.2.2\r\n  lab: 1\r\n")
        self.git("init", "-q")
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x")
        self.git("tag", "v1.2.2")
        code, out, _ = self.run_step(versions.release_main, str(self.catalog))
        self.assertEqual((code, out), (0, "1.2.3\n"))
        self.assertEqual((self.catalog / "catalog.yml").read_bytes(),
                         b"x-gravitee-catalog:\r\n  id: acme\r\n  schema: 1\r\n  version: 1.2.3\r\n  lab: 1\r\n")

    def test_a_catalog_yml_the_release_cannot_change_is_said_in_one_line(self):
        (self.catalog / "catalog.yml").write_text("x-gravitee-catalog:\n  id: acme\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x")
        self.git("tag", "v1.0.0")
        code, out, err = self.run_step(versions.release_main, str(self.catalog))
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("catalog.py ci: catalog.yml has no single version line"), err)

    def test_a_release_its_maintainers_prepared_takes_the_record_with_it(self):
        (self.catalog / "catalog.yml").write_text("x-gravitee-catalog:\n  id: acme\n  version: 1.3.0\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x")
        self.git("tag", "v1.2.2")
        code, out, _ = self.run_step(versions.release_main, str(self.catalog))
        self.assertEqual((code, out), (0, ""))
        self.assertIn("version: 1.3.0", (self.catalog / "catalog.yml").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

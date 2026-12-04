"""The page and the Lab UI as files, without running them: what a module imports exists and what it exports is
imported, the routes the page calls exist, the sprite has the icons the page draws and nothing more, every class of
the stylesheets is used and every class the page writes is styled, every color of a rule is a token, Enter in a dialog of
the page presses its action, every script of a CDN is pinned and checked by its hash, nothing of the page needs a script
or a style the policy of its address would refuse, and every module is valid JavaScript."""

import http.client
import itertools
import json
import re
import shutil
import subprocess
import threading
import unittest
from pathlib import Path

from lab_ui.server import api

from .. import Case

LAB_UI = Path(__file__).resolve().parents[2]
WEB = LAB_UI / "web"
MODULES = sorted((WEB / "js").rglob("*.js"))
INDEX = (WEB / "index.html").read_text()

IMPORT = re.compile(r'^import\s+(?:\{([^}]*)\}\s+from\s+)?"([^"]+)";', re.M)
LAZY_IMPORT = re.compile(r'\bimport\("([^"]+)"\)')
EXPORT = re.compile(r"^export\s+(?:async\s+)?(?:const|let|function|class)\s+([\w$]+)", re.M)
API_PATH = re.compile(r"""[`"'](/api/[^`"'?\s]*)""")   # up to its query string
PLACEHOLDER = re.compile(r"\$\{[^}]*\}")
# What a ${...} of a path may stand for: an id, a job id, an action, a kind of item
SAMPLES = ("abc", "0a1b2c3d", "start", "restart", "addon")
SYMBOL = re.compile(r'<symbol id="i-([\w-]+)"')
ICON_CALL = re.compile(r"\bicon\(([^()]*)\)")
ICON_USE = re.compile(r'href="#i-([\w-]+)"')
CLASS = re.compile(r"\.(-?[a-zA-Z_][\w-]*)")
CLASS_ATTRIBUTE = re.compile(r'\bclass="((?:[^"$]|\$\{[^}]*\})*)"')   # its value, with its ${...} whole
CHOICE = re.compile(r'(?:\?|:|\|\||\?\?)\s*"([\w -]*)"')   # a class a ${...} picks: `cond ? "on" : ""`
COMMENT = re.compile(r"<!--.*?-->|/\*.*?\*/|(?<![:\w\"'`\\/])//[^\n]*", re.S)   # not a // inside an address or a string
SCRIPT_CALL = re.compile(r"\bloadScript\(([^()]*)\)")
STYLE_CALL = re.compile(r"\bloadStyle\(")
HASH = re.compile(r'^const (\w+) = "(sha384-[A-Za-z0-9+/]{64})";', re.M)   # the sha384 of a file, in base64
CDN = re.compile(r'^const \w+ = "(https://[^"]+)"', re.M)


def name(file):
    return file.relative_to(WEB).as_posix()


def imported(source):
    """What a module imports: (the path as written, the names it takes from there)."""
    for names, path in IMPORT.findall(source):
        yield path, [part.split(" as ")[0].strip() for part in names.split(",") if part.strip()]


def code(text):
    """A file of the page as it runs: without its comments, in which a class or an icon named is not one used."""
    return COMMENT.sub("", text)


PAGE = code(INDEX) + "".join(code(module.read_text()) for module in MODULES)   # every file of the page, as one text


def sheets():
    """The rules of each stylesheet without their comments and declarations: just the selectors."""
    found = {}
    for sheet in sorted((WEB / "css").glob("*.css")):
        text = re.sub(r"/\*.*?\*/", "", sheet.read_text(), flags=re.S)
        found[sheet] = re.sub(r"\{[^{}]*\}", "", text)
    return found


def written(source):
    """The classes the class="..." attributes of a file write, and the starts of the ones a template builds (`lv-${level}`)."""
    names, starts = set(), set()
    for value in CLASS_ATTRIBUTE.findall(source):
        for expression in PLACEHOLDER.findall(value):
            for choice in CHOICE.findall(expression):
                names.update(choice.split())
        for word in PLACEHOLDER.sub("\0", value).split():
            if word.endswith("\0") and word != "\0":
                starts.add(word[:-1])
            elif "\0" not in word:
                names.add(word)
    return names, starts


class Imports(Case):

    def test_every_import_finds_its_file_and_its_names(self):
        for module in MODULES:
            source = module.read_text()
            for path in LAZY_IMPORT.findall(source):
                self.assertTrue((module.parent / path).is_file(), f"{name(module)} imports {path}")
            self.assertEqual(len(IMPORT.findall(source)), len(re.findall(r"^import\b", source, re.M)),
                             f"{name(module)} has an import written in a form this test does not read")
            for path, names in imported(source):
                target = module.parent / path
                self.assertTrue(target.is_file(), f"{name(module)} imports {path}")
                exported = set(EXPORT.findall(target.read_text()))
                for wanted in names:
                    self.assertIn(wanted, exported, f"{name(module)} imports {wanted} from {path}")

    def test_every_export_is_imported(self):
        taken = {((module.parent / path).resolve(), wanted) for module in MODULES
                 for path, names in imported(module.read_text()) for wanted in names}
        for module in MODULES:
            unused = [export for export in EXPORT.findall(module.read_text()) if (module, export) not in taken]
            self.assertFalse(unused, f"{name(module)} exports what no module imports")

    def test_the_page_finds_its_styles_and_its_script(self):
        for path in re.findall(r'(?:href|src)="/((?:css|js)/[^"]+)"', INDEX):
            self.assertTrue((WEB / path).is_file(), path)


class Routes(Case):

    def test_the_id_of_an_item_is_written_in_its_path_as_it_is(self):
        # The routes take the slash of `local/hotels` and `@catalog/hotels`: an id written %2F is a 404 (the terminal was)
        for module in MODULES:
            self.assertNotRegex(module.read_text(), r"/api/(?:playgrounds|addons|setups)/\$\{encodeURIComponent\(",
                                f"{name(module)} writes the id of an item with encodeURIComponent in its path")

    def test_only_the_store_asks_a_platform_for_its_check(self):
        # store.cloud.read keeps the one record the pages and the dialogs say, and waits for a read that began before an action: a check
        # asked anywhere else would be said by nothing else, or answer with what the platform held before
        for module in MODULES:
            if module != WEB / "js" / "core.js":
                self.assertNotRegex(module.read_text(), r"/api/platforms/\$\{[^}]*\}/check", f"{name(module)} asks a platform for its check")

    def test_every_api_path_is_a_route(self):
        patterns = [pattern for _, pattern, _ in api.ROUTES]
        for module in MODULES:
            for path in API_PATH.findall(module.read_text()):
                template = PLACEHOLDER.sub("{}", path)
                filled = (template.format(*values)
                          for values in itertools.product(SAMPLES, repeat=template.count("{}")))
                self.assertTrue(any(pattern.fullmatch(candidate) for candidate in filled for pattern in patterns),
                                f"{name(module)} calls {path}")


class Agreements(Case):
    """What the page says in the server's words must be what the server says."""

    def test_the_reasons_a_catalog_item_cannot_run_are_said_as_the_server_refuses_with_them(self):
        """Use the catalog version waits, in the menu of the item, with the reasons the server refuses with when the catalog's item cannot
        run here (contribute.use_catalog_version): the same cases (tests/js/cannot-run.json) go through that function and through the
        menu of the page (lists.test.mjs), so that the two cannot say it two ways."""
        from lab_ui.catalogs import contribute
        cases = json.loads((LAB_UI / "tests" / "web" / "js" / "cannot-run.json").read_text())
        self.assertGreaterEqual(len(cases), 6)
        for case in cases:
            with self.subTest(case["about"]):
                self.assertEqual(contribute._cannot_run(case["unit"]), case["why"])


class Icons(Case):

    def test_every_icon_is_in_the_sprite(self):
        sprite = set(SYMBOL.findall(INDEX))
        for file in [WEB / "index.html", *MODULES]:
            source = file.read_text()
            used = set(ICON_USE.findall(source))
            for arguments in ICON_CALL.findall(source):   # icon("play"), icon(paused ? "play" : "pause")
                used.update(re.findall(r'"([\w-]+)"', arguments))
            self.assertFalse(used - sprite, f"{name(file)} draws icons the sprite does not have")

    def test_every_icon_of_the_sprite_is_drawn(self):
        # Its name between quotes anywhere counts: a page also takes an icon from data ({icon: "link"})
        for symbol in SYMBOL.findall(INDEX):
            drawn = f'href="#i-{symbol}"' in PAGE or re.search(rf"""[`"']{symbol}[`"']""", PAGE)
            self.assertTrue(drawn, f"the sprite has {symbol}, which nothing draws")


class Tooltips(Case):

    def test_nothing_has_the_browsers_title(self):
        # The one tooltip of the Lab UI is its own (data-tip, and data-why for a control that waits): the browser's title waits a
        # second, ignores the theme and the keyboard. The document's <title> and document.title name the tab.
        for file in [WEB / "index.html", *MODULES]:
            source = code(file.read_text())
            self.assertEqual(re.findall(r"\stitle=", source), [], f"{name(file)} writes a title attribute")
            self.assertEqual(re.findall(r"(?<!document)\.title\s*=(?!=)", source), [], f"{name(file)} sets a title")
            self.assertEqual(re.findall(r"setAttribute\(\s*[\"']title", source), [], f"{name(file)} sets a title")


class Dialogs(Case):

    def test_enter_in_a_dialog_of_the_page_presses_its_action(self):
        # Enter submits a form through its first submit button, hidden or not: any other button that is one would answer for it
        dialogs = re.findall(r'<dialog id="([\w-]+)"[^>]*>\s*<form method="dialog">(.*?)</form>', INDEX, re.S)
        self.assertTrue(dialogs, "the page's dialogs are found")
        for dialog, form in dialogs:
            submits = [button for button in re.findall(r"<button\b[^>]*>", form) if 'type="button"' not in button]
            self.assertEqual([re.search(r'id="([\w-]+)"', button)[1] for button in submits], [f"{dialog}-ok"], dialog)


# A version said in words ("API Management 4.12", "Gravitee 4.13.0"): what a platform runs changes with time, so a page reads it from
# data, never from a sentence. Looked for in the strings of a module, without the addresses they hold.
STRING = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`')
VERSION = re.compile(r"\b[A-Za-z]{2,} v?\d+\.\d+\b")
ADDRESS = re.compile(r"https?://\S+")


class Generic(Case):

    def test_no_page_says_a_version_in_words(self):
        # "API Management 4.12" or "without Gamma" is true at one time only: a version a page shows comes from the state or a
        # read, as the Dashboard's products and the reasons the server gives a playground
        for file in MODULES:
            strings = [ADDRESS.sub("", found) for found in STRING.findall(code(file.read_text()))]
            said = sorted({match for text in strings for match in VERSION.findall(text)})
            self.assertEqual(said, [], f"{name(file)} says a version in words")


class Styles(Case):

    def test_every_class_of_the_stylesheets_is_used(self):
        # A class a module builds (`lv-${level}`) counts by what comes before the ${
        built = tuple(re.findall(r"([\w-]+-)\$\{", PAGE))
        for sheet, selectors in sheets().items():
            for found in sorted(set(CLASS.findall(selectors))):
                used = re.search(rf"(?<![\w-]){found}(?![\w-])", PAGE) or found.startswith(built)
                self.assertTrue(used, f"{name(sheet)} styles .{found}, which nothing draws")

    def test_every_class_the_page_writes_has_a_rule(self):
        styled = {found for selectors in sheets().values() for found in CLASS.findall(selectors)}
        for file in [WEB / "index.html", *MODULES]:
            source = code(file.read_text())
            self.assertEqual(len(CLASS_ATTRIBUTE.findall(source)), len(re.findall(r'\bclass="', source)),
                             f"{name(file)} has a class attribute written in a form this test does not read")
            names, starts = written(source)
            self.assertFalse(names - styled, f"{name(file)} writes classes no stylesheet has a rule for: {sorted(names - styled)}")
            for start in sorted(starts):
                self.assertTrue(any(found.startswith(start) for found in styled), f"{name(file)} builds {start}..., which no rule styles")


    def test_no_rule_is_declared_twice_in_one_place(self):
        """One selector has one rule in its context (the same @media or @container): a second is a style that two changes
        wrote, and which of them wins is by order alone."""
        for sheet in sorted((WEB / "css").glob("*.css")):
            text = re.sub(r"/\*.*?\*/", "", sheet.read_text(), flags=re.S)
            stack, head, seen = [], "", set()
            for char in text:
                if char == "{":
                    stack.append(" ".join(head.split()))
                    head = ""
                elif char == "}":
                    selector = stack.pop()
                    if head.strip() and not selector.startswith("@"):
                        context = tuple(item for item in stack if item.startswith("@"))
                        self.assertFalse((selector, context) in seen, f"{name(sheet)} declares {selector} twice {' '.join(context)}")
                        seen.add((selector, context))
                    head = ""
                else:
                    head += char

    def test_every_color_of_a_rule_is_a_token(self):
        """A color is a token of base.css, which the dark theme redefines: a literal (#fff) stays as it is in the dark, where the
        surface it sits on is not. A mask's shape and the shade of a hover toward black (color-mix) are no color of their own."""
        for sheet in sorted((WEB / "css").glob("*.css")):
            if sheet.name == "base.css":
                continue
            text = re.sub(r"/\*.*?\*/", "", sheet.read_text(), flags=re.S)
            for block in re.findall(r"\{([^{}]*)\}", text):
                for declaration in block.split(";"):
                    prop, _, value = declaration.partition(":")
                    if "mask" in prop:
                        continue
                    value = re.sub(r"url\([^)]*\)|color-mix\((?:[^()]|\([^()]*\))*\)", "", value)
                    self.assertNotRegex(value, r"#[0-9a-fA-F]{3,8}\b", f"{name(sheet)} writes a color literal: {declaration.strip()}")


class Libraries(Case):

    def test_every_script_of_a_cdn_is_loaded_with_the_hash_of_its_file(self):
        calls = 0
        for module in MODULES:
            if module.name == "core.js":   # where loadScript is made
                continue
            source = code(module.read_text())
            hashes = {constant for constant, _ in HASH.findall(source)}
            loads = SCRIPT_CALL.findall(source)
            for url in CDN.findall(source) if loads else []:
                self.assertRegex(url, r"[@/]\d+\.\d+\.\d+/", f"{name(module)} loads {url}, which names no exact version")
            for arguments in loads:
                calls += 1
                self.assertIn(arguments.rpartition(",")[2].strip(), hashes, f"{name(module)} loads {arguments} with no sha384 hash")
        self.assertEqual(calls, 6, "marked, DOMPurify and Mermaid for a guide, Monaco's loader for the editor, xterm and its fit addon for the terminal")

    def test_loadscript_asks_the_browser_to_check_the_hash(self):
        core = (WEB / "js" / "core.js").read_text()
        self.assertTrue("export function loadScript(src, integrity) {" in core, "loadScript takes the hash of the file")
        self.assertTrue(re.search(r'\{\s*src, integrity, crossOrigin: "anonymous"', core), "and asks the browser to check it")


def pinned(url):
    """What a policy needs to allow one pinned file: the directory of its exact version, with its trailing slash, which a policy takes as a
    prefix. The page may then load that package at that version and nothing else the CDN serves (an origin alone would let a script that
    finds its way into a guide load any package of it). An address with no version in it is allowed whole."""
    found = re.match(r"(https://[^/]+/.*?[@/]\d+\.\d+\.\d+/)", url)
    return found[1] if found else url


def script_sources():
    """What the page loads a script from, besides itself: the pinned directories of the CDN libraries it loads with their hash (the
    constants of the modules that call loadScript) and the address of any script tag of index.html that names one."""
    found = {pinned(url) for url in re.findall(r'<script\b[^>]*\ssrc="(https://[^"]+)"', INDEX)}
    for module in MODULES:
        source = code(module.read_text())
        if module.name != "core.js" and SCRIPT_CALL.search(source):
            found.update(pinned(url) for url in CDN.findall(source))
    return found


def script_origins():
    """The origins of those sources."""
    return {re.match(r"https://[^/]+", source)[0] for source in script_sources()}


def editor_sources():
    """What the editor's CDN also serves the page: the stylesheet and the icon font of Monaco, loaded from the directory its script comes
    from, so that style-src and font-src name that directory too."""
    return {pinned(url) for url in CDN.findall(code((WEB / "js" / "dialogs" / "editor.js").read_text()))}


def style_sources():
    """What the page loads a stylesheet from: the directory of the editor's, and those of the CDN libraries that the other modules load with
    `loadStyle` (xterm's, for the terminal)."""
    found = set(editor_sources())
    for module in MODULES:
        source = code(module.read_text())
        if module.name not in ("core.js", "editor.js") and STYLE_CALL.search(source):
            found.update(pinned(url) for url in CDN.findall(source))
    return found


def writes_styles():
    """Whether the page writes a style the policy must allow inline: a style attribute in its markup or a style tag."""
    return any(re.search(r"\sstyle=|<style\b", code(file.read_text())) for file in [WEB / "index.html", *MODULES])


def worker_schemes():
    """The schemes the worker of the editor starts from: Monaco's is wrapped in an address of data, or of a blob."""
    editor = code((WEB / "js" / "dialogs" / "editor.js").read_text())
    return [scheme for scheme, uses in (("blob:", "new Blob("), ("data:", "data:text/javascript")) if uses in editor]


def wanted_policy():
    """The policy the page needs, from its files: scripts from itself and the pinned directories of the CDN libraries it loads, never inline;
    styles inline only because the page writes some, and the editor's stylesheet from its CDN; the editor's icon font; images from itself and
    data; requests to itself; frames of the consoles on this machine; the worker of the editor; nothing as an object, a base or a form; and
    never framed. The server's header is this, word for word."""
    editor, styles = sorted(editor_sources()), sorted(style_sources())
    return "; ".join([
        "default-src 'self'",
        f"script-src 'self' {' '.join(sorted(script_sources()))}",
        f"style-src 'self'{''.join(' ' + source for source in styles)}{' ' + chr(39) + 'unsafe-inline' + chr(39) if writes_styles() else ''}",
        f"font-src 'self'{''.join(' ' + source for source in editor)}",
        "img-src 'self' data:",
        "connect-src 'self'",
        "frame-src http://localhost:* http://127.0.0.1:*",
        f"worker-src 'self' {' '.join(worker_schemes())}",
        "object-src 'none'", "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'"])


class Policy(Case):
    """The page is HTML in the origin that holds the keys to Docker: it runs only scripts it loaded itself, so that a guide (or anything else
    that finds its way into a page) cannot add one. What it needs of a policy is read from its files; the answer of the server must say
    that, and no more."""

    def test_the_page_runs_no_inline_script_and_its_first_script_is_a_file_that_runs_before_the_modules(self):
        """The theme and the menu are set before anything is drawn, by web/js/boot.js: a classic script, in the order of the page, ahead of the
        modules, which wait. index.html has no other script than the two files."""
        scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", INDEX, re.S)
        self.assertEqual([re.search(r'\ssrc="([^"]+)"', attributes)[1] for attributes, _ in scripts], ["/js/boot.js", "/js/main.js"])
        self.assertEqual([body.strip() for _, body in scripts], ["", ""], "no script is written in the page")
        boot, main = (attributes for attributes, _ in scripts)
        self.assertNotRegex(boot, r"\b(type|defer|async)\b", "a classic script runs where it stands, before the page is drawn")
        self.assertIn('type="module"', main)
        self.assertEqual(len(re.findall(r"<script\b", INDEX)), 2)
        # ... and it reaches nothing but the page and the browser's storage: no import, no export, no request
        boot_code = code((WEB / "js" / "boot.js").read_text())
        self.assertNotRegex(boot_code, r"(?m)^(import|export)\b|\bfetch\(|\bXMLHttpRequest\b", "boot.js is a classic script")

    def test_no_markup_of_the_page_has_a_handler_a_script_address_or_a_script_made_of_text(self):
        """A policy without 'unsafe-inline' and 'unsafe-eval' refuses an attribute that holds a handler, a javascript: address, eval and the
        constructor of a function; none of the page's files writes one."""
        for file in [WEB / "index.html", *MODULES]:
            source = code(file.read_text())
            self.assertEqual(re.findall(r"""\son[a-z]+\s*=\s*["'`]""", source), [], f"{name(file)} writes a handler in markup")
            self.assertEqual(re.findall(r"javascript\s*:", source, re.I), [], f"{name(file)} writes a javascript: address")
            self.assertEqual(re.findall(r"\beval\s*\(|\bnew\s+Function\s*\(|\bdocument\.write\(", source), [], f"{name(file)} makes a script of text")

    def test_the_scripts_are_loaded_from_a_file_of_the_page_or_from_the_pinned_directories_of_the_cdn_libraries_that_have_a_hash(self):
        self.assertEqual(sorted(script_origins()), ["https://cdn.jsdelivr.net", "https://cdnjs.cloudflare.com"])
        sources = sorted(script_sources())
        self.assertEqual(len(sources), 6, "marked, DOMPurify and Mermaid, Monaco, and xterm with its fit addon")
        for source in sources:
            self.assertRegex(source, r"^https://[^/]+/.+[@/]\d+\.\d+\.\d+/$", f"{source} is the directory of one version, not the whole of a CDN")
        self.assertTrue(re.search(r"\bloadScript\(", (WEB / "js" / "dialogs" / "editor.js").read_text()))
        self.assertEqual(sorted(editor_sources()), [source for source in sources if "monaco" in source], "the editor's stylesheet and icon font come from where its script does")
        self.assertTrue(writes_styles(), "a style attribute is written (a bar's width, a link's), so the policy of styles allows inline ones")
        self.assertEqual(worker_schemes(), ["data:"], "the editor wraps the worker of its CDN in an address of data")


class Burst(Case):
    """A page asks for all its modules at once, each over a connection of its own, and the loop that accepts them may be late:
    every one is answered, as a module that is not leaves the page empty. Only macOS resets what overflows the listen queue;
    Linux drops it and the client tries again, so the test fails without the fix only on a Mac."""

    def test_every_module_is_served_when_they_are_asked_for_together_before_the_server_accepts(self):
        server = api.Server(("127.0.0.1", 0), api.Handler)
        self.addCleanup(server.server_close)
        late = threading.Timer(0.5, lambda: threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start())
        late.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(late.join)
        answers = {}

        def get(path):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            try:
                connection.request("GET", path)
                answers[path] = connection.getresponse().status
            except OSError as error:
                answers[path] = type(error).__name__
            finally:
                connection.close()
        threads = [threading.Thread(target=get, args=("/" + module.relative_to(WEB).as_posix(),)) for module in MODULES]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual({path: answer for path, answer in answers.items() if answer != 200}, {})
        self.assertEqual(len(answers), len(MODULES))


class Syntax(Case):

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_every_module_is_valid_javascript(self):
        for module in MODULES:
            check = subprocess.run(["node", "--input-type=module", "--check"], input=module.read_text(),
                                   capture_output=True, text=True, timeout=60)
            self.assertEqual(check.returncode, 0, f"{name(module)}: {check.stderr}")


if __name__ == "__main__":
    unittest.main()

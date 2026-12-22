"""Git de verdad contra un repositorio local: ramas, cambios hechos a mano y subidas que se cruzan."""

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.helpers import good_draft
from tests.test_laravel import BLOG_PHP, VIEW
from vca import demo, drafts
from vca.sites import ManualChanges, NothingToPublish, SiteData, SiteError
from vca.sites.base import NETWORK_ERROR_RE
from vca.sites.laravel import LaravelSite
from vca.sites.markdown import PRESETS, MarkdownSite

SLUG = "nginx-proxy-inverso"
FILE = f"content/blog/{SLUG}.md"
BRANCH = "contenido/prueba"


@unittest.skipUnless(shutil.which("git"), "hace falta git")
class GitCase(unittest.TestCase):
    """Los repositorios se preparan una vez por clase y cada test trabaja sobre una copia."""

    @classmethod
    def setUpClass(cls):
        cls.template = Path(tempfile.mkdtemp(prefix="vca-test-"))
        cls.addClassCleanup(demo.remove, cls.template)
        cls.seed(cls.template)
        cls.build(cls.template).sync()
        demo.run_git(cls.template, "clone", "--quiet", "github.git", "a-mano")

    def setUp(self):
        folder = Path(tempfile.mkdtemp(prefix="vca-test-"))
        self.addCleanup(demo.remove, folder)
        self.tmp = folder / "x"
        shutil.copytree(self.template, self.tmp)
        for clone in ("estado/site", "a-mano"):
            config = self.tmp / clone / ".git" / "config"
            text = config.read_text(encoding="utf-8")
            for name in {str(self.template), str(self.template).replace("\\", "\\\\"), self.template.as_posix()}:
                text = text.replace(name, self.tmp.as_posix())
            config.write_text(text, encoding="utf-8")
        self.remote = self.tmp / "github.git"
        self.site = self.build(self.tmp)
        self.draft = drafts.finalize(drafts.clean(good_draft()))

    @classmethod
    def seed(cls, folder):
        demo.create_site(folder)

    @classmethod
    def build(cls, folder):
        return MarkdownSite(folder / "estado" / "site", "o/r", "ghp_secreto", "main", "git", "Agente", "agente@localhost",
                            remote=str(folder / "github.git"), preset=PRESETS["markdown"])

    def by_hand(self, branch, files, remove=()):
        """Lo que haría el dueño desde GitHub: un commit suyo en una rama."""
        folder = self.tmp / "a-mano"
        demo.run_git(folder, "fetch", "--quiet", "origin")
        demo.run_git(folder, "checkout", "--quiet", "-B", branch, f"origin/{branch}")
        for name in remove:
            (folder / name).unlink()
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
        demo.run_git(folder, "add", "-A")
        demo.run_git(folder, "commit", "--quiet", "-m", "A mano")
        demo.run_git(folder, "push", "--quiet", "origin", branch)

    def upload(self, slug="nuevo", kind="new", day="2026-11-02", expected=None):
        entry = {"slug": slug, "title": "t", "excerpt": "e", "category": "Sistemas", "date": day, "reading": "5 min", "modified": day}
        paths = self.site.write_article(slug, self.draft, entry, kind, self.site.load())
        sha = self.site.commit(BRANCH, paths, "blog: prueba")
        self.site.push(BRANCH, self.site.remote_head(BRANCH) if expected is None else expected)
        return sha


class BranchTest(GitCase):
    def test_push_creates_and_updates_the_branch(self):
        first = self.upload()
        self.assertEqual(self.site.remote_head(BRANCH), first)
        self.site.sync()
        second = self.upload(day="2026-11-03")
        self.assertEqual(self.site.remote_head(BRANCH), second)
        self.assertEqual(self.site.changed_files(BRANCH), ["content/blog/nuevo.md"])
        self.assertIn("date: 2026-11-03", self.site.read_at(BRANCH, "content/blog/nuevo.md"))
        self.assertEqual(self.site.git("log", "-1", "--format=%an <%ae>", f"origin/{BRANCH}"), "Agente <agente@localhost>")

    def test_a_commit_pushed_meanwhile_is_never_lost(self):
        head = self.upload()
        self.by_hand(BRANCH, {"content/blog/nuevo.md": "---\ntitle: Mío\n---\n\nMío\n"})
        with self.assertRaises(SiteError) as caught:  # todavía no se ha sincronizado: cree que la rama sigue en `head`
            self.upload(day="2026-11-04", expected=head)
        self.assertTrue(caught.exception.transient, caught.exception)
        self.site.sync()
        self.assertIn("Mío", self.site.read_at(BRANCH, "content/blog/nuevo.md"))
        self.assertNotEqual(self.site.remote_head(BRANCH), head)

    def test_sync_recovers_from_an_interrupted_operation(self):
        (self.site.dir / FILE).write_text("a medias", encoding="utf-8")
        (self.site.dir / "content/blog/suelto.md").write_text("suelto", encoding="utf-8")
        (self.site.dir / ".git" / "index.lock").write_text("", encoding="utf-8")
        self.site.sync()
        self.assertFalse((self.site.dir / "content/blog/suelto.md").exists())
        self.assertIn("proxy inverso", (self.site.dir / FILE).read_text(encoding="utf-8"))

    def test_deleted_branches_disappear(self):
        self.upload()
        demo.run_git(self.remote, "update-ref", "-d", f"refs/heads/{BRANCH}")
        self.site.sync()
        self.assertEqual(self.site.remote_head(BRANCH), "")

    def test_nothing_to_publish(self):
        self.upload()
        self.by_hand("main", {"content/blog/nuevo.md": self.site.read_at(BRANCH, "content/blog/nuevo.md")})
        self.site.sync()
        paths = self.site.adopt(BRANCH, "nuevo", "new", "2026-11-02")
        with self.assertRaises(NothingToPublish):
            self.site.commit(BRANCH, paths, "x")

    def test_changed_in_base(self):
        self.upload(SLUG, "improve")
        self.assertFalse(self.site.changed_in_base(BRANCH, FILE))
        self.by_hand("main", {"README.md": "x"})
        self.site.sync()
        self.assertFalse(self.site.changed_in_base(BRANCH, FILE))
        self.by_hand("main", {FILE: "---\ntitle: Otra cosa\n---\n\nHola\n"})
        self.site.sync()
        self.assertTrue(self.site.changed_in_base(BRANCH, FILE))

    def test_in_base_when_everything_has_been_copied_by_hand(self):
        self.assertFalse(self.site.in_base(BRANCH))
        self.upload()
        self.assertFalse(self.site.in_base(BRANCH))
        self.by_hand("main", {"content/blog/nuevo.md": self.site.read_at(BRANCH, "content/blog/nuevo.md"), "README.md": "x"})
        self.site.sync()
        self.assertTrue(self.site.in_base(BRANCH))

    def test_the_token_is_not_written_to_disk(self):
        for path in (self.site.dir / ".git").glob("*"):
            if path.is_file():
                self.assertNotIn(b"ghp_secreto", path.read_bytes())
        self.assertNotIn("ghp_secreto", self.site.git("config", "--list", "--local"))

    def test_errors_never_show_the_token(self):
        self.site.remote = str(self.tmp / "ghp_abcdefghijklmnopqrstuvwxyz0123456789")
        self.site.dir = self.tmp / "otro" / "site"
        with self.assertRaises(SiteError) as caught:
            self.site.sync()
        self.assertIn("git clone ha fallado", str(caught.exception))
        self.assertNotIn("ghp_abc", str(caught.exception))
        self.assertFalse(caught.exception.transient)


class NetworkErrorTest(unittest.TestCase):
    def test_only_what_waiting_can_fix_is_retried(self):
        for text in ("Could not resolve host: github.com", "Failed to connect to github.com port 443: Could not connect to server",
                     "Couldn't connect to server", "Connection reset by peer", "Operation timed out", "The requested URL returned error: 503",
                     "! [rejected] x -> x (stale info)", "RPC failed; curl 56", "the remote end hung up unexpectedly"):
            self.assertTrue(NETWORK_ERROR_RE.search(text), text)
        for text in ("The requested URL returned error: 403", "Repository not found.", "Authentication failed for 'https://github.com/x'"):
            self.assertIsNone(NETWORK_ERROR_RE.search(text), text)


class AdoptMarkdownTest(GitCase):
    def test_text_corrected_by_hand_is_published_with_the_new_date(self):
        self.upload()
        text = self.site.read_at(BRANCH, "content/blog/nuevo.md")
        self.by_hand(BRANCH, {"content/blog/nuevo.md": text.replace("La respuesta corta", "Mi respuesta") + "\n<Video id=\"x\" />\n"})
        self.site.sync()
        paths = self.site.adopt(BRANCH, "nuevo", "new", "2026-11-05")
        out = (self.site.dir / paths[0]).read_text(encoding="utf-8")
        self.assertIn("Mi respuesta", out)
        self.assertIn('<Video id="x" />', out)
        self.assertIn("date: 2026-11-05", out)
        self.assertIn("Mi respuesta", self.site.read_branch(BRANCH, "nuevo").text)

    def test_what_surrounds_the_text_in_a_commit_and_in_a_branch(self):
        sha = self.upload()
        self.site.sync()
        drafted = self.site.frame(sha, "nuevo")
        self.assertEqual(self.site.frame(BRANCH, "nuevo"), drafted)
        text = self.site.read_at(sha, "content/blog/nuevo.md")
        self.by_hand(BRANCH, {"content/blog/nuevo.md": text.replace("title: ", "image: /a.png\ntitle: ")})
        self.site.sync()
        self.assertNotEqual(self.site.frame(BRANCH, "nuevo"), drafted)

    def test_other_files_are_not_touched(self):
        self.upload()
        self.by_hand(BRANCH, {"src/página.astro": "x"})
        self.site.sync()
        with self.assertRaisesRegex(ManualChanges, "src/página.astro"):
            self.site.adopt(BRANCH, "nuevo", "new", "2026-11-05")

    def test_article_moved_or_with_another_slug(self):
        self.upload()
        text = self.site.read_at(BRANCH, "content/blog/nuevo.md")
        self.by_hand(BRANCH, {"content/blog/2026/nuevo.md": text}, remove=["content/blog/nuevo.md"])
        self.site.sync()
        self.assertEqual(self.site.adopt(BRANCH, "nuevo", "new", "2026-11-05"), ["content/blog/2026/nuevo.md"])  # donde lo has puesto tú
        self.by_hand(BRANCH, {"content/blog/2026/nuevo.md": text.replace("---\n", "---\nslug: otro\n", 1)})
        self.site.sync()
        with self.assertRaisesRegex(ManualChanges, "No encuentro el artículo nuevo"):
            self.site.adopt(BRANCH, "nuevo", "new", "2026-11-05")

    def test_improvement_of_an_article_whose_file_has_another_name(self):
        self.by_hand("main", {"content/blog/viejo.md": "---\ntitle: Viejo\nslug: /guias/primero/\ndate: 2026-01-01\n---\n\nHola\n"})
        self.site.sync()
        self.assertEqual(self.upload("primero", "improve") and self.site.changed_files(BRANCH), ["content/blog/viejo.md"])
        self.site.sync()
        self.assertIn("La respuesta corta", self.site.read_branch(BRANCH, "primero").text)
        self.assertEqual(self.site.adopt(BRANCH, "primero", "improve", "2026-11-05"), ["content/blog/viejo.md"])
        text = self.site.read_at("main", "content/blog/viejo.md")  # tal cual: git lo vería como un cambio de nombre
        self.by_hand(BRANCH, {"content/blog/guias/viejo.md": text}, remove=["content/blog/viejo.md"])
        self.site.sync()
        with self.assertRaisesRegex(ManualChanges, "content/blog/viejo.md"):  # quitar el de siempre lo decides tú en GitHub
            self.site.adopt(BRANCH, "primero", "improve", "2026-11-05")

    def test_file_name_with_the_date(self):
        self.site.preset = PRESETS["jekyll"]
        self.by_hand("main", {"_posts/2026-01-01-uno.md": "---\ntitle: Uno\nlayout: post\n---\n\nUno\n"})
        self.site.sync()
        self.upload()
        self.site.sync()
        self.assertEqual(self.site.adopt(BRANCH, "nuevo", "new", "2026-11-09"), ["_posts/2026-11-09-nuevo.md"])


class AdoptLaravelTest(GitCase):
    REGISTRY, NEW, OLD = "app/Support/Blog.php", "resources/views/blog/nuevo.blade.php", "resources/views/blog/dos.blade.php"

    @classmethod
    def seed(cls, folder):
        work = folder / "web"
        for name, text in ((cls.REGISTRY, BLOG_PHP), (cls.OLD, VIEW)):
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_bytes(text.encode("utf-8"))
        demo.run_git(work, "init", "--quiet")
        demo.run_git(work, "add", "-A")
        demo.run_git(work, "commit", "--quiet", "-m", "Web")
        demo.run_git(folder, "clone", "--quiet", "--bare", "web", "github.git")

    @classmethod
    def build(cls, folder):
        site = LaravelSite(folder / "estado" / "site", "o/r", "", "main", "git", "Agente", "agente@localhost",
                           remote=str(folder / "github.git"))
        site.load = lambda: SiteData([{"slug": "dos", "image": "/img/dos.png", "path": "/blog/dos"}], ["DevOps"],  # sin PHP
                                     pages={"/servicios/apps-medida": "", "/blog/pnpm-vs-npm-ventajas": ""})
        return site

    def registry(self):
        return (self.site.dir / self.REGISTRY).read_text(encoding="utf-8")

    def test_only_the_article_is_taken_from_the_branch(self):
        # Mientras el PR esperaba, main ha publicado otro artículo: tiene que seguir ahí.
        self.upload()
        theirs = self.site.read_at(BRANCH, self.REGISTRY).replace("'title' => 't'", "'title' => 'Corregido a mano'")
        self.by_hand(BRANCH, {self.REGISTRY: theirs})
        main = BLOG_PHP.replace("        return [\n", "        return [\n            ['slug' => 'otro', 'date' => '2026-11-03'],\n", 1)
        self.by_hand("main", {self.REGISTRY: main})
        self.site.sync()
        self.assertEqual(self.site.adopt(BRANCH, "nuevo", "new", "2026-11-06"), [self.REGISTRY, self.NEW])
        source = self.registry()
        self.assertIn("'slug' => 'otro'", source)
        self.assertIn("'title' => 'Corregido a mano', 'excerpt' => 'e', 'category' => 'Sistemas', 'date' => '2026-11-06'", source)
        self.assertLess(source.index("'nuevo'"), source.index("'otro'"))

    def test_changes_in_the_entries_of_other_articles_are_not_lost(self):
        self.upload()
        theirs = self.site.read_at(BRANCH, self.REGISTRY)
        self.by_hand(BRANCH, {self.REGISTRY: theirs.replace("'excerpt' => 'Primero'", "'excerpt' => 'Corregido'")})
        self.site.sync()
        with self.assertRaisesRegex(ManualChanges, "otras partes de app/Support/Blog.php"):
            self.site.adopt(BRANCH, "nuevo", "new", "2026-11-06")

    def test_improvement_updates_only_the_modified_date(self):
        self.upload("dos", "improve")
        self.by_hand(BRANCH, {self.OLD: VIEW.replace("compañía", "familia")})
        self.site.sync()
        self.site.adopt(BRANCH, "dos", "improve", "2026-11-07")
        self.assertIn("'date' => '2026-11-02', 'modified' => '2026-11-07'", self.registry())
        self.assertIn("familia", (self.site.dir / self.OLD).read_text(encoding="utf-8"))

    def test_entry_removed_by_hand(self):
        self.upload()
        self.by_hand(BRANCH, {self.REGISTRY: BLOG_PHP, self.NEW: "x"})
        self.site.sync()
        with self.assertRaises(ManualChanges):
            self.site.adopt(BRANCH, "nuevo", "new", "2026-11-06")


if __name__ == "__main__":
    unittest.main()

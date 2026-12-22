"""La web vista desde el agente: qué hay publicado y cómo se escribe un artículo en su repositorio.

`Site` trabaja sobre un clon propio (VCA_STATE_DIR/site), nunca en la carpeta de la web en producción,
y resuelve lo común: git, ramas y cambios hechos a mano en un PR. Cada tecnología añade su formato en
una subclase: `LaravelSite` (registro Blog.php + vista Blade) y `MarkdownSite` (front matter + Markdown).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import re
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Set, Tuple

from ..article import Article
from ..drafts import Links, clean_path
from ..http import redact
from ..util import child_env

try:
    import fcntl
except ImportError:  # Windows, solo para desarrollo
    fcntl = None  # type: ignore[assignment]

NETWORK_COMMANDS = {"clone", "fetch", "push"}
# Un 4xx de GitHub (token sin permiso, repo que no existe) no se arregla esperando.
NETWORK_ERROR_RE = re.compile(
    r"could not resolve|connection|connect to|timed? ?out|early eof|rpc failed|hung up|returned error: (?:5\d\d|429)"
    r"|stale info", re.I)  # «stale info»: alguien ha subido otro commit entretanto; al repetir se tiene en cuenta


class SiteError(Exception):
    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


class ManualChanges(SiteError):
    """Alguien ha cambiado a mano algo que el agente pisaría si siguiera adelante."""


class OwnVersion(ManualChanges):
    """El PR lleva una versión tuya que se puede publicar, pero no redactar otra vez sin perder algo."""


class NothingToPublish(SiteError):
    """El artículo quedaría exactamente igual que el que ya hay en la rama principal."""


@dataclass
class SiteData:
    """Lo que hay publicado. Cada artículo lleva al menos slug, title, category, date y path."""

    posts: List[Dict[str, Any]]
    categories: List[str]
    services: List[Dict[str, Any]] = field(default_factory=list)
    projects: List[Dict[str, Any]] = field(default_factory=list)
    pages: Dict[str, str] = field(default_factory=dict)   # ruta tal como la sirve la web → título

    def post(self, slug: str) -> Optional[Dict[str, Any]]:
        return next((p for p in self.posts if p["slug"] == slug), None)

    def service(self, slug: str) -> Optional[Dict[str, Any]]:
        return next((s for s in self.services if s["slug"] == slug), None)

    def slug_at(self, path: str) -> str:
        """Slug del artículo que se sirve en esa ruta, o una cadena vacía si no es un artículo."""
        target = clean_path(path)
        return next((p["slug"] for p in self.posts if clean_path(p["path"]) == target), "")

    @property
    def post_slugs(self) -> Set[str]:
        return {p["slug"] for p in self.posts}

    @property
    def paths(self) -> Dict[str, str]:
        """Páginas a las que se puede enlazar: ruta limpia → ruta tal como la sirve la web."""
        return {clean_path(p): p for p in self.pages}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def write_lf(path: Path, text: str) -> None:
    """Escribe con finales LF. `Path.write_text(newline=…)` no existe hasta Python 3.10."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


class Site:
    #: Lenguajes que la web sabe colorear en un bloque de código.
    code_languages: Set[str] = set()
    #: Metadatos del borrador que esta web publica y otras no: se enseñan al revisarlo.
    own_metadata: Tuple[str, ...] = ()
    #: Rutas internas que se pueden escribir en un enlace sin riesgo para el formato de la web.
    safe_path = re.compile(r"^/(?:[a-z0-9][a-z0-9-]*(?:/[a-z0-9][a-z0-9-]*)*)?$")

    def __init__(self, directory: Path, repo: str, token: str, base: str, git_bin: str,
                 author_name: str, author_email: str, remote: str = ""):
        self.dir = Path(directory)
        self.token = token
        self.base = base
        self.git_bin = git_bin
        self.author_name = author_name
        self.author_email = author_email
        self.remote = remote or f"https://github.com/{repo}.git"
        self._mutex = threading.RLock()
        self._locked = False

    # --- lo que pone cada tecnología ---------------------------------------------

    def prompt_rules(self) -> str:
        """Reglas propias del formato, para el prompt de redacción."""
        return ""

    def load(self) -> SiteData:
        raise NotImplementedError

    def article_path(self, slug: str, day: str, category: str = "") -> str:
        """Ruta pública que tendría un artículo publicado ese día (AAAA-MM-DD)."""
        raise NotImplementedError

    def path_of(self, slug: str) -> str:
        """Ruta pública de un artículo de la copia de trabajo."""
        raise NotImplementedError

    def files(self, slug: str, kind: str, day: str) -> List[str]:
        """Archivos del repositorio que toca un artículo."""
        raise NotImplementedError

    def read_article(self, slug: str) -> Article:
        """El artículo de la copia de trabajo, en texto."""
        raise NotImplementedError

    def read_branch(self, branch: str, slug: str) -> Article:
        """El artículo tal como está en la rama del PR."""
        raise NotImplementedError

    def besides_text(self, ref: str, slug: str) -> str:
        """Lo que hay del artículo en una rama o en un commit, menos su texto y su fecha: metadatos, imágenes…"""
        raise NotImplementedError

    def frame(self, ref: str, slug: str) -> str:
        """Huella de lo que rodea al texto. Al pedir cambios solo se parte del texto: si lo demás lo has cambiado a
        mano, se perdería."""
        return digest(self.besides_text(ref, slug))

    def unsupported(self, post: Mapping[str, Any]) -> List[str]:
        """Lo que hay en un artículo publicado y se rompería al reescribirlo. Con algo así, no se puede mejorar."""
        return []

    def source(self, slug: str) -> str:
        """Todo lo que hay escrito en la copia de trabajo sobre un artículo, sin interpretar."""
        raise NotImplementedError

    def fingerprint(self, slug: str) -> str:
        """Huella de un artículo de la copia de trabajo: cambia si alguien lo toca."""
        return digest(self.source(slug))

    def check(self, draft: Mapping[str, Any], data: SiteData) -> List[str]:
        """Errores del borrador al convertirlo al formato de esta web."""
        raise NotImplementedError

    def write_article(self, slug: str, draft: Mapping[str, Any], entry: Mapping[str, Any], kind: str,
                      data: SiteData) -> List[str]:
        """Escribe el artículo en la copia de trabajo. Devuelve los archivos que cambia."""
        raise NotImplementedError

    def check_branch(self, branch: str, slug: str) -> None:
        """Lanza ManualChanges si en la rama del PR hay cambios en algo más que el artículo."""
        raise NotImplementedError

    def adopt(self, branch: str, slug: str, kind: str, day: str) -> List[str]:
        """Trae a la copia de trabajo el artículo tal como está en la rama del PR, con la fecha del día."""
        raise NotImplementedError

    def lint(self, paths: List[str]) -> None:
        """Comprobación rápida de lo escrito antes de subirlo; la buena la hace la CI de la web."""

    def links(self, data: SiteData, errors: Optional[List[str]] = None) -> Links:
        return Links(data.paths, self.safe_path, errors)

    # --- git -----------------------------------------------------------------------

    def _env(self) -> Dict[str, str]:
        env = child_env()
        env.update(
            GIT_TERMINAL_PROMPT="0",
            GIT_AUTHOR_NAME=self.author_name,
            GIT_AUTHOR_EMAIL=self.author_email,
            GIT_COMMITTER_NAME=self.author_name,
            GIT_COMMITTER_EMAIL=self.author_email,
        )
        if self.token:
            basic = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
            env.update(
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}",
            )
        return env

    def _git(self, *args: str, cwd: Optional[Path] = None) -> str:
        command = args[0]
        try:
            proc = subprocess.run(
                [self.git_bin, *args], cwd=str(cwd or self.dir), env=self._env(),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
            )
        except subprocess.TimeoutExpired:
            raise SiteError(f"git {command} no ha terminado en 300 s", transient=command in NETWORK_COMMANDS) from None
        if proc.returncode != 0:
            detail = redact((proc.stderr.strip() or proc.stdout.strip())[-500:])
            transient = command in NETWORK_COMMANDS and bool(NETWORK_ERROR_RE.search(detail))
            raise SiteError(f"git {command} ha fallado: {detail}", transient=transient)
        return proc.stdout

    def git(self, *args: str, cwd: Optional[Path] = None) -> str:
        return self._git(*args, cwd=cwd).strip()

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """Uno a la vez sobre el clon: los hilos de este proceso y, con el archivo, el servicio y la línea de órdenes."""
        with self._mutex:
            if self._locked or fcntl is None:
                yield
                return
            self.dir.parent.mkdir(parents=True, exist_ok=True)
            with open(self.dir.parent / "site.lock", "w") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                self._locked = True
                try:
                    yield
                finally:
                    self._locked = False

    def sync(self) -> None:
        """Clona si hace falta y deja el clon limpio en origin/<base>."""
        with self.lock():
            if not (self.dir / ".git").exists():
                self.dir.parent.mkdir(parents=True, exist_ok=True)
                self.git("clone", "--quiet", self.remote, str(self.dir), cwd=self.dir.parent)
            # Si mataron el proceso a mitad de una operación, git se niega a seguir hasta que se quita su bloqueo.
            stale = self.dir / ".git" / "index.lock"
            if stale.exists():
                stale.unlink()
            self.git("fetch", "--quiet", "--prune", "origin")
            self.git("checkout", "--quiet", "--force", "-B", self.base, f"origin/{self.base}")
            self.git("clean", "--quiet", "-fd")

    def remote_head(self, branch: str) -> str:
        """Último commit de la rama en GitHub según el último `sync`, o una cadena vacía si no existe."""
        return self.git("for-each-ref", "--format=%(objectname)", f"refs/remotes/origin/{branch}")

    @staticmethod
    def _ref(name: str) -> str:
        """Un commit, por su SHA, o una rama tal como está en GitHub, no la copia local."""
        return name if re.fullmatch(r"[0-9a-f]{40,64}", name) else f"origin/{name}"

    def changed_files(self, ref: str) -> List[str]:
        """Archivos que toca una rama o un commit desde que se separó de la base. De uno movido salen los dos nombres."""
        out = self._git("diff", "--name-only", "--no-renames", "-z", f"origin/{self.base}...{self._ref(ref)}")
        return [name for name in out.split("\0") if name]

    def read_at(self, ref: str, path: str) -> str:
        return self._git("show", f"{self._ref(ref)}:{path}")

    def fork(self, branch: str) -> str:
        """El commit de la rama principal del que sale la rama."""
        return self.git("merge-base", f"origin/{self.base}", f"origin/{branch}")

    def changed_in_base(self, branch: str, path: str) -> bool:
        """Si ese archivo ha cambiado en la rama principal después de crear la rama."""
        return bool(self.git("diff", "--name-only", self.fork(branch), f"origin/{self.base}", "--", path))

    def in_base(self, branch: str) -> bool:
        """Si la rama principal ya tiene, tal cual, todo lo que cambia la rama."""
        files = self.changed_files(branch) if self.remote_head(branch) else []
        return bool(files) and not self.git("diff", "--name-only", f"origin/{self.base}", f"origin/{branch}", "--", *files)

    def check_only(self, branch: str, allowed: List[str]) -> None:
        """Se niega a rehacer la rama si alguien ha tocado en ella algo más que el artículo."""
        extra = sorted(set(self.changed_files(branch)) - set(allowed))
        if extra:
            raise ManualChanges("El PR tiene cambios tuyos en otros archivos (" + ", ".join(extra) + ")")

    def commit(self, branch: str, paths: List[str], message: str) -> str:
        """Crea la rama desde la copia de trabajo con los cambios ya escritos. Devuelve el SHA."""
        self.git("add", "--", *paths)
        if not self.git("status", "--porcelain", "--", *paths):
            raise NothingToPublish(f"El artículo ya está en {self.base} tal cual: no hay nada que subir")
        self.git("checkout", "--quiet", "-B", branch)
        self.git("commit", "--quiet", "-m", message)
        sha = self.git("rev-parse", "HEAD")
        self.git("checkout", "--quiet", "--force", self.base)
        return sha

    def push(self, branch: str, expected: str = "") -> None:
        """Sube la rama. `expected` es el commit que tiene ahora en GitHub (nada si no existe): si alguien
        ha subido otro entretanto, GitHub rechaza la subida en vez de perderlo."""
        lease = f"--force-with-lease=refs/heads/{branch}:{expected}"
        self.git("push", "--quiet", lease, "origin", f"{branch}:{branch}")

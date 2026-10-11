"""Andamiaje de las pruebas de comportamiento del actualizador de Kuma.

Reglas de estas pruebas:

* **Sin docker y sin red.** `tenant_service._run` es una funcion de modulo: se
  sustituye por `FakeDocker`, que registra los comandos y simula lo poco que el
  contrato necesita (que imagen corre el contenedor, si esta en marcha, y que
  hace `tar`). Lo que se afirma es sobre esa lista de comandos y sobre los
  archivos en disco.
* **Todo bajo `tmp_path`.** `config.BASE_PATH` sale de `KUMAVPN_BASE_PATH`, que
  se fija por prueba. Como `config`, `crypto` y `db` leen esa ruta *al
  importarse*, el import inicial apunta a un directorio centinela vacio en el
  temporal del sistema: el fixture autouse `sin_escrituras_fuera_de_base`
  comprueba que ninguna prueba escribio ahi (ni en `/opt/kumavpn`).
* **Contra el contrato, no contra la implementacion.** Las aserciones miran
  estado observable (archivos, version que corre el contenedor, si esta
  arrancado, fila de la DB), no los pasos internos.

La implementacion bajo prueba se toma de `web/app` del propio repo; con
`KUMAVPN_APP_DIR` se puede apuntar a otra copia (p.ej. un snapshot de un commit)
sin tocar el arbol de trabajo, que es util mientras alguien arregla
`tenant_service.py` en paralelo.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = Path(
    os.environ.get("KUMAVPN_APP_DIR", REPO_ROOT / "web" / "app")
).resolve()
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

# BASE_PATH se evalua al importar config (y crypto guarda ahi su clave, y db su
# .db): hay que fijar el env ANTES de importar, o la propia importacion escribiria
# en /opt/kumavpn. Este directorio centinela tiene que quedar VACIO siempre.
IMPORT_BASE = Path(tempfile.mkdtemp(prefix="kumavpn-import-base-"))
os.environ["KUMAVPN_BASE_PATH"] = str(IMPORT_BASE)

import config  # noqa: E402
import crypto  # noqa: E402
import db  # noqa: E402
import tenant_service as ts  # noqa: E402

# Rutas por defecto de produccion (BASE_PATH cuando nadie fija el env): ninguna
# prueba puede tocarlas. Ojo: en este PC ya existe C:\opt\kumavpn\data\.secret_key
# de una corrida real, asi que el guardia compara huella antes/despues en vez de
# exigir que no exista.
RUTAS_PROHIBIDAS = (Path("/opt/kumavpn"), Path("C:/opt/kumavpn"))


def _huella(p: Path) -> tuple:
    if not p.exists():
        return ("ausente",)
    return tuple(
        sorted(
            (q.relative_to(p).as_posix(), q.stat().st_size, q.stat().st_mtime_ns)
            for q in p.rglob("*")
        )
    )


HUELLA_PROHIBIDAS = {p: _huella(p) for p in RUTAS_PROHIBIDAS}


def servicios_compose(cmd: list[str]) -> list[str]:
    """Servicios sobre los que actua un `docker compose <sub> ... <servicios>`."""
    rest = cmd[2:]
    if "-f" in rest:
        i = rest.index("-f")
        rest = rest[:i] + rest[i + 2:]
    return [a for a in rest[1:] if not a.startswith("-")]

_IMAGE_RE = re.compile(r"image:\s*louislam/uptime-kuma:(\S+)")

# Version que trae cada tag "del registry" cuando se hace pull (mas nueva que la
# que corre el contenedor sembrado).
VERSION_LOCAL = {"1": "1.23.13", "2": "2.0.0"}
VERSION_PULLEADA = {"1": "1.23.16", "2": "2.0.3"}


def _snapshot_dir(root: Path) -> dict:
    out = {}
    if root.exists():
        for p in sorted(root.rglob("*")):
            if p.is_file():
                out[p.relative_to(root).as_posix()] = p.read_text(
                    encoding="utf-8", errors="replace"
                )
    return out


class FakeDocker:
    """Doble de `tenant_service._run`.

    Modela lo imprescindible del mundo real:

    * `docker pull <img>:<tag>` deja el tag local apuntando a una imagen NUEVA
      (es el motivo por el que recrear despues del pull cambia de version).
    * `docker compose up -d [--force-recreate] kuma` **recrea** el contenedor con
      la imagen a la que apunta hoy el tag del compose. Sin `--force-recreate`
      docker tambien recrea si la imagen del tag cambio, asi que arrancar sin
      cambiar de version exige `start`/`docker start` (que respeta la imagen con
      la que se creo el contenedor) o fijar la imagen en el compose.
    * `docker exec` falla si el contenedor esta detenido.
    * `tar -czf` crea el archivo (o no crea nada y devuelve codigo de error real,
      que es lo que pasa con el disco lleno o sin permisos); `tar -xzf` lo
      restaura.
    """

    def __init__(self, compose_file: Path, kuma_dir: Path):
        self.compose_file = Path(compose_file)
        self.kuma_dir = Path(kuma_dir)
        self.commands: list[list[str]] = []
        self.local_image = {t: f"sha256:kuma{t}-local" for t in ("1", "2")}
        self.image_version = {
            f"sha256:kuma{t}-local": VERSION_LOCAL[t] for t in ("1", "2")
        }
        self.container_image: str | None = None  # None = el contenedor no existe
        self.running = False
        # tar: 0 ok, 1 cambios benignos, >1 error real.
        self.tar_backup_rc = 0
        self.tar_extract_rc = 0
        self.archives: dict[str, dict] = {}
        self._pulls = 0

    # -- utilidades para las pruebas -------------------------------------
    def arrancar_contenedor(self, tag: str) -> str:
        """Siembra 'hay un kuma de esta version corriendo'. Devuelve su imagen."""
        self.container_image = self.local_image[tag]
        self.running = True
        return self.container_image

    def que_falle_el_respaldo(self) -> None:
        """Disco lleno: tar devuelve 2 y no deja el .tar.gz."""
        self.tar_backup_rc = 2

    def que_falle_la_restauracion(self) -> None:
        """tar.gz truncado / sin permisos al extraer."""
        self.tar_extract_rc = 2

    def comandos_compose(self, sub: str) -> list[list[str]]:
        out = []
        for c in self.commands:
            if c[:2] == ["docker", "compose"] and sub in c:
                out.append(c)
        return out

    def tokens_sin_rutas(self) -> list[str]:
        """Todos los argumentos de todos los comandos, quitando rutas de archivo
        (el tmp_path de la prueba podria contener cualquier palabra)."""
        rutas = {str(self.compose_file), str(self.kuma_dir), str(self.kuma_dir.parent)}
        return [a for c in self.commands for a in c if a not in rutas and os.sep not in a]

    # -- el doble --------------------------------------------------------
    def __call__(self, cmd, check: bool = True):
        cmd = list(cmd)
        self.commands.append(cmd)
        rc, out, err = self._handle(cmd)
        if check and rc != 0:
            # mismo contrato que el _run real: levanta ServiceError
            raise ts.ServiceError(f"`{' '.join(cmd)}` fallo: {err or out or rc}")
        return subprocess.CompletedProcess(cmd, rc, out, err)

    def _compose_tag(self) -> str:
        try:
            m = _IMAGE_RE.search(self.compose_file.read_text(encoding="utf-8"))
        except OSError:
            return "1"
        return m.group(1) if m else "1"

    def _version_json(self, image: str | None) -> str:
        v = self.image_version.get(image or "", "0.0.0")
        return '  "version": "%s",\n' % v

    def _handle(self, cmd):
        if cmd[0] == "tar":
            return self._tar(cmd)
        if cmd[:2] == ["docker", "pull"]:
            tag = cmd[2].rsplit(":", 1)[-1]
            self._pulls += 1
            new = f"sha256:kuma{tag}-pull{self._pulls}"
            self.local_image[tag] = new
            self.image_version[new] = VERSION_PULLEADA.get(tag, "9.9.9")
            return 0, f"Status: Downloaded newer image for {cmd[2]}\n", ""
        if cmd[:3] == ["docker", "image", "inspect"]:
            tag = cmd[-1].rsplit(":", 1)[-1]
            img = self.local_image.get(tag)
            return (0, img + "\n", "") if img else (1, "", "No such image")
        if cmd[:2] == ["docker", "inspect"]:
            fmt = cmd[cmd.index("-f") + 1] if "-f" in cmd else ""
            if self.container_image is None:
                return 1, "", f"No such object: {cmd[-1]}"
            if ".State.Running" in fmt:
                return 0, ("true" if self.running else "false") + "\n", ""
            if ".Image" in fmt:
                return 0, self.container_image + "\n", ""
            return 0, "", ""
        if cmd[:2] == ["docker", "exec"]:
            if self.container_image is None or not self.running:
                return 1, "", f"Container {cmd[2]} is not running"
            return 0, self._version_json(self.container_image), ""
        if cmd[:2] == ["docker", "run"]:
            ref = next((a for a in cmd if a.startswith("louislam/")), "")
            tag = ref.rsplit(":", 1)[-1]
            img = self.local_image.get(tag)
            if not img:
                return 125, "", "Unable to find image"
            return 0, self._version_json(img), ""
        if cmd[:2] == ["docker", "start"]:
            if self.container_image is None:
                return 1, "", "No such container"
            self.running = True  # respeta la imagen con la que se creo
            return 0, "", ""
        if cmd[:2] == ["docker", "compose"]:
            return self._compose(cmd)
        return 0, "", ""

    def _compose(self, cmd):
        rest = cmd[2:]
        if "-f" in rest:
            i = rest.index("-f")
            rest = rest[:i] + rest[i + 2:]
        sub = rest[0] if rest else ""
        targets = [a for a in rest[1:] if not a.startswith("-")]
        if sub == "stop":
            self.running = False
            return 0, "", ""
        if sub in ("start", "restart"):
            if self.container_image is None:
                return 1, "", "No such service container"
            self.running = True
            return 0, "", ""
        if sub == "down":
            self.container_image = None
            self.running = False
            return 0, "", ""
        if sub == "up":
            deseada = self.local_image.get(self._compose_tag())
            if "--force-recreate" in rest or self.container_image != deseada:
                # docker recrea el contenedor -> adopta la imagen del tag de HOY
                self.container_image = deseada
            self.running = True
            return 0, "", ""
        return 0, "", ""

    def _tar(self, cmd):
        if "-czf" in cmd:
            dest = Path(cmd[cmd.index("-czf") + 1])
            parent = Path(cmd[cmd.index("-C") + 1])
            root = cmd[-1]
            if self.tar_backup_rc > 1:
                # disco lleno: no queda archivo alguno
                return (
                    self.tar_backup_rc,
                    "",
                    f"tar: {dest}: Cannot write: No space left on device",
                )
            archivo = {"root": root, "files": _snapshot_dir(parent / root)}
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(archivo), encoding="utf-8")
            self.archives[str(dest)] = archivo
            return self.tar_backup_rc, "", ""
        if "-xzf" in cmd:
            src = Path(cmd[cmd.index("-xzf") + 1])
            parent = Path(cmd[cmd.index("-C") + 1])
            if self.tar_extract_rc:
                return self.tar_extract_rc, "", f"tar: {src}: Cannot open: truncated"
            archivo = json.loads(src.read_text(encoding="utf-8"))
            for rel, content in archivo["files"].items():
                p = parent / archivo["root"] / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            return 0, "", ""
        return 0, "", ""


@pytest.fixture
def base_path(tmp_path, monkeypatch):
    """`config.BASE_PATH` (y la DB, y la clave de crypto) dentro del tmp_path."""
    base = tmp_path / "kumavpn"
    monkeypatch.setenv("KUMAVPN_BASE_PATH", str(base))
    importlib.reload(config)  # BASE_PATH/TENANTS_DIR/DB_PATH salen del env
    assert str(config.BASE_PATH) == str(base)
    monkeypatch.setattr(db, "DB_PATH", config.DB_PATH)
    monkeypatch.setattr(crypto, "_KEY_FILE", config.BASE_PATH / "data" / ".secret_key")
    ts._kuma_ver_cache.clear()  # cache por image-id: no debe cruzar pruebas
    db.init_db()
    return base


@pytest.fixture
def montar_tenant(base_path):
    """Tenant minimo: fila en la DB + dir de datos + compose renderizado + un
    FakeDocker instalado en lugar de `tenant_service._run`.

    No se usa `create_tenant` a proposito: levanta contenedores y resuelve la IP
    publica por HTTP. Aqui solo hace falta lo que leen las funciones de
    respaldo/actualizacion.
    """
    def _montar(name="acme", kuma_tag="1", con_datos=True, datos="base-sqlite-1.x"):
        with db.connect() as con:
            con.execute(
                """INSERT INTO tenants
                   (name, slot, vpn_port, kuma_port, vpn_subnet, vpn_mask,
                    docker_subnet, wg_port, wg_subnet, public_ip, owner_id,
                    created_at, kuma_tag)
                   VALUES (?, 7, 1200, 3007, '100.64.7.0', '255.255.255.0',
                           '172.30.7.0/24', 51827, '100.65.7.0', '198.51.100.7',
                           NULL, ?, ?)""",
                (name, db.now_iso(), kuma_tag),
            )
        tenant = ts.get_tenant(name)
        tdir = config.TENANTS_DIR / name
        (tdir / "openvpn").mkdir(parents=True, exist_ok=True)
        kuma_dir = tdir / "kuma"
        kuma_dir.mkdir(parents=True, exist_ok=True)
        if con_datos:
            (kuma_dir / "kuma.db").write_text(datos, encoding="utf-8")
            (kuma_dir / "upload").mkdir(exist_ok=True)
            (kuma_dir / "upload" / "logo.txt").write_text("logo", encoding="utf-8")
        ts._compose_file(name).write_text(
            ts._render_compose(tenant), encoding="utf-8"
        )
        docker = FakeDocker(ts._compose_file(name), kuma_dir)
        docker.arrancar_contenedor(kuma_tag)
        # monkeypatch via setattr directo: el fixture monkeypatch ya lo deshace
        # al final de la prueba a traves de base_path -> aqui usamos el mismo.
        _instalar_run(docker)
        return SimpleNamespace(
            name=name, tenant=tenant, docker=docker, kuma_dir=kuma_dir,
            tag=kuma_tag, base=base_path,
        )
    return _montar


@pytest.fixture(autouse=True)
def _run_restaurado():
    original = ts._run
    yield
    ts._run = original


def _instalar_run(docker: FakeDocker) -> None:
    ts._run = docker


@pytest.fixture(autouse=True)
def sin_escrituras_fuera_de_base(tmp_path):
    """Ninguna prueba escribe fuera de su tmp_path: el centinela de import queda
    vacio y las rutas de produccion no existen."""
    yield
    sobras = sorted(p.name for p in IMPORT_BASE.iterdir())
    assert sobras == [], (
        f"se escribio fuera del tmp_path, en {IMPORT_BASE}: {sobras}"
    )
    for p in RUTAS_PROHIBIDAS:
        assert _huella(p) == HUELLA_PROHIBIDAS[p], (
            f"se escribio en la ruta de produccion {p}"
        )


def tag_en_db(name: str) -> str | None:
    with db.connect() as con:
        row = con.execute(
            "SELECT kuma_tag FROM tenants WHERE name = ?", (name,)
        ).fetchone()
    return row["kuma_tag"] if row else None


def respaldos(name: str) -> list[str]:
    d = config.BASE_PATH / "backups" / "kuma"
    return sorted(p.name for p in d.glob(f"{name}-*.tar.gz")) if d.exists() else []

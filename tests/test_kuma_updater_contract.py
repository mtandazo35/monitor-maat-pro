"""Pruebas de comportamiento del actualizador de Uptime Kuma (por tenant).

Por que importan: Kuma 1.x usa SQLite y 2.x MariaDB embebido. Subir de 1 a 2
**migra la base en un solo sentido**; la 1.x ya no puede abrirla. El respaldo
previo no es una cortesia, es la unica via de vuelta. Y recrear SOLO el
contenedor `kuma` es deliberado: tocar `openvpn` cortaria la VPN de los clientes.

Estas pruebas se escriben contra el CONTRATO esperado, no contra la
implementacion. Las de los puntos 1 a 4 describen defectos conocidos: contra el
codigo que los tiene, FALLAN.

Sin docker y sin red: ver `conftest.FakeDocker`.
"""
from __future__ import annotations

import pytest
from conftest import respaldos, servicios_compose, tag_en_db

import tenant_service as ts


# ---------------------------------------------------------------------------
# 1. Un respaldo que no se pueda encontrar luego no es un respaldo.
# ---------------------------------------------------------------------------

def test_el_respaldo_que_hace_update_kuma_se_encuentra_luego_por_su_version(
    montar_tenant,
):
    """Ciclo completo: respaldar por la via del update y despues buscar el
    respaldo de ESA version. El nombre con el que se guarda y el patron con el
    que se busca tienen que casar; si no, el rollback no existe aunque el .tar.gz
    este en el disco."""
    t = montar_tenant(kuma_tag="1")

    ok, msg = ts.update_kuma(t.name)
    assert ok, msg

    en_disco = respaldos(t.name)
    assert len(en_disco) == 1, f"deberia haber un respaldo; hay {en_disco}"

    encontrado = ts._latest_kuma_backup(t.name, "1")
    assert encontrado is not None, (
        f"el respaldo existe en disco ({en_disco[0]}) pero _latest_kuma_backup no "
        f"lo encuentra para la version 1: el nombre guardado y el patron de "
        f"busqueda no casan, asi que no hay vuelta atras"
    )
    assert encontrado.name == en_disco[0]


# ---------------------------------------------------------------------------
# 2. Si el respaldo falla, no puede quedar aplicada la version nueva.
# ---------------------------------------------------------------------------

def test_update_con_respaldo_fallido_no_deja_el_kuma_con_otra_imagen(montar_tenant):
    """Habia datos y el respaldo no se pudo completar (disco lleno): el
    contenedor no puede acabar corriendo una imagen distinta de la que corria.
    Un mensaje que diga 'abortado' mientras el contenedor arranco con la imagen
    nueva es exactamente el fallo que se busca."""
    t = montar_tenant(kuma_tag="2")
    imagen_antes = t.docker.container_image
    t.docker.que_falle_el_respaldo()  # disco lleno: tar devuelve 2 y no deja archivo

    ok, msg = ts.update_kuma(t.name)

    assert ok is False, f"con el respaldo fallido el update no puede reportar exito: {msg}"
    assert t.docker.container_image == imagen_antes, (
        f"update abortado ({msg!r}) pero el contenedor quedo corriendo "
        f"{t.docker.container_image} en vez de {imagen_antes}: se aplico la version "
        f"nueva sin respaldo, y la migracion a 2.x no tiene vuelta"
    )


# ---------------------------------------------------------------------------
# 3. El contenedor nunca queda detenido.
# ---------------------------------------------------------------------------

def test_update_exitoso_deja_el_kuma_corriendo(montar_tenant):
    """El respaldo detiene el kuma para copiarlo en consistencia; el camino feliz
    tiene que devolverlo en marcha."""
    t = montar_tenant(kuma_tag="1")

    ok, msg = ts.update_kuma(t.name)

    assert ok, msg
    assert t.docker.running is True, f"kuma quedo detenido tras un update exitoso: {msg}"


def test_update_con_respaldo_fallido_deja_el_kuma_corriendo(montar_tenant):
    """Aunque se aborte, el tenant no puede quedarse sin monitoreo en silencio."""
    t = montar_tenant(kuma_tag="1")
    t.docker.que_falle_el_respaldo()

    ok, msg = ts.update_kuma(t.name)

    assert ok is False, msg
    assert t.docker.running is True, (
        f"el update se abortó y dejó el kuma detenido: {msg}"
    )


def test_bajar_de_version_sin_respaldo_de_destino_no_deja_el_kuma_detenido(
    montar_tenant,
):
    """Camino que retorna temprano: se pide bajar 2 -> 1 y no existe respaldo de
    la 1. Esta bien negarse (la base ya la migro la 2.x), pero el respaldo ya
    detuvo el contenedor: no se puede devolver el control con el kuma parado."""
    t = montar_tenant(kuma_tag="2")

    ok, msg = ts.set_tenant_kuma_tag(t.name, "1")

    assert ok is False, f"sin respaldo de la 1 no se puede bajar: {msg}"
    assert tag_en_db(t.name) == "2", "se persistio la version rechazada"
    assert t.docker.running is True, (
        f"se rechazo el cambio de version y el kuma quedo detenido (lo paro el "
        f"respaldo y nadie lo volvio a arrancar): {msg}"
    )


def test_bajar_sin_respaldo_de_destino_ni_siquiera_detiene_el_kuma(montar_tenant):
    """Criterio de cierre del usuario: "rechazar downgrade sin backup destino ANTES
    de detener servicio". No basta con volver a arrancarlo: no se para un servicio
    en marcha para despues negarse. La precondicion se comprueba primero."""
    t = montar_tenant(kuma_tag="2")

    ok, msg = ts.set_tenant_kuma_tag(t.name, "1")

    assert ok is False, f"sin respaldo de la 1 no se puede bajar: {msg}"
    paradas = [c for c in t.docker.commands
               if "stop" in c and "kuma" in c]
    assert paradas == [], (
        f"se detuvo el kuma para luego rechazar el cambio: {paradas}"
    )
    assert respaldos(t.name) == [], (
        "no deberia haberse tomado ningun respaldo en un camino que se niega"
    )


# ---------------------------------------------------------------------------
# 4. Subir de version sin respaldo valido tampoco vale.
# ---------------------------------------------------------------------------

def test_subir_de_version_con_respaldo_fallido_no_aplica_la_version_nueva(
    montar_tenant,
):
    """El caso mas caro: habia datos de la 1.x, el respaldo fallo y se pide subir
    a la 2. Si se aplica, la 2.x migra la base y no hay forma de volver."""
    t = montar_tenant(kuma_tag="1")
    imagen_antes = t.docker.container_image
    t.docker.que_falle_el_respaldo()  # disco lleno

    ok, msg = ts.set_tenant_kuma_tag(t.name, "2")

    assert ok is False, (
        f"se subio a la 2 sin respaldo de la 1: la migracion no tiene vuelta ({msg})"
    )
    assert tag_en_db(t.name) == "1", f"se persistio la version nueva sin respaldo: {msg}"
    assert t.docker.container_image == imagen_antes, (
        f"el contenedor quedo corriendo {t.docker.container_image} (version nueva) "
        f"sin respaldo de la anterior: {msg}"
    )
    assert t.docker.running is True, f"y ademas quedo detenido: {msg}"


# ---------------------------------------------------------------------------
# 5. No regresion: lo que ya funciona tiene que seguir funcionando.
# ---------------------------------------------------------------------------

def test_cambio_de_version_normal_recrea_el_kuma_con_la_imagen_destino(montar_tenant):
    t = montar_tenant(kuma_tag="1")

    ok, msg = ts.set_tenant_kuma_tag(t.name, "2")

    assert ok, msg
    assert tag_en_db(t.name) == "2"
    assert t.docker.container_image == t.docker.local_image["2"], msg
    assert t.docker.running is True
    assert "louislam/uptime-kuma:2" in ts._compose_file(t.name).read_text(
        encoding="utf-8"
    )
    assert respaldos(t.name), "un cambio de version siempre deja respaldo de la anterior"


def test_bajar_de_version_con_respaldo_disponible_restaura_los_datos(montar_tenant):
    """2 -> 1 con respaldo de la 1 disponible: la 1.x no puede abrir la base que
    migro la 2.x, asi que bajar SOLO vale restaurando ese respaldo."""
    t = montar_tenant(kuma_tag="1", datos="base-sqlite-1.x")

    ok, msg = ts.set_tenant_kuma_tag(t.name, "2")  # deja respaldo de la 1
    assert ok, msg
    # la 2.x migra la base en el arranque: el dir ya no sirve para la 1.x
    (t.kuma_dir / "kuma.db").write_text("base-migrada-por-2.x", encoding="utf-8")

    ok, msg = ts.set_tenant_kuma_tag(t.name, "1")

    assert ok, msg
    assert tag_en_db(t.name) == "1"
    assert (t.kuma_dir / "kuma.db").read_text(encoding="utf-8") == "base-sqlite-1.x", (
        f"se bajo de version sin restaurar el respaldo de la 1: {msg}"
    )
    assert (t.kuma_dir / "upload" / "logo.txt").exists(), "la restauracion perdio archivos"
    assert t.docker.container_image == t.docker.local_image["1"], msg
    assert t.docker.running is True


def test_la_recreacion_solo_toca_el_contenedor_kuma(montar_tenant):
    """Recrear `openvpn` cortaria la VPN de los clientes: ningun comando del
    actualizador puede nombrarlo."""
    t = montar_tenant(kuma_tag="1")

    ts.update_kuma(t.name)
    ts.set_tenant_kuma_tag(t.name, "2")

    tokens = t.docker.tokens_sin_rutas()
    assert not any("openvpn" in tok for tok in tokens), [
        c for c in t.docker.commands if any("openvpn" in a for a in c)
    ]
    for cmd in t.docker.commands:
        if cmd[:2] == ["docker", "compose"]:
            servicios = servicios_compose(cmd)
            assert servicios == ["kuma"], f"comando compose sobre {servicios}: {cmd}"


def test_todo_lo_que_se_escribe_cae_bajo_base_path(montar_tenant, tmp_path, base_path):
    """El respaldo y el compose viven bajo BASE_PATH; nada se escapa del arbol."""
    t = montar_tenant(kuma_tag="1")

    ts.update_kuma(t.name)
    ts.set_tenant_kuma_tag(t.name, "2")

    escritos = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert escritos, "la prueba no escribio nada: algo esta mal montado"
    fuera = [str(p) for p in escritos if base_path not in p.parents]
    assert fuera == [], f"archivos fuera de BASE_PATH: {fuera}"
    assert (base_path / "backups" / "kuma").is_dir()


# ---------------------------------------------------------------------------
# Extra: dos agujeros de la misma familia que los puntos 2 y 4, por otra puerta.
# ---------------------------------------------------------------------------

def test_update_all_con_respaldo_fallido_no_aplica_la_version_nueva(montar_tenant):
    """`update_all_kuma` hace el `docker pull` ANTES de recorrer los tenants, asi
    que cuando el respaldo de uno falla el tag local ya apunta a la imagen nueva:
    cualquier arranque posterior la adopta. El contrato es el mismo que el del
    punto 2, pero por la via de la actualizacion masiva."""
    t = montar_tenant(kuma_tag="1")
    imagen_antes = t.docker.container_image
    t.docker.que_falle_el_respaldo()

    res = ts.update_all_kuma("1")

    assert res["ok"] == [], f"reporto exito con el respaldo fallido: {res}"
    assert t.docker.container_image == imagen_antes, (
        f"update_all dejo el contenedor en {t.docker.container_image} sin respaldo: {res}"
    )
    assert t.docker.running is True


def test_una_restauracion_fallida_no_deja_el_kuma_detenido_ni_la_version_cambiada(
    montar_tenant,
):
    """`_restore_kuma` vacia el dir de datos y extrae con check=True: si el tar
    esta truncado, la excepcion sale de set_tenant_kuma_tag con el kuma detenido
    y el dir de datos ya borrado. Pase lo que pase, el kuma vuelve a estar en
    marcha y la version no cambia."""
    t = montar_tenant(kuma_tag="1")
    ok, msg = ts.set_tenant_kuma_tag(t.name, "2")  # deja respaldo de la 1
    assert ok, msg
    t.docker.que_falle_la_restauracion()

    try:
        ok, msg = ts.set_tenant_kuma_tag(t.name, "1")
    except Exception as e:  # noqa: BLE001 - el contrato es que no se escape nada
        pytest.fail(f"la restauracion fallo y la excepcion escapo al panel: {e!r}")

    assert ok is False, f"la restauracion fallo pero se reporto exito: {msg}"
    assert tag_en_db(t.name) == "2", "se persistio la version a la que no se pudo bajar"
    assert t.docker.running is True, f"kuma quedo detenido: {msg}"

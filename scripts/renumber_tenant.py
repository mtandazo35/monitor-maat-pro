"""Renumera las subredes VPN de un tenant al esquema 100.100 (OVPN) / 100.101 (WG).

Migración puntual usada el 2026-12-06 para pasar la flota del esquema viejo
(OVPN 100.64.<slot>.0/24, WG 100.65.<slot>.0/24) al nuevo
(OVPN 100.100.<slot>.0/24, WG 100.101.<slot>.0/24). El 3.er octeto es el slot.

Actualiza SOLO la base de datos y regenera CCD/rutas/WG desde ella; NO es
suficiente por sí solo. Los pasos del lado del contenedor OpenVPN hay que darlos
a mano (ver la nota de memoria `project_monitor_maat_pro`):
  1. server.conf: `sed` la línea `server` a 100.100.<slot>.0 (se persiste en el volumen).
  2. server.conf: el `push "route ..."` del WG a 100.101.<slot>.0 (si move_wg).
  3. docker-compose.yml del tenant: env `WG_SUBNET` a 100.101.<slot>.0 (persistencia de wg0).
  4. wg0 en caliente: `ip addr del/add` a 100.101.<slot>.1 (syncconf no reasigna la IP propia).
  5. `docker kill -s HUP openvpn-<tenant>` (recarga sin destruir el netns → Kuma intacto).

OpenVPN es transparente (el server empuja la IP nueva por CCD). WireGuard NO:
el `.conf` del cliente lleva el Address fijo → hay que reinstalarlo en el equipo.

Se ejecuta DENTRO del contenedor del panel, que tiene el entorno y la DB:

    docker exec -w /app -e T_NAME=<tenant> -e T_MOVEWG=<0|1> kumavpn-web \
        python /app/scripts/renumber_tenant.py

Variables de entorno:
    T_NAME    nombre del tenant (obligatoria)
    T_MOVEWG  "1" mueve también WireGuard a 100.101; cualquier otro valor lo deja igual

Usa helpers privados de tenant_service (_rebuild_user_ccd/_rebuild_rutas/_rebuild_wg):
si cambian de firma, ajustar aquí.
"""

import os

from tenant_service import (
    connect,
    get_tenant,
    _rebuild_user_ccd,
    _rebuild_rutas,
    _rebuild_wg,
)

name = os.environ["T_NAME"]
move_wg = os.environ.get("T_MOVEWG") == "1"
t = get_tenant(name)
slot = t["slot"]
new_vpn = "100.100.%d.0" % slot
new_wg = "100.101.%d.0" % slot
old_ovpn_pre, new_ovpn_pre = "100.64.%d." % slot, "100.100.%d." % slot
old_wg_pre, new_wg_pre = "100.65.%d." % slot, "100.101.%d." % slot

with connect() as con:
    con.execute("UPDATE tenants SET vpn_subnet=? WHERE name=?", (new_vpn, name))
    if move_wg:
        con.execute("UPDATE tenants SET wg_subnet=? WHERE name=?", (new_wg, name))
    for uid, ip in con.execute("SELECT id, ip FROM vpn_users WHERE tenant_id=? AND proto=?", (t["id"], "openvpn")).fetchall():
        con.execute("UPDATE vpn_users SET ip=? WHERE id=?", (ip.replace(old_ovpn_pre, new_ovpn_pre), uid))
    if move_wg:
        for uid, ip in con.execute("SELECT id, ip FROM vpn_users WHERE tenant_id=? AND proto=?", (t["id"], "wireguard")).fetchall():
            con.execute("UPDATE vpn_users SET ip=? WHERE id=?", (ip.replace(old_wg_pre, new_wg_pre), uid))
    con.commit()

t = get_tenant(name)
with connect() as con:
    ovpn_users = [dict(r) for r in con.execute("SELECT * FROM vpn_users WHERE tenant_id=? AND proto=?", (t["id"], "openvpn"))]
for u in ovpn_users:
    _rebuild_user_ccd(t, u)
_rebuild_rutas(t)
if move_wg:
    _rebuild_wg(t)
print("%s: vpn_subnet=%s wg_subnet=%s move_wg=%s" % (name, t["vpn_subnet"], t["wg_subnet"], move_wg))
print("OVPN users:", [(u["username"], u["ip"]) for u in ovpn_users])

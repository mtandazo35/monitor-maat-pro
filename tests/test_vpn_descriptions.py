import db
import tenant_service as ts


def _insert_user_and_network():
    with db.connect() as con:
        con.execute(
            """INSERT INTO tenants
               (name, slot, vpn_port, kuma_port, vpn_subnet, vpn_mask,
                docker_subnet, wg_port, wg_subnet, public_ip, owner_id,
                created_at, kuma_tag)
               VALUES ('descriptions', 7, 1200, 3007, '100.64.7.0',
                       '255.255.255.0', '172.30.7.0/24', 51827,
                       '100.65.7.0', '198.51.100.7', NULL, ?, '1')""",
            (db.now_iso(),),
        )
        tenant_id = con.execute(
            "SELECT id FROM tenants WHERE name = 'descriptions'"
        ).fetchone()["id"]
        cur = con.execute(
            """INSERT INTO vpn_users
               (tenant_id, username, password, ip, created_at)
               VALUES (?, 'router', '', '192.0.2.7', ?)""",
            (tenant_id, db.now_iso()),
        )
        user_id = cur.lastrowid
        cur = con.execute(
            """INSERT INTO vpn_networks (vpn_user_id, cidr, created_at)
               VALUES (?, '192.0.2.0/24', ?)""",
            (user_id, db.now_iso()),
        )
        network_id = cur.lastrowid
    return tenant_id, user_id, network_id


def test_set_vpn_user_description_is_listed(base_path):
    tenant_id, user_id, _ = _insert_user_and_network()
    ts.set_vpn_user_description(user_id, "Router norte")
    user = ts.list_vpn_users(tenant_id)[0]
    assert user["description"] == "Router norte"


def test_set_network_description_is_listed(base_path):
    _, user_id, network_id = _insert_user_and_network()
    ts.set_network_description(network_id, "Cámaras")
    network = ts.list_networks(user_id)[0]
    assert network["description"] == "Cámaras"


def test_blank_descriptions_are_none(base_path):
    tenant_id, user_id, network_id = _insert_user_and_network()
    ts.set_vpn_user_description(user_id, "   ")
    ts.set_network_description(network_id, "")
    assert ts.list_vpn_users(tenant_id)[0]["description"] is None
    assert ts.list_networks(user_id)[0]["description"] is None


def test_description_migration_is_idempotent(base_path):
    db.init_db()
    db.init_db()
    with db.connect() as con:
        user_columns = {
            row[1] for row in con.execute("PRAGMA table_info(vpn_users)").fetchall()
        }
        network_columns = {
            row[1] for row in con.execute("PRAGMA table_info(vpn_networks)").fetchall()
        }
    assert "description" in user_columns
    assert "description" in network_columns

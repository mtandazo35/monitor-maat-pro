import db
import tenant_service as ts


def _insert_tenant(name, slot, owner_id=None):
    with db.connect() as con:
        cur = con.execute(
            """INSERT INTO tenants
               (name, slot, vpn_port, kuma_port, vpn_subnet, vpn_mask,
                docker_subnet, wg_port, wg_subnet, public_ip, owner_id,
                created_at, kuma_tag)
               VALUES (?, ?, ?, ?, ?, '255.255.255.0', ?, ?, ?, ?, ?, ?, '1')""",
            (
                name, slot, 1200 + slot, 3000 + slot, f"100.64.{slot}.0",
                f"172.30.{slot}.0/24", 51820 + slot, f"100.65.{slot}.0",
                f"198.51.100.{slot}", owner_id, db.now_iso(),
            ),
        )
    return cur.lastrowid


def _insert_owner(username):
    with db.connect() as con:
        cur = con.execute(
            """INSERT INTO users (username, password_hash, created_at)
               VALUES (?, 'hash', ?)""",
            (username, db.now_iso()),
        )
    return cur.lastrowid


def test_reorder_vpn_users_is_returned_in_requested_order(base_path):
    tenant_id = _insert_tenant("vpn-order", 7)
    user_ids = []
    with db.connect() as con:
        for index, ip_last in enumerate((7, 8, 9), start=1):
            cur = con.execute(
                """INSERT INTO vpn_users
                   (tenant_id, username, password, ip, created_at)
                   VALUES (?, ?, '', ?, ?)""",
                (tenant_id, f"router-{index}", f"192.0.2.{ip_last}", db.now_iso()),
            )
            user_ids.append(cur.lastrowid)
    expected = [user_ids[2], user_ids[0], user_ids[1]]
    ts.reorder_vpn_users(tenant_id, expected)
    assert [user["id"] for user in ts.list_vpn_users(tenant_id)] == expected


def test_reorder_tenants_is_returned_in_requested_order(base_path):
    tenant_ids = [
        _insert_tenant("tenant-a", 7),
        _insert_tenant("tenant-b", 8),
        _insert_tenant("tenant-c", 9),
    ]
    expected = [tenant_ids[1], tenant_ids[2], tenant_ids[0]]
    ts.reorder_tenants(expected)
    assert [tenant["id"] for tenant in ts.list_tenants()] == expected


def test_reorder_tenants_respects_owner_scope(base_path):
    owner_a = _insert_owner("owner-a")
    owner_b = _insert_owner("owner-b")
    tenant_a1 = _insert_tenant("owner-a-one", 7, owner_a)
    tenant_a2 = _insert_tenant("owner-a-two", 8, owner_a)
    tenant_b = _insert_tenant("owner-b-one", 9, owner_b)
    with db.connect() as con:
        con.execute("UPDATE tenants SET position = 42 WHERE id = ?", (tenant_b,))
    ts.reorder_tenants([tenant_a2, tenant_a1], owner_id=owner_a)
    with db.connect() as con:
        owner_b_position = con.execute(
            "SELECT position FROM tenants WHERE id = ?", (tenant_b,)
        ).fetchone()["position"]
    assert owner_b_position == 42


def test_position_migration_is_idempotent(base_path):
    db.init_db()
    db.init_db()
    with db.connect() as con:
        user_columns = {
            row[1] for row in con.execute("PRAGMA table_info(vpn_users)").fetchall()
        }
        tenant_columns = {
            row[1] for row in con.execute("PRAGMA table_info(tenants)").fetchall()
        }
    assert "position" in user_columns
    assert "position" in tenant_columns


def test_reorder_tenants_with_start_offset_no_pisa_otras_paginas(base_path):
    """position = start + indice: reordenar la 'pagina 2' no pisa la 'pagina 1'."""
    a = _insert_tenant("t-a", 1)
    b = _insert_tenant("t-b", 2)
    c = _insert_tenant("t-c", 3)
    d = _insert_tenant("t-d", 4)
    # Pagina 1 (offset 0): [a, b]
    ts.reorder_tenants([a, b], start=0)
    # Pagina 2 (offset 2): [d, c]  -> posiciones 2 y 3, no 0 y 1
    ts.reorder_tenants([d, c], start=2)
    orden = [t["name"] for t in ts.list_tenants()]
    assert orden == ["t-a", "t-b", "t-d", "t-c"]

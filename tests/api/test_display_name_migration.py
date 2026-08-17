from __future__ import annotations

import sqlite3

from priva_data_spine import schema


def test_approved_registration_display_name_is_backfilled_idempotently(tmp_path):
    conn = sqlite3.connect(tmp_path / "display-name.db")
    try:
        schema.create_all(conn)
        conn.execute(
            "INSERT INTO account "
            "(account_id, username, display_name, password_hash, role, status) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("acct-wonder", "wonder6294", None, "hash", "user", "active"),
        )
        conn.execute(
            "INSERT INTO pending_registration "
            "(request_id, username, password_hash, display_name, status) "
            "VALUES (?, ?, ?, ?, ?)",
            ("req-wonder", "wonder6294", "hash", "Wonder Land", "approved"),
        )
        conn.commit()

        schema.create_all(conn)
        assert conn.execute(
            "SELECT display_name FROM account WHERE account_id = ?", ("acct-wonder",)
        ).fetchone()[0] == "Wonder Land"

        schema.create_all(conn)
        assert conn.execute(
            "SELECT display_name FROM account WHERE account_id = ?", ("acct-wonder",)
        ).fetchone()[0] == "Wonder Land"
    finally:
        conn.close()


def test_username_is_the_display_name_fallback(tmp_path):
    conn = sqlite3.connect(tmp_path / "display-name-fallback.db")
    try:
        schema.create_all(conn)
        conn.execute(
            "INSERT INTO account "
            "(account_id, username, display_name, password_hash, role, status) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("acct-admin", "admin", "", "hash", "admin", "active"),
        )
        conn.commit()

        schema.create_all(conn)
        assert conn.execute(
            "SELECT display_name FROM account WHERE account_id = ?", ("acct-admin",)
        ).fetchone()[0] == "admin"
    finally:
        conn.close()

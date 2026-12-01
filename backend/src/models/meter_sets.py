"""Persistence for multi-meter sets and their time-sync / notice state."""
from uuid import uuid4

from psycopg.types.json import Jsonb


METER_SET_SUMMARY = (
    "id, name, state, parameters, input_checksum, offsets, consensus, "
    "suspend_reason, created_at, recomputed_at"
)


def create_set(conn, name, parameters, checksum, created_by):
    return conn.execute(
        f"""INSERT INTO meter_sets(id, name, state, parameters, input_checksum, created_by)
        VALUES (%s,%s,'suspended',%s,%s,%s) RETURNING {METER_SET_SUMMARY}""",
        (uuid4(), name, Jsonb(parameters), checksum, created_by),
    ).fetchone()


def by_name(conn, name, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(f"SELECT * FROM meter_sets WHERE name=%s{suffix}", (name,)).fetchone()


def retrieve(conn, meter_set_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT * FROM meter_sets WHERE id=%s{suffix}", (meter_set_id,)
    ).fetchone()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {METER_SET_SUMMARY} FROM meter_sets "
        "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def update_result(conn, meter_set_id, result):
    if result["status"] == "stitched":
        return conn.execute(
            """UPDATE meter_sets SET state='stitched', offsets=%s, stitched_rows=%s,
            provenance=%s, consensus=%s, boundaries=%s, suspend_reason=NULL,
            suspend_detail=NULL, recomputed_at=now() WHERE id=%s RETURNING id""",
            (
                Jsonb(result["offsets"]), Jsonb(result["stitched_rows"]),
                Jsonb(result["provenance"]), Jsonb(result["consensus"]),
                Jsonb(result["boundaries"]), meter_set_id,
            ),
        ).fetchone()
    return conn.execute(
        """UPDATE meter_sets SET state='suspended', stitched_rows=NULL, provenance=NULL,
        consensus='[]'::jsonb, boundaries='[]'::jsonb, suspend_reason=%s,
        suspend_detail=%s, recomputed_at=now() WHERE id=%s RETURNING id""",
        (result["reason"], Jsonb(result.get("detail", {})), meter_set_id),
    ).fetchone()


def replace_logs(conn, meter_set_id, meters):
    conn.execute("DELETE FROM meter_logs WHERE meter_set_id=%s", (meter_set_id,))
    for meter in meters:
        conn.execute(
            """INSERT INTO meter_logs(id, meter_set_id, meter_id, allowed_offsets, rows)
            VALUES (%s,%s,%s,%s,%s)""",
            (
                uuid4(), meter_set_id, meter["meter_id"],
                Jsonb(meter["allowed_offsets"]), Jsonb(meter["rows"]),
            ),
        )


def logs(conn, meter_set_id):
    return conn.execute(
        "SELECT meter_id, allowed_offsets, rows FROM meter_logs WHERE meter_set_id=%s "
        "ORDER BY meter_id",
        (meter_set_id,),
    ).fetchall()

"""Change-notice rows and their append-only event history."""
from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = (
    "id, meter_set_id, boundary_slot, dominant_reading, direction, "
    "window_start_slot, window_end_slot, confirmation_strength, "
    "confirming_sources, state, created_at, confirmed_at"
)


def list_for_set(conn, meter_set_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {SUMMARY} FROM change_notices WHERE meter_set_id=%s "
        f"ORDER BY boundary_slot, id{suffix}",
        (meter_set_id,),
    ).fetchall()


def retrieve(conn, meter_set_id, notice_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {SUMMARY} FROM change_notices WHERE id=%s AND meter_set_id=%s{suffix}",
        (notice_id, meter_set_id),
    ).fetchone()


def insert(conn, meter_set_id, spec, state):
    return conn.execute(
        f"""INSERT INTO change_notices
        (id, meter_set_id, boundary_slot, dominant_reading, direction,
         window_start_slot, window_end_slot, confirmation_strength,
         confirming_sources, state)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {SUMMARY}""",
        (
            uuid4(), meter_set_id, spec["boundary_slot"], spec["dominant_reading"],
            spec["direction"], spec["window_start_slot"], spec["window_end_slot"],
            spec["confirmation_strength"], Jsonb(spec["confirming_sources"]), state,
        ),
    ).fetchone()


def set_state(conn, notice_id, state, confirmed=False):
    confirmed_clause = ", confirmed_at=now()" if confirmed else ""
    return conn.execute(
        f"UPDATE change_notices SET state=%s{confirmed_clause} "
        "WHERE id=%s RETURNING id",
        (state, notice_id),
    ).fetchone()


def add_event(conn, notice_id, meter_set_id, event, actor_id, details=None):
    conn.execute(
        """INSERT INTO notice_events(notice_id, meter_set_id, event, actor_id, details)
        VALUES (%s,%s,%s,%s,%s)""",
        (notice_id, meter_set_id, event, actor_id, Jsonb(details or {})),
    )


def events(conn, notice_id):
    return conn.execute(
        """SELECT e.id, e.event, e.details, e.created_at, u.username AS actor
        FROM notice_events e LEFT JOIN users u ON u.id=e.actor_id
        WHERE e.notice_id=%s ORDER BY e.id""",
        (notice_id,),
    ).fetchall()

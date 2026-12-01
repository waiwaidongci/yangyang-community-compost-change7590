"""Time-synchronisation records, including late replacements."""
from uuid import uuid4


def active_syncs(conn, meter_set_id):
    return conn.execute(
        """SELECT id, meter_id, local_slot, reference_slot, offset, status, created_at
        FROM time_sync_records WHERE meter_set_id=%s AND status='active'
        ORDER BY meter_id, created_at""",
        (meter_set_id,),
    ).fetchall()


def add_sync(conn, meter_set_id, sync, actor_id):
    record_id = uuid4()
    conn.execute(
        """INSERT INTO time_sync_records
        (id, meter_set_id, meter_id, local_slot, reference_slot, offset, submitted_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (
            record_id, meter_set_id, sync["meter_id"], sync.get("local_slot"),
            sync.get("reference_slot"), sync.get("offset"), actor_id,
        ),
    )
    return record_id


def supersede_for_meter(conn, meter_set_id, meter_id):
    """Mark every active record for one meter historical before a replacement."""
    conn.execute(
        """UPDATE time_sync_records SET status='superseded'
        WHERE meter_set_id=%s AND meter_id=%s AND status='active'""",
        (meter_set_id, meter_id),
    )


def history(conn, meter_set_id):
    return conn.execute(
        """SELECT id, meter_id, local_slot, reference_slot, offset, status, created_at
        FROM time_sync_records WHERE meter_set_id=%s
        ORDER BY created_at DESC, meter_id""",
        (meter_set_id,),
    ).fetchall()

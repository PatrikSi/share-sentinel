"""Read-time presentation of retained collection diagnostics.

These categories do not change severity, run status, or collection coverage.
In particular, a legacy SMB timeout cannot identify whether connection setup
or login timed out, and is never proof that a host is down.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import and_, case, func, literal, or_, select
from sqlalchemy.orm import Session

from app.models import Endpoint, IngestError, ScanRun


def diagnostic_category_expression():
    """Classify a diagnostic in a query joined to its owning ScanRun."""

    endpoint_unobserved = ~(
        select(Endpoint.id)
        .where(Endpoint.run_id == IngestError.run_id, Endpoint.endpoint_key == IngestError.endpoint_key)
        .correlate(IngestError)
        .exists()
    )
    host_level = and_(
        func.length(func.trim(func.coalesce(IngestError.endpoint_key, ""))) > 0,
        func.coalesce(IngestError.resource_name, "") == "",
        func.coalesce(IngestError.path, "") == "",
        endpoint_unobserved,
    )
    # Broad transport codes also cover resets, protocol failures and local
    # configuration errors. Only these established OS unreachable diagnostics
    # are suitable for the neutral connection-observation group.
    unreachable = or_(
        IngestError.message.contains("[Errno 101] Network is unreachable", autoescape=True),
        IngestError.message.contains("[Errno 113] No route to host", autoescape=True),
    )
    # A failed KDC connection can be reported under the legacy SMB transport
    # code before an endpoint is emitted. Keep those diagnostics actionable.
    context = ScanRun.collection_context
    kerberos = or_(
        func.lower(func.coalesce(context["auth_type"].as_string(), "")) == "kerberos",
        func.lower(func.coalesce(context["auth_context"]["auth_type"].as_string(), "")) == "kerberos",
    )
    # Impacket wraps socket.connect errors in an OSError whose first argument
    # names the peer. Match its complete connection-specific message so a
    # generic transport or authentication failure cannot enter this group.
    wrapped_connection_prefix = (
        literal("SMB network failure: [Errno Connection error (") + IngestError.endpoint_key + ")] "
    )
    wrapped_connection_failure = or_(
        *(
            IngestError.message == wrapped_connection_prefix + detail
            for detail in (
                "timed out",
                "[Errno 110] Connection timed out",
                "[Errno 111] Connection refused",
            )
        )
    )
    smb_connection = and_(
        IngestError.endpoint_key.endswith(":445"),
        or_(
            and_(
                IngestError.code == "SMB_NETWORK_FAILED",
                wrapped_connection_failure,
            ),
            and_(
                ~kerberos,
                or_(
                    IngestError.code == "SMB_PORT_CLOSED",
                    and_(
                        IngestError.code == "SMB_TIMEOUT",
                        IngestError.message
                        == literal("SMB connection to ") + IngestError.endpoint_key + " timed out.",
                    ),
                    and_(
                        IngestError.code == "SMB_NETWORK_FAILED",
                        IngestError.message.startswith("SMB network failure:"),
                        unreachable,
                    ),
                ),
            ),
        ),
    )
    nfs_connection = and_(
        IngestError.endpoint_key.endswith(":2049"),
        or_(
            IngestError.code.in_(("NFS_TIMEOUT", "NFS_PORT_CLOSED")),
            and_(
                IngestError.code == "NFS_CONNECT_FAILED",
                IngestError.message.startswith("NFS connectivity failure:"),
                unreachable,
            ),
        ),
    )
    return case(
        (and_(host_level, or_(smb_connection, nfs_connection)), "connection_observation"),
        else_="issue",
    )


def load_run_diagnostic_counts(db: Session, run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, int]]:
    """Count persisted diagnostics for just the already-authorized run page.

    Existing artifacts benefit without a backfill. Counts stay in PostgreSQL;
    at most one aggregate row per selected run enters application memory.
    """

    if not run_ids:
        return {}
    category = diagnostic_category_expression()
    observations = func.sum(case((category == "connection_observation", 1), else_=0))
    stmt = (
        select(IngestError.run_id, func.count().label("total"), observations.label("observations"))
        .join(ScanRun, ScanRun.id == IngestError.run_id)
        .where(IngestError.run_id.in_(run_ids))
        .group_by(IngestError.run_id)
    )
    counts = {run_id: {"actionable_issues": 0, "connection_observations": 0} for run_id in run_ids}
    for run_id, total, connection_count in db.execute(stmt).all():
        counts[run_id] = {
            "actionable_issues": int(total) - int(connection_count),
            "connection_observations": int(connection_count),
        }
    return counts

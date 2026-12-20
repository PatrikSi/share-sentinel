"""Bounded comparison SQL batches; transaction/checkpoint ownership stays in main."""

import re
from typing import Any

import psycopg


def _comparison_batch_keys(
    conn: psycopg.Connection,
    baseline_run_id: str,
    current_run_id: str,
    after_key: str | None,
    limit: int,
) -> list[str]:
    return [
        str(row[0])
        for row in conn.execute(
            """
            SELECT identity_key
            FROM (
                SELECT identity_key FROM resources WHERE run_id = %s
                UNION
                SELECT identity_key FROM resources WHERE run_id = %s
            ) AS identities
            WHERE identity_key IS NOT NULL
              AND (%s::text IS NULL OR identity_key > %s::text)
            ORDER BY identity_key
            LIMIT %s
            """,
            (baseline_run_id, current_run_id, after_key, after_key, max(1, limit)),
        ).fetchall()
    ]


def _comparison_resource_resume_state(
    progress: dict[str, Any],
    *,
    resource_phase_complete: bool,
) -> tuple[str | None, int, int]:
    """Normalize the durable resource cursor without inventing a key.

    A missing JSON value must remain ``None``. Converting it with ``str``
    produces the literal cursor ``"None"`` and can make every hexadecimal
    identity key sort before the cursor, publishing a false empty comparison.
    """

    raw_cursor = progress.get("last_identity_key")
    if raw_cursor is None or raw_cursor == "":
        cursor = None
    elif isinstance(raw_cursor, str) and re.fullmatch(r"[0-9a-f]{64}", raw_cursor):
        cursor = raw_cursor
    else:
        raise ValueError("comparison resource cursor must be a lowercase SHA-256 identity key")

    resume_counts = resource_phase_complete or cursor is not None
    processed = int(progress.get("processed") or 0) if resume_counts else 0
    emitted = int(progress.get("changes_emitted") or 0) if resume_counts else 0
    return cursor, processed, emitted


def _materialize_comparison_batch(
    conn: psycopg.Connection,
    comparison_id: str,
    baseline_run_id: str,
    current_run_id: str,
    identity_keys: list[str],
    compatibility: dict[str, Any],
) -> int:
    if not identity_keys:
        return 0
    structural = compatibility.get("structural_interpretable") is True
    content = compatibility.get("content_interpretable") is True
    capability_access = compatibility.get("capability_interpretable") is True
    direct_permissions_expected = compatibility.get("direct_permissions_interpretable") is True
    row = conn.execute(
        """
        WITH baseline_counts AS (
            SELECT item.resource_id, COUNT(*)::bigint AS item_count
            FROM items AS item
            JOIN resources AS resource
              ON resource.id = item.resource_id AND resource.run_id = item.run_id
            WHERE item.run_id = %(baseline_run_id)s
              AND item.deleted IS FALSE
              AND resource.identity_key = ANY(%(identity_keys)s)
            GROUP BY item.resource_id
        ),
        current_counts AS (
            SELECT item.resource_id, COUNT(*)::bigint AS item_count
            FROM items AS item
            JOIN resources AS resource
              ON resource.id = item.resource_id AND resource.run_id = item.run_id
            WHERE item.run_id = %(current_run_id)s
              AND item.deleted IS FALSE
              AND resource.identity_key = ANY(%(identity_keys)s)
            GROUP BY item.resource_id
        ),
        baseline_permissions AS (
            SELECT
                resource.identity_key,
                COALESCE(resource.permission_summary->>'evidence_available', 'false') = 'true'
                    AS evidence_present,
                COALESCE(resource.permission_summary->>'comparable', 'false') = 'true'
                    AS evidence_comparable,
                COALESCE(resource.permission_summary->>'scope_exact', 'false') = 'true'
                    AS scope_exact,
                resource.permission_summary->>'comparison_evidence_hash' AS evidence_hash,
                resource.permission_summary->>'comparison_quality_hash' AS quality_hash
            FROM resources AS resource
            WHERE resource.run_id = %(baseline_run_id)s
              AND resource.identity_key = ANY(%(identity_keys)s)
        ),
        current_permissions AS (
            SELECT
                resource.identity_key,
                COALESCE(resource.permission_summary->>'evidence_available', 'false') = 'true'
                    AS evidence_present,
                COALESCE(resource.permission_summary->>'comparable', 'false') = 'true'
                    AS evidence_comparable,
                COALESCE(resource.permission_summary->>'scope_exact', 'false') = 'true'
                    AS scope_exact,
                resource.permission_summary->>'comparison_evidence_hash' AS evidence_hash,
                resource.permission_summary->>'comparison_quality_hash' AS quality_hash
            FROM resources AS resource
            WHERE resource.run_id = %(current_run_id)s
              AND resource.identity_key = ANY(%(identity_keys)s)
        ),
        permission_rollup AS (
            SELECT
                COALESCE(current_permissions.identity_key, baseline_permissions.identity_key) AS identity_key,
                COALESCE(baseline_permissions.evidence_present, FALSE)
                    OR COALESCE(current_permissions.evidence_present, FALSE) AS evidence_present,
                baseline_permissions.evidence_present
                    AND current_permissions.evidence_present
                    AND baseline_permissions.evidence_comparable
                    AND current_permissions.evidence_comparable
                    AND baseline_permissions.quality_hash IS NOT NULL
                    AND baseline_permissions.quality_hash = current_permissions.quality_hash
                    AND baseline_permissions.evidence_hash IS NOT NULL
                    AND current_permissions.evidence_hash IS NOT NULL
                    AS directly_comparable,
                baseline_permissions.scope_exact
                    AND current_permissions.scope_exact AS scope_exact,
                baseline_permissions.evidence_present
                    AND current_permissions.evidence_present
                    AND baseline_permissions.evidence_hash IS DISTINCT FROM current_permissions.evidence_hash
                    AS evidence_difference,
                baseline_permissions.evidence_present IS DISTINCT FROM current_permissions.evidence_present
                    OR baseline_permissions.evidence_comparable IS DISTINCT FROM current_permissions.evidence_comparable
                    OR baseline_permissions.quality_hash IS DISTINCT FROM current_permissions.quality_hash
                    AS quality_difference
            FROM baseline_permissions
            FULL OUTER JOIN current_permissions USING (identity_key)
        ),
        baseline AS (
            SELECT
                resource.id,
                resource.identity_key,
                resource.resource_type::text AS resource_type,
                COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) AS provider,
                resource.provider_resource_id,
                endpoint.provider_metadata->>'identity_strength' AS identity_strength,
                resource.name,
                endpoint.endpoint_key,
                resource.access_level::text AS access_level,
                resource.access_capabilities,
                COALESCE((
                    SELECT jsonb_object_agg(
                        capability.name,
                        jsonb_build_object(
                            'status', capability.evidence->>'status',
                            'method', capability.evidence->>'method',
                            'scope', capability.evidence->>'scope'
                        )
                        ORDER BY capability.name
                    )
                    FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                    WHERE capability.name <> '_metadata'
                ), '{}'::jsonb) AS comparable_capabilities,
                EXISTS (
                    SELECT 1 FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                    WHERE capability.name <> '_metadata'
                      AND capability.evidence->>'status' <> 'not_tested'
                ) AS capability_observation_present,
                resource.access_capabilities#>>'{_metadata,assessed_identity_fingerprint}'
                    AS capability_identity_fingerprint,
                CASE
                    WHEN COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) = 'smb'
                    THEN COALESCE(resource.access_capabilities#>>'{_metadata,finalized}', 'false') = 'true'
                         AND COALESCE(resource.access_capabilities#>>'{_metadata,degraded}', 'true') = 'false'
                         AND COALESCE(resource.access_capabilities#>>'{_metadata,transport_failed}', 'true') = 'false'
                         AND COALESCE(
                             resource.access_capabilities#>>'{_metadata,assessed_identity_fingerprint}', ''
                         ) <> ''
                    ELSE FALSE
                END AS capability_observation_valid,
                CASE
                    WHEN COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) = 'smb'
                    THEN COALESCE(resource.access_capabilities->'list'->>'status', '') = 'allowed'
                         AND COALESCE(
                             resource.access_capabilities#>>'{_metadata,listing_truncated}', 'true'
                         ) = 'false'
                    WHEN COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1))
                         = 'sharepoint'
                    THEN TRUE
                    ELSE FALSE
                END AS content_observation_complete,
                resource.exposure,
                resource.permission_summary,
                resource.permission_summary || jsonb_build_object(
                    'status', CASE
                        WHEN COALESCE(resource.permission_summary->>'evidence_available', 'false') = 'true'
                            THEN COALESCE(resource.permission_summary->>'status', 'available')
                        WHEN EXISTS (
                            SELECT 1 FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' <> 'not_tested'
                        ) THEN 'observed_capabilities'
                        ELSE 'not_assessed'
                    END,
                    'evidence_available',
                        COALESCE(resource.permission_summary->>'evidence_available', 'false') = 'true'
                        OR EXISTS (
                            SELECT 1 FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' <> 'not_tested'
                        ),
                    'direct_permissions', resource.permission_summary,
                    'capability_observations', jsonb_build_object(
                        'evidence_available', EXISTS (
                            SELECT 1 FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' <> 'not_tested'
                        ),
                        'allowed', COALESCE((
                            SELECT jsonb_agg(capability.name ORDER BY capability.name)
                            FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' IN ('allowed', 'mixed')
                        ), '[]'::jsonb),
                        'denied', COALESCE((
                            SELECT jsonb_agg(capability.name ORDER BY capability.name)
                            FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' IN ('denied', 'mixed')
                        ), '[]'::jsonb),
                        'inconclusive', COALESCE((
                            SELECT jsonb_agg(capability.name ORDER BY capability.name)
                            FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' = 'inconclusive'
                        ), '[]'::jsonb),
                        'raw', resource.access_capabilities
                    ),
                    'compatibility_access_level', resource.access_level::text,
                    'exposure', resource.exposure
                ) AS access_evidence_summary,
                COALESCE(baseline_counts.item_count, 0) AS item_count
            FROM resources AS resource
            JOIN endpoints AS endpoint
              ON endpoint.id = resource.endpoint_id AND endpoint.run_id = resource.run_id
            LEFT JOIN baseline_counts ON baseline_counts.resource_id = resource.id
            WHERE resource.run_id = %(baseline_run_id)s
              AND resource.identity_key = ANY(%(identity_keys)s)
        ),
        current AS (
            SELECT
                resource.id,
                resource.identity_key,
                resource.resource_type::text AS resource_type,
                COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) AS provider,
                resource.provider_resource_id,
                endpoint.provider_metadata->>'identity_strength' AS identity_strength,
                resource.name,
                endpoint.endpoint_key,
                resource.access_level::text AS access_level,
                resource.access_capabilities,
                COALESCE((
                    SELECT jsonb_object_agg(
                        capability.name,
                        jsonb_build_object(
                            'status', capability.evidence->>'status',
                            'method', capability.evidence->>'method',
                            'scope', capability.evidence->>'scope'
                        )
                        ORDER BY capability.name
                    )
                    FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                    WHERE capability.name <> '_metadata'
                ), '{}'::jsonb) AS comparable_capabilities,
                EXISTS (
                    SELECT 1 FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                    WHERE capability.name <> '_metadata'
                      AND capability.evidence->>'status' <> 'not_tested'
                ) AS capability_observation_present,
                resource.access_capabilities#>>'{_metadata,assessed_identity_fingerprint}'
                    AS capability_identity_fingerprint,
                CASE
                    WHEN COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) = 'smb'
                    THEN COALESCE(resource.access_capabilities#>>'{_metadata,finalized}', 'false') = 'true'
                         AND COALESCE(resource.access_capabilities#>>'{_metadata,degraded}', 'true') = 'false'
                         AND COALESCE(resource.access_capabilities#>>'{_metadata,transport_failed}', 'true') = 'false'
                         AND COALESCE(
                             resource.access_capabilities#>>'{_metadata,assessed_identity_fingerprint}', ''
                         ) <> ''
                    ELSE FALSE
                END AS capability_observation_valid,
                CASE
                    WHEN COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) = 'smb'
                    THEN COALESCE(resource.access_capabilities->'list'->>'status', '') = 'allowed'
                         AND COALESCE(
                             resource.access_capabilities#>>'{_metadata,listing_truncated}', 'true'
                         ) = 'false'
                    WHEN COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1))
                         = 'sharepoint'
                    THEN TRUE
                    ELSE FALSE
                END AS content_observation_complete,
                resource.exposure,
                resource.permission_summary,
                resource.permission_summary || jsonb_build_object(
                    'status', CASE
                        WHEN COALESCE(resource.permission_summary->>'evidence_available', 'false') = 'true'
                            THEN COALESCE(resource.permission_summary->>'status', 'available')
                        WHEN EXISTS (
                            SELECT 1 FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' <> 'not_tested'
                        ) THEN 'observed_capabilities'
                        ELSE 'not_assessed'
                    END,
                    'evidence_available',
                        COALESCE(resource.permission_summary->>'evidence_available', 'false') = 'true'
                        OR EXISTS (
                            SELECT 1 FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' <> 'not_tested'
                        ),
                    'direct_permissions', resource.permission_summary,
                    'capability_observations', jsonb_build_object(
                        'evidence_available', EXISTS (
                            SELECT 1 FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' <> 'not_tested'
                        ),
                        'allowed', COALESCE((
                            SELECT jsonb_agg(capability.name ORDER BY capability.name)
                            FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' IN ('allowed', 'mixed')
                        ), '[]'::jsonb),
                        'denied', COALESCE((
                            SELECT jsonb_agg(capability.name ORDER BY capability.name)
                            FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' IN ('denied', 'mixed')
                        ), '[]'::jsonb),
                        'inconclusive', COALESCE((
                            SELECT jsonb_agg(capability.name ORDER BY capability.name)
                            FROM jsonb_each(resource.access_capabilities) AS capability(name, evidence)
                            WHERE capability.name <> '_metadata'
                              AND capability.evidence->>'status' = 'inconclusive'
                        ), '[]'::jsonb),
                        'raw', resource.access_capabilities
                    ),
                    'compatibility_access_level', resource.access_level::text,
                    'exposure', resource.exposure
                ) AS access_evidence_summary,
                COALESCE(current_counts.item_count, 0) AS item_count
            FROM resources AS resource
            JOIN endpoints AS endpoint
              ON endpoint.id = resource.endpoint_id AND endpoint.run_id = resource.run_id
            LEFT JOIN current_counts ON current_counts.resource_id = resource.id
            WHERE resource.run_id = %(current_run_id)s
              AND resource.identity_key = ANY(%(identity_keys)s)
        ),
        paired AS (
            SELECT
                COALESCE(current.identity_key, baseline.identity_key) AS identity_key,
                baseline.id AS before_id,
                current.id AS after_id,
                COALESCE(current.provider, baseline.provider) AS provider,
                COALESCE(current.resource_type, baseline.resource_type) AS resource_type,
                COALESCE(current.provider_resource_id, baseline.provider_resource_id) AS provider_resource_id,
                COALESCE(current.identity_strength, baseline.identity_strength) AS identity_strength,
                baseline.name AS before_name,
                current.name AS after_name,
                baseline.endpoint_key AS before_endpoint,
                current.endpoint_key AS after_endpoint,
                baseline.access_level AS before_access,
                current.access_level AS after_access,
                baseline.access_capabilities AS before_capabilities,
                current.access_capabilities AS after_capabilities,
                baseline.comparable_capabilities AS before_comparable_capabilities,
                current.comparable_capabilities AS after_comparable_capabilities,
                baseline.capability_observation_present AS before_capability_present,
                current.capability_observation_present AS after_capability_present,
                baseline.capability_identity_fingerprint AS before_capability_identity,
                current.capability_identity_fingerprint AS after_capability_identity,
                baseline.capability_observation_valid AS before_capability_valid,
                current.capability_observation_valid AS after_capability_valid,
                (
                    %(capability_access)s
                    AND baseline.capability_observation_present
                    AND current.capability_observation_present
                    AND baseline.capability_observation_valid
                    AND current.capability_observation_valid
                    AND baseline.capability_identity_fingerprint = current.capability_identity_fingerprint
                ) AS capability_access_comparable,
                baseline.content_observation_complete AS before_content_complete,
                current.content_observation_complete AS after_content_complete,
                baseline.exposure AS before_exposure,
                current.exposure AS after_exposure,
                baseline.permission_summary AS before_permissions,
                current.permission_summary AS after_permissions,
                baseline.access_evidence_summary AS before_access_summary,
                current.access_evidence_summary AS after_access_summary,
                baseline.item_count AS before_items,
                current.item_count AS after_items,
                (%(direct_permissions)s AND COALESCE(permission_rollup.directly_comparable, FALSE))
                    AS direct_access_comparable,
                COALESCE(permission_rollup.evidence_present, FALSE) AS permission_evidence_present,
                (
                    COALESCE(permission_rollup.evidence_present, FALSE)
                    OR baseline.capability_observation_present
                    OR current.capability_observation_present
                ) AS access_evidence_present,
                COALESCE(permission_rollup.scope_exact, FALSE) AS direct_access_scope_exact,
                COALESCE(permission_rollup.evidence_difference, FALSE) AS raw_permission_difference,
                COALESCE(permission_rollup.quality_difference, FALSE) AS permission_quality_difference
            FROM baseline
            FULL OUTER JOIN current USING (identity_key)
            LEFT JOIN permission_rollup
              ON permission_rollup.identity_key = COALESCE(current.identity_key, baseline.identity_key)
        ),
        classified AS (
            SELECT
                paired.*,
                (before_id IS NOT NULL AND after_id IS NOT NULL AND %(structural)s AND (
                    CASE
                        WHEN provider = 'smb'
                        THEN lower(before_name) IS DISTINCT FROM lower(after_name)
                        ELSE before_name IS DISTINCT FROM after_name
                    END
                    OR CASE
                        WHEN provider IN ('smb', 'nfs')
                        THEN lower(before_endpoint) IS DISTINCT FROM lower(after_endpoint)
                        ELSE before_endpoint IS DISTINCT FROM after_endpoint
                    END
                )) AS location_changed,
                (before_id IS NOT NULL AND after_id IS NOT NULL AND NOT %(structural)s AND (
                    CASE
                        WHEN provider = 'smb'
                        THEN lower(before_name) IS DISTINCT FROM lower(after_name)
                        ELSE before_name IS DISTINCT FROM after_name
                    END
                    OR CASE
                        WHEN provider IN ('smb', 'nfs')
                        THEN lower(before_endpoint) IS DISTINCT FROM lower(after_endpoint)
                        ELSE before_endpoint IS DISTINCT FROM after_endpoint
                    END
                )) AS location_indeterminate,
                (before_id IS NOT NULL AND after_id IS NOT NULL
                    AND capability_access_comparable
                    AND (
                    before_access IS DISTINCT FROM after_access
                    OR before_comparable_capabilities IS DISTINCT FROM after_comparable_capabilities
                )) AS access_changed,
                (before_id IS NOT NULL AND after_id IS NOT NULL AND direct_access_comparable
                    AND raw_permission_difference) AS permissions_changed,
                (before_id IS NOT NULL AND after_id IS NOT NULL AND %(content)s
                    AND before_content_complete AND after_content_complete
                    AND before_items IS DISTINCT FROM after_items) AS item_count_changed,
                (before_id IS NOT NULL AND after_id IS NOT NULL
                    AND (before_capability_present OR after_capability_present)
                    AND (
                        NOT %(capability_access)s
                        OR before_capability_present IS DISTINCT FROM after_capability_present
                        OR NOT before_capability_valid
                        OR NOT after_capability_valid
                        OR before_capability_identity IS DISTINCT FROM after_capability_identity
                    )) AS access_indeterminate,
                (before_id IS NOT NULL AND after_id IS NOT NULL
                    AND before_exposure IS DISTINCT FROM after_exposure) AS exposure_indeterminate,
                (before_id IS NOT NULL AND after_id IS NOT NULL AND (
                    (permission_evidence_present AND NOT direct_access_comparable)
                    OR (
                        %(direct_permissions)s
                        AND provider IN ('smb', 'sharepoint')
                        AND NOT permission_evidence_present
                    )
                    OR permission_quality_difference
                    OR (NOT direct_access_comparable AND raw_permission_difference)
                )) AS permissions_indeterminate,
                (before_id IS NOT NULL AND after_id IS NOT NULL
                    AND before_items IS DISTINCT FROM after_items
                    AND (
                        NOT %(content)s
                        OR NOT before_content_complete
                        OR NOT after_content_complete
                    )) AS content_indeterminate
            FROM paired
        ),
        shaped AS (
            SELECT
                *,
                ARRAY_REMOVE(ARRAY[
                    CASE WHEN location_changed THEN 'location' END,
                    CASE WHEN location_indeterminate THEN 'structure_not_comparable' END,
                    CASE WHEN access_changed THEN 'access' END,
                    CASE WHEN permissions_changed THEN 'permission_evidence' END,
                    CASE WHEN item_count_changed THEN 'item_count' END,
                    CASE WHEN access_indeterminate THEN 'access_not_comparable' END,
                    CASE WHEN exposure_indeterminate THEN 'exposure_not_comparable' END,
                    CASE WHEN permissions_indeterminate THEN 'permission_evidence_not_comparable' END,
                    CASE WHEN content_indeterminate THEN 'item_count_not_comparable' END
                ]::text[], NULL) AS categories,
                CASE
                    WHEN before_id IS NULL AND %(structural)s THEN 'appeared'
                    WHEN before_id IS NULL THEN 'indeterminate'
                    WHEN after_id IS NULL AND %(structural)s THEN 'disappeared'
                    WHEN after_id IS NULL THEN 'indeterminate'
                    WHEN location_changed OR access_changed OR permissions_changed OR item_count_changed THEN 'changed'
                    WHEN location_indeterminate OR access_indeterminate OR exposure_indeterminate
                         OR permissions_indeterminate OR content_indeterminate THEN 'indeterminate'
                    ELSE NULL
                END AS change_type
            FROM classified
        )
        INSERT INTO comparison_resource_changes (
            comparison_id, identity_key, change_type, provider, resource_type,
            provider_resource_id, match_basis, match_quality, before_resource_id,
            after_resource_id, endpoint_key_before, endpoint_key_after,
            resource_name_before, resource_name_after, change_categories,
            structural_state, access_state, content_state, access_interpretation,
            item_count_before, item_count_after, before_snapshot, after_snapshot,
            search_text, impact_rank
        )
        SELECT
            %(comparison_id)s,
            identity_key,
            change_type,
            provider,
            resource_type,
            provider_resource_id,
            CASE WHEN provider_resource_id IS NOT NULL THEN 'provider_resource_id' ELSE 'location' END,
            CASE
                WHEN provider_resource_id IS NULL THEN 'weak'
                WHEN provider = 'smb'
                     AND %(identity_scope_exact)s
                     AND identity_strength = 'strong' THEN 'strong'
                WHEN provider = 'smb' AND identity_strength IN ('moderate', 'weak')
                    THEN identity_strength
                WHEN provider = 'smb' THEN 'weak'
                ELSE 'strong'
            END,
            before_id,
            after_id,
            before_endpoint,
            after_endpoint,
            before_name,
            after_name,
            to_jsonb(categories),
            CASE
                WHEN before_id IS NULL AND %(structural)s THEN 'appeared'
                WHEN before_id IS NULL THEN 'indeterminate'
                WHEN after_id IS NULL AND %(structural)s THEN 'disappeared'
                WHEN after_id IS NULL THEN 'indeterminate'
                WHEN location_changed THEN 'changed'
                WHEN location_indeterminate THEN 'indeterminate'
                ELSE 'unchanged'
            END,
            CASE
                WHEN before_id IS NULL OR after_id IS NULL THEN 'not_comparable'
                WHEN access_changed OR permissions_changed THEN 'changed'
                WHEN access_indeterminate OR exposure_indeterminate OR permissions_indeterminate
                THEN 'not_comparable'
                WHEN direct_access_comparable OR capability_access_comparable THEN 'unchanged'
                WHEN NOT access_evidence_present THEN 'not_assessed'
                ELSE 'not_comparable'
            END,
            CASE
                WHEN before_id IS NULL OR after_id IS NULL THEN 'not_computed'
                WHEN item_count_changed THEN 'changed'
                WHEN content_indeterminate THEN 'not_comparable'
                ELSE 'not_computed'
            END,
            CASE
                WHEN permissions_changed AND direct_access_scope_exact
                THEN 'scope-complete permission evidence changed; effective access was not computed'
                WHEN permissions_changed
                THEN 'observed permission evidence changed; negative and effective-access conclusions are unsupported'
                WHEN access_changed
                THEN 'bounded capability observations changed; effective access was not computed'
                WHEN permissions_indeterminate OR exposure_indeterminate
                THEN 'permission or exposure evidence is incomplete or not comparable; no negative conclusion can be drawn'
                WHEN direct_access_comparable
                THEN 'comparable direct-permission evidence was unchanged; effective access was not computed'
                WHEN capability_access_comparable
                THEN 'bounded capability observations were unchanged; effective access was not computed'
                WHEN NOT access_evidence_present THEN 'access was not assessed for either run'
                ELSE 'access evidence was not comparable'
            END,
            before_items,
            after_items,
            CASE WHEN before_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object(
                'resource_id', before_id,
                'endpoint_key', before_endpoint,
                'name', before_name,
                'access_level', before_access,
                'access_capabilities', before_capabilities,
                'exposure', before_exposure,
                'access_evidence_summary', before_access_summary,
                'item_count', before_items
            ) END,
            CASE WHEN after_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object(
                'resource_id', after_id,
                'endpoint_key', after_endpoint,
                'name', after_name,
                'access_level', after_access,
                'access_capabilities', after_capabilities,
                'exposure', after_exposure,
                'access_evidence_summary', after_access_summary,
                'item_count', after_items
            ) END,
            lower(concat_ws(
                ' ',
                before_name,
                after_name,
                before_endpoint,
                after_endpoint,
                provider_resource_id
            )),
            CASE
                WHEN after_id IS NULL AND %(structural)s THEN 100
                WHEN before_id IS NULL AND %(structural)s THEN 90
                WHEN access_changed OR permissions_changed THEN 80
                WHEN change_type = 'indeterminate' THEN 70
                WHEN item_count_changed THEN 50
                WHEN location_changed THEN 40
                ELSE 10
            END
        FROM shaped
        WHERE change_type IS NOT NULL
        ON CONFLICT (comparison_id, identity_key) DO NOTHING
        RETURNING id
        """,
        {
            "comparison_id": comparison_id,
            "baseline_run_id": baseline_run_id,
            "current_run_id": current_run_id,
            "identity_keys": identity_keys,
            "structural": structural,
            "content": content,
            "capability_access": capability_access,
            "direct_permissions": direct_permissions_expected,
            "identity_scope_exact": compatibility.get("identity_scope_exact") is True,
        },
    ).fetchall()
    return len(row)


def _next_item_resource_change(
    conn: psycopg.Connection,
    comparison_id: str,
    after_id: int,
) -> tuple[int, int | None, int | None, str] | None:
    row = conn.execute(
        """
        SELECT id, before_resource_id, after_resource_id, provider
        FROM comparison_resource_changes
        WHERE comparison_id = %s
          AND id > %s
          AND (before_resource_id IS NOT NULL OR after_resource_id IS NOT NULL)
        ORDER BY id
        LIMIT 1
        """,
        (comparison_id, after_id),
    ).fetchone()
    if row is None:
        return None
    return (
        int(row[0]),
        int(row[1]) if row[1] is not None else None,
        int(row[2]) if row[2] is not None else None,
        str(row[3]),
    )


def _item_resource_change_by_id(
    conn: psycopg.Connection,
    comparison_id: str,
    resource_change_id: int,
) -> tuple[int, int | None, int | None, str] | None:
    row = conn.execute(
        """
        SELECT id, before_resource_id, after_resource_id, provider
        FROM comparison_resource_changes
        WHERE comparison_id = %s AND id = %s
        """,
        (comparison_id, resource_change_id),
    ).fetchone()
    if row is None:
        return None
    return (
        int(row[0]),
        int(row[1]) if row[1] is not None else None,
        int(row[2]) if row[2] is not None else None,
        str(row[3]),
    )


def _mark_item_identity_indeterminate(
    conn: psycopg.Connection,
    comparison_id: str,
    resource_change_id: int,
) -> None:
    conn.execute(
        """
        UPDATE comparison_resource_changes
        SET change_type = CASE
                WHEN change_categories = '["item_history_candidate"]'::jsonb THEN 'indeterminate'
                ELSE change_type
            END,
            change_categories = CASE
                WHEN change_categories = '["item_history_candidate"]'::jsonb
                THEN '["item_identity_ambiguous"]'::jsonb
                WHEN change_categories ? 'item_identity_ambiguous' THEN change_categories
                ELSE change_categories || '["item_identity_ambiguous"]'::jsonb
            END,
            content_state = 'indeterminate',
            access_interpretation =
                'item history is indeterminate because item identities are missing or duplicated',
            impact_rank = GREATEST(impact_rank, 60)
        WHERE comparison_id = %s AND id = %s
        """,
        (comparison_id, resource_change_id),
    )


def _ensure_item_candidate_resource_changes(
    conn: psycopg.Connection,
    *,
    comparison_id: str,
    baseline_run_id: str,
    current_run_id: str,
    identity_keys: list[str],
) -> int:
    if not identity_keys:
        return 0
    rows = conn.execute(
        """
        WITH baseline AS (
            SELECT resource.*, endpoint.endpoint_key
            FROM resources AS resource
            JOIN endpoints AS endpoint
              ON endpoint.id = resource.endpoint_id AND endpoint.run_id = resource.run_id
            WHERE resource.run_id = %(baseline_run_id)s
              AND resource.identity_key = ANY(%(identity_keys)s)
        ),
        current AS (
            SELECT resource.*, endpoint.endpoint_key
            FROM resources AS resource
            JOIN endpoints AS endpoint
              ON endpoint.id = resource.endpoint_id AND endpoint.run_id = resource.run_id
            WHERE resource.run_id = %(current_run_id)s
              AND resource.identity_key = ANY(%(identity_keys)s)
        )
        INSERT INTO comparison_resource_changes (
            comparison_id, identity_key, change_type, provider, resource_type,
            provider_resource_id, match_basis, match_quality, before_resource_id,
            after_resource_id, endpoint_key_before, endpoint_key_after,
            resource_name_before, resource_name_after, change_categories,
            structural_state, access_state, content_state, access_interpretation,
            item_count_before, item_count_after, before_snapshot, after_snapshot,
            search_text, impact_rank
        )
        SELECT
            %(comparison_id)s,
            current.identity_key,
            'changed',
            COALESCE(current.provider, split_part(current.resource_type::text, '_', 1)),
            current.resource_type::text,
            current.provider_resource_id,
            CASE WHEN current.provider_resource_id IS NOT NULL THEN 'provider_resource_id' ELSE 'location' END,
            CASE WHEN current.provider_resource_id IS NOT NULL THEN 'strong' ELSE 'weak' END,
            baseline.id,
            current.id,
            baseline.endpoint_key,
            current.endpoint_key,
            baseline.name,
            current.name,
            '["item_history_candidate"]'::jsonb,
            'unchanged',
            'not_assessed',
            'pending',
            'resource is temporarily materialized while item-level changes are evaluated',
            NULL,
            NULL,
            jsonb_build_object(
                'resource_id', baseline.id,
                'endpoint_key', baseline.endpoint_key,
                'name', baseline.name,
                'access_level', baseline.access_level,
                'exposure', baseline.exposure
            ),
            jsonb_build_object(
                'resource_id', current.id,
                'endpoint_key', current.endpoint_key,
                'name', current.name,
                'access_level', current.access_level,
                'exposure', current.exposure
            ),
            lower(concat_ws(' ', baseline.name, current.name, baseline.endpoint_key, current.endpoint_key)),
            0
        FROM baseline
        JOIN current USING (identity_key)
        WHERE EXISTS (
            SELECT 1
            FROM items AS item
            WHERE (
                    item.run_id = %(baseline_run_id)s
                    AND item.resource_id = baseline.id
                  )
               OR (
                    item.run_id = %(current_run_id)s
                    AND item.resource_id = current.id
                  )
            LIMIT 1
        )
        ON CONFLICT (comparison_id, identity_key) DO NOTHING
        RETURNING id
        """,
        {
            "comparison_id": comparison_id,
            "baseline_run_id": baseline_run_id,
            "current_run_id": current_run_id,
            "identity_keys": identity_keys,
        },
    ).fetchall()
    return len(rows)


def _finalize_item_candidate_resources(conn: psycopg.Connection, comparison_id: str) -> None:
    conn.execute(
        """
        DELETE FROM comparison_resource_changes AS resource_change
        WHERE resource_change.comparison_id = %s
          AND resource_change.change_categories = '["item_history_candidate"]'::jsonb
          AND resource_change.content_state <> 'indeterminate'
          AND NOT EXISTS (
              SELECT 1
              FROM comparison_item_changes AS item_change
              WHERE item_change.resource_change_id = resource_change.id
          )
        """,
        (comparison_id,),
    )
    conn.execute(
        """
        UPDATE comparison_resource_changes AS resource_change
        SET change_categories = '["item_changes"]'::jsonb,
            content_state = 'changed',
            access_interpretation = 'item-level changes were materialized; access evidence was unchanged or not assessed',
            impact_rank = GREATEST(resource_change.impact_rank, 50)
        WHERE resource_change.comparison_id = %s
          AND resource_change.change_categories = '["item_history_candidate"]'::jsonb
          AND EXISTS (
              SELECT 1
              FROM comparison_item_changes AS item_change
              WHERE item_change.resource_change_id = resource_change.id
          )
        """,
        (comparison_id,),
    )


def _item_identity_is_ambiguous(
    conn: psycopg.Connection,
    before_resource_id: int | None,
    after_resource_id: int | None,
) -> bool:
    resource_ids = [resource_id for resource_id in (before_resource_id, after_resource_id) if resource_id is not None]
    if not resource_ids:
        return False
    row = conn.execute(
        """
        SELECT 1
        FROM items
        WHERE resource_id = ANY(%s)
          AND deleted IS FALSE
        GROUP BY resource_id, identity_key
        HAVING identity_key IS NULL OR COUNT(*) > 1
        LIMIT 1
        """,
        (resource_ids,),
    ).fetchone()
    return row is not None


def _item_change_batch_keys(
    conn: psycopg.Connection,
    before_resource_id: int | None,
    after_resource_id: int | None,
    after_key: str | None,
    limit: int,
) -> list[str]:
    return [
        str(row[0])
        for row in conn.execute(
            """
            SELECT identity_key
            FROM (
                SELECT identity_key
                FROM items
                WHERE resource_id = %s AND deleted IS FALSE
                UNION
                SELECT identity_key
                FROM items
                WHERE resource_id = %s AND deleted IS FALSE
            ) AS identities
            WHERE identity_key IS NOT NULL
              AND (%s::text IS NULL OR identity_key > %s::text)
            ORDER BY identity_key
            LIMIT %s
            """,
            (before_resource_id, after_resource_id, after_key, after_key, max(1, limit)),
        ).fetchall()
    ]


def _materialize_item_change_batch(
    conn: psycopg.Connection,
    *,
    comparison_id: str,
    resource_change_id: int,
    before_resource_id: int | None,
    after_resource_id: int | None,
    provider: str,
    identity_keys: list[str],
    direct_permissions_comparable: bool,
) -> int:
    if not identity_keys:
        return 0
    rows = conn.execute(
        """
        WITH baseline AS (
            SELECT
                item.id,
                item.identity_key,
                item.provider_item_id,
                item.provider_parent_id,
                item.path,
                item.name,
                item.is_dir,
                item.size_bytes,
                item.allocation_size_bytes,
                item.mtime,
                item.created_at,
                item.accessed_at,
                item.changed_at,
                item.file_attributes,
                item.mime_type,
                item.web_url,
                item.exposure,
                encode(sha256(convert_to(item.provider_metadata::text, 'UTF8')), 'hex')
                    AS provider_metadata_hash,
                item.permission_summary
            FROM items AS item
            WHERE item.resource_id = %(before_resource_id)s
              AND item.identity_key = ANY(%(identity_keys)s)
              AND item.deleted IS FALSE
        ),
        current AS (
            SELECT
                item.id,
                item.identity_key,
                item.provider_item_id,
                item.provider_parent_id,
                item.path,
                item.name,
                item.is_dir,
                item.size_bytes,
                item.allocation_size_bytes,
                item.mtime,
                item.created_at,
                item.accessed_at,
                item.changed_at,
                item.file_attributes,
                item.mime_type,
                item.web_url,
                item.exposure,
                encode(sha256(convert_to(item.provider_metadata::text, 'UTF8')), 'hex')
                    AS provider_metadata_hash,
                item.permission_summary
            FROM items AS item
            WHERE item.resource_id = %(after_resource_id)s
              AND item.identity_key = ANY(%(identity_keys)s)
              AND item.deleted IS FALSE
        ),
        paired AS (
            SELECT
                COALESCE(current.identity_key, baseline.identity_key) AS identity_key,
                baseline.id AS before_id,
                current.id AS after_id,
                COALESCE(current.provider_item_id, baseline.provider_item_id) AS provider_item_id,
                baseline.provider_parent_id AS before_parent_id,
                current.provider_parent_id AS after_parent_id,
                baseline.path AS before_path,
                current.path AS after_path,
                baseline.name AS before_name,
                current.name AS after_name,
                baseline.is_dir AS before_is_dir,
                current.is_dir AS after_is_dir,
                baseline.size_bytes AS before_size,
                current.size_bytes AS after_size,
                baseline.allocation_size_bytes AS before_allocation_size,
                current.allocation_size_bytes AS after_allocation_size,
                baseline.mtime AS before_mtime,
                current.mtime AS after_mtime,
                baseline.created_at AS before_created_at,
                current.created_at AS after_created_at,
                baseline.accessed_at AS before_accessed_at,
                current.accessed_at AS after_accessed_at,
                baseline.changed_at AS before_changed_at,
                current.changed_at AS after_changed_at,
                baseline.file_attributes AS before_attributes,
                current.file_attributes AS after_attributes,
                baseline.mime_type AS before_mime_type,
                current.mime_type AS after_mime_type,
                baseline.web_url AS before_web_url,
                current.web_url AS after_web_url,
                baseline.exposure AS before_exposure,
                current.exposure AS after_exposure,
                baseline.provider_metadata_hash AS before_provider_metadata_hash,
                current.provider_metadata_hash AS after_provider_metadata_hash,
                baseline.permission_summary AS before_permissions,
                current.permission_summary AS after_permissions,
                COALESCE((baseline.permission_summary->>'evidence_available')::boolean, FALSE)
                    AS before_permission_present,
                COALESCE((current.permission_summary->>'evidence_available')::boolean, FALSE)
                    AS after_permission_present,
                COALESCE((baseline.permission_summary->>'comparable')::boolean, FALSE)
                    AS before_permission_comparable,
                COALESCE((current.permission_summary->>'comparable')::boolean, FALSE)
                    AS after_permission_comparable,
                baseline.permission_summary->>'comparison_evidence_hash' AS before_permission_hash,
                current.permission_summary->>'comparison_evidence_hash' AS after_permission_hash,
                baseline.permission_summary->>'comparison_quality_hash' AS before_permission_quality_hash,
                current.permission_summary->>'comparison_quality_hash' AS after_permission_quality_hash
            FROM baseline
            FULL OUTER JOIN current USING (identity_key)
        ),
        classified AS (
            SELECT
                *,
                before_id IS NOT NULL AND after_id IS NOT NULL AND provider_item_id IS NOT NULL
                    AND (
                        before_parent_id IS DISTINCT FROM after_parent_id
                        OR (
                            before_path IS DISTINCT FROM after_path
                            AND before_name IS NOT DISTINCT FROM after_name
                        )
                    ) AS moved,
                before_id IS NOT NULL AND after_id IS NOT NULL AND provider_item_id IS NOT NULL
                    AND before_name IS DISTINCT FROM after_name AS renamed,
                before_id IS NOT NULL AND after_id IS NOT NULL AND provider_item_id IS NOT NULL
                    AND before_path IS DISTINCT FROM after_path AS path_changed,
                before_id IS NOT NULL AND after_id IS NOT NULL AND (
                    before_is_dir IS DISTINCT FROM after_is_dir
                    OR before_size IS DISTINCT FROM after_size
                    OR before_allocation_size IS DISTINCT FROM after_allocation_size
                    OR before_mtime IS DISTINCT FROM after_mtime
                    OR before_created_at IS DISTINCT FROM after_created_at
                    OR before_accessed_at IS DISTINCT FROM after_accessed_at
                    OR before_changed_at IS DISTINCT FROM after_changed_at
                    OR before_attributes IS DISTINCT FROM after_attributes
                    OR before_mime_type IS DISTINCT FROM after_mime_type
                    OR before_web_url IS DISTINCT FROM after_web_url
                    OR before_exposure IS DISTINCT FROM after_exposure
                    OR before_provider_metadata_hash IS DISTINCT FROM after_provider_metadata_hash
                ) AS metadata_changed,
                before_id IS NOT NULL AND after_id IS NOT NULL
                    AND %(direct_permissions_comparable)s
                    AND before_permission_present AND after_permission_present
                    AND before_permission_comparable AND after_permission_comparable
                    AND before_permission_hash IS NOT NULL AND after_permission_hash IS NOT NULL
                    AND before_permission_quality_hash IS NOT NULL
                    AND after_permission_quality_hash IS NOT NULL
                    AND before_permission_quality_hash IS NOT DISTINCT FROM after_permission_quality_hash
                    AND before_permission_hash IS DISTINCT FROM after_permission_hash
                    AS raw_permission_changed,
                before_id IS NOT NULL AND after_id IS NOT NULL
                    AND (before_permission_present OR after_permission_present)
                    AND (
                        NOT %(direct_permissions_comparable)s
                        OR NOT before_permission_comparable
                        OR NOT after_permission_comparable
                        OR before_permission_hash IS NULL
                        OR after_permission_hash IS NULL
                        OR before_permission_quality_hash IS DISTINCT FROM after_permission_quality_hash
                    )
                    AND (
                        (before_permissions - 'observed_at') IS DISTINCT FROM
                            (after_permissions - 'observed_at')
                        OR before_permission_quality_hash IS DISTINCT FROM after_permission_quality_hash
                    ) AS permission_indeterminate
            FROM paired
        ),
        shaped AS (
            SELECT
                *,
                ARRAY_REMOVE(ARRAY[
                    CASE WHEN before_id IS NULL THEN 'added' END,
                    CASE WHEN after_id IS NULL THEN 'removed' END,
                    CASE WHEN moved THEN 'moved' END,
                    CASE WHEN renamed THEN 'renamed' END,
                    CASE WHEN path_changed THEN 'path' END,
                    CASE WHEN metadata_changed THEN 'metadata' END,
                    CASE WHEN raw_permission_changed THEN 'permission' END,
                    CASE WHEN permission_indeterminate THEN 'permission_not_comparable' END
                ]::text[], NULL) AS categories,
                CASE
                    WHEN before_id IS NULL THEN 'added'
                    WHEN after_id IS NULL THEN 'removed'
                    WHEN moved THEN 'moved'
                    WHEN renamed THEN 'renamed'
                    WHEN raw_permission_changed THEN 'permission_changed'
                    WHEN metadata_changed THEN 'metadata_changed'
                    WHEN permission_indeterminate THEN 'indeterminate'
                    ELSE NULL
                END AS change_type
            FROM classified
        )
        INSERT INTO comparison_item_changes (
            comparison_id, resource_change_id, identity_key, change_type, provider,
            before_item_id, after_item_id, match_basis, match_quality,
            change_categories, evidence_state, limitations, before_snapshot,
            after_snapshot, search_text, impact_rank
        )
        SELECT
            %(comparison_id)s,
            %(resource_change_id)s,
            identity_key,
            change_type,
            %(provider)s,
            before_id,
            after_id,
            CASE WHEN provider_item_id IS NOT NULL THEN 'provider_item_id' ELSE 'path' END,
            CASE WHEN provider_item_id IS NOT NULL THEN 'strong' ELSE 'weak' END,
            to_jsonb(categories),
            CASE
                WHEN permission_indeterminate THEN 'indeterminate'
                WHEN provider_item_id IS NOT NULL THEN 'exact'
                ELSE 'bounded'
            END,
            CASE
                WHEN permission_indeterminate
                THEN '["Permission summaries differ, but their evidence planes are not comparable."]'::jsonb
                WHEN provider_item_id IS NULL
                THEN '["Path fallback cannot distinguish a move or rename from removal plus addition."]'::jsonb
                ELSE '[]'::jsonb
            END,
            CASE WHEN before_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object(
                'item_id', before_id,
                'provider_item_id', provider_item_id,
                'provider_parent_id', before_parent_id,
                'path', before_path,
                'name', before_name,
                'is_dir', before_is_dir,
                'size_bytes', before_size,
                'allocation_size_bytes', before_allocation_size,
                'mtime', before_mtime,
                'created_at', before_created_at,
                'accessed_at', before_accessed_at,
                'changed_at', before_changed_at,
                'file_attributes', before_attributes,
                'mime_type', before_mime_type,
                'web_url', before_web_url,
                'exposure', before_exposure,
                'provider_metadata_hash', before_provider_metadata_hash,
                'permission_evidence_hash', before_permission_hash,
                'permission_quality_hash', before_permission_quality_hash,
                'permission_comparable', before_permission_comparable
            ) END,
            CASE WHEN after_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object(
                'item_id', after_id,
                'provider_item_id', provider_item_id,
                'provider_parent_id', after_parent_id,
                'path', after_path,
                'name', after_name,
                'is_dir', after_is_dir,
                'size_bytes', after_size,
                'allocation_size_bytes', after_allocation_size,
                'mtime', after_mtime,
                'created_at', after_created_at,
                'accessed_at', after_accessed_at,
                'changed_at', after_changed_at,
                'file_attributes', after_attributes,
                'mime_type', after_mime_type,
                'web_url', after_web_url,
                'exposure', after_exposure,
                'provider_metadata_hash', after_provider_metadata_hash,
                'permission_evidence_hash', after_permission_hash,
                'permission_quality_hash', after_permission_quality_hash,
                'permission_comparable', after_permission_comparable
            ) END,
            lower(concat_ws(' ', before_path, after_path, before_name, after_name, provider_item_id)),
            CASE
                WHEN raw_permission_changed THEN 90
                WHEN before_id IS NULL OR after_id IS NULL THEN 70
                WHEN moved OR renamed THEN 60
                WHEN permission_indeterminate THEN 50
                ELSE 30
            END
        FROM shaped
        WHERE change_type IS NOT NULL
        ON CONFLICT (comparison_id, resource_change_id, identity_key) DO NOTHING
        RETURNING id
        """,
        {
            "comparison_id": comparison_id,
            "resource_change_id": resource_change_id,
            "before_resource_id": before_resource_id,
            "after_resource_id": after_resource_id,
            "provider": provider,
            "identity_keys": identity_keys,
            "direct_permissions_comparable": direct_permissions_comparable,
        },
    ).fetchall()
    return len(rows)


def _item_change_summary(
    conn: psycopg.Connection,
    comparison_id: str,
    *,
    computed: bool,
    limitations: list[str],
) -> dict[str, Any]:
    counts = {
        "added": 0,
        "removed": 0,
        "moved": 0,
        "renamed": 0,
        "metadata_changed": 0,
        "permission_changed": 0,
        "indeterminate": 0,
    }
    bounded = 0
    if computed:
        for change_type, count in conn.execute(
            """
            SELECT change_type, COUNT(*)::bigint
            FROM comparison_item_changes
            WHERE comparison_id = %s
            GROUP BY change_type
            """,
            (comparison_id,),
        ).fetchall():
            if str(change_type) in counts:
                counts[str(change_type)] = int(count)
        bounded = int(
            conn.execute(
                """
                SELECT COUNT(*)::bigint
                FROM comparison_item_changes
                WHERE comparison_id = %s AND evidence_state <> 'exact'
                """,
                (comparison_id,),
            ).fetchone()[0]
        )
    counts["total"] = sum(counts.values())
    return {
        "item_churn_computed": computed,
        "item_summary_exact": computed and bounded == 0 and counts["indeterminate"] == 0 and not limitations,
        "item_changes": counts,
        "item_limitations": list(dict.fromkeys(limitations)),
    }

"""Calibrate semantic answer reuse from scored production shadow observations."""
import os

import engine_quality


def enabled():
    return os.environ.get("ENGINE_SEMANTIC_CALIBRATION_ENABLED") == "true"


async def threshold(conn, tenant, region, task, policy_hash, encoder, floor):
    """Pick the lowest observed cosine cutoff with sufficient distinct, current evidence.

    Equal similarity scores move together. Rejected comparisons count against their
    bucket. Keep only the latest observation of each input to avoid retry inflation.
    """
    revision = engine_quality.revision(task)
    row = await conn.fetchrow("""
        WITH latest AS (
            SELECT DISTINCT ON (o.input_hash) o.similarity, o.quality_revision, o.quality_passed,
                CASE WHEN o.quality_passed AND l.outcome='delivered' AND s.outcome='delivered'
                    AND l.feedback IS DISTINCT FROM 'rejected' AND s.feedback IS DISTINCT FROM 'rejected'
                    THEN coalesce(o.agreement,0) ELSE 0 END AS agreement
            FROM tank.semantic_observations o
            JOIN tank.ledger l ON l.tenant_id=o.tenant_id AND l.id=o.ledger_id
                AND l.region=o.region AND l.task_type=o.task_type
            JOIN tank.ledger s ON s.tenant_id=o.tenant_id AND s.id=o.source_id
                AND s.region=o.region AND s.task_type=o.task_type
            WHERE o.tenant_id=$1 AND o.region=$2 AND o.task_type=$3 AND o.policy_hash=$4
              AND o.encoder_id=$5 AND o.status='hit' AND o.similarity BETWEEN $6 AND 1
            ORDER BY o.input_hash,o.created_at DESC,o.ledger_id DESC
        ), buckets AS (
            SELECT similarity, count(*) AS observations, count(quality_passed) AS samples, sum(agreement::numeric) AS score
            FROM latest WHERE quality_revision=$7 GROUP BY similarity
        ), cutoffs AS (
            SELECT similarity, sum(samples) OVER w AS samples, sum(observations) OVER w AS observations, sum(score) OVER w AS score
            FROM buckets WINDOW w AS (ORDER BY similarity DESC)
        )
        SELECT similarity, samples, score/observations AS agreement FROM cutoffs
        WHERE samples>=200 AND score>=0.99*observations ORDER BY similarity LIMIT 1
        """, tenant, region, task, policy_hash, encoder, floor, revision)
    if row is None:
        return None
    return {"threshold": row["similarity"], "samples": int(row["samples"]),
            "agreement": float(row["agreement"]), "quality_revision": revision}

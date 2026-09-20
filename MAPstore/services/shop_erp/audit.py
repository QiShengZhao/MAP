"""ERP 事务内审计记录。"""
from MAPstore.backend.domain.erp_models import ErpAuditEvent
from thor.platform.infra.trace import get_trace_id


def record_audit(db, auth, *, action: str, entity_type: str = "",
                 entity_id: str = "", before: dict | None = None,
                 after: dict | None = None, metadata: dict | None = None):
    audit_metadata = dict(metadata or {})
    request_id = get_trace_id()
    if request_id:
        audit_metadata.setdefault("request_id", request_id)
    db.add(ErpAuditEvent(
        tenant_id=auth.tenant_id,
        actor_id=auth.user_id,
        actor_kind=getattr(auth, "actor_kind", "user"),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        before_json=before or {},
        after_json=after or {},
        metadata_json=audit_metadata,
    ))

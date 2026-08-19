"""ERP 事务内审计记录。"""
from MAPstore.backend.domain.erp_models import ErpAuditEvent


def record_audit(db, auth, *, action: str, entity_type: str = "",
                 entity_id: str = "", before: dict | None = None,
                 after: dict | None = None, metadata: dict | None = None):
    db.add(ErpAuditEvent(
        tenant_id=auth.tenant_id,
        actor_id=auth.user_id,
        actor_kind=getattr(auth, "actor_kind", "user"),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        before_json=before or {},
        after_json=after or {},
        metadata_json=metadata or {},
    ))

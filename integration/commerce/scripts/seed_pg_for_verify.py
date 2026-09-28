"""3A2-3 验证专用：往刚建好表结构的 PG 里灌几行真实形状的数据，供
pg_sync/对账测试有东西可同步。**不是生产代码**，验收完可删——留着方便
下次重验（同 test_producer.py 的定位）。
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from thor.domain.models import Tenant, User, AgentDef
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem
from thor.domain.models import AgentDecision, DecisionOutcome
from MAPstore.backend.domain.erp_models import ErpInventory
from MAPstore.backend.domain.e2_customers import CustomerProfile
from thor.domain.version_models import AgentVersion

ENGINE = create_engine(
    "postgresql+psycopg2://agent_admin:agent_admin@127.0.0.1:5433/agent_platform")


def main() -> None:
    with Session(ENGINE) as db:
        tenant = Tenant(name="3A2 Verify Tenant", slug="3a2-verify-tenant",
                        plan="pro")
        db.add(tenant)
        db.flush()

        user = User(email="verify@3a2.test", display_name="Verify User")
        db.add(user)
        db.flush()

        agent = AgentDef(tenant_id=tenant.id, name="verify-agent",
                         model="gpt-4o-verify")
        db.add(agent)
        db.flush()

        av = AgentVersion(tenant_id=tenant.id, entity_id=agent.id, version=1,
                          content_snapshot={"model": "gpt-4o-verify"},
                          created_by="verify-script")
        db.add(av)

        product = Product(tenant_id=tenant.id, name="Verify Widget",
                          slug="verify-widget", price_cents=1999,
                          stock=50, reserved_stock=5)
        db.add(product)
        db.flush()

        inv = ErpInventory(tenant_id=tenant.id, warehouse_id="wh-verify",
                           product_id=product.id, qty=50, locked_qty=5)
        db.add(inv)

        cust = CustomerProfile(tenant_id=tenant.id, contact_id="contact-1",
                               user_id=user.id, tier="gold",
                               points_balance=100)
        db.add(cust)

        order = Order(tenant_id=tenant.id, user_id=user.id,
                     order_no="SHOP-VERIFY-0001", status="paid",
                     is_test=True, subtotal_cents=1999,
                     shipping_fee_cents=500, total_cents=2499)
        db.add(order)
        db.flush()

        item = OrderItem(tenant_id=tenant.id, order_id=order.id,
                         product_id=product.id, product_name=product.name,
                         unit_price_cents=1999, qty=1)
        db.add(item)

        decision = AgentDecision(
            tenant_id=tenant.id, env="sim", domain="commerce",
            agent_type="verify-agent", playbook_id="verify:playbook",
            playbook_version=1, action="verify_action",
            expected_signal="conversion_rate", expected_direction="up")
        db.add(decision)
        db.flush()

        outcome = DecisionOutcome(
            decision_id=decision.id, tenant_id=tenant.id, env="sim",
            window="primary", settle_at=datetime.utcnow(),
            verdict="hit", feeds_rsi=True, observed_delta=0.05)
        db.add(outcome)

        db.commit()
        print("seeded: tenant=%s user=%s agent=%s product=%s order=%s "
              "decision=%s" % (tenant.id, user.id, agent.id, product.id,
                               order.id, decision.id))


if __name__ == "__main__":
    main()

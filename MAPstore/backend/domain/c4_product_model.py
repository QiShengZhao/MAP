"""二期批次 C · C4 商品模型扩展：类目属性 / 捆绑 / 商品关系。

这些表跟随 catalog 库，访问方是 shop_catalog / shop_erp。这里不建外键，
只存弱引用 id，与既有 catalog 模型保持一致。
"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, JSON, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid


class ShopAttributeDef(Base):
    """类目属性模板。商品属于某类目时应填写哪些属性、是否必填。"""
    __tablename__ = "shop_attribute_defs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "category_id", "key",
                         name="uq_shop_attribute_defs_tenant_cat_key"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    category_id: Mapped[str] = mapped_column(String(36), index=True)
    key: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(128), default="")
    kind: Mapped[str] = mapped_column(String(16), default="text")
    # text / number / boolean / select
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    options: Mapped[list] = mapped_column(JSON, default=list)  # select 候选项
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ProductAttribute(Base):
    """商品对属性模板的赋值。value_json 容纳文本/数字/布尔/多选。"""
    __tablename__ = "product_attributes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "product_id", "attribute_def_id",
                         name="uq_product_attributes_tenant_product_def"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    attribute_def_id: Mapped[str] = mapped_column(String(36), index=True)
    value_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ProductBundleItem(Base):
    """捆绑商品子件。parent 是可售捆绑 SKU，child 是真实商品；下单按 qty 展开。"""
    __tablename__ = "product_bundle_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "parent_id", "child_id", "variant_id",
                         name="uq_product_bundle_items_tenant_parent_child"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    parent_id: Mapped[str] = mapped_column(String(36), index=True)
    child_id: Mapped[str] = mapped_column(String(36), index=True)
    # A bundle component is a concrete child SKU. Empty means the child
    # product itself is the SKU and is only valid when that child has no
    # variants; variant-bearing children must name the exact variant.
    variant_id: Mapped[str] = mapped_column(String(36), default="",
                                            index=True)
    qty: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ProductRelation(Base):
    """商品关系：accessory / substitute / related。"""
    __tablename__ = "product_relations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "from_id", "to_id", "kind",
                         name="uq_product_relations_tenant_from_to_kind"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    from_id: Mapped[str] = mapped_column(String(36), index=True)
    to_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="related")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

"""Preference Pool（三期批次 3B5-3，docs/phase3/batch3B-plan.md §7）。

批次计划「后续批次钩子」表点名的债——「Preference 池表含 §34 治理字段」
——在这里还清：``app.domain.preference_models.PreferencePair`` 是落库
形态（chosen/rejected 两侧 + §34 治理三列，rejected 侧必填/chosen 侧可空，
详见该模块 docstring），``ingest.py`` 是两条入池通路（``auto_rejection``/
``human_annotation``）各自的幂等摄入实现。

池查询 API（对外读接口）是 3E 的范围（批次计划「不动的」列表把
``api/`` 划给 3E），本子包只负责"数据怎么进池"这一步。
"""
from agent.intelligence.preference.ingest import (annotation_pair_key,
                                                ingest_annotation_pair,
                                                ingest_rejection,
                                                rejection_pair_key)

__all__ = [
    "ingest_rejection", "ingest_annotation_pair",
    "rejection_pair_key", "annotation_pair_key",
]

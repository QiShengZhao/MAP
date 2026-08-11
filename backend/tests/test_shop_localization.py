"""_localized 多语言回落 + 语种别名归一测试。"""
from services.shop_catalog.api import _localized


def test_localized_exact_and_fallback():
    d = {"en": "Tea cup", "ja": "茶碗"}
    assert _localized(d, "ja", "cup") == "茶碗"
    assert _localized(d, "ko", "cup") == "Tea cup"
    assert _localized(d, "", "cup") == "cup"
    assert _localized(None, "ja", "cup") == "cup"


def test_localized_alias_canonical():
    # 存储侧历史码 pt-BR / zh-TW，读取侧 pt / zh-Hant，均能命中
    d = {"pt-BR": "Xícara", "zh-TW": "繁體"}
    assert _localized(d, "pt", "cup") == "Xícara"
    assert _localized(d, "pt-BR", "cup") == "Xícara"
    assert _localized(d, "zh-Hant", "name") == "繁體"
    assert _localized(d, "zh-hant", "name") == "繁體"


def test_localized_case_insensitive_key():
    d = {"zh-cn": "简体"}
    assert _localized(d, "zh-CN", "name") == "简体"


def test_localized_base_lang_fallback():
    d = {"ja": "茶碗"}
    assert _localized(d, "ja-JP", "cup") == "茶碗"

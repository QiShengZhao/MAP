"""上品多语言：国家→语言映射与覆盖校验（workbuddy/wb_admin.py 纯函数）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "workbuddy"))

from wb_admin import COUNTRY_TO_LANG, missing_lang_hint  # noqa: E402

# 公开商城本地化语种全集（SKILL.md 声明的 19 语种）
LOCALES = {"en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt",
           "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id",
           "hi"}


def test_mapping_covers_all_platform_locales():
    missing = LOCALES - set(COUNTRY_TO_LANG.values())
    assert not missing, f"缺少国家映射的语种: {sorted(missing)}"


def test_typical_country_lang_pairs():
    assert COUNTRY_TO_LANG["JP"] == "ja"
    assert COUNTRY_TO_LANG["KR"] == "ko"
    assert COUNTRY_TO_LANG["FR"] == "fr"
    assert COUNTRY_TO_LANG["DE"] == "de"
    assert COUNTRY_TO_LANG["US"] == "en"
    assert COUNTRY_TO_LANG["CN"] == "zh-CN"
    assert COUNTRY_TO_LANG["TW"] == "zh-TW"
    assert COUNTRY_TO_LANG["SA"] == "ar"   # 沙特阿拉伯 → 阿拉伯语
    assert COUNTRY_TO_LANG["AR"] == "es"   # 阿根廷 → 西班牙语（勿与 ar 混淆）
    assert COUNTRY_TO_LANG["BR"] == "pt"
    assert COUNTRY_TO_LANG["IN"] == "hi"


def test_missing_lang_hint_empty_without_countries():
    assert missing_lang_hint([], {"ja": "…"}, {}) == ""
    assert missing_lang_hint(None, {}, {}) == ""


def test_missing_lang_hint_empty_when_covered():
    names = {"ja": "充電器", "fr": "Chargeur"}
    descs = {"ja": "説明"}
    assert missing_lang_hint(["JP", "FR"], names, descs) == ""
    # 国家大小写不敏感；任一字段覆盖该语种即算覆盖
    assert missing_lang_hint(["jp", "fR"], names, descs) == ""


def test_missing_lang_hint_reports_missing_locale():
    hint = missing_lang_hint(["JP", "FR", "DE"], {"ja": "…"}, {})
    assert "fr" in hint and "de" in hint and "ja" not in hint


def test_missing_lang_hint_ignores_unknown_countries():
    assert missing_lang_hint(["XX", "ZZ"], {}, {}) == ""

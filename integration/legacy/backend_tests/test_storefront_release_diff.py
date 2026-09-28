from MAPstore.services.shop_erp.storefront_publishing import summarize_release_diff


def test_release_diff_explains_immutable_module_changes_without_draft_state():
    base = {"template": "brand", "modules": [
        {"id": "hero", "type": "hero", "config": {"title": "Before"}, "visibility": {"enabled": True, "countries": []}},
        {"id": "grid", "type": "grid", "config": {"columns": 4}, "visibility": {"enabled": True, "countries": []}},
    ]}
    target = {"template": "campaign", "modules": [
        {"id": "grid", "type": "grid", "config": {"columns": 3}, "visibility": {"enabled": True, "countries": []}},
        {"id": "hero", "type": "hero", "config": {"title": "After"}, "visibility": {"enabled": False, "countries": []}},
        {"id": "collection", "type": "collection", "config": {"limit": 12}, "visibility": {"enabled": True, "countries": []}},
    ]}
    result = summarize_release_diff(base, target)
    assert result["summary"] == {"template_changed": True, "modules_added": 1,
                                 "modules_removed": 0, "modules_changed": 2,
                                 "modules_reordered": 2}
    assert any(change["kind"] == "module_config_changed" and change["field"] == "title"
               for change in result["changes"])
    assert any(change["kind"] == "module_visibility_changed" for change in result["changes"])

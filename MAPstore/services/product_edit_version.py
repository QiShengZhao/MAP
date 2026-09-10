"""Stable optimistic edit token excluding live inventory counters."""
import hashlib
import json


def edit_version(snapshot):
    keys = ("name", "price_cents", "currency", "category_id", "description", "weight_g",
            "hs_code", "country_of_origin", "safety_stock", "active", "names", "descriptions",
            "image_url", "option_names", "payment_provider", "sale_policy", "certifications")
    raw = json.dumps({key: snapshot.get(key) for key in keys}, sort_keys=True, default=str,
                     separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()

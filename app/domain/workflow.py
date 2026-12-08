from app.jsoncodec import integer, text
from app.regression import DEPRECATED_MARKERS, REPLACEMENT_MARKERS


def _acknowledges_replacement(sentence, old_part, new_part):
    folded = sentence.casefold()
    return (old_part in sentence and new_part in sentence
            and any(marker.casefold() in folded for marker in DEPRECATED_MARKERS)
            and any(marker.casefold() in folded for marker in REPLACEMENT_MARKERS))


def apply(command, payload, records, policy, context):
    key = text(payload.get("id"), "凭据", 80)
    version = integer(payload.get("edition"), "凭据版本", 1)
    existing = next((row for row in records if row["id"] == key and row.get("kind") in ("fit", "wash")), None)
    if not existing or existing.get("edition") != version:
        raise ValueError("凭据不存在或版本已改变")
    if command == "revoke-reference":
        return {"changes": [{**existing, "withdrawn": True}], "response": {"withdrawn": key, "edition": version}}
    if command != "replace-reference":
        raise ValueError("未知凭据操作")
    part = text(payload.get("part", existing.get("part")), "配件号", 70)
    sentence = text(payload.get("text"), "凭据原文", 1200)
    if part not in sentence and part != existing.get("part"):
        raise ValueError("配件号改变时必须在凭据原文中写明")
    if part != existing.get("part") and not _acknowledges_replacement(sentence, existing.get("part"), part):
        raise ValueError("换圈号必须在原文注明旧号已停用、由新号替代")
    next_version = version + 1
    revised = {**existing, "part": part, "text": sentence, "edition": next_version}
    return {"changes": [revised], "response": {"id": key, "edition": next_version}}


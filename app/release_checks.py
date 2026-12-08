import re

from app import inventory, policies, regression, releases
from app.domain.contracts import DEMOS
from app.errors import BusinessError, Conflict
from app.jsoncodec import digest, integer, object_value
from app.search import validate_examples


CHECKSUM = re.compile(r"[0-9a-f]{64}")


def _snapshot(db):
    snapshot = inventory.rows_at_head(db)
    return [row[2] for row in snapshot], inventory.change_number(db), inventory.snapshot_digest(snapshot)


def _regression(db, current, rows):
    """对点开过答复的问法做上线前回归；没有线上旧版时没有可回归样本。"""
    if current is None:
        return None
    previous = releases.checked_snapshot(db, current)
    return regression.run(
        db, current, [body for _, _, body in previous], rows,
        policies.get(db, current["revision"]),
    )


def _draft(db, actor, generation, revision, policy, snapshot, examples):
    rows, high_water, checksum = snapshot
    current = releases.active(db)
    report = validate_examples(rows, policy, actor, examples,
                               {"revision": revision, "generation": generation})
    # 回归样本与判定纳入预览签名：预览后晚到的点选记录或草稿变化都会改变签名，
    # 发布时 expected_preview_checksum 对不上即被 CAS 拦下。
    regression_report = _regression(db, current, rows)
    signature = digest({"policy": policy, "revision": revision, "generation": generation,
                        "high_water": high_water, "checksum": checksum,
                        "examples": examples if examples is not None else DEMOS,
                        "checks": report["cases"],
                        "regression": regression_report})
    return {**report, "generation": generation, "revision": revision, "high_water": high_water,
            "checksum": checksum, "preview_checksum": signature,
            "regression": regression_report}


def preview(db, actor, payload):
    payload = object_value(payload)
    current = releases.active(db) or {"generation": 0, "revision": 0}
    revision = payload.get("revision", current["revision"])
    return _draft(db, actor, current["generation"], revision, policies.get(db, revision),
                  _snapshot(db), payload.get("examples"))


def _expect(body, field, actual):
    if field not in body:
        return
    expected = body[field]
    if field == "expected_high_water":
        expected = integer(expected, field)
    elif not isinstance(expected, str) or not CHECKSUM.fullmatch(expected):
        raise BusinessError(f"{field} must be a lowercase SHA-256 digest")
    if actual != expected:
        raise Conflict("Draft changed after preview", details={field.removeprefix("expected_"): actual})


def publish(db, actor, body):
    current = releases.require_generation(db, body.get("expected_generation")) or {"generation": 0}
    revision = integer(body.get("revision"), "revision", 1)
    require_match = body.get("require_match", False)
    if type(require_match) is not bool:
        raise BusinessError("require_match must be boolean")
    snapshot = _snapshot(db)
    _, high_water, checksum = snapshot
    _expect(body, "expected_high_water", high_water)
    _expect(body, "expected_checksum", checksum)
    policy = policies.get(db, revision)
    # Always exercise the application's supported query shapes. Explicit examples add checks,
    # so a passing custom case cannot promote a policy with unrelated broken query handling.
    default = _draft(db, actor, current["generation"], revision, policy, snapshot, None)
    examples = body.get("examples")
    report = default if examples is None else _draft(
        db, actor, current["generation"], revision, policy, snapshot, examples)
    _expect(body, "expected_preview_checksum", report["preview_checksum"])
    if require_match and report["matched"] != report["total"]:
        failures = [case for case in report["cases"] if not case["pass"]]
        raise Conflict("Draft failed requested release checks", details={
            "matched": report["matched"], "total": report["total"], "failures": failures,
        })
    # 回归门禁：真改指、答不出、未注明停用替代的换圈号一律拦下；正常换件（part_swap）放行。
    regression_report = report["regression"]
    if regression_report is not None and regression_report["blocking"]:
        raise Conflict("Opened-query regression blocks publication", details={
            "sampled": regression_report["sampled"],
            "blocking_count": regression_report["blocking_count"],
            "blocking": regression_report["blocking"],
        })
    return releases.publish(db, revision, body["expected_generation"], actor.name)

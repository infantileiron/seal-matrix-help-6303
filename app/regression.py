"""上线前回归：只拿真正问过、且点开过答复的问法，核对新版目录的答复。

样本来源是 impressions 表（search observe=true 才会写入），即“确实问出并点开过答复”。
报告只提盒型与 fit 凭据（维修台照着取件的圈号 part 不点名）；圈号只在内部用于区分
“正常换件”和“真改指”。
"""

from app.access import Actor
from app.jsoncodec import digest, load, object_value
from app.search import context_for, execute

# 判定结论。只有 BLOCKING_VERDICTS 中的结论会拦下发布。
UNCHANGED = "unchanged"                        # 首条凭据不变（含普通文本修订）
PART_SWAP = "part_swap"                        # 同一凭据换新圈号，原文注明旧号停用、新号替代
REPOINTED = "repointed"                        # 同盒型改指到另一条 fit 凭据
UNANSWERED = "unanswered"                      # 原来答得出，新版答不出/需澄清
UNACKNOWLEDGED = "unacknowledged_part_change"  # 换了圈号，但原文没有注明停用与替代
BLOCKING_VERDICTS = frozenset({REPOINTED, UNANSWERED, UNACKNOWLEDGED})

DEPRECATED_MARKERS = ("停用", "作废", "淘汰", "不再使用", "discontinued", "retired")
REPLACEMENT_MARKERS = ("替代", "改用", "更换为", "替换为", "replaced by", "superseded by")

REGRESSION_ACTOR = Actor("release-regression", "publisher")


def sampled_queries(db):
    """回读所有点开过答复的问法，按内容去重并保持稳定顺序。"""
    seen, ordered = set(), []
    rows = db.execute("SELECT query FROM impressions ORDER BY id").fetchall()
    for row in rows:
        try:
            query = object_value(load(row["query"]), "stored query")
        except Exception:
            continue
        key = digest(query)
        if key not in seen:
            seen.add(key)
            ordered.append(query)
    return ordered


def _top(result):
    items = result.get("items") or []
    return items[0]["id"] if items else None


def _mentions(sentence, tokens):
    folded = sentence.casefold()
    return any(token.casefold() in folded for token in tokens if token)


def _part_swap_verdict(previous_fit, current_fit):
    """同一条 fit 凭据的圈号变化：原文同时注明旧号停用与新号替代，才算正常换件。"""
    sentence = current_fit.get("text", "")
    acknowledged = (
        _mentions(sentence, DEPRECATED_MARKERS)
        and _mentions(sentence, REPLACEMENT_MARKERS)
        and previous_fit.get("part") in sentence
        and current_fit.get("part") in sentence
    )
    return PART_SWAP if acknowledged else UNACKNOWLEDGED


def classify(query, previous_rows, current_rows, policy, release):
    """对同一条问法，分别在旧版（线上）和新版（草稿）上执行，给出判定。"""
    context = context_for(REGRESSION_ACTOR, release, query)
    before = execute(query, previous_rows, policy, context)
    after = execute(query, current_rows, policy, context)
    before_top, after_top = _top(before), _top(after)
    case = {"query": query, "before_top": before_top, "after_top": after_top,
            "before_status": before["status"], "after_status": after["status"]}

    if before_top is None:
        # 旧版本来就没给出可点开的首条凭据（需澄清/证据不足），没有可回归的答复。
        case["verdict"] = UNCHANGED
        return case
    if after_top is None:
        case["verdict"] = UNANSWERED
        return case
    previous_fit = next((row for row in previous_rows if row.get("id") == before_top), None)
    current_fit = next((row for row in current_rows if row.get("id") == after_top), None)
    if before_top == after_top:
        if (previous_fit and current_fit and previous_fit.get("kind") == "fit"
                and previous_fit.get("part") != current_fit.get("part")):
            case["verdict"] = _part_swap_verdict(previous_fit, current_fit)
        else:
            case["verdict"] = UNCHANGED
        return case
    # 首条凭据换了：同盒型改指到另一条 fit 凭据，属于真改指。
    case["verdict"] = REPOINTED
    return case


def run(db, previous_release, previous_rows, current_rows, policy):
    """回读每条点开过的问法，在旧版与新版上各执行一次并汇总。"""
    release = {"revision": previous_release["revision"],
               "generation": previous_release["generation"]}
    cases = [classify(query, previous_rows, current_rows, policy, release)
             for query in sampled_queries(db)]
    counts = {}
    for case in cases:
        counts[case["verdict"]] = counts.get(case["verdict"], 0) + 1
    blocking = [case for case in cases if case["verdict"] in BLOCKING_VERDICTS]
    return {"sampled": len(cases), "verdicts": counts,
            "blocking_count": len(blocking), "blocking": blocking,
            "cases": cases, "signature": digest(cases)}

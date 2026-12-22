"""Which branch of a `randomizer` did better.

The first split of a run gives it a random `run_group`. Every later event of the run carries that name in its own column
(`analytics.record`), so a branch and its goals stay connected when the person is forgotten, and nothing in them leads
back to the person. The visit of the randomizer keeps the index of the branch and the version of the flow. Splits from
before this was recorded are not counted.

One start of the flow counts once, in the branch it was sent to first, and only a goal after that split counts.
"""
from __future__ import annotations

import json
import math
import re
import secrets
from statistics import NormalDist
from typing import Any

from . import analytics
from .contacts import ContactError
from .flow_spec import ID_PATTERN, message_postbacks
from .store import Store

MIN_PEOPLE = 50                     # in every branch
MIN_REACHED = 10                    # in all branches together
CONFIDENCE = 0.95
MAX_GOALS = 50
GOAL_TYPES = ("button", "link", "tag", "step", "finish")
_PRESS = re.compile(f"({ID_PATTERN})/({ID_PATTERN})")

_COUNT = """
WITH split AS (
 SELECT run_group, MIN(id) AS id, at, meta FROM events
 WHERE flow_id = :flow AND type = 'node_visited' AND node_id = :node AND run_group IS NOT NULL
  AND instr(meta, '"variant":') GROUP BY run_group
), goal AS (
 SELECT run_group, MAX(id) AS id FROM events
 WHERE flow_id = :flow AND run_group IS NOT NULL AND ({goal}) GROUP BY run_group
)
SELECT json_extract(split.meta, '$.version') AS version, json_extract(split.meta, '$.variant') AS variant,
 COUNT(*), COUNT(CASE WHEN goal.id > split.id THEN 1 END)
FROM split LEFT JOIN goal ON goal.run_group = split.run_group
WHERE split.at >= :since AND split.at < :until GROUP BY 1, 2
"""


def join_group(c: Any, run_id: int) -> None:
    """Give the run its random name, the one its opened links already have if there is one."""
    c.execute("UPDATE flow_runs SET run_group = COALESCE((SELECT run_group FROM tracked_links WHERE run_id = :run "
              "AND run_group IS NOT NULL LIMIT 1), :fresh) WHERE id = :run AND run_group IS NULL",
              {"run": run_id, "fresh": secrets.token_hex(8)})


def record_finish(c: Any, run_id: int, flow_id: str, contact_id: str, *, now: float) -> None:
    analytics.record(c, analytics.SPLIT_FINISHED, at=now, contact_id=contact_id, flow_id=flow_id,
                     meta={"run_id": run_id}, event_key=f"run:{run_id}:finished")


def parse_goal(goal: object) -> tuple[str, list[str]]:
    """`button:<step>/<button>`, `link:<step>/<button>`, `tag:<key>`, `step:<step>` or `finish`.

    Several ids after a comma are one goal: any of them counts.
    """
    if goal == "finish":
        return "finish", []
    kind, _, rest = goal.partition(":") if isinstance(goal, str) else ("", "", "")
    ids = list(dict.fromkeys(rest.split(",")))
    if kind not in GOAL_TYPES[:-1] or not all(ids) or len(ids) > MAX_GOALS:
        raise ContactError("invalid_contact", "goal must be button:<step>/<button>, link:<step>/<button>, tag:<key>, "
                                              "step:<step> or finish")
    if kind in ("button", "link") and not all(_PRESS.fullmatch(item) for item in ids):
        raise ContactError("invalid_contact", f"a {kind} goal needs a step and a button: {kind}:<step>/<button>")
    return kind, ids


def _goal_sql(kind: str, ids: list[str]) -> tuple[str, dict[str, str]]:
    values = {f"g{index}": value for index, value in enumerate(ids)}
    if kind == "finish":
        return "type = 'split_finished'", {}
    if kind == "step":
        return f"type = 'node_visited' AND node_id IN ({', '.join(':' + name for name in values)})", values
    if kind == "tag":
        names = ", ".join(":" + name for name in values)
        return f"type = 'split_tag' AND json_extract(meta, '$.tag') IN ({names})", values
    pairs = [item.split("/") for item in ids]
    values = {f"n{index}": node for index, (node, _) in enumerate(pairs)}
    values |= {f"b{index}": button for index, (_, button) in enumerate(pairs)}
    pressed = " OR ".join(f"(node_id = :n{index} AND button_id = :b{index})" for index in range(len(pairs)))
    return f"type = '{'button_clicked' if kind == 'button' else 'link_clicked'}' AND ({pressed})", values


def _links(node: dict) -> list[str]:
    buttons = [button for block in node.get("blocks", ()) for holder in (block, *block.get("cards", ()))
               for button in holder.get("buttons", ())]
    return [button.get("id") for button in buttons if button.get("type") == "url"]


def _goals(nodes: dict[str, dict], ids: Any) -> set[tuple[str, str]]:
    """Every goal the given steps can bring. A draft may have gaps."""
    found = {("finish", "")}
    for node_id in ids:
        node = nodes[node_id]
        found.add(("step", node_id))
        if node["type"] == "message":
            found |= {("button", f"{node_id}/{button.get('id')}") for _, button in message_postbacks(node)}
            found |= {("link", f"{node_id}/{button}") for button in _links(node)}
        elif node["type"] == "action":
            found |= {("tag", action.get("tag")) for action in node["actions"] if action.get("type") == "add_tag"}
    return found


def _next_steps(node: Any) -> list[str]:
    """Every id under next, else or target, wherever it is inside the step."""
    if isinstance(node, list):
        return [target for item in node for target in _next_steps(item)]
    if not isinstance(node, dict):
        return []
    return [target for key, value in node.items() for target in (
        [value] if key in ("next", "else", "target") and isinstance(value, str) else _next_steps(value))]


def _behind(nodes: dict[str, dict], node_id: str) -> list[str]:
    """The steps a person can meet after this one; the step itself only when a loop leads back."""
    seen: dict[str, None] = {}
    queue = _next_steps(nodes[node_id])
    while queue:
        target = queue.pop()
        if target in nodes and target not in seen:
            seen[target] = None
            queue += _next_steps(nodes[target])
    return sorted(seen)


def _fingerprint(spec: dict, node_id: str, behind: list[str]) -> str:
    """The same for two versions in which people meet the same after the split."""
    steps = {key: {name: value for name, value in spec["nodes"][key].items() if name != "ui"}
             for key in {node_id, *behind}}
    return json.dumps([steps, spec.get("variables")], ensure_ascii=False, sort_keys=True)


def _wilson(reached: int, people: int, z: float) -> tuple[float, float]:
    share = reached / people
    middle = (share + z * z / (2 * people)) / (1 + z * z / people)
    half = z * math.sqrt(share * (1 - share) / people + z * z / (4 * people * people)) / (1 + z * z / people)
    return middle - half, middle + half


def verdict(counts: list[tuple[int, int]]) -> tuple[bool, str]:
    """`(enough, difference)` for (people, reached) of every branch.

    The branch with the highest share is compared with every other one: Newcombe's interval for the difference of two
    proportions, made of two Wilson intervals. The leader was picked by looking at the data, so the 5 % of error is
    divided by the number of all pairs (Bonferroni). `likely` only when the leader is above every other branch.
    """
    if len(counts) < 2 or min(people for people, _ in counts) < MIN_PEOPLE or \
            sum(reached for _, reached in counts) < MIN_REACHED:
        return False, "unclear"
    pairs = len(counts) * (len(counts) - 1) / 2
    z = NormalDist().inv_cdf(1 - (1 - CONFIDENCE) / 2 / pairs)
    first, *others = sorted(counts, key=lambda count: count[1] / count[0], reverse=True)
    share, (low, _) = first[1] / first[0], _wilson(first[1], first[0], z)
    for people, reached in others:
        other, (_, high) = reached / people, _wilson(reached, people, z)
        if share - other - math.hypot(share - low, high - other) <= 0:
            return True, "unclear"
    return True, "likely"


def _result(counts: list[tuple[int, int]], variants: list[dict], known: bool) -> dict[str, Any]:
    def numbers(people: int, reached: int) -> dict[str, Any]:
        return {"people": people, "reached": reached if known else None,
                "share": reached / people if known and people else None}

    enough, difference = verdict(counts) if known else (False, "unclear")
    return {**numbers(sum(people for people, _ in counts), sum(reached for _, reached in counts)),
            "variants": [{"index": index, "weight": variant["weight"], "next": variant["next"],
                          **numbers(*counts[index])} for index, variant in enumerate(variants)],
            "enough": enough, "difference": difference}


def compare(db: Store, flow: dict[str, Any], node_id: str, goal: object, *, since: float,
            until: float) -> dict[str, Any] | None:
    """Results of the branches for runs that came to the split in [since, until); None when there is no such split.

    Versions of the flow share one result while the split and everything behind it are the same. Otherwise each has its
    own: people who saw different texts are never added up. The running version comes first, then the newest.
    """
    start, end = analytics._check_range(since, until)
    kind, ids = parse_goal(goal)
    condition, values = _goal_sql(kind, ids)
    with db.tx() as c:
        rows = c.execute(_COUNT.format(goal=condition),
                         {"flow": flow["id"], "node": node_id, "since": start, "until": end, **values}).fetchall()
        published = c.execute("SELECT version, spec, created_at FROM flow_versions WHERE flow_id = ? ORDER BY version",
                              (flow["id"],)).fetchall()
    specs = [json.loads(row["spec"]) for row in published]
    if not any(spec["nodes"].get(node_id, {}).get("type") == "randomizer" for spec in (*specs, flow["draft"])):
        return None
    wanted = {(kind, item) for item in ids or [""]}
    missing = wanted.difference(*(_goals(spec["nodes"], spec["nodes"]) for spec in (*specs, flow["draft"])))
    if missing:
        raise ContactError("invalid_contact", "the flow has no such goal: "
                           + ", ".join(sorted(f"{kind}:{item}" for kind, item in missing)))

    editions: dict[str, dict[str, Any]] = {}
    for row, spec in zip(published, specs):
        nodes = spec["nodes"]
        if nodes.get(node_id, {}).get("type") != "randomizer":
            continue
        behind = _behind(nodes, node_id)
        edition = editions.setdefault(_fingerprint(spec, node_id, behind), {
            "versions": [], "published_at": row["created_at"], "variants": nodes[node_id]["variants"],
            "known": bool(wanted & _goals(nodes, behind))})
        edition["versions"].append(row["version"])
    counted = {(version, variant): (people, reached) for version, variant, people, reached in rows}
    results = []
    for edition in editions.values():
        counts = []
        for index in range(len(edition["variants"])):
            parts = [counted.get((version, index), (0, 0)) for version in edition["versions"]]
            counts.append((sum(people for people, _ in parts), sum(reached for _, reached in parts)))
        current = flow["active_version"] in edition["versions"]
        if current or any(people for people, _ in counts):
            results.append({"versions": edition["versions"], "published_at": edition["published_at"],
                            "current": current, **_result(counts, edition["variants"], edition["known"])})
    results.sort(key=lambda result: (result["current"], result["versions"][-1]), reverse=True)
    return {"node_id": node_id, "goal": goal, "people": sum(result["people"] for result in results),
            "needed": {"people": MIN_PEOPLE, "reached": MIN_REACHED}, "results": results}

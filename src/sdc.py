"""
The order the SDC points are drawn in on the SDC tab, as each user sets it.
"""


def resolve_order(saved: object, points: list[str]) -> list[str]:
    """The saved order, without names that are no longer SDC points, then the
    points it doesn't have yet, in their default order"""
    kept = list(dict.fromkeys(name for name in saved if name in points)) if isinstance(saved, list) else []
    return kept + [name for name in points if name not in kept]


def reordered(order: list[str], name: str, gap: int) -> list[str]:
    """The order with `name` moved to the gap before position `gap` (0 = first,
    len(order) = last), positions counted with `name` still in its place"""
    if gap > order.index(name):
        gap -= 1
    rest = [n for n in order if n != name]
    rest.insert(gap, name)
    return rest

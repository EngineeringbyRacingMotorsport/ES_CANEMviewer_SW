"""
Checks the order of the SDC points: what a saved order keeps, and moving a point.

Run from the project root: python -m tests.test_sdc
"""

from src.sdc import reordered, resolve_order

POINTS = ["A", "B", "C", "D"]


def test_resolve_order() -> None:
    assert resolve_order(None, POINTS) == POINTS
    assert resolve_order("not a list", POINTS) == POINTS
    # unknown names go, duplicates go, missing points come at the end
    assert resolve_order(["C", "gone", "A", "C"], POINTS) == ["C", "A", "B", "D"]


def test_reordered() -> None:
    assert reordered(POINTS, "A", 0) == POINTS
    assert reordered(POINTS, "A", 1) == POINTS  # dropped right after itself: stays
    assert reordered(POINTS, "A", 3) == ["B", "C", "A", "D"]
    assert reordered(POINTS, "A", 4) == ["B", "C", "D", "A"]
    assert reordered(POINTS, "D", 0) == ["D", "A", "B", "C"]
    assert reordered(POINTS, "C", 1) == ["A", "C", "B", "D"]


if __name__ == "__main__":
    test_resolve_order()
    test_reordered()
    print("OK")

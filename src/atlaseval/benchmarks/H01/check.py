from random import Random
from windows import merge_windows


def rejects_invalid():
    try:
        merge_windows([(2, 9), (6, 4)])
    except ValueError:
        return True
    return False


def components(items):
    # Independent oracle: connected components under strict intersection.
    todo = {(a, b) for a, b in items if a < b}
    result = []
    while todo:
        component = {todo.pop()}
        while more := {(a, b) for a, b in todo if any(a < y and x < b for x, y in component)}:
            component.update(more)
            todo.difference_update(more)
        result.append((min(x for x, _ in component), max(y for _, y in component)))
    return sorted(result)


def generated():
    rng = Random(8101)
    for _ in range(35):
        items = [(start, start + rng.randrange(7)) for start in rng.choices(range(-12, 13), k=8)]
        if merge_windows(items.copy()) != components(items):
            return False
    return True


original = [(8, 10), (1, 5)]
copy = original.copy()
res = merge_windows(copy)
checks = {
    "ordering": res == [(1, 5), (8, 10)] and merge_windows([]) == [],
    "overlap": merge_windows([(6, 8), (-1, 7), (2, 3), (2, 3)]) == [(-1, 8)],
    "touching": merge_windows([(3, 5), (1, 3), (4, 4)]) == [(1, 3), (3, 5)],
    "invalid": rejects_invalid(),
    "immutable": copy == original,
    "generated": generated(),
}

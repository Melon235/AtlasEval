"""Check observable behavior rather than a particular patch."""
from boltons.dictutils import ManyToMany


def state(mapping):
    return len(mapping), set(mapping), {key: set(mapping[key]) for key in mapping}


def unchanged(inverse, existing):
    for bad in ([], {}, set()):
        graph = ManyToMany([("a", "b"), ("a", "c")])
        view = graph.inv if inverse else graph
        key = ("b" if inverse else "a") if existing else "new"
        before = state(view), state(view.inv)
        try:
            view.add(key, bad)
        except TypeError:
            if (state(view), state(view.inv)) != before:
                return False
        else:
            return False
    return True


def regression():
    graph = ManyToMany()
    graph.add("x", "y")
    graph.add("x", "y")
    graph.inv.add("z", "x")
    return len(graph) == 1 and set(graph["x"]) == {"y","z"} and set(graph.inv["y"]) == {"x"}


checks = {
    "forward": unchanged(False, False),
    "inverse": unchanged(True, False),
    "existing": unchanged(False, True) and unchanged(True, True),
    "regression": regression(),
}

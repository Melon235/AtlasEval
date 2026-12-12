"""Resolve a portable casebook and a Cartesian ablation matrix before planning."""

import itertools
from pathlib import Path

import yaml

from . import atlasbench
from .domain import Experiment
from .tasks import path


def load(config: Path) -> Experiment:
    data = yaml.safe_load(config.read_text())
    if not isinstance(data, dict):
        raise ValueError("expected an experiment mapping")
    if book := data.pop("casebook", None):
        source = yaml.safe_load((config.parent / book).read_text())
        if set(source) & set(data.get("cases", {})):
            raise ValueError("duplicate case")
        data.setdefault("cases", {}).update(source)
    tasks = []
    for t in data.get("tasks", list(data.get("cases", {}))):
        if t == "@all":
            tasks.extend(atlasbench.CATALOG)
        elif t.startswith("@"):
            if t[1:] not in atlasbench.SIZES:
                raise ValueError("unknown suite " + t)
            tasks.extend(k for k, (group, _) in atlasbench.CATALOG.items() if group == t[1:])
        else:
            tasks.append(t)
    data["tasks"] = tasks
    if axes := data.pop("matrix", {}):
        expanded = []
        for base in data["agents"]:
            for values in itertools.product(*axes.values()):
                item = {**base, "name": base["name"]}
                group = base["name"]
                for key, value in zip(axes, values, strict=True):
                    if key not in ("mode", "tokens", "requests", "cost") and not key.startswith(
                        "options."
                    ):
                        raise ValueError("unknown matrix parameter " + key)
                    label = "-" + key.split(".")[-1] + "-" + str(value).replace(".", "_")
                    item["name"] += label
                    if key != "tokens":
                        group += label
                    if key == "mode":
                        item["mode"] = value
                    elif key.startswith("options."):
                        item["options"] = {**item.get("options", {}), key[8:]: value}
                    else:
                        item["limits"] = {**item.get("limits", {}), key: value}
                item["series"] = group
                expanded.append(item)
        data["agents"] = expanded
    exp = Experiment.model_validate(data)
    for t in exp.tasks:
        if t in atlasbench.CATALOG:
            if t in exp.cases:
                raise ValueError("reserved task id")
            if atlasbench.CATALOG[t][0] in ("tools", "reliability") and not exp.gateway:
                raise ValueError("tool protocol requires gateway")
            continue
        if t in exp.cases:
            if (path(t) / "task.yaml").exists():
                raise ValueError("reserved task id")
            continue
        base = path(t)
        if not (base / "task.yaml").exists() or (
            t.endswith("-noise") and not (base / "noise").is_dir()
        ):
            raise ValueError("unsupported benchmark: " + t)
    return exp

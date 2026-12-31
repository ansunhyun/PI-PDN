"""Saved cutout checks adapted from RC46 board_cut for PDN case nets."""
import math


def inventory(edb, signals):
    copper = {net: {"area": 0.0, "voids": 0} for net in signals}
    for primitive in edb.modeler.primitives:
        if primitive.is_void or primitive.net_name not in copper:
            continue
        row = copper[primitive.net_name]
        row["area"] += float(primitive.area())
        row["voids"] += len(primitive.voids)
    return {
        "stackup": [[name, str(layer.material), float(layer.thickness)]
                    for name, layer in edb.stackup.layers.items()],
        "copper": copper,
    }


def verify(before, after, actual_nets, signals, ground):
    if before["stackup"] != after["stackup"]:
        raise ValueError("Cutout changed physical stackup")
    allowed = set(signals) | {ground}
    actual = set(actual_nets)
    if not allowed.issubset(actual) or actual - allowed:
        raise ValueError("Cutout nets differ from case signals and ground")
    for net in signals:
        a, b = before["copper"][net], after["copper"][net]
        if a["area"] <= 0 or not math.isclose(a["area"], b["area"], rel_tol=1e-6, abs_tol=1e-12):
            raise ValueError(f"Cutout changed signal copper area: {net}")
        if a["voids"] != b["voids"]:
            raise ValueError(f"Cutout changed signal voids: {net}")

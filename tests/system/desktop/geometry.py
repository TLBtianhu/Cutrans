"""Use the public NanoUI target geometry to exercise the actual pointer path."""
import math


def surface(targets, key):
    item = targets[key]
    assert item["enabled"] and (item["role"], item["action"]) == ("image", "editSurface"), item
    assert math.isfinite(item["deviceScale"]) and item["deviceScale"] > 0, item
    # In the default layouts all editor controls, including promotion to
    # the main stage, must be outside the drawing area.
    assert item["available"] and item["occludedPixels"] == [], item
    full, visible = item["pixels"], item["visiblePixels"]
    for start, size in (("x", "w"), ("y", "h")):
        assert visible[size] > 0 and visible[start] >= full[start], item
        assert visible[start] + visible[size] <= full[start] + full[size], item
    return item


def point(item, u, v):
    """Convert fractions of the complete image to window points after testing visibility."""
    full = item["pixels"]
    x, y = full["x"] + u * full["w"], full["y"] + v * full["h"]
    return checked_point(item, x, y)


def plot_point(item, fraction):
    """Click the reported linear plot, including any inset endpoints."""
    p = item["plot"]
    assert item["available"] and p["mapping"] == "linear" and p["w"] > 0 and p["h"] > 0, item
    scale = item["deviceScale"]
    return checked_point(item, (p["x"] + fraction * p["w"]) * scale, (p["y"] + p["h"] / 2) * scale)


def checked_point(item, x, y):
    def contains(box):
        return box["x"] <= x < box["x"] + box["w"] and box["y"] <= y < box["y"] + box["h"]

    assert contains(item["visiblePixels"]), (x, y, item)
    assert not any(contains(box) for box in item["occludedPixels"]), (x, y, item)
    scale = item["deviceScale"]
    return f"{x / scale},{y / scale}"

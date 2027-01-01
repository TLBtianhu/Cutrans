def marker(rows, key):
    return next(row for row in rows if row["$id"] == key)


def model_position(row, request, detail=False):
    scale = request["scale"]
    w, h = request["width"], request["height"]
    pad = min(16 * scale, min(w, h)/8)
    def axis(value, extent):
        return pad + ((value-.25)*2 if detail else value) * (extent - 2*pad)
    return (axis(row["x"], w), axis(row["y"], h))


def check_move(old, new, key, delta, request, detail=False, tol=1e-6):
    assert len(old) == len(new)
    for previous, actual in zip(old, new):
        if previous["$id"] != key:
            assert previous == actual
            continue
        assert previous["$id"] == actual["$id"] and previous["name"] == actual["name"]
        a, b = (model_position(row, request, detail) for row in (previous, actual))
        assert all(abs((y-x)-d) <= tol for x, y, d in zip(a, b, delta)), (a, b, delta, tol)


def independent(c, s, i, editor):
    left = dict(space=s, observer="crew", viewId="whole")
    right = dict(space=s, observer="crew", viewId="center")
    c.call("view.create", **left, id=i)
    c.call("view.create", **right, id=i)
    c.call("view", **left, id=i, editor=editor)
    c.call("view", **right, id=i, editor=editor, settings=dict(mark="cape", detail=True))
    def read(key, preview=False):
        return c.call("observe", **key, id=i, preview=preview)["value"]
    def settings(key):
        return c.call("state", **key)["view"]["settings"]
    def revision():
        return c.call("env.status", space=s)["revision"]

    rev = revision()
    baseline = read(left)
    assert baseline == read(right)
    reports = []
    for key, request, detail in [(left, dict(width=320, height=176, scale=1), False),
                                 (right, dict(width=970, height=484, scale=2), True)]:
        old = settings(key)
        assert old == dict(mark="cape" if detail else "", detail=detail)
        w, h = request["width"], request["height"]
        # Test delivered thumbnails with a real crop, not just the full viewport.
        crop = dict(x=w//10, y=h//10, width=w*8//10, height=h*8//10)
        delivery = dict(crop=crop, maxWidth=crop["width"]//2, encoding="rgba")
        x, y = model_position(marker(baseline, "buoy"), request, detail)
        def preview(appearance):
            return c.call("observe", **key, id=i, editor=editor, request=request,
                          appearance=appearance, delivery=delivery)
        def point(frame, x, y):
            p = c.call("frame.point", space=s, frame=frame["frame"],
                       x=int((x-crop["x"])/2), y=int((y-crop["y"])/2))
            assert p["observation"] == frame["observation"]
            return dict(x=p["x"], y=p["y"])

        a, b = preview("light"), preview("dark")
        assert a["rgba"] != b["rgba"] and read(left) == baseline and read(right) == baseline
        for phase in ("cancel", "up"):
            frame = preview("dark" if detail else "light")
            stroke = dict(key, observation=frame["observation"])
            start, end = point(frame, x+2, y), point(frame, x+32, y+18)
            assert abs(start["x"]-x) < 4 and abs(start["y"]-y) < 2
            c.call("pointer", **stroke, phase="down", **start)
            draft = c.call("pointer", **stroke, phase="drag", includeValues=True, **end)
            moved = draft["values"]["marks"]
            check_move(baseline, moved, "buoy", (30, 18), request, detail)
            assert read(key, True) == moved and read(left) == read(right) == baseline
            assert revision() == rev
            if phase == "cancel":
                assert c.call("pointer", **stroke, phase="cancel")["cancelled"]
                assert settings(key) == old and read(key, True) == baseline and revision() == rev
                continue
            rev += 1
            committed = c.call("pointer", **stroke, phase="up", **end)
            assert committed["revision"] == rev and read(left) == read(right) == moved
            assert settings(key) == dict(mark="buoy", detail=detail)
            reports.append(dict(request=request, detail=detail, crop=crop, fromPixel=start,
                                toPixel=end, moved=marker(moved, "buoy"), revision=rev))
            c.call("undo", space=s)
            rev += 1
            assert read(left) == read(right) == baseline and revision() == rev
    # A click without motion updates only the shared view. The second
    # viewport must keep its previous selection and magnification.
    selection = c.call("observe", **left, id=i, editor=editor, request=request,
                       delivery={"encoding": "none"})
    sx, sy = model_position(marker(baseline, "pier"), request)
    for phase in ("down", "up"):
        c.call("pointer", **left, observation=selection["observation"], phase=phase, x=sx+5, y=sy)
    assert revision() == rev and read(left) == read(right) == baseline
    assert settings(left) == dict(mark="pier", detail=False)
    assert settings(right) == dict(mark="buoy", detail=True)
    return reports


def replay(c, editor, baseline, route, target, request, detail, dx, dy):
    """Repeat the same gesture on a fresh in-memory copy via MCP."""
    space = c.call("blank")["space"]
    i = c.call("create", space=space, plugin="ink.route", values={"marks": baseline})["id"]
    c.call("view", space=space, id=i, editor=editor, settings=dict(detail=detail))
    img = c.call("observe", space=space, id=i, editor=editor, request=request, delivery=dict(encoding="none"))
    x, y = model_position(marker(baseline, target), request, detail)
    stroke = dict(space=space, observation=img["observation"])
    c.call("pointer", **stroke, phase="down", x=x, y=y)
    for phase in ("drag", "up"):
        c.call("pointer", **stroke, phase=phase, x=x+dx*request["scale"], y=y+dy*request["scale"])
    settings = c.call("state", space=space)["view"]["settings"]
    assert settings == dict(mark=target, detail=detail)
    result = c.call("observe", space=space, id=i)["value"]
    check_move(route, result, target, (0, 0), request, detail, tol=.25)
    return dict(mark=marker(result, target), settings=settings)

"""Read documented NanoUI PNG snapshots through macOS ImageIO. No image changes."""
from ctypes import CDLL, c_size_t as size, c_void_p as ref, c_char_p, string_at


def routine(lib, name, ret, *args):
    fn = getattr(lib, name)
    fn.restype = ret
    fn.argtypes = args
    return fn


def framework(name):
    return CDLL(f"/System/Library/Frameworks/{name}.framework/{name}")


def pixels(path):
    cf, io, cg = map(framework, ["CoreFoundation", "ImageIO", "CoreGraphics"])
    release = routine(cf, "CFRelease", None, ref)
    data = path.read_bytes()
    raw = routine(cf, "CFDataCreate", ref, ref, c_char_p, size)(None, data, len(data))
    src = routine(io, "CGImageSourceCreateWithData", ref, ref, ref)(raw, None)
    img = routine(io, "CGImageSourceCreateImageAtIndex", ref, ref, size, ref)(src, 0, None)
    assert img
    try:
        w = routine(cg, "CGImageGetWidth", size, ref)(img)
        h = routine(cg, "CGImageGetHeight", size, ref)(img)
        stride = routine(cg, "CGImageGetBytesPerRow", size, ref)(img)
        assert routine(cg, "CGImageGetBitsPerPixel", size, ref)(img) == 32
        provider = routine(cg, "CGImageGetDataProvider", ref, ref)(img)
        buf = routine(cg, "CGDataProviderCopyData", ref, ref)(provider)
        try:
            addr = routine(cf, "CFDataGetBytePtr", ref, ref)(buf)
            return [string_at(addr+y*stride, 4*w) for y in range(h)]
        finally:
            release(buf)
    finally:
        for r in (img, src, raw):
            release(r)


def stage_bounds(rows):
    # The editor is opaque. Find long runs of the neutral grey backdrop,
    # then their interior hole. Coordinates are half-open image pixels.
    grey = b"\x80\x80\x80\xff"
    band = grey * 12
    lines = []
    for y, row in enumerate(rows):
        left = row.find(band)
        if left >= 0:
            right = row.rfind(band)+len(band)
            if right - left > 4 * 90:
                lines.append((y, left//4, right//4))
    assert lines
    y0, y1 = lines[0][0], lines[-1][0] + 1
    x0 = min(q[1] for q in lines)
    x1 = max(q[2] for q in lines)
    interiors = []
    for y in range(y0, y1):
        row = rows[y][x0*4:x1*4]
        if row == grey * (x1-x0):
            continue
        l, r = 0, x1-x0
        while row[l*4:l*4+4] == grey:
            l += 1
        while row[r*4-4:r*4] == grey:
            r -= 1
        interiors.append((y, x0+l, x0+r))
    assert interiors
    l = min(q[1] for q in interiors)
    r = max(q[2] for q in interiors)
    t = interiors[0][0]
    b = interiors[-1][0]+1
    return (dict(x=x0, y=y0, width=x1-x0, height=y1-y0),
            dict(x=l, y=t, width=r-l, height=b-t))


def marker_matches(rows, pixel, dark, selected=False):
    color = ("ffb74d" if dark else "8e4200") if selected else ("46bfae" if dark else "087666")
    x, y = map(round, pixel)
    return rows[y][4*x:4*x+4].hex() == color + "ff"


def embedded_bounds(rows, rect, k, dark):
    # In the inspector the backdrop uses a panel colour. Use the editor's
    # opaque lane fill to locate its bounds inside the documented target.
    lane = bytes.fromhex("1b2533ff" if dark else "fdfefeff")
    x0 = round(rect["x"]*k)
    y0 = round(rect["y"]*k)
    x1 = x0 + round(rect["w"]*k)
    y1 = y0 + round(rect["h"]*k)
    bounds = []
    for y in range(y0, y1):
        row = rows[y][4*x0:4*x1]
        left, right = row.find(lane), row.rfind(lane)
        if left >= 0 and right-left > 4*90:
            bounds.append((y, x0+left//4, x0+right//4+1))
    l = min(b[1] for b in bounds)
    r = max(b[2] for b in bounds)
    t = bounds[0][0]
    b = bounds[-1][0]+1
    return dict(x=l, y=t, width=r-l, height=b-t)

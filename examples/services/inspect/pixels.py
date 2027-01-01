"""Read a signed desktop screenshot with macOS CoreGraphics."""
import ctypes as ct
import math

def screenshot(path):
    cg = ct.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cf = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ptr, count = ct.c_void_p, ct.c_size_t
    def fn(dll, name, result, *args):
        f = getattr(dll, name)
        f.restype, f.argtypes = result, args
        return f

    provider = fn(cg, "CGDataProviderCreateWithFilename", ptr, ct.c_char_p)(bytes(path))
    assert provider
    image = fn(cg, "CGImageCreateWithPNGDataProvider", ptr, ptr, ptr, ct.c_bool, ct.c_int)(
        provider, None, False, 0)
    assert image
    try:
        width, height, row, bits = (fn(cg,"CGImageGet"+k,count,ptr)(image)
                                    for k in ("Width","Height","BytesPerRow","BitsPerPixel"))
        assert bits in (24,32)
        source = fn(cg,"CGImageGetDataProvider", ptr, ptr)(image)
        data = fn(cg,"CGDataProviderCopyData", ptr, ptr)(source)
        assert data
        try:
            buf = ct.string_at(fn(cf, "CFDataGetBytePtr", ptr, ptr)(data), row*height)
        finally:
            fn(cf,"CFRelease", None, ptr)(data)
    finally:
        fn(cg,"CGImageRelease",None,ptr)(image)
        fn(cg,"CGDataProviderRelease",None,ptr)(provider)
    bpp = bits // 8
    return width, height, lambda x,y: tuple(buf[y*row+x*bpp:y*row+x*bpp+3])


def dial_box(path, container=(234,212,390,386)):
    w,h,pixel = screenshot(path)
    scale = w // 1000
    assert scale * 680 == h and scale*1000 == w
    xs,ys=set(), set()
    left,top,width,height = container
    for y in range(math.floor(top*scale), math.ceil((top+height)*scale)):
        for x in range(math.floor(left*scale), math.ceil((left+width)*scale)):
            if pixel(x,y) in {(22,188,153),(33,42,58)}:
                xs.add(x)
                ys.add(y)
    return [min(xs)/scale,min(ys)/scale,(max(xs)+1)/scale,(max(ys)+1)/scale], scale

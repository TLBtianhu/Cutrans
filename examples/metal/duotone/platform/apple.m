#import "../../Pipeline.h"

static NSString *const tone =
    @"#include <metal_stdlib>\nusing namespace metal;\n"
    "kernel void paint(texture2d<uint, access::write> dst [[texture(0)]],"
    "                 texture2d<uint, access::read> src [[texture(1)]],"
    "                 constant uint &amount [[buffer(0)]], uint2 p [[thread_position_in_grid]]) {"
    "  uint4 rgba = src.read(p);"
    "  dst.write((rgba * (100u-amount) + rgba.bgra * amount + 50u)/100u, p);"
    "}";

CTV atelierTone(CT *c, CTV input, uint32_t strength) {
    @autoreleasepool {
        return renderPass(c, tone, input, strength);
    }
}

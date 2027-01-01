#import "../../Pipeline.h"

static NSString *const sky =
    @"#include <metal_stdlib>\nusing namespace metal;\n"
    "kernel void paint(texture2d<uint, access::write> dst [[texture(0)]],"
    "                 constant uint &sun [[buffer(0)]], uint2 p [[thread_position_in_grid]]) {"
    "  int x = int(p.x*960u/dst.get_width()), y = int(p.y*540u/dst.get_height());"
    "  int u = x - int(960u*sun/100u), v = y-238;"
    "  uint dx = min(109u, abs(int(p.x) - int(dst.get_width()*sun/100u))*540u/dst.get_height());"
    "  int3 rgb = int3(42,42,97) + int3(198,83,21)*min(y,300)/300;"
    "  if (dx*dx+uint(v*v) < 108u*108u) rgb = int3(255,232,164);"
    "  int ridge = min(165+int(abs(x-127))*3/5, 223+int(abs(x-811))/3);"
    "  if (y >= ridge) rgb = int3(140,63,105);"
    "  if (y >= min(225+x/3,235+(960-x)/4)) rgb = int3(70,42,84);"
    "  if (y >= 330) {"
    "    rgb = int3(193,89,114)-int3(164,55,48)*(y-330)/210;"
    "    int row = y/6;"
    "    if (y%6<3 && int(abs(u+((row*67)%71)-35)) < 96-(y-330)/3)"
    "      rgb = int3(254,185,112);"
    "  }"
    "  if (y >= min(337+x/2,355+(960-x)/2)) rgb = int3(25,25,56);"
    "  dst.write(uint4(uint3(rgb),255u),p);"
    "}";

CTV atelierSky(CT *c, uint32_t sun) {
    @autoreleasepool {
        return renderPass(c, sky, NULL, sun);
    }
}

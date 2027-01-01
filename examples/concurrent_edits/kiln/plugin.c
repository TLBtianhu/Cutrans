#include "Cutrans.h"
#include <unistd.h>

CTV ct_render(CT *c, CTV plan) {
    return plan;
}

CTV ct_validate(CT *c, CTV plan) {
    int peak = (int)c->number(c->get(plan,"peak"));
    int limit = (int)c->number(c->get(plan,"limit"));
    // Test instrumentation only. The runner timestamps stderr externally.
    if (peak >= 1280 && peak <= 1282) {
        char marker[] = "kiln 0 begin\n";
        marker[5] = '0' + peak - 1280;
        (void)write(2,marker,sizeof(marker)-1);
        for (int i=0; i<10; ++i) usleep(500000);
        memcpy(marker+7,"end\n",4);
        (void)write(2,marker,11);
    }
    return peak > limit ? c->str(c,"目标温度超过窑具耐温") : NULL;
}

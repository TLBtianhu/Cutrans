// Cancel only this hidden test window's own export sheet. Never confirm a
// default destination. The path-entry test separately checks the written files.
#import <AppKit/AppKit.h>
#include <dispatch/dispatch.h>

static dispatch_source_t timer;
static void tick(void *context) {
    (void)context;
    @autoreleasepool {
        for (NSWindow *owner in NSApp.windows) {
            NSWindow *window = owner.attachedSheet;
            if (![window isKindOfClass:[NSSavePanel class]]) continue;
            NSSavePanel *sheet = (NSSavePanel *)window;
            if (![sheet.prompt isEqualToString:@"导出"]) continue;
            dispatch_source_cancel(timer);
            [sheet cancel:nil];
            return;
        }
    }
}

__attribute__((constructor)) static void begin(void) {
    timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    dispatch_source_set_timer(timer, DISPATCH_TIME_NOW, 20000000, 1000000);
    dispatch_source_set_event_handler_f(timer, tick);
    dispatch_resume(timer);
}

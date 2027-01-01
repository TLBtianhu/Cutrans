// Test-only AppKit driver. Operates inside the temporary hidden Cutrans
// process, exclusively on its attached rename sheet. No event synthesis.
#import <AppKit/AppKit.h>
#include <dispatch/dispatch.h>
#include <sys/socket.h>
#include <unistd.h>

static int channel;
static dispatch_source_t timer;
static BOOL announced;

static void fields(NSView *view, NSTextField **text, NSButton **ok) {
    if ([view isKindOfClass:[NSTextField class]] && [(NSTextField *)view isEditable]) {
        *text = (NSTextField *)view;
    }
    if ([view isKindOfClass:[NSButton class]] && [[(NSButton *)view title] isEqualToString:@"确定"]) {
        *ok = (NSButton *)view;
    }
    for (NSView *sub in view.subviews) fields(sub, text, ok);
}

static void tick(void *unused) {
    (void)unused;
    @autoreleasepool {
        for (NSWindow *owner in NSApp.windows) {
            NSWindow *window = owner.attachedSheet;
            if (!window) continue;
            NSTextField *text = nil;
            NSButton *ok = nil;
            fields(window.contentView, &text, &ok);
            if (!text || !ok) continue;
            if (!announced) {
                announced = YES;
                if (write(channel, "open\n", 5) != 5) dispatch_source_cancel(timer);
            }
            char action = 0;
            if (recv(channel, &action, 1, MSG_DONTWAIT) != 1) return;
            if (action != 'a') abort();
            dispatch_source_cancel(timer);
            [window makeFirstResponder:nil];
            text.stringValue = @"来自窗口";
            [ok performClick:nil];
            return;
        }
    }
}

__attribute__((constructor)) static void begin(void) {
    const char *fd = getenv("CUTRANS_TEST_SHEET_FD");
    if (!fd) return;
    channel = atoi(fd);
    if (channel < 3) abort();
    timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    dispatch_source_set_timer(timer, DISPATCH_TIME_NOW, 20000000, 1000000);
    dispatch_source_set_event_handler_f(timer, tick);
    dispatch_resume(timer);
}

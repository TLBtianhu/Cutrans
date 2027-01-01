// Test-only helper for the macOS desktop. The test launcher passes one end of
// a socketpair to this process only. Nothing is installed in the app bundle.
#include <dispatch/dispatch.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

static int channel;
static dispatch_source_t requests;

static void block_main(void *unused) {
    (void)unused;
    char command;
    if (read(channel, &command, 1) != 1) {
        dispatch_source_cancel(requests);
        return;
    }
    const int ms = command == 'a' ? 500 : command == 'b' ? 2000 : command == 'c' ? 5000 : 0;
    uint64_t tid = 0;
    if (!ms || !pthread_main_np() || pthread_threadid_np(NULL, &tid)) abort();
    // Acknowledge *on the main queue*, so the parent can issue an MCP read
    // during the stall and compare real device counters on either side.
    dprintf(channel, "{\"main_thread\":%llu,\"requested_ms\":%d}\n", (unsigned long long)tid, ms);
    struct timespec delay = {.tv_sec = ms / 1000, .tv_nsec = (ms % 1000) * 1000000L};
    const uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    while (nanosleep(&delay, &delay)) {
        if (errno != EINTR) abort();
    }
    const uint64_t end = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    dprintf(channel, "{\"start_ns\":%llu,\"elapsed_ns\":%llu}\n",
            (unsigned long long)start, (unsigned long long)(end - start));
}

__attribute__((constructor)) static void start_probe(void) {
    const char *fd = getenv("CUTRANS_TEST_STALL_FD");
    if (!fd) return;
    channel = atoi(fd);
    if (channel < 3) abort();
    requests = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, channel, 0, dispatch_get_main_queue());
    if (!requests) abort();
    dispatch_source_set_event_handler_f(requests, block_main);
    dispatch_resume(requests);
}

#pragma once
#ifdef __cplusplus
extern "C" {
#endif

typedef struct { int dest, pre; double scale; } CTRouteSend;
typedef struct { int target, ns; const CTRouteSend *send; } CTRoute;

// Slots: 0 main, 1..count groups. target=-1 suppresses the direct signal.
int ct_route_valid(const CTRoute *route, int count);

// Validate and sort groups[1..count]. sidechain[i]=0 disables the detector.
// Returns 1 and writes count slots to order[0..count-1], or 0 on error or cycle.
int ct_route_order(const CTRoute *groups, const int *sidechain, int count, int *order);

// Fast paths require a validated route. Bus layout: (count+1) x channels.
// The caller supplies a 0-based channel and the two samples at that channel.
void ct_route_add(const CTRoute *route, double *bus, int channels, int ch, double pre, double post);

// Reverse pass. weights[0..count] are downstream gains at each bus input.
double ct_route_weight(const CTRoute *route, const double *weights, double gain);

#ifdef __cplusplus
}
#endif

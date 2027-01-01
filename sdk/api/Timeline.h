// Cutrans 0.46 · The editor's visible time interval, in seconds.
#pragma once
#include "Canvas.h"
#include "media/Location.h"

typedef struct { double first, span; } CTTimeRange;

// Keep the chosen view for empty selections or intervals below float resolution.
static inline CTTimeRange ct_time_fit(CTTimeRange view,double first,double until) {
    double span=until-first;
    if (!(isfinite(first) && isfinite(span) && span>0 && first+span>first && isfinite(first+span))) return view;
    return (CTTimeRange){first,span};
}

// Anchor the page sequence at the supplied origin, including fractional starts.
// Follow only in response to transport motion, never in a painter or mid-drag.
static inline CTTimeRange ct_time_page(CTTimeRange view,double t) {
    if (view.span>0 && isfinite(view.span) && isfinite(t) && (t<view.first || t>=view.first+view.span)) {
        double first=view.first+floor((t-view.first)/view.span)*view.span;
        if (t<first) first-=view.span;
        else if (t>=first+view.span) first+=view.span;
        if (first<=t && t<first+view.span && isfinite(first+view.span)) view.first=first;
    }
    return view;
}

// Hold an arbitrary time under the same point while changing the visible span.
static inline CTTimeRange ct_time_zoom(CTTimeRange view,double anchor,double span) {
    if (!(view.span>0 && isfinite(view.span) && span>0 && isfinite(span))) return view;
    double first=view.first+(anchor-view.first)*(1-span/view.span);
    if (!(isfinite(first) && first+span>first && isfinite(first+span))) return view;
    return (CTTimeRange){first,span};
}

static inline CTTimeRange ct_time_pan(CTTimeRange view,double dt) {
    double first=view.first+dt;
    if (isfinite(first) && isfinite(first+view.span) && first+view.span>first) view.first=first;
    return view;
}

// Use the same axis for the marks, cursor and pointer. Coordinates are points.
static inline CTAxis ct_time_axis(CTTimeRange view,CTRect plot) {
    return (CTAxis){view.first,view.first+view.span,plot.x,plot.x+plot.w,0};
}

#import "Apple.h"
#import "Frontend.h"
#import <AppKit/AppKit.h>

@interface TidalSurface87 : NSView
@end

@implementation TidalSurface87
- (BOOL)isOpaque {return YES;}
- (void)drawRect:(NSRect)rect {
    [self.window.backgroundColor setFill];
    NSRectFill(rect);
}
@end

// This process owns its window. It borrows only the ordered byte stream from Cutrans.
@interface TidalShell87 : NSObject <NSWindowDelegate> {
    const CTEndpoint *link;
    NSDictionary *item, *view, *values, *schema;
    NSNumber *revision;
    NSWindow *window;
    NSImageView *image;
    NSTextField *status, *counter, *heading, *labels[2], *titles[2];
    NSScrollView *projection;
    NSSlider *sliders[2];
    NSButton *apply, *refresh;
    NSOperationQueue *worker;
    NSOperation *pending;
    NSDictionary *reply;
    NSArray<NSString *> *paths;
    BOOL closed, broken, needsReload;
    NSString *probe;
    NSUInteger command;
    NSDictionary *active;
}
- (NSString *)run:(const CTEndpoint *)endpoint args:(NSArray *)args;
@end

@implementation TidalShell87
// This method and all operations using the connection run on one serial worker.
- (NSDictionary *)call:(NSString *)name args:(NSDictionary *)args {
    if (broken) return @{@"err":@"Disconnected"};
    NSData *wire=[NSJSONSerialization dataWithJSONObject:@{@"op":name,@"args":args} options:0 error:NULL];
    NSString *msg=[[NSString alloc] initWithData:wire encoding:NSUTF8StringEncoding];
    char *answer=ct_exchange(link,msg.UTF8String);
    if (!answer) {
        broken=YES;
        return @{@"err":@"Disconnected"};
    }
    NSData *line=[NSData dataWithBytesNoCopy:answer length:strlen(answer) freeWhenDone:YES];
    id result=[NSJSONSerialization JSONObjectWithData:line options:0 error:NULL];
    if (![result isKindOfClass:NSDictionary.class]) return @{@"err":@"Invalid reply"};
    return result;
}
- (NSDictionary *)describe {
    NSDictionary *state=[self call:@"state" args:@{@"space":item[@"space"]}];
    if (state[@"err"]) return state;
    NSDictionary *comp=state[@"comps"][[item[@"id"] stringValue]];
    if (!comp) return @{@"err":@"合成不存在"};
    NSDictionary *found=[self call:@"discover" args:@{@"space":item[@"space"],@"plugin":comp[@"plugin"]}];
    if (found[@"err"]) return found;
    NSDictionary *fields=[found[@"plugins"] firstObject][@"schema"][@"fields"];
    NSMutableArray *controls=[NSMutableArray array];
    for (NSString *name in [fields.allKeys sortedArrayUsingSelector:@selector(compare:)]) {
        NSDictionary *f=fields[name];
        if (([f[@"type"] isEqual:@"number"] || [f[@"type"] isEqual:@"integer"]) &&
            f[@"min"] && f[@"max"] && [f[@"min"] doubleValue]<[f[@"max"] doubleValue])
            [controls addObject:name];
        if (controls.count==2) break;
    }
    if (!controls.count) return @{@"err":@"没有可调的有界数值"};
    return @{@"fields":fields,@"paths":controls,@"title":comp[@"title"]?:comp[@"plugin"]};
}
- (NSDictionary *)request:(NSArray *)patches base:(NSNumber *)base preview:(BOOL)preview {
    NSDictionary *description=base ? @{} : [self describe];
    if (description[@"err"]) return description;
    NSDictionary *attached;
    if (!base) {
        NSMutableDictionary *args=[view mutableCopy];
        args[@"id"]=item[@"id"];
        attached=[self call:@"view.create" args:args];
        if ([attached[@"err"] isEqual:@"ViewExists"]) attached=[self call:@"view.attach" args:view];
    } else attached=[self call:@"view.attach" args:view];
    if (attached[@"err"]) return attached;
    if (![attached[@"id"] isEqual:item[@"id"]]) return @{@"err":@"视图已切到另一合成"};
    NSMutableDictionary *edit=[item mutableCopy];
    if (patches.count) {
        edit[@"revision"]=base;
        edit[@"patches"]=patches;
        if (!preview) {
            NSDictionary *commit=[self call:@"patch" args:edit];
            if (commit[@"err"]) return commit;
        }
    }
    NSDictionary *read=preview ? @{} : [self call:@"read" args:item];
    if (read[@"err"]) return read;
    NSMutableDictionary *observe=preview ? edit : [item mutableCopy];
    if (!preview) [observe addEntriesFromDictionary:view];
    observe[@"revision"]=preview ? base : read[@"revision"];
    observe[@"request"]=@{@"width":@800,@"height":@450};
    NSDictionary *frame=[self call:preview ? @"preview" : @"observe" args:observe];
    if (frame[@"frame"] && frame[@"frame"]!=NSNull.null)
        [self call:@"frame.release" args:@{@"space":item[@"space"],@"frame":frame[@"frame"]}];
    if (frame[@"err"]) return frame;
    NSMutableDictionary *result=[@{@"read":read,@"view":attached,@"preview":@(preview),@"info":description} mutableCopy];
    if ([frame[@"image"] isKindOfClass:NSString.class]) result[@"image"]=frame[@"image"];
    else if (frame[@"value"] && [NSJSONSerialization isValidJSONObject:frame[@"value"]]) {
        NSData *data=[NSJSONSerialization dataWithJSONObject:frame[@"value"]
            options:NSJSONWritingPrettyPrinted|NSJSONWritingSortedKeys error:NULL];
        result[@"text"]=[[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    } else return @{@"err":@"只支持图像或 JSON 投影"};
    return result;
}

static NSTextField *label(NSView *root, NSString *text, NSRect rect, CGFloat size, CGFloat weight) {
    NSTextField *l=[NSTextField labelWithString:text];
    l.frame=rect;
    l.font=[NSFont systemFontOfSize:size weight:weight];
    l.lineBreakMode=NSLineBreakByTruncatingTail;
    [root addSubview:l];
    return l;
}
- (void)build {
    [NSApplication sharedApplication];
    [NSApp setActivationPolicy:probe ? NSApplicationActivationPolicyAccessory : NSApplicationActivationPolicyRegular];
    [NSApp finishLaunching];
    window=[[NSWindow alloc] initWithContentRect:NSMakeRect(0,0,676,578)
           styleMask:NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskMiniaturizable
           backing:NSBackingStoreBuffered defer:NO];
    window.delegate=self;
    window.releasedWhenClosed=NO;
    window.title=@"浮光   ·   参数台";
    NSView *root=[[TidalSurface87 alloc] initWithFrame:window.contentView.bounds];
    window.contentView=root;
    window.appearance=[NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    window.backgroundColor=[NSColor colorWithSRGBRed:.091 green:.107 blue:.142 alpha:1];
    NSColor *accent=[NSColor colorWithSRGBRed:1 green:.71 blue:.46 alpha:1];
    heading=label(root,@"读取合成…", NSMakeRect(26,524,346,36),24,NSFontWeightSemibold);
    counter=label(root,@"正在连接",NSMakeRect(373,528,275,23),13,NSFontWeightMedium);
    counter.alignment=NSTextAlignmentRight;
    counter.textColor=NSColor.secondaryLabelColor;
    image=[[NSImageView alloc] initWithFrame:NSMakeRect(26,164,624,351)];
    image.imageScaling=NSImageScaleAxesIndependently;
    [root addSubview:image];
    projection=[NSTextView scrollableTextView];
    projection.frame=image.frame;
    projection.hidden=YES;
    NSTextView *text=projection.documentView;
    text.editable=NO;
    text.textContainerInset=NSMakeSize(18,18);
    text.font=[NSFont monospacedSystemFontOfSize:18 weight:NSFontWeightRegular];
    [root addSubview:projection];
    for (int i=0;i<2;i++) {
        CGFloat x=26+i*327;
        titles[i]=label(root,@"",NSMakeRect(x,120,156,23),15,NSFontWeightMedium);
        labels[i]=label(root,@"",NSMakeRect(x+160,120,136,23),16,NSFontWeightSemibold);
        labels[i].alignment=NSTextAlignmentRight;
        labels[i].textColor=accent;
        sliders[i]=[NSSlider sliderWithValue:0 minValue:0 maxValue:100 target:self action:@selector(tune:)];
        sliders[i].trackFillColor=accent;
        sliders[i].frame=NSMakeRect(x-2,88,301,26);
        sliders[i].continuous=NO;
        [root addSubview:sliders[i]];
    }
    NSBox *rule=[[NSBox alloc] initWithFrame:NSMakeRect(26,71,624,1)];
    rule.boxType=NSBoxSeparator;
    [root addSubview:rule];
    status=label(root,@"正在读取…",NSMakeRect(26,22,370,26),13,NSFontWeightRegular);
    status.selectable=YES;
    refresh=[NSButton buttonWithTitle:@"重新读取" target:self action:@selector(reload:)];
    refresh.frame=NSMakeRect(399,15,119,40);
    refresh.toolTip=@"丢弃未提交的调整，读取最新版本";
    [root addSubview:refresh];
    apply=[NSButton buttonWithTitle:@"提交调整" target:self action:@selector(submit:)];
    apply.frame=NSMakeRect(522,15,132,40);
    apply.keyEquivalent=@"\r";
    [root addSubview:apply];
    [window center];
    if (probe) [window orderBack:nil];
    else {
        [window makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
    }
}
- (void)windowWillClose:(NSNotification *)note {closed=YES;}
- (NSArray *)diff {
    NSMutableArray *patches=[NSMutableArray array];
    for (int i=0; i<paths.count && values; i++) {
        NSNumber *v=@(sliders[i].doubleValue);
        if (![v isEqual:values[paths[i]]])
            [patches addObject:@{@"op":@"replace",@"path":[@"/" stringByAppendingString:paths[i]],@"value":v}];
    }
    return patches;
}
- (void)update {
    for (int i=0; i<2;i++) {
        sliders[i].hidden=titles[i].hidden=labels[i].hidden=i>=paths.count;
        if (i>=paths.count) continue;
        sliders[i].enabled=!pending && values && !broken && !needsReload;
        labels[i].stringValue=[NSString stringWithFormat:@"%.6g %@",sliders[i].doubleValue,schema[paths[i]][@"unit"]?:@""];
    }
    refresh.enabled=!pending && !broken;
    apply.enabled=!pending && self.diff.count && !broken && !needsReload;
}
- (void)perform:(NSArray *)patches preview:(BOOL)preview {
    if (pending) return;
    NSNumber *base=revision;
    status.stringValue=preview ? @"正在预览…" : patches.count ? @"正在提交…" : @"正在读取…";
    pending=[NSBlockOperation blockOperationWithBlock:^{
        @autoreleasepool {
            @try {
                self->reply=[self request:patches base:base preview:preview];
            } @catch (NSException *e) {
                self->reply=@{@"err":e.name,@"message":e.reason?:@"请重新读取"};
            }
        }
    }];
    [self update];
    [worker addOperation:pending];
}
- (void)reload:(id)sender {[self perform:@[] preview:NO];}
- (void)submit:(id)sender {[self perform:self.diff preview:NO];}
- (void)tune:(id)sender {
    NSSlider *s=sender;
    if ([schema[paths[s==sliders[0]?0:1]][@"type"] isEqual:@"integer"]) s.doubleValue=round(s.doubleValue);
    NSArray *delta=self.diff;
    [self perform:delta preview:delta.count!=0];
}
- (void)finish {
    pending=nil;
    if (!reply[@"err"]) {
        needsReload=NO;
        NSDictionary *read=reply[@"read"];
        if (![reply[@"preview"] boolValue]) {
            values=read[@"value"];
            if (!revision) {
                schema=reply[@"info"][@"fields"];
                paths=reply[@"info"][@"paths"];
                heading.stringValue=reply[@"info"][@"title"];
                for (int i=0;i<paths.count;i++) {
                    NSDictionary *field=schema[paths[i]];
                    titles[i].stringValue=field[@"title"]?:paths[i];
                    sliders[i].minValue=[field[@"min"] doubleValue];
                    sliders[i].maxValue=[field[@"max"] doubleValue];
                }
                if (paths.count==1) {
                    sliders[0].frame=NSMakeRect(24,88,628,26);
                    labels[0].frame=NSMakeRect(473,120,177,23);
                    titles[0].frame=NSMakeRect(26,120,440,23);
                }
            }
            revision=read[@"revision"];
            for (int i=0;i<paths.count;i++) sliders[i].doubleValue=[values[paths[i]] doubleValue];
        }
        counter.stringValue=[NSString stringWithFormat:@"合成 #%@   /   空间 %@   /   修订 %@",item[@"id"],item[@"space"],revision];
        image.hidden=!reply[@"image"];
        projection.hidden=!reply[@"text"];
        if (reply[@"image"]) {
            NSData *data=[[NSData alloc] initWithBase64EncodedString:reply[@"image"] options:0];
            image.image=[[NSImage alloc] initWithData:data];
            if (probe) [data writeToFile:[probe stringByAppendingPathComponent:@"frame.png"] atomically:YES];
        } else [(NSTextView *)projection.documentView setString:reply[@"text"]];
        status.stringValue=self.diff.count ? @"预览中 · 调整尚未提交" :
            [NSString stringWithFormat:@"已同步到编辑空间   ·   游标 %.2f s",[reply[@"view"][@"position"][@"t"] doubleValue]];
    } else {
        NSString *err=reply[@"err"];
        if ([err isEqual:@"Conflict"]) {
            needsReload=YES;
            status.stringValue=@"修改冲突 · 已保留草稿，重新读取会丢弃草稿";
        } else status.stringValue=self.diff.count ?
            [NSString stringWithFormat:@"%@ · 已保留输入，可重新读取",err] :
            [NSString stringWithFormat:@"%@ · %@",err,reply[@"message"]?:@"请检查连接"];
        fprintf(stderr,"tidal.window: %s\n",reply.description.UTF8String);
    }
    status.toolTip=reply[@"message"]?:status.stringValue;
    [self update];
}
// Explicit background probe mode. Drive the very same controls that own the
// AppKit target/action handlers. Report only after the worker has finished.
- (void)drive {
    NSString *dir=probe;
    if (active) {
        [window displayIfNeeded];
        if ([active[@"do"] isEqual:@"capture"]) {
            NSView *v=window.contentView.superview;
            [v layoutSubtreeIfNeeded];
            NSBitmapImageRep *rep=[v bitmapImageRepForCachingDisplayInRect:v.bounds];
            [v cacheDisplayInRect:v.bounds toBitmapImageRep:rep];
            NSData *png=[rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
            [png writeToFile:[dir stringByAppendingPathComponent:@"capture.png"] atomically:YES];
        }
        NSDictionary *out=@{@"status":status.stringValue,@"revision":revision?:NSNull.null,
            @"heading":heading.stringValue,@"keys":paths?:@[],@"text":reply[@"text"]?:NSNull.null,
            @"values":values?:NSNull.null,@"view":reply[@"view"]?:NSNull.null,@"draft":self.diff,
            @"window":@(window.windowNumber),@"visible":@(window.visible),@"err":reply[@"err"]?:NSNull.null};
        NSData *r=[NSJSONSerialization dataWithJSONObject:out options:0 error:NULL];
        [r writeToFile:[dir stringByAppendingPathComponent:[NSString stringWithFormat:@"%lu.out",command]] atomically:YES];
        command++;
        active=nil;
    }
    NSData *input=[NSData dataWithContentsOfFile:[dir stringByAppendingPathComponent:[NSString stringWithFormat:@"%lu.in",command]]];
    if (!input) return;
    active=[NSJSONSerialization JSONObjectWithData:input options:0 error:NULL];
    NSString *action=active[@"do"];
    if ([action isEqual:@"change"]) {
        NSUInteger i=[paths indexOfObject:active[@"key"]];
        if (i<2 && sliders[i].enabled) {
            sliders[i].doubleValue=[active[@"value"] doubleValue];
            [sliders[i] sendAction:sliders[i].action to:sliders[i].target];
        }
    } else if ([action isEqual:@"submit"]) [apply performClick:nil];
    else if ([action isEqual:@"reload"]) [refresh performClick:nil];
    else if ([action isEqual:@"close"]) [window performClose:nil];
}
- (NSString *)run:(const CTEndpoint *)endpoint args:(NSArray *)args {
    if (args.count!=2 && !(args.count==4 && [args[2] isEqual:@"--probe"]))
        return @"frontend tidal.window SPACE ID [--probe DIR]";
    link=endpoint;
    probe=args.count==4 ? args[3] : nil;
    item=@{@"space":args[0],@"id":@([args[1] integerValue])};
    view=@{@"space":args[0],@"observer":@"tidal",@"viewId":[@"color-" stringByAppendingString:args[1]]};
    worker=[[NSOperationQueue alloc] init];
    worker.maxConcurrentOperationCount=1;
    @try {
        [self build];
        active=@{@"do":@"start"};
        [self reload:nil];
        while (!closed) @autoreleasepool {
            NSEvent *event=[NSApp nextEventMatchingMask:NSEventMaskAny
                untilDate:[NSDate dateWithTimeIntervalSinceNow:probe?.025:.1]
                inMode:NSDefaultRunLoopMode dequeue:YES];
            if (event) [NSApp sendEvent:event];
            if (pending.finished) [self finish];
            [NSApp updateWindows];
            if (probe && !pending && !closed) [self drive];
        }
    } @finally {
        [worker waitUntilAllOperationsAreFinished];
        pending=nil;
        window.delegate=nil;
        [window orderOut:nil];
    }
    return nil;
}
@end

CTV ct_service(CT *c, CTV input) {
    const CTEndpoint *endpoint=ct_endpoint(c,input);
    if (!endpoint) return c->fail(c,"Use cutrans frontend");
    @autoreleasepool {
        @try {
            NSString *error=[TidalShell87.new run:endpoint args:CTApple(c,c->get(input,"args"))];
            if (error) return c->fail(c,error.UTF8String);
        } @catch (NSException *e) {
            return c->fail(c,e.description.UTF8String);
        }
    }
    return c->object(c);
}

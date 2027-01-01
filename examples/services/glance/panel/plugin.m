#import "Apple.h"
#include "Frontend.h"
#include <stdio.h>

typedef NSDictionary Map;
typedef NSMutableDictionary Dict;

static NSString *const usage =
    @"open 合成号 · get /字段路径 · put JSON值 · sync 重新挂接并读取 · "
     "retry 重交刚才未成功的值 · seek 秒 · help · quit";

static Map *error(NSString *message) {
    return @{@"err": @"Glance", @"message": message};
}

static Map *adding(Map *base, Map *extra) {
    Dict *result = [base mutableCopy];
    [result addEntriesFromDictionary:extra];
    return result;
}

static NSString *json(id obj) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:obj
        options:NSJSONWritingWithoutEscapingSlashes | NSJSONWritingFragmentsAllowed error:NULL];
    return [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
}

static id parse(NSString *text) {
    return [NSJSONSerialization JSONObjectWithData:[text dataUsingEncoding:NSUTF8StringEncoding]
        options:NSJSONReadingFragmentsAllowed error:NULL];
}

// The endpoint is borrowed. No CT or CTV objects enter the session dictionary.
static Map *call(const CTEndpoint *endpoint, Dict *session, NSString *op, Map *args) {
    NSString *request = json(@{@"op":op, @"args":args});
    char *line = ct_exchange(endpoint, request.UTF8String);
    if (!line) {
        session[@"lost"] = @YES;
        return error(@"连接中断。请重新挂接，核对当前值后再决定是否重交。");
    }
    size_t received = strlen(line) + 1;
    Map *answer = parse(@(line));
    free(line);
    if (session[@"trace"]) {
        // Count actual UTF-8 message bytes, including the newline in each direction.
        [session[@"trace"] addObject:@{
            @"op": args[@"metadataOnly"] ? @"read.meta" : op,
            @"path": args[@"path"] ?: args[@"patches"][0][@"path"] ?: @"",
            @"sent": @(strlen(request.UTF8String) + 1), @"received": @(received)
        }];
    }
    if (![answer isKindOfClass:NSDictionary.class]) {
        session[@"lost"] = @YES;
        return error(@"服务端回复不是 JSON 对象");
    }
    return answer;
}

// Traverse the public declaration, never the composition. Reading a container
// could fetch the entire list, so require a leaf before issuing a field read.
static Map *leaf(Map *schema, NSString *path) {
    if (![path isKindOfClass:NSString.class] || ![path hasPrefix:@"/"]) return nil;
    for (NSString *part in [[path substringFromIndex:1] componentsSeparatedByString:@"/"]) {
        if (!part.length) return nil;
        if ([schema[@"type"] isEqual:@"array"]) {
            BOOL key = [part hasPrefix:@"@"] && [schema[@"identity"] boolValue];
            NSCharacterSet *bad = NSCharacterSet.decimalDigitCharacterSet.invertedSet;
            if (!key && [part rangeOfCharacterFromSet:bad].location != NSNotFound) return nil;
            schema = schema[@"items"];
        } else {
            schema = schema[@"fields"][part];
        }
        if (!schema) return nil;
    }
    return schema[@"items"] || schema[@"fields"] ? nil : schema;
}

static void examples(Map *schema, NSString *prefix, NSMutableArray *paths) {
    if (schema[@"fields"]) {
        for (NSString *name in [[schema[@"fields"] allKeys] sortedArrayUsingSelector:@selector(compare:)])
            examples(schema[@"fields"][name], [prefix stringByAppendingFormat:@"/%@", name], paths);
    } else if (schema[@"items"]) {
        examples(schema[@"items"], [prefix stringByAppendingString:@"/0"], paths);
    } else {
        [paths addObject:prefix];
    }
}

static Map *update(const CTEndpoint *endpoint, Dict *session, Map *change) {
    Map *args = adding(session[@"key"], @{@"generation":session[@"view"][@"generation"]});
    Map *view = call(endpoint, session, @"view.update", adding(args, change));
    if (!view[@"err"]) session[@"view"] = view;
    return view;
}

// Reattach never overwrites somebody else's view. Only an explicit open or
// get may update the target and the field shared by this view's panels.
static Map *inspect(const CTEndpoint *endpoint, Dict *session, NSNumber *number, NSString *path) {
    session[@"field"] = nil;
    Map *view = session[@"view"];
    NSNumber *target = number ?: view[@"id"];
    if (![target longLongValue]) return @{@"view":view, @"help":usage};

    Map *base = @{@"space":session[@"key"][@"space"], @"id":target};
    // A get following open uses that exact revision. Never silently retarget
    // an index to the row now occupying its slot. A sync fetches a fresh one.
    Map *meta = session[@"schemaOwner"];
    if (!path || ![meta[@"id"] isEqual:target])
        meta = call(endpoint, session, @"read", adding(base, @{@"metadataOnly":@YES}));
    if (meta[@"err"]) return meta;
    Map *schema = session[@"schema"];
    if (![meta isEqual:session[@"schemaOwner"]]) {
        Map *spec = call(endpoint, session, @"discover",
                         @{@"space":base[@"space"], @"plugin":meta[@"plugin"]});
        if (spec[@"err"]) return spec;
        schema = [spec[@"plugins"] firstObject][@"schema"];
        if (!schema) return error(@"目标未返回逻辑声明");
        session[@"schemaOwner"] = meta;
        session[@"schema"] = schema;
    }
    if (![target isEqual:view[@"id"]]) {
        view = update(endpoint, session, @{@"id":target});
        if (view[@"err"]) return view;
    }
    Dict *result = [@{@"meta":meta, @"view":view} mutableCopy];
    NSString *saved = view[@"states"][@"glanceField"][@"value"][@"path"];
    NSString *requested = path ?: saved;
    if (!requested) {
        NSMutableArray *paths = [NSMutableArray array];
        examples(schema, @"", paths);
        result[@"examples"] = paths;
        return result;
    }
    Map *rule = leaf(schema, requested);
    if (!rule) return adding(result, error(@"只接受已声明的单个字段，例如 /lights/0/level"));
    Map *field = call(endpoint, session, @"read",
        adding(base, @{@"path":requested, @"revision":meta[@"revision"]}));
    if (field[@"err"]) {
        session[@"schemaOwner"] = nil;
        return adding(result, field);
    }

    NSString *stable = field[@"stablePath"];
    if (![stable length] || !field[@"revision"]) return error(@"缺少稳定路径或修订号，不能提交");
    if (path && ![stable isEqual:saved]) {
        Map *selected = @{@"type":@"glance.panel/field", @"value":@{@"path":stable}};
        view = update(endpoint, session, @{@"states":@{@"glanceField":selected}});
        if (view[@"err"]) return view;
        result[@"view"] = view;
    }
    session[@"field"] = field;
    result[@"field"] = field;
    result[@"rule"] = rule;
    return result;
}

static Map *attach(const CTEndpoint *endpoint, Dict *session, BOOL initial) {
    Map *key = session[@"key"];
    NSString *op = @"view.attach";
    if (initial) {
        Map *list = call(endpoint, session, @"view.list", key);
        if (list[@"err"]) return list;
        if (![list[@"views"] count]) op = @"view.create";
    }
    Map *view = call(endpoint, session, op, key);
    if ([view[@"err"] isEqual:@"ViewExists"]) view = call(endpoint, session, @"view.attach", key);
    if (view[@"err"]) return view;
    session[@"view"] = view;
    return inspect(endpoint, session, nil, nil);
}

static Map *put(const CTEndpoint *endpoint, Dict *session, id value) {
    Map *field = session[@"field"];
    if (!field) return error(@"请先用 get 读取要改的字段");
    Map *target = @{@"id":field[@"id"], @"path":field[@"stablePath"]};
    if (!value) {
        if (![target isEqual:session[@"draftTarget"]]) return error(@"当前字段没有可重交的值");
        value = session[@"draft"];
    }
    session[@"draftTarget"] = target;
    session[@"draft"] = value;
    Map *view = call(endpoint, session, @"view.attach", session[@"key"]);
    if (view[@"err"]) return view;
    if (![view[@"id"] isEqual:target[@"id"]] ||
        ![view[@"states"][@"glanceField"][@"value"][@"path"] isEqual:target[@"path"]]) {
        session[@"field"] = nil;
        return error(@"另一窗口已切换目标。输入 sync 核对后再操作。");
    }
    Map *patch = @{@"op":@"replace", @"path":target[@"path"], @"value":value};
    Map *reply = call(endpoint, session, @"patch", @{
        @"space":view[@"space"], @"id":target[@"id"],
        @"revision":field[@"revision"], @"patches":@[patch]
    });
    if (reply[@"err"]) return adding(reply, @{@"draft":value, @"target":target});
    session[@"draft"] = nil;
    session[@"draftTarget"] = nil;
    session[@"field"] = nil;
    session[@"schemaOwner"] = nil;
    return @{@"committed":reply, @"target":target, @"value":value};
}

static Map *command(const CTEndpoint *endpoint, Dict *session, NSString *line) {
    if ([line isEqual:@"sync"]) return attach(endpoint, session, NO);
    if ([line isEqual:@"retry"]) return put(endpoint, session, nil);
    if ([line isEqual:@"help"]) return @{@"help":usage};
    if ([line hasPrefix:@"get "]) return inspect(endpoint, session, nil, [line substringFromIndex:4]);
    NSRange space = [line rangeOfString:@" "];
    if (space.location == NSNotFound) return error(usage);
    NSString *op = [line substringToIndex:space.location];
    id value = parse([line substringFromIndex:space.location + 1]);
    if ([op isEqual:@"put"]) {
        if (![value isKindOfClass:NSNumber.class] && ![value isKindOfClass:NSString.class])
            return error(@"请输入 JSON 数字、布尔或带双引号的字符串");
        return put(endpoint, session, value);
    }
    if (![value isKindOfClass:NSNumber.class] || !strcmp([value objCType], @encode(BOOL)))
        return error(usage);
    if ([op isEqual:@"seek"] && [value doubleValue] >= 0)
        return update(endpoint, session, @{@"position":@{@"t":value}});
    if ([op isEqual:@"open"] && [value longLongValue] > 0 &&
        [value longLongValue] == [value doubleValue])
        return inspect(endpoint, session, value, nil);
    return error(usage);
}

static void show(Dict *session, Map *response) {
    if (session[@"trace"]) {
        response = adding(response, @{@"trace":session[@"trace"]});
        session[@"trace"] = [NSMutableArray array];
    }
    if (!session[@"trace"] && isatty(STDOUT_FILENO)) {
        Map *view = response[@"view"] ?: session[@"view"];
        Map *meta = response[@"meta"], *field = response[@"field"];
        if (view) printf("%s · %s/%s · #%lld · %.3f s\n",
            [view[@"space"] UTF8String], [view[@"observer"] UTF8String], [view[@"viewId"] UTF8String],
            [view[@"id"] longLongValue], [view[@"position"][@"t"] doubleValue]);
        if (meta) printf("%s · %s · 修订 %lld\n", [meta[@"title"] UTF8String],
            [meta[@"plugin"] UTF8String], [meta[@"revision"] longLongValue]);
        if (response[@"examples"]) printf("可用路径示例（数组从 0 开始）\n  get %s\n",
            [[response[@"examples"] componentsJoinedByString:@"\n  get "] UTF8String]);
        if (field) printf("%s = %s  %s\n", [field[@"stablePath"] UTF8String],
            json(field[@"value"]).UTF8String, json(response[@"rule"]).UTF8String);
        if (response[@"committed"]) printf("已提交 #%lld %s = %s，输入 sync 查看最新结果。\n",
            [response[@"target"][@"id"] longLongValue], [response[@"target"][@"path"] UTF8String],
            json(response[@"value"]).UTF8String);
        if (response[@"err"]) printf("%s · %s\n", [response[@"err"] UTF8String],
            [(response[@"message"] ?: @"请重新读取") UTF8String]);
        if (response[@"draft"]) printf("待核对的值 %s，输入 sync 核对后可用 retry 重交。\n",
            json(response[@"draft"]).UTF8String);
        if (response[@"help"]) puts(usage.UTF8String);
    } else {
        puts(json(response).UTF8String);
    }
    fflush(stdout);
}

CTV ct_service(CT *c, CTV input) {
    @autoreleasepool {
        const CTEndpoint *endpoint = ct_endpoint(c, input);
        if (!endpoint) return c->fail(c, "use cutrans frontend");
        NSArray *args = CTApple(c, c->get(input, "args"));
        if (args.count < 3 || args.count > 4 || (args.count == 4 && ![args[3] isEqual:@"--trace"]))
            return c->fail(c, "frontend glance.panel SPACE OBSERVER VIEW [--trace]");
        Dict *session = [NSMutableDictionary dictionary];
        session[@"key"] = @{@"space":args[0], @"observer":args[1], @"viewId":args[2]};
        if (args.count == 4) session[@"trace"] = [NSMutableArray array];
        show(session, attach(endpoint, session, YES));
        if (!session[@"view"]) return c->fail(c, "cannot attach view");
        char *buf = NULL;
        size_t size = 0;
        while (!session[@"lost"]) {
            @autoreleasepool {
                if (isatty(STDIN_FILENO)) {
                    fputs("glance › ", stderr);
                    fflush(stderr);
                }
                if (getline(&buf, &size, stdin) < 0) break;
                NSString *text = [@(buf) stringByTrimmingCharactersInSet:
                                   NSCharacterSet.whitespaceAndNewlineCharacterSet];
                if ([text isEqual:@"quit"]) break;
                if (text.length) show(session, command(endpoint, session, text));
            }
        }
        free(buf);
        if (session[@"lost"]) return c->fail(c, "disconnected");
        return c->object(c);
    }
}

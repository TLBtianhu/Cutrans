// Optional Foundation convenience functions for plugin.m only.
// No runtime-specific types in exported ABI. All conversion uses public CT services.
#pragma once
#import <Foundation/Foundation.h>
#include "Cutrans.h"
#include <string.h>

// CTApple walks the full value and observes all descendants. For an
// independent edit, call c->byKey and c->get first, then convert the leaf.
static inline id CTApple(CT *c, CTV v) {
    switch(c->kind(v)) {
    case CT_BOOL: return @((BOOL)(c->number(v)!=0));
    case CT_NUMBER: return @(c->number(v));
    case CT_STRING: return @(c->text(v));
    case CT_BYTES: {
        size_t n=0;
        const void *p=c->data(v,&n);
        return [NSData dataWithBytes:p length:n];
    }
    case CT_OBJECT: {
        NSMutableDictionary *map=[NSMutableDictionary dictionary];
        for(size_t i=0;i<c->count(v);++i) {
            const char *k=c->key(v,i);
            id x=CTApple(c,c->get(v,k));
            if(!x) return nil;
            map[@(k)]=x;
        }
        return map;
    }
    case CT_ARRAY: {
        NSMutableArray *list=[NSMutableArray array];
        for(size_t i=0;i<c->count(v);++i) {
            id x=CTApple(c,c->at(v,i));
            if(!x) return nil;
            [list addObject:x];
        }
        return list;
    }
    case CT_RESOURCE: c->fail(c,"Use CT.handle with the declared resource type"); return nil;
    default: return nil;
    }
}

static inline CTV CTBox(CT *c,id obj) {
    if([obj isKindOfClass:NSString.class]) return c->str(c,[obj UTF8String]);
    if([obj isKindOfClass:NSNumber.class]) {
        if(CFGetTypeID((__bridge CFTypeRef)obj)==CFBooleanGetTypeID()) return c->boolean(c,[obj boolValue]);
        return c->num(c,[obj doubleValue]);
    }
    if([obj isKindOfClass:NSData.class]) {
        NSData *bytes=obj;
        void *p=NULL;
        CTV out=c->buffer(c,bytes.length,&p);
        if(p && bytes.length) memcpy(p,bytes.bytes,bytes.length);
        return out;
    }
    if([obj isKindOfClass:NSDictionary.class]) {
        CTV out=c->object(c);
        for(NSString *k in obj) {
            if(![k isKindOfClass:NSString.class]) return c->fail(c,"Expected a string key");
            c->put(c,out,k.UTF8String,CTBox(c,obj[k]));
        }
        return out;
    }
    if([obj isKindOfClass:NSArray.class]) {
        CTV out=c->array(c);
        for(id x in obj) c->append(c,out,CTBox(c,x));
        return out;
    }
    return c->fail(c,"Unsupported value for CTBox");
}

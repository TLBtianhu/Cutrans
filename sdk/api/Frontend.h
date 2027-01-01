// An independent frontend has one ordered connection to the running space.
// Its event loop and any workers belong to the frontend process.
#pragma once
#include "Cutrans.h"
#include <sys/socket.h>
#include <errno.h>
#include <stdlib.h>
#include <unistd.h>
typedef struct CTEndpoint { int fd; } CTEndpoint;
static inline const CTEndpoint *ct_endpoint(CT *c, CTV input) {
    CTV v = c->get(input,"endpoint");
    return c->kind(v) == CT_RESOURCE ? (const CTEndpoint *)c->handle(c,v,"ct.endpoint") : NULL;
}
// Synchronous convenience form. Give a single compact JSON command without
// a trailing newline. Serialize calls. Free the answer with free(). On a
// transport failure stop using this connection. Do not close the borrowed fd.
static inline char *ct_exchange(const CTEndpoint *e, const char *command) {
    if (!e || !command || !command[strspn(command," \t")] || strpbrk(command,"\r\n")) return NULL;
    size_t size=strlen(command);
    if (size>32u*1024*1024) return NULL;
    for (int i=0;i<2;i++) {
        const char *p=i?"\n":command;
        size_t n=i?1:size;
        while (n) {
            ssize_t written=send(e->fd,p,n,0);
            if (written<0 && errno==EINTR) continue;
            if (written<=0) return NULL;
            n-=(size_t)written; p+=written;
        }
    }
    char *answer=NULL;
    size_t used=0,capacity=0;
    for (;;) {
        if (capacity-used<1024) {
            if (capacity>SIZE_MAX/2) break;
            size_t next=capacity?capacity*2:4096;
            char *buf=(char *)realloc(answer,next);
            if (!buf) break;
            answer=buf; capacity=next;
        }
        ssize_t n=recv(e->fd,answer+used,capacity-used,0);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) break;
        used+=(size_t)n;
        if (answer[used-1]=='\n') {answer[used-1]=0; return answer;}
    }
    free(answer);
    return NULL;
}

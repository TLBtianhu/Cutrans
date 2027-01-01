#pragma once
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#define CHECK(test) do { if (!(test)) { fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #test); exit(1); } } while (0)

enum { PORTABLE, TARGET, DIRECT, IMPLEMENTATIONS };
typedef struct {
    const char *name;
    int calls;
} Case;

// A workload owns its buffers and table of three resolved implementations.
// verify() checks outputs and writes three equally sized arrays of binary64
// values in enum order. It returns a NULL-terminated array of timing cases.
const Case *verify(void *handles[IMPLEMENTATIONS], FILE *samples);
void batch(const Case *test, int implementation);
void *symbol(void *handle, const char *name);

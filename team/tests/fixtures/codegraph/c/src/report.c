#include <stdio.h>
#include "report.h"
#include "util.h"

static int clamp(int value)
{
    return value > 100 ? 100 : value;
}

void print_total(int value)
{
    printf("total: %d\n", clamp(scale(value, 3)));
}

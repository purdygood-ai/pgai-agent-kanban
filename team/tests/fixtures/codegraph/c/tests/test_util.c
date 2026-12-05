#include "util.h"

static int test_add(void)
{
    return add(2, 3) == 5;
}

static int test_scale(void)
{
    return scale(2, 3) == 6;
}

int main(void)
{
    return test_add() && test_scale() ? 0 : 1;
}

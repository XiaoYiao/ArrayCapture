/* Host regression check. No device access. */
#include <assert.h>
#define INVALID_TEMP (-999)
#include "../camera/heat_policy.h"
int main(void){
    heat_policy h={.peak=INVALID_TEMP};
    assert(update_heat(&h,799,1)==NORMAL);
    assert(update_heat(&h,800,2)==WARNING);
    assert(update_heat(&h,899,3)==WARNING);
    assert(update_heat(&h,900,4)==COOLING && h.locked);
    assert(update_heat(&h,750,5)==COOLING);
    assert(update_heat(&h,751,34)==COOLING);
    assert(update_heat(&h,730,35)==COOLING);
    assert(update_heat(&h,740,64)==COOLING);
    assert(update_heat(&h,750,65)==NORMAL && !h.locked);
    assert(update_heat(&h,INVALID_TEMP,66)==FAULT && !h.locked);
    assert(update_heat(&h,INVALID_TEMP,67)==FAULT && !h.locked);
    assert(update_heat(&h,INVALID_TEMP,68)==FAULT && h.locked);
    assert(update_heat(&h,700,69)==COOLING);
    assert(update_heat(&h,700,99)==NORMAL && h.peak==900);
    return 0;
}

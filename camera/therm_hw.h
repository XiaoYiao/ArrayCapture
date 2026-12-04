/* CV610 SoC User Guide 3.10.7. The vendor PM driver already runs the
 * T-Sensor. Map its page read-only. Never change clock, limits or IRQs. */
#include <stdint.h>
#include <sys/mman.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdio.h>
#include <string.h>
#define INVALID_TEMP (-999)
static volatile const uint32_t *ts;
static int sensor_init(void){
    int fd=open("/dev/mem",O_RDONLY|O_SYNC|O_CLOEXEC);
    if(fd<0)return -1;
    const void *p=mmap(NULL,4096,PROT_READ,MAP_SHARED,fd,0x1102a000);
    close(fd);
    if(p==MAP_FAILED)return -1;
    ts=p;
    return 0;
}
static int decic(unsigned raw){
    return raw<127||raw>911 ? INVALID_TEMP : ((int)(raw-127)*1650+392)/784-400;
}
static int measure(unsigned now){
    static uint32_t prev[4];
    static unsigned changed;
    if(!ts && sensor_init())return INVALID_TEMP;
    if((ts[0]>>30)!=3)return INVALID_TEMP;
    uint32_t data[4];
    for(int i=0;i<4;i++)data[i]=ts[2+i];
    if(memcmp(prev,data,sizeof(data))){
        memcpy(prev,data,sizeof(data));changed=now;
    }else if(now-changed>=60)return INVALID_TEMP;
    return decic(data[0]&1023);
}

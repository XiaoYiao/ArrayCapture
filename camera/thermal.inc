#include "therm_hw.h"
#include "heat_policy.h"
#include <stdatomic.h>
#include <sys/prctl.h>
#include <sys/wait.h>

static struct shared_heat {
    atomic_int valid,blocked,critical;
    atomic_uint updated;
} *heat;
static unsigned seconds_now(void){
    struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (unsigned)t.tv_sec;
}
static int blocked(void){
    return heat->blocked || !heat->updated || seconds_now()-heat->updated>3;
}
static int permitted(void){return heat->valid && !blocked();}
static void guard(const char *id){
    int fd=socket(AF_INET,SOCK_DGRAM|SOCK_CLOEXEC|SOCK_NONBLOCK,0);
    struct sockaddr_in addr={.sin_family=AF_INET,.sin_port=htons(9861)};
    if(fd>=0 && bind(fd,(struct sockaddr*)&addr,sizeof addr)){close(fd);fd=-1;}
    heat_policy h={.peak=INVALID_TEMP};
    int t=INVALID_TEMP;
    unsigned last=0,round=0;
    while(!quit){
        unsigned now=seconds_now();
        if(!round || now!=last){
            last=now;round++;
            t=measure(now);
#ifdef BENCH_TRIP
            /* Separate RAM-only validation build. No simulation in production. */
            if(access("/run/ac4_bench_trip",F_OK)==0)t=905;
#endif
            update_heat(&h,t,now);
            heat->valid=t!=INVALID_TEMP;
            heat->critical=t>=980;
            heat->blocked=h.locked;
            heat->updated=now;
        }
        struct pollfd p={fd,POLLIN,0};
        if(poll(&p,1,100)<=0)continue;
        struct sockaddr_in src;socklen_t n=sizeof src;
        char buf[128],nonce[17];
        ssize_t len=recvfrom(fd,buf,sizeof(buf)-1,0,(struct sockaddr*)&src,&n);
        if(len!=22 || src.sin_addr.s_addr!=pc.sin_addr.s_addr)continue;
        buf[len]=0;
        if(sscanf(buf,"THERM %16[0-9a-f]",nonce)!=1||strlen(nonce)!=16)continue;
        int size=snprintf(buf,sizeof buf,"THERM %s %s %d %d %d",nonce,id,t,h.state,h.peak);
        sendto(fd,buf,size,0,(struct sockaddr*)&src,n);
    }
    if(fd>=0)close(fd);
}
static pid_t start_guard(const char *id){
    heat=mmap(NULL,sizeof(*heat),PROT_READ|PROT_WRITE,MAP_ANONYMOUS|MAP_SHARED,-1,0);
    if(heat==MAP_FAILED)return -1;
    pid_t parent=getpid(),pid=fork();
    if(!pid){
        prctl(PR_SET_PDEATHSIG,SIGTERM);
        if(getppid()!=parent)_exit(1);
        guard(id);_exit(0);
    }
    return pid;
}

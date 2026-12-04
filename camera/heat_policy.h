/* All temperatures in tenths of a degree Celsius. Monotonic seconds. */
enum { NORMAL, WARNING, COOLING, FAULT };
typedef struct {
    int state,peak,locked,bad,cooling;
    unsigned since;
} heat_policy;
static int update_heat(heat_policy *p,int t,unsigned now){
    if(t==INVALID_TEMP){
        p->cooling=0;
        if(p->bad<3)p->bad++;
        if(p->bad>=3)p->locked=1;
        return p->state=FAULT;
    }
    p->bad=0;
    if(t>p->peak)p->peak=t;
    if(t>=900)p->locked=1;
    if(p->locked){
        if(t>750)p->cooling=0;
        else if(!p->cooling){p->cooling=1;p->since=now;}
        else if(now-p->since>=30){p->locked=0;p->cooling=0;}
    }
    return p->state=p->locked?COOLING:(t>=800?WARNING:NORMAL);
}

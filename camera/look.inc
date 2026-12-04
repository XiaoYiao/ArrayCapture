/* Stored preferences are applied against the ISP defaults on each wake. */
#include <math.h>
#define LOOK "/etc/arraycam.look"
enum {RED,GREEN,BLUE,SAT,CONTR,SHARP,NR,GAMMA,NLOOK};
static int look[NLOOK];
struct isp_base {
    ot_isp_wb_attr wb;
    ot_isp_csc_attr csc;
    ot_isp_sharpen_attr sharp;
    ot_isp_nr_attr nr;
    ot_isp_gamma_attr gamma;
};
static struct isp_base original;
static int valid_look(const int *v){
    if(v[RED]||v[GREEN]||v[BLUE])
        for(int i=0;i<3;i++)if(v[i]<64||v[i]>4095)return 0;
    return v[SAT]>=-1&&v[SAT]<=100&&v[CONTR]>=-1&&v[CONTR]<=100&&
      v[SHARP]>=0&&v[SHARP]<=200&&v[NR]>=-1&&v[NR]<=1&&v[GAMMA]>=60&&v[GAMMA]<=160;
}
static int parse_look(const char *s,int *v){
    char extra;
    return sscanf(s,"%d%d%d%d%d%d%d%d %c",v,v+1,v+2,v+3,v+4,v+5,v+6,v+7,&extra)==8&&valid_look(v);
}
static void load_look(void){
    int v[]={0,0,0,-1,-1,100,-1,100};
    memcpy(look,v,sizeof look);
    FILE *f=fopen(LOOK,"r");char line[96];
    if(f){if(fgets(line,sizeof line,f)&&parse_look(line,v))memcpy(look,v,sizeof look);fclose(f);}
}
static unsigned scale_gain(unsigned n,int pct){n=n*pct/100;return n>4095?4095:n;}
static int apply_look(const int *v,const int *prev){
    if(!selected)return 0;
    struct isp_base a=original;
    if(v[RED]){
        a.wb.bypass=TD_FALSE;a.wb.op_type=OT_OP_MODE_MANUAL;
        a.wb.manual_attr=(ot_isp_mwb_attr){v[RED],v[GREEN],v[GREEN],v[BLUE]};
    }
    if(v[SAT]>=0)a.csc.satu=v[SAT];
    if(v[CONTR]>=0)a.csc.contr=v[CONTR];
    if(v[SAT]>=0||v[CONTR]>=0)a.csc.enable=TD_TRUE;
    if(v[NR]>=0)a.nr.enable=v[NR];
    if(v[SHARP]!=100){
        a.sharp.enable=v[SHARP]!=0;
        for(unsigned j=0;j<OT_ISP_SHARPEN_GAIN_NUM;j++){
            a.sharp.manual_attr.texture_strength[j]=scale_gain(a.sharp.manual_attr.texture_strength[j],v[SHARP]);
            a.sharp.manual_attr.edge_strength[j]=scale_gain(a.sharp.manual_attr.edge_strength[j],v[SHARP]);
            for(unsigned k=0;k<OT_ISP_AUTO_ISO_NUM;k++){
                a.sharp.auto_attr.texture_strength[j][k]=scale_gain(a.sharp.auto_attr.texture_strength[j][k],v[SHARP]);
                a.sharp.auto_attr.edge_strength[j][k]=scale_gain(a.sharp.auto_attr.edge_strength[j][k],v[SHARP]);
            }
        }
    }
    if(v[GAMMA]!=100){
        a.gamma.enable=TD_TRUE;a.gamma.curve_type=OT_ISP_GAMMA_CURVE_USER_DEFINE;
        for(unsigned j=0;j<OT_ISP_GAMMA_NODE_NUM;j++){
            double x=original.gamma.table[j]/4095.0;
            a.gamma.table[j]=(td_u16)(4095*pow(x,100.0/v[GAMMA])+0.5);
        }
    }
    if(memcmp(v,prev,3*sizeof(int)))CHECK(ss_mpi_isp_set_wb_attr(0,&a.wb));
    if(v[SAT]!=prev[SAT]||v[CONTR]!=prev[CONTR])CHECK(ss_mpi_isp_set_csc_attr(0,&a.csc));
    if(v[SHARP]!=prev[SHARP])CHECK(ss_mpi_isp_set_sharpen_attr(0,&a.sharp));
    if(v[NR]!=prev[NR])CHECK(ss_mpi_isp_set_nr_attr(0,&a.nr));
    if(v[GAMMA]!=prev[GAMMA])CHECK(ss_mpi_isp_set_gamma_attr(0,&a.gamma));
    return 0;
}
static int init_look(void){
    CHECK(ss_mpi_isp_get_wb_attr(0,&original.wb));
    CHECK(ss_mpi_isp_get_csc_attr(0,&original.csc));
    CHECK(ss_mpi_isp_get_sharpen_attr(0,&original.sharp));
    CHECK(ss_mpi_isp_get_nr_attr(0,&original.nr));
    CHECK(ss_mpi_isp_get_gamma_attr(0,&original.gamma));
    load_look();
    int defaults[]={0,0,0,-1,-1,100,-1,100};
    return apply_look(look,defaults);
}
static int store_look(const int *v){
    if(!valid_look(v))return -1;
    if(!memcmp(v,look,sizeof look))return 0;
    if(apply_look(v,look)){apply_look(look,v);return -1;}
    FILE *f=fopen(LOOK ".tmp","w");
    int ok=f!=NULL;
    if(f){
        for(int i=0;i<NLOOK;i++)if(fprintf(f,"%d%c",v[i],i==NLOOK-1?'\n':' ')<0)ok=0;
        if(fflush(f)||fsync(fileno(f)))ok=0;
        if(fclose(f))ok=0;
    }
    if(!ok||rename(LOOK ".tmp",LOOK)){unlink(LOOK ".tmp");apply_look(look,v);return -1;}
    memcpy(look,v,sizeof look);return 0;
}
static void look_reply(int fd,const char *args){
    pthread_mutex_lock(&ae_lock);
    if(!selected)load_look();
    int v[NLOOK],ok=!args||(parse_look(args,v)&&!store_look(v));
    ot_isp_wb_info wb={0};ot_isp_csc_attr c={0};
    if(selected){ss_mpi_isp_query_wb_info(0,&wb);ss_mpi_isp_get_csc_attr(0,&c);}
    char msg[190];int n=snprintf(msg,sizeof msg,"%s",ok?"LOOK":"ERROR");
    for(int i=0;i<NLOOK;i++)n+=snprintf(msg+n,sizeof(msg)-n," %d",look[i]);
    n+=snprintf(msg+n,sizeof(msg)-n," %d %u %u %u %u %u\n",selected!=NULL,wb.r_gain,wb.gr_gain,wb.b_gain,c.satu,c.contr);
    pthread_mutex_unlock(&ae_lock);tx(fd,msg,n);
}
static void health_reply(int fd){
    char bootid[48]="unknown",msg[480],s[160];long available=0;
    FILE *f=fopen("/proc/sys/kernel/random/boot_id","r");if(f){fscanf(f,"%47s",bootid);fclose(f);}
    f=fopen("/proc/meminfo","r");if(f){while(fgets(s,sizeof s,f))if(sscanf(s,"MemAvailable: %ld",&available)==1)break;fclose(f);}
    struct clock_sample cs={0};int valid=selected&&!clock_now(&cs);
    int n=snprintf(msg,sizeof msg,"INFO 0.9.0 %s %u %ld %lld %lld %lld %lld %u %lld %u %lld\n",
        bootid,seconds_now(),available,atomic_load(&last_index),atomic_load(&last_utc),atomic_load(&last_pts),
        atomic_load(&last_rtt),atomic_load(&last_hold),atomic_load(&queued_bytes),atomic_load(&link_retries),
        valid?pts()-cs.at:-1LL);
    tx(fd,msg,n);
}

#include <sys/klog.h>
/* Read without clearing the kernel ring. Only send the most recent messages. */
static void diagnostic_reply(int fd){
    char buf[8192];int n=klogctl(3,buf,sizeof buf);
    if(n>0)tx(fd,buf,n);
}

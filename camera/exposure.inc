/* Requested ISO uses unity = ISO 100. Report the ISP's measured, quantized
 * shutter and aggregate ISO separately. Persist only explicit changed settings. */
#include "ss_mpi_ae.h"
#define PREF "/etc/arraycam.exposure"
static pthread_mutex_t ae_lock=PTHREAD_MUTEX_INITIALIZER;
static unsigned wanted_us,wanted_iso;
static ot_isp_exposure_attr defaults;
static unsigned limit_us(void){return 1000000/selected->fps-160;}
static int valid_pair(unsigned us,unsigned iso){
    return (!us||(us>=100&&us<=39840))&&(!iso||(iso>=100&&iso<=6400));
}
static int apply_pair(unsigned us,unsigned iso){
    ot_isp_exposure_attr a=defaults;
    if(us&&!iso){
        /* Use AE with a fixed integration interval so gain can still track light. */
        unsigned t=us>limit_us()?limit_us():us;
        a.op_type=OT_OP_MODE_AUTO;
        a.auto_attr.exp_time_range=(ot_isp_ae_range){.min=t,.max=t};
    }else if(iso&&!us){
        unsigned g=(iso*1024+50)/100;
        unsigned analog=iso>4700?4700:iso;
        unsigned ag=(analog*1024+50)/100,dg=(g*1024+ag/2)/ag;
        a.op_type=OT_OP_MODE_AUTO;
        a.auto_attr.a_gain_range=(ot_isp_ae_range){ag,ag};
        a.auto_attr.d_gain_range=(ot_isp_ae_range){dg,dg};
        a.auto_attr.ispd_gain_range=(ot_isp_ae_range){1024,1024};
    }else if(us&&iso){
        a.op_type=OT_OP_MODE_MANUAL;
        a.manual_attr.exp_time_op_type=us?OT_OP_MODE_MANUAL:OT_OP_MODE_AUTO;
        a.manual_attr.a_gain_op_type=a.manual_attr.d_gain_op_type=
            a.manual_attr.ispd_gain_op_type=iso?OT_OP_MODE_MANUAL:OT_OP_MODE_AUTO;
        if(us)a.manual_attr.exp_time=us>limit_us()?limit_us():us;
        if(iso){
            unsigned analog=iso>4700?4700:iso;
            a.manual_attr.a_gain=(analog*1024+50)/100;
            a.manual_attr.d_gain=(iso*1024+analog/2)/analog;
            a.manual_attr.isp_d_gain=1024;
        }
    }
    return ss_mpi_isp_set_exposure_attr(0,&a);
}
static void load_pair(void){
    wanted_us=wanted_iso=0;
    FILE *f=fopen(PREF,"r");
    if(f){
        unsigned u,i;
        if(fscanf(f,"%u %u",&u,&i)==2&&valid_pair(u,i)){wanted_us=u;wanted_iso=i;}
        fclose(f);
    }
}
static int init_ae(void){
    if(ss_mpi_isp_get_exposure_attr(0,&defaults))return -1;
    load_pair();
    return apply_pair(wanted_us,wanted_iso);
}
static int save_pair(unsigned u,unsigned i){
    if(!valid_pair(u,i)||blocked())return -1;
    if(u==wanted_us && i==wanted_iso)return 0;
    if(selected&&apply_pair(u,i))return -1;
    FILE *f=fopen(PREF ".tmp","w");
    int ok=f&&fprintf(f,"%u %u\n",u,i)>0&&!fflush(f)&&!fsync(fileno(f));
    if(f&&fclose(f))ok=0;
    if(!ok||rename(PREF ".tmp",PREF)){
        unlink(PREF ".tmp");if(selected)apply_pair(wanted_us,wanted_iso);return -1;
    }
    wanted_us=u;wanted_iso=i;
    return 0;
}
static int exposure_reply(int fd,const char *id,int set,unsigned u,unsigned i){
    pthread_mutex_lock(&ae_lock);
    if(!selected)load_pair();
    int rc=set?save_pair(u,i):0;
    if(!selected){
        char msg[128];
        int n=rc?snprintf(msg,sizeof msg,"ERROR exposure\n"):
            snprintf(msg,sizeof msg,"SLEEP %s %u %u\n",id,wanted_us,wanted_iso);
        pthread_mutex_unlock(&ae_lock);
        return tx(fd,msg,n);
    }
    if(set&&!rc)usleep(230000);
    ot_isp_exp_info e={0};
    if(!rc)rc=ss_mpi_isp_query_exposure_info(0,&e);
    char msg[200];
    int n=rc?snprintf(msg,sizeof msg,"ERROR exposure\n"):
        snprintf(msg,sizeof msg,"AE %s %u %u %u %u %u %u %u %u\n",id,wanted_us,wanted_iso,
                 e.exp_time,e.iso,limit_us(),e.a_gain,e.d_gain,e.isp_d_gain);
    pthread_mutex_unlock(&ae_lock);
    return tx(fd,msg,n);
}

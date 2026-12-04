#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <unistd.h>
#include "sample_comm.h"
#include "modes.h"
static const struct mode modes[]={
 {"4k20",3840,2160,20,3150,2250},
 {"1440p60",2560,1440,60,2058,1476},
 {"1080p60",1920,1080,60,2076,1138},
 {"4k26avc",3840,2160,26,2352,2318},
 {"4k26hevc",3840,2160,26,2352,2318},
 {"4k25",3840,2160,25,2520,2250}
};
const struct mode *selected;
static volatile sig_atomic_t done;
static void stop(int s){(void)s;done=1;}
#define TRY(x) do{int e=(x);if(e){printf("FAIL %s %08x\n",#x,e);goto out;}}while(0)
#ifdef AGENT
extern int run_take(void);
extern volatile sig_atomic_t quit;
static void both(int sig){stop(sig);quit=1;}
#define main stream_pipeline
#endif
int main(int argc,char **argv){
 setbuf(stdout,NULL);
 if(argc!=3)return 2;
 for(unsigned k=0;k<sizeof(modes)/sizeof(modes[0]);k++)if(!strcmp(argv[1],modes[k].id))selected=&modes[k];
 if(!selected)return 2;
 signal(SIGINT,stop);signal(SIGTERM,stop);signal(SIGPIPE,SIG_IGN);
#ifdef AGENT
 signal(SIGINT,both);signal(SIGTERM,both);
#endif
 unsigned w=selected->w,h=selected->h;
 int sys=0,vi=0,vp=0,bound=0,result=1;
 select_sensor();
 sample_vi_cfg cfg={0};ot_size sz={w,h};
 /* Reuse the SDK linear RAW10 template. Sensor callback object, geometry,
    MIPI, ISP, Bayer order and timing are all replaced for this board. */
 sample_comm_vi_init_vi_cfg(SC450AI_MIPI_4M_30FPS_10BIT,&sz,&cfg);
 cfg.mipi_info.divide_mode=LANE_DIVIDE_MODE_0;
 combo_dev_attr_t *rx=&cfg.mipi_info.combo_dev_attr;
 rx->devno=0;rx->input_mode=INPUT_MODE_MIPI;rx->data_rate=MIPI_DATA_RATE_X1;
 rx->img_rect.x=rx->img_rect.y=0;rx->img_rect.width=w;rx->img_rect.height=h;
 rx->mipi_attr.input_data_type=DATA_TYPE_RAW_10BIT;
 for(int k=0;k<4;k++)rx->mipi_attr.lane_id[k]=k;
 cfg.grp_info.fusion_grp_attr[0].cache_line=h;
 cfg.dev_info.dev_attr.in_size=sz;cfg.dev_info.dev_attr.component_mask[0]=0xfff00000;
 sample_vi_pipe_info *p=&cfg.pipe_info[0];p->pixel_rate=w==2560?410400000:283500000;
 p->pipe_attr.size=sz;p->pipe_attr.pixel_format=OT_PIXEL_FORMAT_RGB_BAYER_10BPP;
#ifdef AGENT
 extern int shot_kind;
 if(shot_kind==3)p->pipe_attr.compress_mode=OT_COMPRESS_MODE_NONE;
#endif
 p->chn_info[0].chn_attr.size=sz;p->chn_info[0].chn_attr.compress_mode=OT_COMPRESS_MODE_NONE;
 p->isp_info.isp_pub_attr=(ot_isp_pub_attr){.wnd_rect={0,0,w,h},.sns_size={w,h},.frame_rate=selected->fps,.bayer_format=OT_ISP_BAYER_BGGR,.wdr_mode=OT_WDR_MODE_NONE};
 ot_vb_cfg vb={0};vb.max_pool_cnt=32;
 vb.common_pool[0].blk_size=((w*h*2+1048575)/1048576+1)*1048576;
 vb.common_pool[0].blk_cnt=15;
#ifdef AGENT
 extern int burst_count;
 if(shot_kind==3)vb.common_pool[0].blk_cnt+=burst_count;
#endif
 ot_vpss_grp_attr grp={0};sample_vpss_chn_attr ch={0};
 sample_comm_vpss_get_default_grp_attr(&grp);grp.max_width=w;grp.max_height=h;
 sample_comm_vpss_get_default_chn_attr(&ch.chn_attr[0]);ch.chn_array_size=OT_VPSS_MAX_PHYS_CHN_NUM;
 ch.chn_enable[0]=TD_TRUE;ch.chn_attr[0].width=w;ch.chn_attr[0].height=h;
 ch.chn_attr[0].depth=7;ch.chn_attr[0].compress_mode=(selected->fps==60||selected->fps==26)?OT_COMPRESS_MODE_SEG_COMPACT:OT_COMPRESS_MODE_NONE;
#ifdef AGENT
 extern int idle_view;
 if(idle_view)ch.chn_attr[0].depth=1;
 ch.chn_enable[1]=TD_TRUE;ch.chn_attr[1]=ch.chn_attr[0];
 ch.chn_attr[1].width=idle_view?1280:640;ch.chn_attr[1].height=idle_view?720:360;ch.chn_attr[1].depth=1;
 ch.chn_attr[1].compress_mode=OT_COMPRESS_MODE_NONE;
 ch.chn_attr[1].frame_rate.src_frame_rate=selected->fps;
 ch.chn_attr[1].frame_rate.dst_frame_rate=idle_view?25:10;
 vb.common_pool[1].blk_size=idle_view?2097152:524288;vb.common_pool[1].blk_cnt=4;
#endif
 printf("Starting %s %ux%u @ %u\n",selected->id,w,h,selected->fps);
 TRY(sample_comm_sys_init_with_vb_supplement(&vb,0));sys=1;
 TRY(sample_comm_vi_set_vi_vpss_mode((selected->fps==60||selected->fps==26)?OT_VI_OFFLINE_VPSS_ONLINE:OT_VI_OFFLINE_VPSS_OFFLINE,OT_VI_AIISP_MODE_DEFAULT));
 TRY(sample_comm_vi_start_vi(&cfg));vi=1;
 TRY(sample_common_vpss_start(0,&grp,&ch));vp=1;
 TRY(sample_comm_vi_bind_vpss(0,0,0,0));bound=1;
#ifdef AGENT
 result=run_take();
#else
 unsigned count=0,limit=atoi(argv[2]);unsigned long long first=0,last=0;int misses=0;
 while(!done && (!limit||count<limit)){
   ot_video_frame_info f={0};int rc=ss_mpi_vpss_get_chn_frame(0,0,&f,700);
   if(rc){printf("no frame %08x\n",rc);if(++misses>=5)goto out;continue;}
   unsigned long long pts=f.video_frame.pts;
   if(count==0)printf("frame %ux%u fmt %d\n",f.video_frame.width,f.video_frame.height,f.video_frame.pixel_format);
   TRY(ss_mpi_vpss_release_chn_frame(0,0,&f));
   if(count==10)first=pts;
   if(count>10 && (count%30==0 || count+1==limit))printf("PTS %u %llu delta %lld avg %.4f\n",count,pts,pts-last,1000000.0*(count-10)/(pts-first));
   last=pts;count++;
 }
 result=0;
#endif
out:
 if(bound)sample_comm_vi_un_bind_vpss(0,0,0,0);
 if(vp)sample_common_vpss_stop(0,ch.chn_enable,ch.chn_array_size);
 if(vi)sample_comm_vi_stop_vi(&cfg);
 if(sys)sample_comm_sys_exit();
 printf("pipeline exit %d\n",result);return result;
}

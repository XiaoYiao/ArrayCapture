#include <stdatomic.h>
#include "modes.h"
#include "ss_mpi_sys_mem.h"
#include "ss_mpi_vb.h"
/* ArrayCapture owns the VI, ISP and encoder only while a client needs images. */
#include "ss_mpi_vi.h"
#include "ss_mpi_isp.h"
#include "ss_mpi_awb.h"
#include "ss_mpi_ae.h"
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <unistd.h>
#include <errno.h>
#include <signal.h>
#include <time.h>
#include <poll.h>
#include <pthread.h>
#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include "ss_mpi_sys.h"
#include "ss_mpi_vpss.h"
#include "ss_mpi_venc.h"

enum { GROUP=0, TAP=0, ENC=0, MAXPACK=256 };
typedef long long i64;
static struct sockaddr_in pc;
volatile sig_atomic_t quit;
static pthread_mutex_t mu=PTHREAD_MUTEX_INITIALIZER;
struct clock_sample { i64 offset,at,rtt; };
static struct clock_sample history[32];
static int have_enc,receiving;
static i64 pts(void) { td_u64 t; return ss_mpi_sys_get_cur_pts(&t)==0?(i64)t:-1; }
static void stop(int s) { (void)s; quit=1; }
static int connect_pc(int type) {
    int fd=socket(AF_INET,type,0);
    if(fd<0)return -1;
    struct timeval tv={3,0};
    setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof tv);
    if(type==SOCK_STREAM){int one=1;setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&one,sizeof one);}
    if(connect(fd,(struct sockaddr*)&pc,sizeof pc)){close(fd);return -1;}
    return fd;
}
static int tx(int fd,const void *data,size_t n){
    const char *p=data;
    while(n){ssize_t k=send(fd,p,n,MSG_NOSIGNAL);if(k<0&&errno==EINTR)continue;
        if(k<=0)return -1;p+=k;n-=(size_t)k;}
    return 0;
}
static int line(int fd,char *s,size_t n){
    for(size_t i=0;!quit && i+1<n;i++){
        struct pollfd p={fd,POLLIN,0};int v;
        /* The supervisor alarm checks the independent thermal guard. An
         * interrupted wait is not a peer disconnect or a partial command. */
        do{v=poll(&p,1,250);}while(!quit && (v==0||(v<0&&errno==EINTR)));
        if(v<=0||quit)return -1;
        ssize_t got;
        do{got=recv(fd,s+i,1,0);}while(got<0&&errno==EINTR&&!quit);
        if(got!=1)return -1;
        if(s[i]=='\n'){s[i]=0;return 0;}
    }return -1;
}
/* Four timestamps in microseconds. The low-RTT sample expires, so a stale
 * offset cannot carry an entire take. Both device timestamps use the MPI PTS clock. */
static void *clock_worker(void *unused){
    (void)unused;int fd=-1;unsigned j=0;
    while(!quit){
        if(fd<0)fd=connect_pc(SOCK_DGRAM);
        char buf[160];i64 a=pts(),echo,b,c;
        if(fd>=0 && a>=0){
            int n=snprintf(buf,sizeof buf,"TIME %lld",a);
            if(send(fd,buf,n,0)<0){close(fd);fd=-1;continue;}
            struct pollfd p={fd,POLLIN,0};
            if(poll(&p,1,100)>0){
                n=recv(fd,buf,sizeof(buf)-1,0);i64 d=pts();
                if(n>0){buf[n]=0;
                    if(sscanf(buf,"TIME %lld %lld %lld",&echo,&b,&c)==3&&echo==a&&d>=a&&c>=b){
                        i64 r=(d-a)-(c-b);
                        if(r>=0&&r<10000){
                            pthread_mutex_lock(&mu);
                            history[j++%32]=(struct clock_sample){((b-a)+(c-d))/2,d,r};
                            pthread_mutex_unlock(&mu);
                        }
                    }
                }
            }
        }
        usleep(90000);
    }
    if(fd>=0)close(fd);return NULL;
}
static int clock_now(struct clock_sample *best){
    i64 now=pts();int count=0;best->rtt=100000;
    pthread_mutex_lock(&mu);
    for(int i=0;i<32;i++){
        struct clock_sample s=history[i];
        if(s.at>0&&now>=s.at&&now-s.at<2000000){
            count++;if(s.rtt<best->rtt)*best=s;
        }
    }
    pthread_mutex_unlock(&mu);
    return count>=4&&best->rtt<=5000?0:-1;
}
#define CHECK(x) do{int rc=(x);if(rc){fprintf(stderr,"%s failed 0x%08x\n",#x,(unsigned)rc);return -1;}}while(0)
static void cleanup(void){
    if(receiving)ss_mpi_venc_stop_chn(ENC);
    if(have_enc)ss_mpi_venc_destroy_chn(ENC);
}
static int gop_seconds=1;
static atomic_llong last_utc,last_pts,last_rtt,last_index,queued_bytes;
static atomic_uint last_hold,link_retries;
extern int burst_count;
static int prepare(int photo,unsigned rate){
    ot_vpss_chn_attr base={0}; CHECK(ss_mpi_vpss_get_chn_attr(GROUP,0,&base));
    if(base.width!=selected->w||base.height!=selected->h)return -1;
    if(photo==3){
        ot_vi_frame_dump_attr dump={.enable=TD_TRUE,.depth=burst_count?burst_count:2};
        CHECK(ss_mpi_vi_set_pipe_frame_dump_attr(0,&dump));
        return 0;
    }
    if(photo==2){
        if(base.dynamic_range!=OT_DYNAMIC_RANGE_SDR8 ||
           (base.pixel_format!=OT_PIXEL_FORMAT_YVU_SEMIPLANAR_420 &&
            base.pixel_format!=OT_PIXEL_FORMAT_YUV_SEMIPLANAR_420))return -1;
        return 0;
    }
    ot_venc_chn_attr a={0};
    int avc=selected->w==2560||!strcmp(selected->id,"4k26avc");
    a.venc_attr.type=photo?OT_PT_JPEG:avc?OT_PT_H264:OT_PT_H265;
    if(avc)a.venc_attr.profile=2;
    a.venc_attr.max_pic_width=a.venc_attr.pic_width=selected->w;
    a.venc_attr.max_pic_height=a.venc_attr.pic_height=selected->h;
    a.venc_attr.buf_size=photo?12582912:6291456;a.venc_attr.is_by_frame=TD_TRUE;
    a.gop_attr.gop_mode=OT_VENC_GOP_MODE_NORMAL_P;
    if(photo){a.venc_attr.jpeg_attr.recv_mode=OT_VENC_PIC_RECV_SINGLE;}
    else{
        a.venc_attr.h265_attr.frame_buf_ratio=75;
        a.gop_attr.normal_p.ip_qp_delta=2;
        a.rc_attr.rc_mode=avc?OT_VENC_RC_MODE_H264_CBR:OT_VENC_RC_MODE_H265_CBR;
        a.rc_attr.h265_cbr=(ot_venc_h265_cbr){.gop=selected->fps*gop_seconds,.stats_time=1,.src_frame_rate=selected->fps,.dst_frame_rate=selected->fps,.bit_rate=rate};
    }
    CHECK(ss_mpi_venc_create_chn(ENC,&a));have_enc=1;
    if(photo){ot_venc_jpeg_param p={0};CHECK(ss_mpi_venc_get_jpeg_param(ENC,&p));p.qfactor=97;CHECK(ss_mpi_venc_set_jpeg_param(ENC,&p));}
    if(!photo){
        ot_venc_rc_param r={0};CHECK(ss_mpi_venc_get_rc_param(ENC,&r));
        r.first_frame_start_qp=32;if(avc)r.h264_cbr_param.max_reencode_times=0;else r.h265_cbr_param.max_reencode_times=0;
        CHECK(ss_mpi_venc_set_rc_param(ENC,&r));
    }
    ot_venc_start_param start={.recv_pic_num=photo?1:-1};
    CHECK(ss_mpi_venc_start_chn(ENC,&start));receiving=1;
    return 0;
}
#include "video_buffer.inc"
static int output(int fd,i64 local,i64 stamp,i64 rtt,unsigned seq,int photo,unsigned held_ms){
    int vfd=ss_mpi_venc_get_fd(ENC);if(vfd<0)return -1;
    struct pollfd p={vfd,POLLIN,0};if(poll(&p,1,1500)<=0){fprintf(stderr,"encoder timeout\n");return -1;}
    ot_venc_chn_status st={0};CHECK(ss_mpi_venc_query_status(ENC,&st));
    if(!st.cur_packs||st.cur_packs>MAXPACK){fprintf(stderr,"pack count %u\n",st.cur_packs);return -1;}
    ot_venc_pack pk[MAXPACK]={0};ot_venc_stream stream={.pack=pk,.pack_cnt=st.cur_packs};
    CHECK(ss_mpi_venc_get_stream(ENC,&stream,500));
    int rc=-1;size_t len=0;
    for(unsigned i=0;i<stream.pack_cnt;i++){
        if(pk[i].offset>pk[i].len||!pk[i].addr)goto done;
        len+=pk[i].len-pk[i].offset;
    }
    if(pk[0].pts!=(td_u64)local){fprintf(stderr,"encoder timestamp mismatch %lld vs %lld\n",(i64)pk[0].pts,local);goto done;}
    if(!len||len>16*1024*1024)goto done;
    char header[160];int n=snprintf(header,sizeof header,"FRAME %u %lld %lld %lld %zu\n",seq,local,stamp,rtt,len);
    if(!photo&&buffered)n=snprintf(header,sizeof header,"FRAME %u %lld %lld %lld %zu %u\n",seq,local,stamp,rtt,len,held_ms);
    if(!photo){rc=enqueue(header,n,&stream,len);goto done;}
    if(tx(fd,header,n))goto done;
    for(unsigned i=0;i<stream.pack_cnt;i++)
        if(tx(fd,pk[i].addr+pk[i].offset,pk[i].len-pk[i].offset))goto done;
    rc=0;
done:
    if(ss_mpi_venc_release_stream(ENC,&stream)!=0)rc=-1;
    return rc;
}
/* Retain one ISP frame in the VPSS pool during transfer. Send only visible
 * rows, without padding. No extra full-frame copy in the small Linux heap. */
static int plane(int fd,td_phys_addr_t addr,unsigned stride,unsigned rows,unsigned visible){
    if(!addr||stride<3840||stride>16384)return -1;
    unsigned size=stride*rows;
    unsigned char *p=ss_mpi_sys_mmap(addr,size);
    if(!p||p==(void*)-1)return -1;
    int rc=0;
    if(stride==visible)rc=tx(fd,p,size);
    else for(unsigned y=0;y<rows&&!rc;y++)rc=tx(fd,p+y*stride,visible);
    if(ss_mpi_sys_munmap(p,size)!=0)return -1;
    return rc;
}
static int uncompressed(int fd,const ot_video_frame *f,i64 stamp,i64 rtt){
    if(f->width!=3840||f->height!=2160||f->compress_mode!=OT_COMPRESS_MODE_NONE||
       f->video_format!=OT_VIDEO_FORMAT_LINEAR||f->dynamic_range!=OT_DYNAMIC_RANGE_SDR8)return -1;
    const char *fmt;
    if(f->pixel_format==OT_PIXEL_FORMAT_YVU_SEMIPLANAR_420)fmt="nv21";
    else if(f->pixel_format==OT_PIXEL_FORMAT_YUV_SEMIPLANAR_420)fmt="nv12";
    else return -1;
    const char *matrix=f->color_gamut==OT_COLOR_GAMUT_BT601?"bt601":
        f->color_gamut==OT_COLOR_GAMUT_BT709?"bt709":
        f->color_gamut==OT_COLOR_GAMUT_BT2020?"bt2020":"unknown";
    char h[160];
    int n=snprintf(h,sizeof h,"FRAME 0 %lld %lld %lld 12441600 %s %s\n",(i64)f->pts,stamp,rtt,fmt,matrix);
    return tx(fd,h,n)||plane(fd,f->phys_addr[0],f->stride[0],2160,3840)||
           plane(fd,f->phys_addr[1],f->stride[1],1080,3840);
}
/* Feed VPSS, drain VENC and transmit independently. Validate the encoder PTS
 * against each queued input to catch any silent drops. */
struct ticket {i64 local,stamp,rtt;unsigned seq,held_ms;};
static struct {
    pthread_mutex_t lock;pthread_cond_t wake;
    struct ticket ring[32];unsigned head,tail;int done,failed,fd;
    pthread_t thread;
} enc={.lock=PTHREAD_MUTEX_INITIALIZER,.wake=PTHREAD_COND_INITIALIZER};
static int submit(i64 local,i64 stamp,i64 rtt,unsigned seq,unsigned held_ms){
    pthread_mutex_lock(&enc.lock);
    if(enc.failed||enc.tail-enc.head>=32){pthread_mutex_unlock(&enc.lock);return -1;}
    enc.ring[enc.tail++%32]=(struct ticket){local,stamp,rtt,seq,held_ms};
    pthread_cond_signal(&enc.wake);pthread_mutex_unlock(&enc.lock);return 0;
}
static void *drain(void *unused){
    (void)unused;
    for(;;){
        pthread_mutex_lock(&enc.lock);
        while(!enc.done && enc.head==enc.tail)pthread_cond_wait(&enc.wake,&enc.lock);
        if(enc.head==enc.tail){pthread_mutex_unlock(&enc.lock);return NULL;}
        struct ticket t=enc.ring[enc.head++%32];pthread_mutex_unlock(&enc.lock);
        if(output(enc.fd,t.local,t.stamp,t.rtt,t.seq,0,t.held_ms)){
            fprintf(stderr,"encoder drain failed frame %u\n",t.seq);
            pthread_mutex_lock(&enc.lock);enc.failed=1;pthread_mutex_unlock(&enc.lock);return NULL;
        }
    }
}
#include "thermal.inc"
/* A still from the VI pipe, upstream of demosaic, VPSS and all video encoders.
 * Preserve the native row bytes. Refuse unexpected compression or geometry. */
static int raw_still(int fd,const ot_video_frame *f,i64 stamp,i64 rtt){
    unsigned stride=f->stride[0];
    fprintf(stderr,"VI still %ux%u format=%u compression=%u stride=%u pts=%lld\n",
        f->width,f->height,f->pixel_format,f->compress_mode,stride,(i64)f->pts);
    if(f->width!=3840||f->height!=2160||f->pixel_format!=OT_PIXEL_FORMAT_RGB_BAYER_10BPP||
        f->compress_mode!=OT_COMPRESS_MODE_NONE||stride<4800||stride>7680||!f->phys_addr[0])return -1;
    ot_isp_dng_image_static_info d={0};ot_isp_wb_info wb={0};ot_isp_exp_info ae={0};
    ss_mpi_isp_get_dng_image_static_info(0,&d);
    ss_mpi_isp_query_wb_info(0,&wb);ss_mpi_isp_query_exposure_info(0,&ae);
    char meta[420];int m=snprintf(meta,sizeof meta,"RAWMETA %u %u %u %u %u %u",
        ae.exp_time,ae.iso,wb.r_gain,wb.gr_gain,wb.b_gain,d.calibration_illuminant2);
    for(int k=0;k<9;k++)m+=snprintf(meta+m,sizeof(meta)-m," %d",
        d.color_matrix2[k].denominator?(int)(10000LL*d.color_matrix2[k].numerator/d.color_matrix2[k].denominator):0);
    meta[m++]='\n';
    if(tx(fd,meta,m))return -1;
    char h[180];int n=snprintf(h,sizeof h,"FRAME 0 %lld %lld %lld %u bggr10 %u\n",
        (i64)f->pts,stamp,rtt,stride*2160,stride);
    return tx(fd,h,n)||plane(fd,f->phys_addr[0],stride,2160,stride);
}
static int release_input(int photo,ot_video_frame_info *f){
    return photo==3?ss_mpi_vi_release_pipe_frame(0,f):ss_mpi_vpss_release_chn_frame(GROUP,TAP,f);
}
/* Match a reduced preview frame to its submitted recording frame by sensor PTS.
   Keep the MOV frame grid separate from the measured UTC capture timestamp. */
struct tc_entry { i64 local,utc,index; unsigned held; };
static struct tc_entry tc_ring[64];
static unsigned tc_head;
static void remember_tc(i64 local,i64 stamp,i64 start,unsigned seq,unsigned held){
    i64 index=(start*selected->fps+500000)/1000000+seq;
    pthread_mutex_lock(&mu);
    tc_ring[tc_head++%64]=(struct tc_entry){local,stamp,index,held};
    pthread_mutex_unlock(&mu);
}
static int acquire(int fd,int photo){
    unsigned tripped=0;
    char buf[160];struct clock_sample cs,last_sync={0};
    unsigned warm=0,seq=0;int ready=0;i64 start=0,end=0,last=0;
    while(!quit){
        if(blocked()){
            if(!tripped)tripped=seconds_now();
            /* Allow the PC to schedule one common stop and drain the encoders. */
            if(!start||photo||heat->critical||seconds_now()-tripped>=3)return seq?(int)seq:-1;
        }
        ot_video_frame_info f={0};
        CHECK(photo==3?ss_mpi_vi_get_pipe_frame(0,&f,1000):ss_mpi_vpss_get_chn_frame(GROUP,TAP,&f,1000));
        /* Recheck the trigger after the blocking frame wait. Otherwise a
           command arriving during that wait could cost a full frame. */
        struct pollfd cmd={fd,POLLIN,0};
        int pending=poll(&cmd,1,0);
        int invalid=pending<0;
        if(pending){
            if(pending<0||line(fd,buf,sizeof buf))invalid=1;
            else if(!start&&ready&&sscanf(buf,"GO %lld",&start)==1&&start>0){}
            else if(start&&!photo&&sscanf(buf,"STOP %lld",&end)==1&&end>start){}
            else invalid=1;
        }
        if(invalid){release_input(photo,&f);return -1;}
        i64 local=f.video_frame.pts;int good=clock_now(&cs)==0;
        unsigned held_ms=0;
        if(good)last_sync=cs;
        else if(buffered&&!photo&&seq&&last_sync.at){
            i64 age=pts()-last_sync.at;
            if(age>=0&&age<=12000000){
                cs=last_sync;good=1;held_ms=(unsigned)(age/1000)+1;
            }else failure="clock_expired";
        }
        i64 stamp=good?local+cs.offset:0;
        /* All cameras receive the same integral frame window. Independent
           oscillators can cross a half-frame boundary near STOP. Finish on the
           common count, with a hard time bound if acquisition fell behind.
           Retain every actual PTS for the host drift and cadence audit. */
        i64 planned=end?((end-start)*selected->fps+500000)/1000000:0;
        int finish=end&&((i64)seq>=planned||stamp>=end+50000);
        int use=start&&good&&stamp>=start-(500000/selected->fps)&&!finish;
        if(use&&!photo&&seq%300==0)fprintf(stderr,"input %u latency_us=%lld\n",seq,pts()-local);
        int sent=0;
        if(use)sent=photo==3?raw_still(fd,&f.video_frame,stamp,cs.rtt):photo==2?uncompressed(fd,&f.video_frame,stamp,cs.rtt):ss_mpi_venc_send_frame(ENC,&f,500);
        CHECK(release_input(photo,&f));
        if(sent||(!good&&ready)||local<=last){
            fprintf(stderr,"capture interrupted sent=%d clock=%d pts=%lld previous=%lld\n",sent,good,local,last);
            return -1;
        }
        last=local;
        if(!ready&&good&&++warm>=selected->fps){
            if(!photo&&reserve_video())return -1;
            int n=buffered?snprintf(buf,sizeof buf,"READY %lld %zu\n",stamp,q.capacity):
                           snprintf(buf,sizeof buf,"READY %lld\n",stamp);
            if(tx(fd,buf,n))return -1;
            ready=1;
        }
        if(finish)break;
        if(!use)continue;
        if(photo>=2){seq=1;break;}
        if(photo?output(fd,local,stamp,cs.rtt,seq,photo,0):submit(local,stamp,cs.rtt,seq,held_ms))return -1;
        if(!photo){
            remember_tc(local,stamp,start,seq,held_ms);
            atomic_store(&last_pts,local);atomic_store(&last_rtt,cs.rtt);atomic_store(&last_hold,held_ms);
            atomic_store(&last_utc,stamp);atomic_store(&last_index,seq+1);
        }
        seq++;
        if(photo)break;
    }
    if(quit||!seq)return -1;
    return (int)seq;
}
#include "burst.inc"
static int link_fd;
int shot_kind;
static unsigned bitrate;
extern int stream_pipeline(int,char **);
static int record(int fd,int photo,unsigned rate){
    char buf[160];if(prepare(photo,rate))return -1;
    q.done=q.failed=0;q.fd=fd;
    if(!photo){
        struct timeval timeout={30,0};
        setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof timeout);
    }
    if(!photo&&pthread_create(&q.thread,NULL,sender,NULL))return -1;
    enc.fd=fd;
    if(!photo&&pthread_create(&enc.thread,NULL,drain,NULL))return -1;
    int seq=burst_count?burst(fd):acquire(fd,photo);
    if(!photo){
        pthread_mutex_lock(&enc.lock);enc.done=1;pthread_cond_signal(&enc.wake);pthread_mutex_unlock(&enc.lock);
        pthread_join(enc.thread,NULL);
        pthread_mutex_lock(&q.lock);q.done=1;pthread_cond_signal(&q.wake);pthread_mutex_unlock(&q.lock);
        pthread_join(q.thread,NULL);
        free_video();
        fprintf(stderr,"video DDR peak=%zu capacity=%zu\n",q.peak,q.capacity);
        if(q.failed||enc.failed||seq<=0){
            if(buffered&&!q.failed){
                int n=snprintf(buf,sizeof buf,"ERROR %s %zu\n",failure,q.peak);
                tx(fd,buf,n);
            }
            return -1;
        }
    }
    if(photo==3){
        ot_vi_frame_dump_attr off={0};
        CHECK(ss_mpi_vi_set_pipe_frame_dump_attr(0,&off));
    }
    if(seq<=0)return -1;
    if(buffered)snprintf(buf,sizeof buf,"DONE %d %zu\n",seq,q.peak);
    else snprintf(buf,sizeof buf,"DONE %d\n",seq);
    return tx(fd,buf,strlen(buf));
}
#include "rejoin.inc"
#include "preview.inc"
int run_take(void){return native_session();}
#include "supervisor.inc"

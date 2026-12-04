/* Native ArrayCapture service. Restrict to the configured controller and
 * require the expected camera ID on every request. No filesystem media cache. */
#include "exposure.inc"
#include "look.inc"
#include <fcntl.h>
#include "update.inc"
static const char *camera_id;
int idle_view;
static atomic_int clients;
static pthread_mutex_t jpeg_lock[2]={PTHREAD_MUTEX_INITIALIZER,PTHREAD_MUTEX_INITIALIZER};
static int jpeg_init(int ch){
    ot_venc_chn_attr a={0};
    a.venc_attr.type=OT_PT_JPEG;
    a.venc_attr.max_pic_width=a.venc_attr.pic_width=ch?(idle_view?1280:640):3840;
    a.venc_attr.max_pic_height=a.venc_attr.pic_height=ch?(idle_view?720:360):2160;
    a.venc_attr.buf_size=ch?2097152:12582912;
    a.venc_attr.is_by_frame=TD_TRUE;
    a.venc_attr.jpeg_attr.recv_mode=OT_VENC_PIC_RECV_SINGLE;
    a.gop_attr.gop_mode=OT_VENC_GOP_MODE_NORMAL_P;
    CHECK(ss_mpi_venc_create_chn(ch,&a));
    ot_venc_jpeg_param j={0};
    CHECK(ss_mpi_venc_get_jpeg_param(ch,&j));j.qfactor=ch?78:92;
    CHECK(ss_mpi_venc_set_jpeg_param(ch,&j));
    ot_venc_start_param start={.recv_pic_num=-1};
    CHECK(ss_mpi_venc_start_chn(ch,&start));return 0;
}
/* APP15 keeps legacy JPEG readers and the length-prefixed transport compatible.
   Payload is ASCII: ACTC1 utc_us fps MOV_absolute_frame_or_minus_one holdover_ms PTS. */
static size_t frame_tag(unsigned char *out,i64 local){
    struct tc_entry e={local,0,-1,0};
    for(int attempt=0;attempt<4;attempt++){
        pthread_mutex_lock(&mu);
        unsigned seen=tc_head;
        for(unsigned i=0;i<64;i++)if(local>0&&tc_ring[i].local==local){e=tc_ring[i];break;}
        pthread_mutex_unlock(&mu);
        if(e.index>=0||!seen||attempt==3)break;
        usleep(1000);
    }
    if(e.index<0){
        struct clock_sample cs;
        if(local>0&&!clock_now(&cs))e.utc=local+cs.offset;
    }
    int n=snprintf((char*)out+4,112,"ACTC1 %lld %u %lld %u %lld",e.utc,selected->fps,e.index,e.held,local);
    if(n<1||n>=112)return 0;
    out[0]=255;out[1]=239;out[2]=0;out[3]=n+2;
    return n+4;
}
static int jpeg_send(int sock,int ch,int first){
    unsigned char *data=NULL;size_t len=0;i64 local=0;
    pthread_mutex_lock(&jpeg_lock[ch]);
    ot_video_frame_info f={0};
    if(first){
        for(int k=0;k<3&&!ss_mpi_vpss_get_chn_frame(0,ch,&f,0);k++)
            ss_mpi_vpss_release_chn_frame(0,ch,&f);
    }
    if(ss_mpi_vpss_get_chn_frame(0,ch,&f,500))goto end;
    local=f.video_frame.pts;
    int rc=ss_mpi_venc_send_frame(ch,&f,200);
    ss_mpi_vpss_release_chn_frame(0,ch,&f);
    if(rc)goto end;
    ot_venc_pack pk[MAXPACK]={0};ot_venc_stream s={.pack=pk,.pack_cnt=MAXPACK};
    if(ss_mpi_venc_get_stream(ch,&s,800))goto end;
    if(!s.pack_cnt||pk[0].pts!=(td_u64)local)goto release;
    for(unsigned k=0;k<s.pack_cnt;k++){
        if(!pk[k].addr||pk[k].offset>pk[k].len)goto release;
        len+=pk[k].len-pk[k].offset;
    }
    if(!len||len>(ch?2097152u:12582912u))goto release;
    data=malloc(len);
    if(data){
        size_t pos=0;
        for(unsigned k=0;k<s.pack_cnt;k++){
            size_t n=pk[k].len-pk[k].offset;
            memcpy(data+pos,pk[k].addr+pk[k].offset,n);pos+=n;
        }
    }
release:
    ss_mpi_venc_release_stream(ch,&s);
end:
    pthread_mutex_unlock(&jpeg_lock[ch]);
    if(!data)return -1;
    unsigned char header[118]={255,216};
    size_t tag=frame_tag(header+2,local);
    if(len<2||data[0]!=255||data[1]!=216||len+tag>(ch?2097152u:12582912u)){free(data);return -1;}
    uint32_t n=htonl((uint32_t)(len+tag));
    int result=tx(sock,&n,4)||tx(sock,header,2+tag)||tx(sock,data+2,len-2);
    free(data);return result;
}
static int listener=-1,first_fd=-1;
static char first_cmd[112];
static atomic_uint last_view;
static int request(int fd,char *cmd){
    for(unsigned i=0;i<111;i++){
        if(recv(fd,cmd+i,1,0)!=1)return -1;
        if(cmd[i]=='\n'){cmd[i]=0;return 0;}
    }
    return -1;
}
static int read_op(const char *cmd,char *op,char *id,unsigned *us,unsigned *iso){
    char tail;
    return sscanf(cmd,"%11s %35s %u %u %c",op,id,us,iso,&tail);
}
static void *client(void *arg){
    int fd=(int)(intptr_t)arg;
    char cmd[112],op[12],id[36];unsigned us=0,iso=0;
    if(fd<0){fd=first_fd;strcpy(cmd,first_cmd);}
    else if(request(fd,cmd))goto done;
    if(blocked())goto done;
    int n=read_op(cmd,op,id,&us,&iso);
    if(n<2||strcmp(id,camera_id))goto done;
    if(!strcmp(op,"UPDATE")&&fd==first_fd)maintenance(fd);
    else if(!strcmp(op,"KLOG"))diagnostic_reply(fd);
    else if(!strcmp(op,"INFO"))health_reply(fd);
    else if(!strcmp(op,"LOOK"))look_reply(fd,NULL);
    else if(!strcmp(op,"COLOR")&&strlen(cmd)>strlen(id)+7)look_reply(fd,cmd+strlen(id)+7);
    else if(!strcmp(op,"TEMPSET")&&n==4&&selected&&valid_pair(us,iso)){
        pthread_mutex_lock(&ae_lock);int rc=apply_pair(us,iso);pthread_mutex_unlock(&ae_lock);
        if(!rc)tx(fd,"OK\n",3);
    }
    else if((n==2&&!strcmp(op,"GET"))||(n==4&&!strcmp(op,"SET"))){
        exposure_reply(fd,id,n==4,us,iso);
    }else if(n==2&&!strcmp(op,"FIND")){
        static const unsigned char burst[65536]={0};
        tx(fd,burst,sizeof burst);
    }else if(n==2&&selected&&(!strcmp(op,"LIVE")||!strcmp(op,"FRAME")||(!strcmp(op,"FULL")&&idle_view))){
        int stream=!strcmp(op,"LIVE"),ch=strcmp(op,"FULL")!=0,first=1;
        do{
            last_view=seconds_now();
            if(quit||blocked()||jpeg_send(fd,ch,first))break;
            first=0;
            /* Leave headroom for the original stream on a 100 Mbps link. */
            i64 backlog=atomic_load(&queued_bytes);
            if(stream&&!deferred&&backlog>4*MIB)
                usleep(backlog>24*MIB?350000:90000);
        }while(stream);
    }
done:
    close(fd);atomic_fetch_sub(&clients,1);return NULL;
}
static int listen_local(void){
    int fd=socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC,0),one=1;
    if(fd<0)return -1;
    setsockopt(fd,SOL_SOCKET,SO_REUSEADDR,&one,sizeof one);
    struct sockaddr_in a={.sin_family=AF_INET,.sin_port=htons(9862)};
    if(bind(fd,(struct sockaddr*)&a,sizeof a)||listen(fd,16)){close(fd);return -1;}
    return fd;
}
static int accept_local(int timeout){
    struct pollfd p={listener,POLLIN,0};
    if(poll(&p,1,timeout)<=0)return -1;
    struct sockaddr_in a;socklen_t sz=sizeof a;int fd=accept(listener,(struct sockaddr*)&a,&sz);
    if(fd<0)return -1;
    if(a.sin_addr.s_addr!=pc.sin_addr.s_addr||atomic_load(&clients)>=6){close(fd);return -1;}
    struct timeval tv={1,0};int one=1,size=131072;
    setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&tv,sizeof tv);
    setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof tv);
    setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&one,sizeof one);
    setsockopt(fd,SOL_SOCKET,SO_SNDBUF,&size,sizeof size);
    return fd;
}
static void dispatch(int fd){
    pthread_t thread;atomic_fetch_add(&clients,1);
    if(pthread_create(&thread,NULL,client,(void*)(intptr_t)fd)){
        close(fd<0?first_fd:fd);atomic_fetch_sub(&clients,1);
    }else pthread_detach(thread);
}
static void *serve_local(void *unused){
    (void)unused;
    if(first_fd>=0)dispatch(-1);
    while(!quit){
        int fd=accept_local(100);
        if(fd>=0)dispatch(fd);
    }
    return NULL;
}
static int native_session(void){
    if(init_ae()||init_look()||jpeg_init(1)||(idle_view&&jpeg_init(0)))return -1;
    last_view=seconds_now();
    pthread_t server,clock;
    if(pthread_create(&clock,NULL,clock_worker,NULL))return -1;
    if(pthread_create(&server,NULL,serve_local,NULL)){quit=1;pthread_join(clock,NULL);return -1;}
    int rc=0;
    if(idle_view){
        while(!quit&&!blocked()&&seconds_now()-last_view<4)usleep(50000);
    }else{
        rc=bridged_record(link_fd,shot_kind,bitrate);
        cleanup();
    }
    quit=1;pthread_join(clock,NULL);pthread_join(server,NULL);
    for(int n=0;n<150&&atomic_load(&clients);n++)usleep(20000);
    if(atomic_load(&clients))_exit(1);
    for(int ch=idle_view?0:1;ch<=1;ch++){
        ss_mpi_venc_stop_chn(ch);ss_mpi_venc_destroy_chn(ch);
    }
    return rc!=0;
}

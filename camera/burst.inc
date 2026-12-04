/* Hold VI buffer references in DDR while the VI continues exposing. */
int burst_count;static int burst_pre;
struct raw_slot {ot_video_frame_info frame;int held;unsigned stride;char meta[460];i64 pts,utc,rtt;};
static int snap_slot(struct raw_slot *s,ot_video_frame *f,struct clock_sample cs){
    unsigned stride=f->stride[0];
    if(f->width!=3840||f->height!=2160||f->pixel_format!=OT_PIXEL_FORMAT_RGB_BAYER_10BPP||
       f->compress_mode!=OT_COMPRESS_MODE_NONE||stride<4800||stride>7680||!f->phys_addr[0])return -1;
    s->stride=stride;s->pts=f->pts;s->utc=s->pts+cs.offset;s->rtt=cs.rtt;
    ot_isp_dng_image_static_info d={0};ot_isp_wb_info wb={0};ot_isp_exp_info ae={0};
    ss_mpi_isp_get_dng_image_static_info(0,&d);
    ss_mpi_isp_query_wb_info(0,&wb);ss_mpi_isp_query_exposure_info(0,&ae);
    int m=snprintf(s->meta,sizeof s->meta,"RAWMETA %u %u %u %u %u %u",ae.exp_time,ae.iso,wb.r_gain,wb.gr_gain,wb.b_gain,d.calibration_illuminant2);
    for(int k=0;k<9;k++)m+=snprintf(s->meta+m,sizeof(s->meta)-m," %d",d.color_matrix2[k].denominator?(int)(10000LL*d.color_matrix2[k].numerator/d.color_matrix2[k].denominator):0);
    strcpy(s->meta+m,"\n");return 0;
}
static int burst(int fd){
    struct raw_slot a[8]={0};int rc=-1,ready=0,warm=0,after=0;
    unsigned long long seen=0;i64 target=0,prev=0;
    char cmd[128];
    if(burst_count<2||burst_count>8||burst_pre<0||burst_pre>=burst_count)return -1;
    while(!quit&&!blocked()){
        ot_video_frame_info f={0};struct clock_sample cs;
        struct raw_slot *s=a+seen%burst_count;
        if(s->held){if(ss_mpi_vi_release_pipe_frame(0,&s->frame))break;s->held=0;}
        if(ss_mpi_vi_get_pipe_frame(0,&f,1000))break;
        if(clock_now(&cs)){
            ss_mpi_vi_release_pipe_frame(0,&f);
            if(ready)break;
            continue;
        }
        s->frame=f;s->held=1;
        int err=snap_slot(s,&f.video_frame,cs);
        if(err||s->pts<=prev)break;
        prev=s->pts;seen++;
        struct pollfd p={fd,POLLIN,0};
        if(poll(&p,1,0)>0){
            if(!ready||target||line(fd,cmd,sizeof cmd)||sscanf(cmd,"GO %lld",&target)!=1||target<=0)break;
        }
        if(!ready&&++warm>=25){
            int n=snprintf(cmd,sizeof cmd,"READY %lld\n",s->utc);
            if(tx(fd,cmd,n))break;
            ready=1;
        }
        if(target){
            after=0;
            while(after<burst_count && a[(seen-1-after)%burst_count].utc>=target)after++;
            if(after>burst_count-burst_pre)break;
        }
        if(after==burst_count-burst_pre){
            for(int j=0;j<burst_count;j++){
                s=a+(seen-burst_count+j)%burst_count;
                if(blocked()||quit||((s->utc<target)!=(j<burst_pre)))goto done;
                unsigned bytes=s->stride*2160;
                int n=snprintf(cmd,sizeof cmd,"FRAME %d %lld %lld %lld %u bggr10 %u\n",j,s->pts,s->utc,s->rtt,bytes,s->stride);
                if(tx(fd,s->meta,strlen(s->meta))||tx(fd,cmd,n)||plane(fd,s->frame.video_frame.phys_addr[0],s->stride,2160,s->stride))goto done;
            }
            rc=burst_count;break;
        }
    }
done:
    for(int j=0;j<8;j++)if(a[j].held)ss_mpi_vi_release_pipe_frame(0,&a[j].frame);
    return rc;
}

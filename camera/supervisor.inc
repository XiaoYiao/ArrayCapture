#include <sys/file.h>
static void watchdog(int sig){
    (void)sig;
    if(!heat->updated||seconds_now()-heat->updated>9)_exit(75);
    alarm(3);
}
static pid_t viewer;
static int control_fd=-1;
static void stop_view(void){
    if(viewer<=0)return;
    kill(viewer,SIGTERM);
    for(int i=0;i<75;i++){
        if(waitpid(viewer,NULL,WNOHANG)==viewer){viewer=0;return;}
        usleep(50000);
    }
    kill(viewer,SIGKILL);waitpid(viewer,NULL,0);viewer=0;
}
static pid_t launch(int fd,char *profile){
    pid_t parent=getpid(),pid=fork();
    if(pid==0){
        prctl(PR_SET_PDEATHSIG,SIGTERM);
        if(getppid()!=parent)_exit(1);
        if(fd<0 && control_fd>=0)close(control_fd);
        idle_view=fd<0;link_fd=fd;
        char *args[]={"pipeline",profile,"0",NULL};
        int rc=stream_pipeline(3,args);
        if(fd>=0){
            if(rc)tx(fd,"ERROR capture\n",14);
            close(fd);
        }
        _exit(rc!=0);
    }
    return pid;
}
static void maintain(void){
    if(viewer>0&&waitpid(viewer,NULL,WNOHANG)==viewer)viewer=0;
    if(quit||!permitted()){stop_view();return;}
    if(viewer>0)return;
    int fd=accept_local(0);
    if(fd<0)return;
    char op[12],id[36];unsigned u,i;
    if(request(fd,first_cmd)){close(fd);return;}
    int n=read_op(first_cmd,op,id,&u,&i);
    if(n<2||strcmp(id,camera_id)){close(fd);return;}
    first_fd=fd;
    if(n==2&&(!strcmp(op,"LIVE")||!strcmp(op,"FRAME")||!strcmp(op,"FULL"))){
        viewer=launch(-1,"4k25");
        close(fd);
    }else{
        atomic_fetch_add(&clients,1);
        client((void*)(intptr_t)-1);
    }
    first_fd=-1;
}
static int serve(int fd,const char *id){
    char buf[180],mode,profile[24];unsigned rate;
    snprintf(buf,sizeof buf,"HELLO %s YUV420 AC3 AVC1440 THERM1 NATIVE5 SLEEP6 RAW10 DDR7 STORE7 MAX80 TC8 PRO9 LINK9 4k26avc 4k26hevc 4k20 4k25 1440p60 1080p60\n",id);
    if(tx(fd,buf,strlen(buf)))return -1;
    unsigned resume=0;
    while(!quit){
        maintain();
        if(restart_requested)return -1;
        if(resume&&seconds_now()>=resume){
            int on=1;setsockopt(fd,SOL_SOCKET,SO_KEEPALIVE,&on,sizeof on);resume=0;
        }
        struct pollfd p[2]={{fd,POLLIN,0},{viewer>0?-1:listener,POLLIN,0}};
        int n=poll(p,2,100);
        if(n<0&&errno!=EINTR)return -1;
        if(n<=0||!p[0].revents)continue;
        if(line(fd,buf,sizeof buf))return -1;
        if(!strcmp(buf,"QUIET")||!strcmp(buf,"RESUME")){
            int on=!strcmp(buf,"RESUME");
            setsockopt(fd,SOL_SOCKET,SO_KEEPALIVE,&on,sizeof on);
            resume=on?0:seconds_now()+180;
            if(!on)stop_view();
            continue;
        }
        break;
    }
    if(quit)return -1;
    if(sscanf(buf,"ARM %c %u %23s",&mode,&rate,profile)!=3||
       (mode!='P'&&mode!='V'&&mode!='L'&&mode!='R')||rate<4000||rate>80000)return -1;
    if(strcmp(profile,"4k20")&&strcmp(profile,"4k25")&&(mode!='V'||(strcmp(profile,"1440p60")&&strcmp(profile,"1080p60")&&strcmp(profile,"4k26avc")&&strcmp(profile,"4k26hevc"))))return -1;
    if(!permitted())return -1;
    stop_view();
    if(!permitted())return -1;
    burst_count=burst_pre=0;gop_seconds=1;token[0]=0;
    char *opt=strstr(buf," BURST ");
    if(opt&&(mode!='R'||sscanf(opt," BURST %d %d",&burst_count,&burst_pre)!=2||burst_count<2||burst_count>8||burst_pre<0||burst_pre>=burst_count))return -1;
    opt=strstr(buf," GOP ");
    if(opt&&(sscanf(opt," GOP %d",&gop_seconds)!=1||gop_seconds<1||gop_seconds>4))return -1;
    opt=strstr(buf," LINK9 ");
    if(opt&&(mode!='V'||sscanf(opt," LINK9 %32[0-9a-f]",token)!=1||strlen(token)!=32))return -1;
    buffered=mode=='V'&&strstr(buf," DDR7")!=NULL;
    deferred=buffered&&strstr(buf," STORE7")!=NULL;
    shot_kind=mode=='R'?3:mode=='L'?2:mode=='P';bitrate=rate;
    pid_t child=launch(fd,profile);if(child<=0)return -1;
    int status=0;unsigned hot=0;
    for(;;){
        pid_t result=waitpid(child,&status,WNOHANG);
        if(result==child)break;
        if(result<0){if(errno==EINTR)continue;return -1;}
        if((blocked()||quit)&&!hot)hot=seconds_now();
        if(quit||(hot&&seconds_now()-hot>=4))kill(child,SIGTERM);
        if(hot&&seconds_now()-hot>=7)kill(child,SIGKILL);
        usleep(50000);
    }
    shutdown(fd,SHUT_RDWR);
    return WIFEXITED(status)?WEXITSTATUS(status):-1;
}
int main(int argc,char **argv){
    if(argc!=4)return 2;
    int lock=open("/run/arraycam.lock",O_RDWR|O_CREAT|O_CLOEXEC,0600);
    if(lock<0||flock(lock,LOCK_EX|LOCK_NB))return 1;
    int port=atoi(argv[2]);if(port<1024||port>65535||strlen(argv[3])>32)return 2;
    camera_id=argv[3];
    pc.sin_family=AF_INET;pc.sin_port=htons(port);
    if(inet_pton(AF_INET,argv[1],&pc.sin_addr)!=1)return 2;
    signal(SIGINT,stop);signal(SIGTERM,stop);signal(SIGPIPE,SIG_IGN);
    pid_t guard_pid=start_guard(argv[3]);if(guard_pid<0)return 1;
    listener=listen_local();if(listener<0)return 1;
    signal(SIGALRM,watchdog);alarm(12);
    while(!quit&&!restart_requested){
        maintain();
        if(restart_requested)break;
        int fd=connect_pc(SOCK_STREAM);
        if(fd>=0){
            int yes=1,secs=15,interval=5,tries=3;
            setsockopt(fd,SOL_SOCKET,SO_KEEPALIVE,&yes,sizeof yes);
            setsockopt(fd,IPPROTO_TCP,TCP_KEEPIDLE,&secs,sizeof secs);
            setsockopt(fd,IPPROTO_TCP,TCP_KEEPINTVL,&interval,sizeof interval);
            setsockopt(fd,IPPROTO_TCP,TCP_KEEPCNT,&tries,sizeof tries);
            control_fd=fd;serve(fd,argv[3]);control_fd=-1;close(fd);
        }
        for(int i=0;i<(fd<0?10:2)&&!quit&&!restart_requested;i++){maintain();usleep(100000);}
    }
    alarm(0);stop_view();
    kill(guard_pid,SIGTERM);waitpid(guard_pid,NULL,0);
    return restart_requested?76:0;
}

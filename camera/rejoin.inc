/* Replay up to two unacknowledged blocks. A fresh random token binds a
 * reconnect to this recording. Both directions use absolute byte offsets. */
extern unsigned ac_crc(const void *,size_t);
static char token[33];
static const char *camera_id;
static int exact_rx(int fd,void *data,size_t n){
    unsigned char *p=data;
    while(n){ssize_t k=recv(fd,p,n,0);if(k<0&&errno==EINTR)continue;if(k<=0)return -1;p+=k;n-=k;}
    return 0;
}
static int short_line(int fd,char *s,size_t n){
    for(size_t i=0;i+1<n;i++){if(exact_rx(fd,s+i,1))return -1;if(s[i]=='\n'){s[i]=0;return 0;}}
    return -1;
}
static int dial_again(void){
    int fd=socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC,0);
    if(fd<0)return -1;
    struct timeval tv={1,0};setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof tv);
    int one=1;setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&one,sizeof one);
    char hello[140];int n=snprintf(hello,sizeof hello,"HELLO %s JOIN9 %s\n",camera_id,token);
    if(connect(fd,(struct sockaddr*)&pc,sizeof pc)||tx(fd,hello,n)){close(fd);return -1;}
    return fd;
}
struct tunnel {int local,wire;};
enum { WINDOW=2, PAYLOAD=196608 };
struct part { i64 offset; unsigned n,crc; unsigned char data[PAYLOAD]; };
static int send_part(int fd,const struct part *b,i64 seen){
    char hdr[140];
    int len=snprintf(hdr,sizeof hdr,"BLOCK %lld %lld %u %u\n",b->offset,seen,b->n,b->crc);
    return tx(fd,hdr,len)||tx(fd,b->data,b->n);
}
static void *bridge(void *arg){
    struct tunnel t=*(struct tunnel*)arg;
    struct part *buf=calloc(WINDOW,sizeof *buf);
    int fd=t.wire,eof=0;
    unsigned since=0,head=0,count=0,on_wire=0;
    i64 sent=0,received=0;
    while(buf&&!quit){
        if(since&&seconds_now()-since>10)break;
        if(fd<0){
            usleep(110000);fd=dial_again();if(fd<0)continue;
            atomic_fetch_add(&link_retries,1);
        }
        if(!on_wire){
            struct timeval tv={2,0};
            setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&tv,sizeof tv);
            setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof tv);
        }
        /* Overlap CRC and the next write with the preceding acknowledgement.
           Drain a pending ACK before waiting for more local data or closing. */
        if(!eof&&on_wire==count&&count<WINDOW){
            struct pollfd p={t.local,POLLIN,0};
            int k=poll(&p,1,count?1:18);
            if(k<0&&errno==EINTR)continue;
            if(k<0)break;
            if(k||!count){
                struct part *b=&buf[(head+count)%WINDOW];
                int n=k?recv(t.local,b->data,PAYLOAD,0):0;
                if(k&&n<=0)eof=1;
                else{
                    while(n>0&&n<PAYLOAD&&poll(&p,1,1)>0){
                        int more=recv(t.local,b->data+n,PAYLOAD-n,0);
                        if(more<=0)break;
                        n+=more;
                    }
                    b->offset=sent;b->n=n;b->crc=ac_crc(b->data,n);sent+=n;count++;
                }
            }
        }
        if(!count)break;
        if(on_wire<count){
            if(send_part(fd,&buf[(head+on_wire)%WINDOW],received))goto retry;
            on_wire++;continue;
        }
        char reply[140],cmd[256];i64 ack,offset;unsigned m;
        if(short_line(fd,reply,sizeof reply))goto retry;
        if(!strcmp(reply,"CLOSE"))break;
        if(sscanf(reply,"ACK %lld %lld %u",&ack,&offset,&m)!=3||
           ack!=buf[head].offset+buf[head].n||m>sizeof cmd||offset<0||offset>received||
           (offset!=received&&received-offset!=m)||exact_rx(fd,cmd,m))goto retry;
        /* Two replies may contain the same unconfirmed GO or STOP. */
        if(offset==received&&m){
            if(tx(t.local,cmd,m))break;
            received+=m;
        }
        head=(head+1)%WINDOW;count--;on_wire--;since=0;continue;
retry:
        shutdown(fd,SHUT_RDWR);close(fd);fd=-1;on_wire=0;
        if(!since)since=seconds_now();
    }
    free(buf);if(fd>=0){shutdown(fd,SHUT_RDWR);close(fd);}close(t.local);return NULL;
}
static int bridged_record(int fd,int photo,unsigned rate){
    if(!token[0])return record(fd,photo,rate);
    int pair[2];if(socketpair(AF_UNIX,SOCK_STREAM,0,pair))return -1;
    struct tunnel t={pair[1],dup(fd)};pthread_t tid;
    if(t.wire<0||pthread_create(&tid,NULL,bridge,&t)){close(pair[0]);close(pair[1]);if(t.wire>=0)close(t.wire);return -1;}
    int rc=record(pair[0],photo,rate);
    shutdown(pair[0],SHUT_WR);pthread_join(tid,NULL);close(pair[0]);return rc;
}

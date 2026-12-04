/* CPU-only ring in board DDR. The encoder owns its DMA buffers separately.
 * Never recycle bytes still being sent. No flash files, no overwrites on overflow. */
enum {MIB=1024*1024, CHUNK=16*MIB, MAX_BLOCKS=14};
static int buffered,deferred;
static const char *_Atomic failure="capture";
static struct {
    pthread_mutex_t lock;
    pthread_cond_t wake;
    void *block[MAX_BLOCKS];
    td_phys_addr_t phys[MAX_BLOCKS];
    unsigned blocks;
    size_t capacity,read,bytes,peak;
    int done,failed,fd;
    pthread_t thread;
} q={.lock=PTHREAD_MUTEX_INITIALIZER,.wake=PTHREAD_COND_INITIALIZER};

static int reserve_video(void){
    /* Allocate after warm-up, once capture, ISP and both encoders are live.
       Hold a spare allocation during sizing to leave space for media drivers. */
    td_phys_addr_t spare_pa=0;
    void *spare=NULL;
    if(!ss_mpi_sys_mmz_alloc_cached(&spare_pa,&spare,"ac_spare",NULL,32*MIB)){
        while(q.blocks<MAX_BLOCKS){
            unsigned k=q.blocks;
            if(ss_mpi_sys_mmz_alloc_cached(&q.phys[k],&q.block[k],"ac_queue",NULL,CHUNK))break;
            q.blocks++;q.capacity+=CHUNK;
        }
        ss_mpi_sys_mmz_free(spare_pa,spare);
    }
    if(!q.capacity){
        q.block[0]=malloc(8*MIB);
        if(!q.block[0])return -1;
        q.capacity=8*MIB;
    }
    fprintf(stderr,"video DDR capacity=%zu MiB blocks=%u\n",q.capacity/MIB,q.blocks);
    return 0;
}
static void free_video(void){
    if(!q.blocks)free(q.block[0]);
    for(unsigned k=0;k<q.blocks;k++)ss_mpi_sys_mmz_free(q.phys[k],q.block[k]);
}
static size_t contiguous(size_t pos,size_t n){
    size_t left=CHUNK-pos%CHUNK;
    if(left>q.capacity-pos)left=q.capacity-pos;
    return n<left?n:left;
}
static unsigned char *at_byte(size_t pos){
    return (unsigned char*)q.block[pos/CHUNK]+pos%CHUNK;
}
static void append_bytes(const void *data,size_t n){
    const unsigned char *p=data;
    while(n){
        size_t pos=(q.read+q.bytes)%q.capacity,k=contiguous(pos,n);
        memcpy(at_byte(pos),p,k);
        q.bytes+=k;p+=k;n-=k;
    }
}
static void *sender(void *unused){
    (void)unused;pthread_mutex_lock(&q.lock);
    /* In store mode only occupancy is reported until capture has stopped.
       A small heartbeat also lets the PC stop all cameras before the first fills. */
    unsigned long long next=0;
    while(deferred&&!q.done){
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC,&now);
        unsigned long long ms=(unsigned long long)now.tv_sec*1000+now.tv_nsec/1000000;
        if(q.bytes&&ms>=next){
            char line[64];int n=snprintf(line,sizeof line,"FILL %zu\n",q.bytes);
            next=ms+200;
            pthread_mutex_unlock(&q.lock);
            int rc=tx(q.fd,line,n);
            pthread_mutex_lock(&q.lock);
            if(rc){q.failed=1;pthread_mutex_unlock(&q.lock);return NULL;}
        }
        if(!q.done)pthread_cond_wait(&q.wake,&q.lock);
    }
    for(;;){
        while(!q.bytes&&!q.done)pthread_cond_wait(&q.wake,&q.lock);
        if(!q.bytes)break;
        size_t n=contiguous(q.read,q.bytes);
        if(n>256*1024)n=256*1024;
        unsigned char *data=at_byte(q.read);
        pthread_mutex_unlock(&q.lock);
        int rc=tx(q.fd,data,n);
        pthread_mutex_lock(&q.lock);
        if(rc){q.failed=1;break;}
        q.read=(q.read+n)%q.capacity;q.bytes-=n;atomic_store(&queued_bytes,q.bytes);
    }
    pthread_mutex_unlock(&q.lock);return NULL;
}
static int enqueue(const char *hdr,size_t hn,const ot_venc_stream *s,size_t len){
    pthread_mutex_lock(&q.lock);
    if(q.failed||hn+len>q.capacity-q.bytes){
        failure=q.failed?"send_failed":"buffer_full";
        fprintf(stderr,"%s pending=%zu frame=%zu\n",failure,q.bytes,len);
        pthread_mutex_unlock(&q.lock);return -1;
    }
    append_bytes(hdr,hn);
    for(unsigned i=0;i<s->pack_cnt;i++){
        const ot_venc_pack *v=&s->pack[i];
        append_bytes(v->addr+v->offset,v->len-v->offset);
    }
    atomic_store(&queued_bytes,q.bytes);if(q.bytes>q.peak)q.peak=q.bytes;
    pthread_cond_signal(&q.wake);
    pthread_mutex_unlock(&q.lock);return 0;
}

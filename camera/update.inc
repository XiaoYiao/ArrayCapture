/* One-use challenges authenticate maintenance requests with a camera-specific
 * 32-byte secret provisioned locally. Never accept a pathname or shell command. */
#include <sys/stat.h>
#include <sys/statvfs.h>
extern void ac_mac(unsigned char*,const unsigned char*,const void*,size_t);
extern void ac_sha(unsigned char*,const void*,size_t);
static int restart_requested;
static void hex32(char *out,const unsigned char *p){
    static const char h[]="0123456789abcdef";
    for(int i=0;i<32;i++){out[2*i]=h[p[i]>>4];out[2*i+1]=h[p[i]&15];}out[64]=0;
}
static int read_key(const char *path,unsigned char key[32]){
    FILE *f=fopen(path,"rb");if(!f)return -1;
    int ok=fread(key,1,32,f)==32;fclose(f);return ok?0:-1;
}
static int write_new(const char *path,const void *data,size_t n){
    int fd=open(path,O_EXCL|O_CREAT|O_WRONLY|O_NOFOLLOW,0700);if(fd<0)return -1;
    size_t pos=0;
    while(pos<n){ssize_t k=write(fd,(char*)data+pos,n-pos);if(k<=0)break;pos+=k;}
    int ok=pos==n&&!fsync(fd);if(close(fd))ok=0;
    if(!ok)unlink(path);return ok?0:-1;
}
static void maintenance(int fd){
    if(selected||!permitted()||access("/etc/arraycam.ota",R_OK))return;
    unsigned char key[32],nonce[32],digest[32];char challenge[65],signature[65],expected[65],msg[300],cmd[190],op[12],hash[65],extra;
    unsigned size;
    if(read_key("/etc/arraycam.ota",key)||read_key("/dev/urandom",nonce))return;
    hex32(challenge,nonce);
    int n=snprintf(msg,sizeof msg,"CHALLENGE %s\n",challenge);
    if(tx(fd,msg,n)||short_line(fd,cmd,sizeof cmd)||sscanf(cmd,"%11s %u %64[0-9a-f] %64[0-9a-f] %c",op,&size,hash,signature,&extra)!=4||strlen(hash)!=64||strlen(signature)!=64)return;
    n=snprintf(msg,sizeof msg,"AC9 %s %s %s %u %s",camera_id,challenge,op,size,hash);
    ac_mac(digest,key,msg,n);memset(key,0,sizeof key);hex32(expected,digest);
    unsigned diff=0;for(int i=0;i<64;i++)diff|=expected[i]^signature[i];if(diff)return;
    struct stat st;
    if(stat("/root/arraycam",&st)||st.st_size<4096||st.st_size>3145728)return;
    unsigned char *data=malloc(3145728);if(!data)return;
    FILE *f=fopen("/root/arraycam","rb");if(!f)goto done;
    int ok=fread(data,1,st.st_size,f)==(size_t)st.st_size;fclose(f);if(!ok)goto done;
    ac_sha(digest,data,st.st_size);hex32(expected,digest);
    if(!strcmp(op,"BACKUP")){
        n=snprintf(msg,sizeof msg,"IMAGE %ld %s\n",(long)st.st_size,expected);
        if(!tx(fd,msg,n))tx(fd,data,st.st_size);
    }else if(!strcmp(op,"CONFIRM")&&!strcmp(hash,expected)){
        if(!unlink("/etc/arraycam.pending")||errno==ENOENT){sync();tx(fd,"OK\n",3);}
    }else if(!strcmp(op,"INSTALL")&&size>=4096&&size<=3145728&&access("/etc/arraycam.pending",F_OK)&&access("/root/arraycam.next",F_OK)){
        struct statvfs fs;
        if(statvfs("/root",&fs)||(unsigned long long)fs.f_bavail*fs.f_frsize<size+st.st_size+524288)goto done;
        if(tx(fd,"SEND\n",5)||exact_rx(fd,data,size))goto done;
        ac_sha(digest,data,size);hex32(expected,digest);
        if(strcmp(hash,expected)||memcmp(data,"\177ELF\1\1",6)||data[18]!=40||data[19]!=0||!permitted())goto done;
        if(write_new("/root/arraycam.next",data,size))goto done;
        unlink("/root/arraycam.rollback");
        if(link("/root/arraycam","/root/arraycam.rollback")||write_new("/etc/arraycam.pending",hash,64)){
            unlink("/root/arraycam.next");goto done;
        }
        sync();
        if(rename("/root/arraycam.next","/root/arraycam")){unlink("/etc/arraycam.pending");unlink("/root/arraycam.next");goto done;}
        sync();restart_requested=1;tx(fd,"RESTART\n",8);
    }
done:
    free(data);
}

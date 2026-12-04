#include <stdio.h>
#include "modes.h"
#include "sensor_common.h"
#include <sys/ioctl.h>
#include <linux/i2c.h>
#include <linux/i2c-dev.h>
static int regread(cis_i2c *bus,unsigned a){
 unsigned char cmd[2]={a>>8,a&255},data=0;
 struct i2c_msg msgs[2]={{bus->addr>>1,0,2,cmd},{bus->addr>>1,I2C_M_RD,1,&data}};
 struct i2c_rdwr_ioctl_data x={msgs,2};
 return ioctl(bus->fd,I2C_RDWR,&x)==2?data:-1;
}
static int set16(cis_info *c,unsigned a,unsigned v){
 if(cis_write_reg(&c->i2c,a,v>>8)||cis_write_reg(&c->i2c,a+1,v&255))return -1;
 return 0;
}
static int timing(cis_info *c){
 const struct mode *m=selected;
 /* Keep the known 27 MHz / four-lane RAW10 PLL and the analogue settings.
    These are candidate centre windows. Only measured PTS can qualify them. */
 printf("default 3200..3213:");for(unsigned a=0x3200;a<0x3214;a++)printf(" %02x",regread(&c->i2c,a));puts("");
 /* 1440p trial uses the faster PLL pair from the supplied 4-lane sensor
    table. Keep linear exposure and VC0. No voltage or SoC frequency changes. */
 if(m->w==2560){
   #include "clock_generated.inc"
   for(unsigned k=0;k<sizeof(pair)/sizeof(pair[0]);k++)if(cis_write_reg(&c->i2c,pair[k][0],pair[k][1]))return -1;
 }
 if(m->w!=3840){
   unsigned x=(3840-m->w)/2,y=(2160-m->h)/2;
   if(set16(c,0x3200,x)||set16(c,0x3202,y)||set16(c,0x3204,x+m->w+7)||set16(c,0x3206,y+m->h+7)||
      set16(c,0x3208,m->w)||set16(c,0x320a,m->h)||set16(c,0x3210,4)||set16(c,0x3212,4))return -1;
 }
 if(set16(c,0x320c,m->hts)||set16(c,0x320e,m->vts))return -1;
 if(cis_write_reg(&c->i2c,0x3e00,0)||cis_write_reg(&c->i2c,0x3e01,0x30)||cis_write_reg(&c->i2c,0x3e02,0))return -1;
 printf("Sensor window/timing readback 3200..3213:");
 for(unsigned a=0x3200;a<0x3214;a++)printf(" %02x",regread(&c->i2c,a));
 puts("");return 0;
}
#include "control_generated.inc"

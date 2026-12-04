#include "modes.h"
#include "sensor_generated.inc"
void select_sensor(void){
 cis_video_mode_tbl *t=&g_sc835hai_info[0].mode_tbl[0];
 t->width=selected->w;t->height=selected->h;t->max_fps=selected->fps;
 t->ver_lines=selected->vts;t->min_fps=(float)selected->fps*selected->vts/t->max_ver_lines;
 t->mode_name=selected->id;
}

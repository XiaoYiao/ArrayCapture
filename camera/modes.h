#pragma once
struct mode {const char *id;unsigned w,h,fps,hts,vts;};
extern const struct mode *selected;
void select_sensor(void);

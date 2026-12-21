#define _GNU_SOURCE
#define CL_TARGET_OPENCL_VERSION 120
#include <CL/cl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <unistd.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/mman.h>
#include <fcntl.h>
#include <time.h>
static volatile uint32_t *settings;
static double now(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC,&t);
    return t.tv_sec+t.tv_nsec*1e-9;
}
static int enabled(double start) {
    double t=now();
    return t-start<1890 && t-settings[0]<10 && settings[0]!=0;
}
#define OK(x) do { cl_int rc=(x); if(rc){fprintf(stderr,"OpenCL %d at line %d\n",rc,__LINE__);return 2;} } while(0)
static const char *src =
"__kernel void compute(__global float4 *dst, float b) {"
" uint i=get_global_id(0); float a=b+convert_float(i%256)*0.001f;"
" float4 x=(float4)(a,a+0.001f,a+0.002f,a+0.003f);"
" for(int k=0;k<512;k++){"
"  x=fma(x, (float4)(0.99991f,0.99987f,0.99971f,0.99993f), (float4)(0.00008f));"
"  x=fma(x, (float4)(0.99981f,0.99977f,0.99961f,0.99992f), (float4)(0.00011f));"
" } dst[i]=x; }";
int main(void) {
    if(prctl(PR_SET_PDEATHSIG,SIGTERM)||getppid()==1)return 1;
    int fd=open("control",O_RDONLY);
    if(fd<0)return 1;
    settings=mmap(NULL,12,PROT_READ,MAP_SHARED,fd,0);close(fd);
    if(settings==MAP_FAILED)return 1;
    double start=now();
    cl_platform_id platform; cl_device_id dev; cl_int err;
    OK(clGetPlatformIDs(1,&platform,NULL));
    OK(clGetDeviceIDs(platform,CL_DEVICE_TYPE_GPU,1,&dev,NULL));
    char name[512]={0}; OK(clGetDeviceInfo(dev,CL_DEVICE_NAME,sizeof name,name,NULL));
    cl_context ctx=clCreateContext(NULL,1,&dev,NULL,NULL,&err); OK(err);
    cl_command_queue queue=clCreateCommandQueue(ctx,dev,0,&err); OK(err);
    cl_program prog=clCreateProgramWithSource(ctx,1,&src,NULL,&err); OK(err);
    OK(clBuildProgram(prog,1,&dev,"",NULL,NULL));
    cl_kernel k=clCreateKernel(prog,"compute",&err);OK(err);
    size_t n=1048576,local=128;
    cl_mem dst=clCreateBuffer(ctx,CL_MEM_WRITE_ONLY,n*4*sizeof(float),NULL,&err);OK(err);
    OK(clSetKernelArg(k,0,sizeof dst,&dst));
    long count=0; double last=0;
    while(enabled(start)) {
        double t=now();
        float b=(float)(count%200)/1000.0f;
        OK(clSetKernelArg(k,1,sizeof b,&b));
        for(int i=0;i<4;i++) {OK(clEnqueueNDRangeKernel(queue,k,1,NULL,&n,&local,0,NULL,NULL));}
        OK(clFlush(queue)); usleep(2300);
        OK(clFinish(queue)); count+=4;
        if(t-last>5){
            float val[4];OK(clEnqueueReadBuffer(queue,dst,CL_TRUE,0,sizeof val,val,0,NULL,NULL));
            float ref=b;
            for(int i=0;i<512;i++){ref=fmaf(ref,0.99991f,0.00008f);ref=fmaf(ref,0.99981f,0.00011f);}
            if(!isfinite(val[0])||fabsf(val[0]-ref)>0.00001f)return 3;
            printf("%.2f %s %ld %.7f\n",t-start,name,count,val[0]);fflush(stdout);last=t;
        }
        double delay=(now()-t)*(100.0/settings[2]-1);
        if(delay>0)usleep((unsigned)fmin(50000,delay*1e6));
    }
    return 0;
}

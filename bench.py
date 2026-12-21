"""Bounded cyclictest runs, grouped by physical core. Always run unprivileged."""
import json
import math
import os
from collections import Counter, defaultdict
from pathlib import Path
import struct
import subprocess as sp
import time

from probe import SYS, read, require, topology, output


def batches(topo):
    # One logical CPU per physical core, at most eight RT workers per batch.
    groups = defaultdict(list)
    for c, siblings in sorted(topo.items()):
        groups[siblings].append(c)
    width = max(1, min(8, len(groups)-1))
    for index in range(max(map(len,groups.values()))):
        row = [v[index] for v in groups.values() if index < len(v)]
        for j in range(0,len(row),width):
            yield row[j:j+width]


def spare(topo, cpus):
    busy = {topo[c] for c in cpus}
    rest = {}
    for c in topo:
        if topo[c] not in busy:
            rest.setdefault(topo[c], c)
    return list(rest.values())[:2]


def parse(data, cpus, seconds):
    require(data['return_code']==0 and data['sysinfo']['realtime']==1 and
            data['resolution_in_ns']==0, 'cyclictest 状态、RT 标志或时间单位异常')
    ts = list(data['thread'].values())
    require(sorted(t['cpu'] for t in ts)==sorted(cpus), '实际测试核与请求不符')
    for t in ts:
        n = t['cycles']
        h = {int(k):v for k,v in t['histogram'].items()}
        require(any(h.values()) and abs(n-1000*seconds) <= max(30,seconds*2) and sum(h.values())==n and
                all(k>=0 and v>=0 for k,v in h.items()) and
                max(k for k,v in h.items() if v)==t['max'],
                f"CPU {t['cpu']} 数据不完整或直方图溢出，拒绝自动写入")
    return ts


def rank(threads):
    grouped = defaultdict(list)
    for t in threads:
        grouped[t['cpu']].append(t)
    scores = []
    for c, ts in grouped.items():
        h = Counter()
        for t in ts:
            h.update({int(k):v for k,v in t['histogram'].items()})
        n = sum(h.values())
        left = math.ceil(n*.999)
        for q in sorted(h):
            left -= h[q]
            if left<=0:
                break
        scores.append(dict(cpu=c, samples=n, max_us=max(k for k,v in h.items() if v), p999_us=q,
                           ge100=sum(v for k,v in h.items() if k>=100),
                           ge1000=sum(v for k,v in h.items() if k>=1000),
                           avg_us=round(sum(t['avg']*t['cycles'] for t in ts)/n,3)))
    return sorted(scores,key=lambda s:(s['ge1000']/s['samples'],s['max_us'],
                  s['ge100']/s['samples'],s['p999_us'],s['avg_us'],s['cpu']))


def shortlist(topo, scores):
    best = {}
    for s in scores:
        best.setdefault(topo[s['cpu']], s['cpu'])
    count = len(best)
    return list(best.values())[:min(6,max(1,count-1))]


class Monitor:
    def __init__(self, folder, gpu):
        self.folder = folder
        self.gpu = gpu
        self.sensors = []
        self.limit = 88.0
        for d in (SYS/'class/hwmon').glob('hwmon*'):
            if read(d/'name') in ('coretemp','k10temp','zenpower','cpu_thermal','soc_thermal'):
                for sensor in d.glob('temp*_input'):
                    self.sensors.append(sensor)
                    crit = read(sensor.with_name(sensor.name.replace('_input','_crit')))
                    if crit and int(crit)>0:
                        self.limit = min(self.limit, int(crit)/1000-10)
        if not self.sensors:
            self.sensors = [d/'temp' for d in (SYS/'class/thermal').glob('thermal_zone*')
                            if read(d/'type') in ('x86_pkg_temp','cpu-thermal','cpu_thermal')]
        require(self.sensors, '找不到可信 CPU 测温点，停止自动压力测试')
        sources = list((SYS/'class/power_supply').glob('*'))
        self.ac = [p/'online' for p in sources if read(p/'type') in ('Mains','USB','USB_C','USB_PD')]
        self.bat = [p/'status' for p in sources if read(p/'type')=='Battery']
        self.log = folder/'temperature.csv'
        self.log.write_text('unix_s,phase,cpu_C,gpu_C,cpu_limit_C,cpu_duty_pct,gpu_target_pct\n')

    def tick(self, phase):
        require(not (self.folder/'STOP').exists(), '用户要求停止')
        if self.bat:
            require(any(read(p)=='1' for p in self.ac) and
                    all(read(p) in ('Charging','Full','Not charging') for p in self.bat),
                    '未确认外接电源，停止测试')
        temps = [int(read(p))/1000 for p in self.sensors]
        require(min(temps)>0, 'CPU 传感器异常')
        cpu = max(temps)
        gpu = 0
        if self.gpu:
            gpu = float(output('nvidia-smi','--query-gpu=temperature.gpu',
                               '--format=csv,noheader,nounits',timeout=4))
            require(gpu>0,'GPU 测温异常')
        margin = self.limit - cpu
        self.cpu_duty = 1 if margin<10 else 4 if margin<16 else 10
        self.gpu_duty = 8 if margin<12 or gpu>68 else 25
        if phase=='preflight' or phase.endswith('-idle'):
            self.cpu_duty = self.gpu_duty = 0
        if not self.gpu:
            self.gpu_duty = 0
        with self.log.open('a') as f:
            print(time.time(),phase,cpu,gpu,self.limit,self.cpu_duty,self.gpu_duty,sep=',',file=f)
        message = f'触发温度保护 CPU {cpu} °C，停止测试'
        if self.gpu:
            message += f'，GPU {gpu} °C'
        require(cpu<self.limit and gpu<78, message)
        return cpu,gpu


# The load process also exits on parent death or expiry of its heartbeat.
WORKER = """
import os,time,struct
control=os.open("control",os.O_RDONLY)
parent=int(__import__('sys').argv[1])
while os.getppid()==parent:
    stamp,duty,_=struct.unpack("III",os.pread(control,12,0))
    if time.monotonic()-stamp>6: break
    start=time.monotonic()
    while time.monotonic()-start < duty*0.0001:
        sum(range(500))
    time.sleep(max(0,start+0.01-time.monotonic()))
"""


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=2)
        except sp.TimeoutExpired:
            p.kill()
            p.wait()


def verify_process(pid, cpus):
    proc = Path('/proc')/str(pid)
    require(int(read(proc/'status').split('VmLck:')[1].split()[0])>0, '没有锁定内存')
    masks = []
    for task in (proc/'task').iterdir():
        tid = int(task.name)
        if os.sched_getscheduler(tid)==os.SCHED_FIFO and os.sched_getparam(tid).sched_priority==80:
            masks.append(os.sched_getaffinity(tid))
    require(len(masks)==len(cpus) and all({c} in masks for c in cpus), 'FIFO 80 或实际线程亲和性不符')


def measure(folder, topo, monitor, name, cpus, seconds, loaded):
    background = spare(topo, cpus) if loaded else []
    require(not loaded or background, '没有可用的独立物理核承载后台负载')
    require(topology()==topo, 'CPU 拓扑或允许范围变化，停止')
    print(name, seconds,'秒，测量',cpus,'背景',background,flush=True)
    dest = folder/(name+'.json')
    args = ['cyclictest','--laptop','-q','-m','--policy=fifo','-p80',f'-t{len(cpus)}',
            '-a'+','.join(map(str,cpus)),'-i1000',f'-D{seconds}','-h5000','--json='+dest.name]
    procs = []
    def tick():
        monitor.tick(name)
        if loaded:
            with (folder/'control').open('r+b',buffering=0) as f:
                f.write(struct.pack('III',int(time.monotonic()),monitor.cpu_duty,monitor.gpu_duty))
        require(all(p.poll() is None for p in procs), '后台负载提前退出')
    try:
        if loaded:
            (folder/'control').write_bytes(bytes(12))
        tick()
        if monitor.gpu and loaded:
            with (folder/(name+'.gpu.log')).open('w') as log:
                procs.append(sp.Popen(['taskset','-c',str(background[0]),'./load'],cwd=folder,
                                      stdout=log,env=dict(os.environ,OPENCL_WORKER='1')))
            for _ in range(12):
                time.sleep(.5)
                tick()
                if 'NVIDIA' in read(log.name):
                    break
            require('NVIDIA' in read(log.name), '未确认 NVIDIA OpenCL 负载')
        for c in background:
            procs.append(sp.Popen(['taskset','-c',str(c),'/usr/bin/python3','-I','-c',
                                   WORKER,str(os.getpid())],cwd=folder))
        if background:
            time.sleep(.5)
            tick()
        with (folder/(name+'.hist')).open('w') as hist:
            test = sp.Popen(args,stdout=hist,cwd=folder)
            try:
                deadline = time.monotonic()+seconds+10
                time.sleep(.35)
                verify_process(test.pid,cpus)
                while test.poll() is None:
                    require(time.monotonic()<deadline, 'cyclictest 超时')
                    tick()
                    time.sleep(.5)
                require(test.returncode==0, 'cyclictest 失败，检查 rtprio 和 memlock')
                tick()
            finally:
                stop(test)
        return parse(json.loads(dest.read_text()),cpus,seconds)
    finally:
        for p in procs:
            stop(p)


def benchmark(info, folder, mode, gpu):
    topo = info['topology']
    require(len(set(topo.values()))>=2, '带载筛选至少需要两个可用物理核')
    require(max(topo)<1024,'CPU 编号超出当前 C++ 掩码范围')
    monitor = Monitor(folder,gpu)
    for delay in range(31):
        ct,gt = monitor.tick('preflight')
        if ct<=monitor.limit-12 and gt<65:
            break
        if not delay:
            print('等待 CPU / GPU 冷却，最长 30 秒',flush=True)
        time.sleep(1)
    else:
        raise RuntimeError('起测温度过高，请停止其他重载并等待冷却')
    if gpu:
        sp.run(['gcc','-O2',str(Path(__file__).with_name('load.c')),'-o',str(folder/'load'),
                '-l:libOpenCL.so.1','-lm'],check=True)
    seconds,repeat,length = {'quick':(2,1,3),'normal':(15,3,60),'long':(60,6,300)}[mode]
    screening = []
    for j, batch in enumerate(batches(topo)):
        for loaded in (False,True):
            name = f"screen-{j}-{'load' if loaded else 'idle'}"
            screening.extend(measure(folder,topo,monitor,name,batch,seconds,loaded))
    initial = rank(screening)
    picks = shortlist(topo,initial)
    (folder/'screening.json').write_text(json.dumps(initial,indent=2))
    final = []
    # A two-core system has room for one probe plus one load worker.
    groups = [picks]
    if len(set(topo.values()))==2:
        other = next(s['cpu'] for s in initial if topo[s['cpu']]!=topo[picks[0]])
        groups.append([other])
    for r in range(repeat):
        for j, group in enumerate(groups):
            final.extend(measure(folder,topo,monitor,f'final-{r}-{j}',sorted(group),length,True))
    scores = rank(final)
    result = dict(mode=mode,gpu=gpu,ranking=scores,selected=scores[0]['cpu'],
                  siblings=topo[scores[0]['cpu']],backup=scores[1]['cpu'] if len(scores)>1 else None)
    require(topology()==topo, '测试期间拓扑已改变')
    (folder/'result.json').write_text(json.dumps(result,indent=2))
    print('CPU  样本数  最大µs  ≥100µs  ≥1ms  P99.9µs  平均µs')
    for s in scores:
        print(*(s[k] for k in ('cpu','samples','max_us','ge100','ge1000','p999_us','avg_us')))
    print('首选 CPU',result['selected'],'同胞组',result['siblings'],'备选',result['backup'])
    return result

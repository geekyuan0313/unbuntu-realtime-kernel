"""Linux inventory. No root privileges, device control or configuration changes."""
import json
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import subprocess as sp

SYS = Path('/sys')
PENDING = Path('/var/lib/franka-rt/pending.json')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read(path, default=''):
    try:
        return Path(path).read_text().strip()
    except FileNotFoundError:
        return default


def output(*args, optional=False, timeout=30):
    try:
        p = sp.run(args, text=True, capture_output=True, timeout=timeout, check=True)
    except (sp.CalledProcessError, FileNotFoundError, sp.TimeoutExpired) as e:
        if optional:
            return ''
        raise RuntimeError(f"{' '.join(args)} 失败 {getattr(e,'stderr','') or e}") from e
    return p.stdout.strip()


def parse_list(s):
    ids = set()
    for part in s.split(','):
        ends = list(map(int, part.split('-')))
        require(len(ends) in (1, 2) and 0 <= ends[0] <= ends[-1], 'CPU 列表无效')
        ids.update(range(ends[0], ends[-1]+1))
    return ids


def topology():
    base = SYS/'devices/system/cpu'
    allowed = set(os.sched_getaffinity(0)) & parse_list(read(base/'online'))
    topo = {}
    for c in sorted(allowed):
        p = base/f'cpu{c}/topology'
        siblings = parse_list(read(p/'thread_siblings_list') or read(p/'core_cpus_list'))
        require(c in siblings, f'CPU {c} 拓扑无效')
        topo[c] = tuple(sorted(siblings))
    require(topo and all(topo[k] == v for v in topo.values() for k in v if k in topo),
            '拓扑发生变化，请重试')
    return topo


def devices():
    found = {}
    for dev in sorted((SYS/'bus/pci/devices').glob('*')):
        kind = read(dev/'class')[2:4]
        if kind in ('02', '03'):
            found[dev.name] = dict(kind=kind, vendor=read(dev/'vendor'),
                                   device=read(dev/'device'), driver=module(dev))
    return found


def module(dev):
    p = dev/'driver/module'
    return p.resolve().name if p.exists() else ''


def dkms_for(kernel):
    if not shutil.which('dkms'):
        return []
    lines = output('dkms', 'status', '-k', kernel).splitlines()
    return sorted({line.split(',')[0] for line in lines
                   if f', {kernel},' in line and ': installed' in line})


def inventory():
    distro = platform.freedesktop_os_release()
    kernel = platform.release()
    pci = devices()
    net = {p.name: module(p/'device') for p in (SYS/'class/net').glob('*')
           if (p/'device').exists()}
    smi = ''
    if any(d['vendor'] == '0x10de' and d['kind']=='03' for d in pci.values()):
        smi = output('nvidia-smi', '--query-gpu=name,driver_version', '--format=csv,noheader',
                     optional=True, timeout=10)
    sb = output('mokutil', '--sb-state', optional=True)
    status = output('pro', 'status', '--format', 'json', optional=True, timeout=15)
    pro = json.loads(status) if status else {}
    rt = next((x for x in pro.get('services', []) if x['name']=='realtime-kernel'), {})
    cpu = next((s.split(':',1)[1].strip() for s in read('/proc/cpuinfo').splitlines()
                if s.startswith('model name')), platform.machine())
    model = ' '.join(read(SYS/'class/dmi/id'/k) for k in ('sys_vendor','product_name','product_version'))
    return dict(ubuntu=distro.get('ID'), release=distro.get('VERSION_ID'), arch=platform.machine(),
                model=model.strip(), cpu=cpu, topology=topology(), kernel=kernel,
                realtime=read(SYS/'kernel/realtime')=='1', pci=pci, network=net, nvidia=smi,
                dkms=dkms_for(kernel), secure_boot=sb or '未知', pro=pro.get('attached'),
                rt_service=rt.get('status'), rtprio=resource.getrlimit(resource.RLIMIT_RTPRIO)[0],
                memlock=resource.getrlimit(resource.RLIMIT_MEMLOCK)[0],
                power=output('powerprofilesctl', 'get', optional=True) or '未知')


def check_drivers(info):
    for slot, d in info['pci'].items():
        if d['kind']=='03' and d['vendor']=='0x10de':
            require(d['driver']=='nvidia' and info['nvidia'],
                    f'{slot} NVIDIA 驱动未正常工作，先在当前内核修复或核实独显模式')
    if PENDING.exists() and info['realtime']:
        expected = json.loads(PENDING.read_text())
        require(info['kernel']==expected['kernel'], '没有进入待验证的 RT 内核，请核对启动项')
        for slot, mod in expected['pci'].items():
            require(info['pci'].get(slot,{}).get('driver')==mod, f'{slot} 驱动 {mod} 未恢复')
        require(set(expected['dkms']) <= set(info['dkms']), '重启后 DKMS 模块不齐')
        require(set(expected['net']) <= set(info['network'].values()), '重启后网卡模块不齐')
        require(info['nvidia']==expected['gpu'], 'NVIDIA 与安装前记录不一致')


def describe(i):
    print(i['model'], i['cpu'], i['arch'])
    print(i['ubuntu'], i['release'], i['kernel'], 'PREEMPT_RT', i['realtime'],
          'Pro', i['pro'], 'realtime-kernel', i['rt_service'], i['secure_boot'])
    print('可用逻辑 CPU', list(i['topology']), '物理核数', len(set(i['topology'].values())))
    print('同胞组', *dict.fromkeys(i['topology'].values()))
    for slot, d in i['pci'].items():
        print(slot, '显示' if d['kind']=='03' else '网络', d['vendor'], d['device'], d['driver'] or '未绑定')
    print('网卡', i['network'], 'DKMS', i['dkms'])
    if i['nvidia']:
        print(i['nvidia'])
    print('rtprio', i['rtprio'], 'memlock 字节', i['memlock'], '电源模式', i['power'])

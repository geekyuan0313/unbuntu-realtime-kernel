"""Portable deployment entry point. Only install.py runs under sudo."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from probe import PENDING, check_drivers, describe, inventory, output, require
from bench import benchmark

HELP = """用法
  ./franka-rt.sh                  同 deploy
  ./franka-rt.sh detect           只读硬件、驱动、拓扑和权限
  ./franka-rt.sh deploy [--long] [--gpu]   配置、测试并应用选核结果
  ./franka-rt.sh test [--quick|--long] [--gpu]   只测不写工作区
  ./franka-rt.sh restore          恢复上一次写入前的工作区配置
  --quick 只验证流程    --long 六轮各 300 秒    --gpu 同时施加 NVIDIA OpenCL 负载
  所有命令支持 --help。以普通用户在系统终端运行。首次安装重启后再次运行同一命令。"""
STATE = Path.home()/'.local/state/franka-rt'
WS = Path.home()/'franka_ws'


def args(argv):
    action = argv[0] if argv else 'deploy'
    flags = set(argv[1:])
    choices = {'deploy':{'--gpu','--long'},'test':{'--gpu','--quick','--long'},
               'detect':set(),'restore':set(),'--help':set()}
    require(action in choices and len(flags)==len(argv[1:]) and
            flags <= choices[action] | {'--help'} and not {'--quick','--long'} <= flags, HELP)
    return action, flags


def confirmed(message):
    require(sys.stdin.isatty() and input(message+' [y/N] ').strip().lower()=='y', '已取消')


def run(action, flags):
    import workspace
    if action=='restore':
        confirmed('恢复上次部署前的工作区文件？')
        workspace.restore(WS,STATE)
        return
    i = inventory()
    describe(i)
    if action=='detect':
        if i['realtime']:
            from install import verify_kernel
            check_drivers(i)
            verify_kernel(i['kernel'],i)
            print('当前驱动及模块核对通过')
        if not i['realtime'] and i['ubuntu']=='ubuntu':
            from install import candidates
            if i['release'] in {'22.04','24.04','26.04'}:
                print('待核对 Pro 元包',candidates(i['release']))
            else:
                print('此系统需要手动准备 RT 内核')
        return
    require(not any(c.startswith(('franka','ros2_control','cyclictest','robot_control'))
                    for c in output('ps','-e','-o','comm=').split()), '检测到可能的控制或测量进程，请先停止')
    check_drivers(i)
    gpu = '--gpu' in flags
    if gpu:
        require(len(i['nvidia'].splitlines())==1 and
                [p.name for p in Path('/etc/OpenCL/vendors').glob('*.icd')]==['nvidia.icd'],
                '混合测试需单张可用 NVIDIA 显卡和唯一 nvidia.icd，请检查 OpenCL 或去掉 --gpu')
    if action=='deploy':
        print('将按需开通 Pro RT、安装内核及工具、配置当前用户 rtprio 99。')
        print('内核包可能刷新启动菜单和默认项。本工具不更改 GRUB 参数，不自动重启。')
        print('确认可从菜单回退 generic。测试成功会备份并更新兼容的 ~/franka_ws 配置。')
        confirmed('请先停止实机控制及其他重负载，接通电源。继续部署？')
        extra = ['gpu'] if gpu else []
        if i['rtprio'] not in (-1,99):
            extra.append('limits')
        if (not i['realtime'] or PENDING.exists() or 'limits' in extra or
                not shutil.which('cyclictest') or
                (gpu and (not shutil.which('gcc') or not Path('/usr/include/CL/cl.h').exists()))):
            sp.run(['sudo','/usr/bin/python3','-IB',str(HERE/'install.py'),*extra],check=True)
            if not i['realtime'] or 'limits' in extra:
                print('重启或重新登录后，请再次执行相同部署命令继续。尚未选核。')
                return
    require(i['realtime'], '请先启动 PREEMPT_RT 内核')
    require(i['rtprio']==-1 or i['rtprio']>=80, 'rtprio 不足，请执行 deploy 并完整注销登录')
    require(shutil.which('cyclictest'), '缺少 rt-tests，请先执行 deploy')
    require(os.sched_getscheduler(0)==os.SCHED_OTHER, '请从普通调度的终端启动')
    output('chrt','-f','80','/usr/bin/chrt','-p','0')
    mode = 'quick' if '--quick' in flags else 'long' if '--long' in flags else 'normal'
    folder = Path(tempfile.mkdtemp(prefix='run-',dir=STATE))
    print('数据目录',folder,flush=True)
    (folder/'machine.json').write_text(json.dumps(i,indent=2))
    try:
        result = benchmark(i,folder,mode,gpu)
    except (Exception, KeyboardInterrupt) as error:
        (folder/'stopped.txt').write_text(str(error) or '用户中止')
        raise
    if mode=='quick':
        print('仅验证流程，不作为部署依据')
    if action=='deploy':
        screening = json.loads((folder/'screening.json').read_text())
        winner = next(s for s in screening if s['cpu']==result['selected'])
        require(not winner['ge1000'] and result['ranking'][0]['ge1000']==0, '首选核观测到 ≥1 ms 延迟，拒绝写入')
        workspace.apply(WS,STATE,folder,result['selected'])
    else:
        print('仅输出报告，未修改工作区')


def main():
    action,flags = args(sys.argv[1:])
    if action=='--help' or '--help' in flags:
        print(HELP)
        return
    require(os.getuid()!=0,'请直接由普通用户运行，需要时程序会调用 sudo')
    if action=='detect':
        return run(action,flags)
    os.umask(0o077)
    STATE.mkdir(parents=True,exist_ok=True)
    with (STATE/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run(action,flags)


def cancel(*_):
    raise KeyboardInterrupt


if __name__=='__main__':
    for sig in (signal.SIGTERM,signal.SIGHUP):
        signal.signal(sig,cancel)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit('已中止，请检查未完成的安装或测量')
    except (RuntimeError, ValueError, KeyError, IndexError, EOFError, OSError, sp.SubprocessError) as e:
        sys.exit(f'未完成。{e}')

"""Update only recognized source settings. Never run as root or launch ROS."""
import json
import os
from pathlib import Path
import re
import tempfile

from probe import require

TEMPLATES = Path(__file__).with_name('templates')
HEADER = 'include/franka_lab/control.hpp'
SCOPE = 'include/franka_lab/scoped_cpu.hpp'
ROS = 'handeye_ros2/src/moveit2_handeye_calib/Franka_ros2/'
CONFIGS = (ROS+'franka_bringup/config/controllers.yaml',
           ROS+'franka_fr3_moveit_config/config/fr3_ros_controllers.yaml')
KEY = r'(?m)^inline constexpr int kControlCpu = (\d+);$'


def replace_cpu(text, cpu):
    require('ScopedCpu affinity{kControlCpu}' in text, '已有不同的控制封装，请手动合并头文件')
    matches = list(re.finditer(KEY, text))
    require(len(matches)==1, '无法唯一识别 kControlCpu')
    m = matches[0]
    return text[:m.start(1)]+str(cpu)+text[m.end(1):]


def change_yaml(text, cpu):
    # Match only the known block. Parsing and re-serializing a whole ROS file
    # would drop repeated wildcard namespaces and comments.
    lines = text.splitlines(keepends=True)
    starts = [j for j,line in enumerate(lines) if re.fullmatch(r'controller_manager:\s*',line.strip())]
    require(len(starts)==1, 'controller_manager 参数块不唯一')
    j = starts[0]
    require(0<j<len(lines)-1 and lines[j-1].strip()=='/**:' and lines[j].rstrip()=='  controller_manager:'
            and lines[j+1].rstrip()=='    ros__parameters:', '未知 ROS 参数结构')
    block = []
    for idx in range(j+2,len(lines)):
        line = lines[idx]
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if not line.startswith('      '):
            break
        block.append(idx)
    rates = [i for i in block if re.fullmatch(r'      update_rate: +1000 *(#.*)?',lines[i].rstrip())]
    require(len(rates)==1, '无法确认 1000 Hz 更新线程')
    require(lines[rates[0]].endswith('\n'), '更新频率所在行缺少换行符，请检查 YAML')
    keys = [i for i in block if 'cpu_affinity' in lines[i].split('#')[0]]
    if not keys:
        lines.insert(rates[0]+1,f'      cpu_affinity: {cpu}\n')
    else:
        require(len(keys)==1 and re.fullmatch(r'      cpu_affinity: +\d+ *(#.*)?',lines[keys[0]].rstrip()),
                '未知或重复的 cpu_affinity')
        lines[keys[0]] = re.sub(r'\d+',str(cpu),lines[keys[0]],count=1)
    return ''.join(lines)


def contents(path):
    require(not path.is_symlink(),f'拒绝覆盖符号链接 {path}')
    if path.exists():
        return path.read_bytes().decode()
    return None


def write(path, value):
    if value is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True,exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    with tempfile.NamedTemporaryFile('w',dir=path.parent,delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
            tmp.chmod(mode)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def resolve(ws, rel):
    path = ws/rel
    require(path.resolve().is_relative_to(ws.resolve()), f'路径超出工作区 {path}')
    return path


def apply(ws, state, folder, cpu):
    require(cpu in os.sched_getaffinity(0), '目标 CPU 已不可用')
    require(not (state/'pending.json').exists(),'有未完成的配置写入，请先执行 restore')
    header = (TEMPLATES/'control.hpp.in').read_text().replace('@CPU@',str(cpu))
    scope = (TEMPLATES/'scoped_cpu.hpp').read_text()
    write(folder/HEADER,header)
    write(folder/SCOPE,scope)
    write(folder/'cpu_affinity.yaml',f'/**:\n  controller_manager:\n    ros__parameters:\n      cpu_affinity: {cpu}\n')
    changes = {}
    for rel in (HEADER,SCOPE,*CONFIGS):
        path = resolve(ws,rel)
        old = contents(path)
        if rel==HEADER:
            new = header if old is None else replace_cpu(old,cpu)
        elif rel==SCOPE:
            require(old is None or old==scope, '已有不同的 scoped_cpu.hpp，请人工合并')
            new = scope
        elif old is None:
            print('跳过未安装配置',rel)
            continue
        else:
            new = change_yaml(old,cpu)
        if old!=new:
            changes[rel] = dict(before=old,after=new)
    if not changes:
        print('工作区已匹配，无需修改')
        return
    record = json.dumps(changes,ensure_ascii=False,indent=2)
    write(folder/'backup.json',record)
    write(state/'pending.json',record)
    try:
        for rel,pair in changes.items():
            path = resolve(ws,rel)
            require(contents(path)==pair['before'], f'{path} 在部署期间被修改')
            write(path,pair['after'])
        (state/'pending.json').replace(state/'last.json')
    except BaseException:
        if (state/'pending.json').exists():
            restore(ws,state)
        raise
    print('已备份并写入',*changes,sep='\n')
    print('请重新构建并加载相关目标，确认真实更新线程的 CPU 掩码。没有启动设备。')


def restore(ws,state):
    journal = state/'pending.json'
    if not journal.exists():
        journal = state/'last.json'
    require(journal.exists(),'没有待恢复的工作区备份')
    changes = json.loads(journal.read_text())
    for rel,pair in changes.items():
        require(rel in (HEADER,SCOPE,*CONFIGS),'备份中存在未知文件')
        require(contents(resolve(ws,rel)) in (pair['before'],pair['after']),
                f'{rel} 已有后续修改，停止自动覆盖')
    for rel,pair in changes.items():
        path = resolve(ws,rel)
        if contents(path)!=pair['before']:
            write(path,pair['before'])
    journal.unlink()
    print('已恢复上次写入前的工作区文件，请重新构建相关目标')

"""Privileged stage only. No workspace access or bootloader edits."""
import os
import pwd
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe import PENDING, json, inventory, output, read, require, check_drivers, dkms_for


def run(*args, nvidia=False):
    print('+', *args, flush=True)
    env = os.environ.copy()
    if nvidia:
        env['IGNORE_PREEMPT_RT_PRESENCE'] = '1'
    sp.run(args, env=env, check=True)


def candidates(release):
    require(release in ('22.04','24.04','26.04'), '此版本请手动准备 RT 内核')
    return {'22.04':['linux-realtime-hwe-22.04'],
            '24.04':['linux-realtime-hwe-24.04','linux-realtime'],
            '26.04':['linux-realtime']}[release]


def select_kernel(info):
    for meta in candidates(info['release']):
        deps = output('apt-cache', 'depends', meta, optional=True)
        pkg = re.search(r'Depends:\s+(linux-image-realtime[\w.-]*)', deps)
        if not pkg:
            continue
        images = output('apt-cache', 'depends', pkg[1])
        match = re.search(r'Depends:\s+linux-image-(\d+\.\d+\.\d+-\d+-realtime)\b', images)
        if not match:
            continue
        target = match[1]
        for pair in info['dkms']:
            source = Path('/usr/src')/pair.replace('/','-')/'dkms.conf'
            for rule in read(source).splitlines():
                bound = re.fullmatch(r"""BUILD_EXCLUSIVE_KERNEL=["']([^"']+)["']""", rule.strip())
                if bound:
                    require(re.search(bound[1],target), f'{pair} 明确排除 {target}，先解决驱动兼容性')
        return meta,target
    raise RuntimeError('未解析出受支持的 Pro 内核及对应镜像，请核对软件源与版本')


def validate_plan(plan, target):
    for line in plan.splitlines():
        if line.startswith(('Remv ', 'Purg ')):
            raise RuntimeError('计划包含移除软件包')
        if not line.startswith('Inst '):
            continue
        name = line.split()[1]
        require(' [' not in line.split(' (')[0] and
                not re.search('nvidia|cuda|^linux-(generic|oem)', name),
                f'计划涉及升级或显卡栈变更，请先手动核对 {line}')
        if re.match(r'linux-image-(unsigned-)?\d',name):
            require(name == 'linux-image-'+str(target), '内核镜像与预期不一致')


def verify_kernel(k, i):
    for prefix in ('vmlinuz-', 'initrd.img-'):
        require((Path('/boot')/(prefix+k)).stat().st_size, f'{prefix}{k} 缺失')
    require(set(i['dkms']) <= set(dkms_for(k)), f'{k} 的 DKMS 模块不完整')
    mods = {d['driver'] for d in i['pci'].values()} | set(i['network'].values())
    if i['nvidia']:
        mods.update(('nvidia','nvidia_uvm','nvidia_modeset','nvidia_drm'))
        ver = output('modinfo','-k',k,'-F','version','nvidia')
        require(ver and all(s.endswith(', '+ver) for s in i['nvidia'].splitlines()), 'NVIDIA 版本不符')
    for mod in sorted(mods-{''}):
        path = output('modinfo','-k',k,'-F','filename',mod)
        if path != '(builtin)':
            magic = output('modinfo','-k',k,'-F','vermagic',mod)
            require(magic.startswith(k+' '), f'{mod} 与 {k} 不匹配')
            if 'SecureBoot enabled' in i['secure_boot']:
                require(output('modinfo','-k',k,'-F','signer',mod), f'{mod} 未签名')
        output('modprobe','--show-depends','--set-version',k,mod)


def kernel_precheck(i):
    require(i['ubuntu']=='ubuntu' and i['arch']=='x86_64' and i['kernel'].endswith('-generic'),
            '自动安装仅适配 Ubuntu amd64 generic。其他系统请先手动准备 PREEMPT_RT')
    candidates(i['release'])
    require(i['pro'], '请在系统终端完成 sudo pro attach 后重试')
    require(not i['nvidia'] or any(m.startswith('nvidia/') for m in i['dkms']),
            '当前 NVIDIA 不属于 DKMS 路线，请先准备相同版本的目标 RT 模块')
    require(not i['dkms'] or i['secure_boot']!='未知' or not Path('/sys/firmware/efi').exists(),
            '无法确定 Secure Boot，请先安装 mokutil 并检查签名环境')
    require(not re.search('^next_entry=.+',output('grub-editenv','/boot/grub/grubenv','list'),re.M),
            '已有一次性启动项，请先核实')
    verify_kernel(i['kernel'], i)
    require('vmlinuz-'+i['kernel'] in read('/boot/grub/grub.cfg'), '无法确认当前内核的 GRUB 回退项')
    if i['rt_service']!='enabled':
        run('pro','enable','realtime-kernel','--access-only')


def configure_user(user):
    # Limit access to the invoking user even if a shared realtime group exists.
    require(re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_-]*', user), '请手动为该用户名配置 limits')
    path = Path('/etc/security/limits.d')/f'91-franka-rt-{user}.conf'
    rule = f'{user} - rtprio 99\n'
    if path.exists() or path.is_symlink():
        require(not path.is_symlink() and path.read_text()==rule, f'已有不同配置 {path}')
    else:
        with path.open('x') as f:
            f.write(rule)
    print('已配置',path,'请完整注销后重新登录')


def main():
    require(os.geteuid()==0 and os.environ.get('SUDO_USER'), '请从普通用户运行部署入口')
    user = os.environ['SUDO_USER']
    require(pwd.getpwnam(user).pw_uid==int(os.environ['SUDO_UID'])!=0, '无效的 sudo 调用者')
    os.chdir('/')
    os.umask(0o022)
    os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin',LC_ALL='C')
    i = inventory()
    check_drivers(i)
    if i['realtime'] and PENDING.exists():
        PENDING.unlink()
        print('跨重启驱动核对通过')
    require(not output('dpkg','--audit'), '请先处理 dpkg --audit')
    packages = [] if shutil.which('cyclictest') else ['rt-tests']
    if 'gpu' in sys.argv:
        if not shutil.which('gcc'):
            packages.append('gcc')
        if not Path('/usr/include/CL/cl.h').exists():
            packages.append('opencl-c-headers')
    target = None
    if not i['realtime']:
        kernel_precheck(i)
    if packages or not i['realtime']:
        run('apt-get','update')
    if not i['realtime']:
        meta,target = select_kernel(i)
        print(f"保留 {i['kernel']}，目标 {target}，确认可在启动菜单回退")
        packages.extend([meta,'linux-headers-'+target,'linux-image-'+target])
    bypass = bool(target and i['nvidia'])
    if packages:
        args = ['--no-remove','--no-install-recommends','install',*packages]
        plan = output('apt-get','-s',*args,timeout=120)
        print(plan)
        validate_plan(plan,target)
        run('apt-get','--download-only','-y',*args)
        # Refuse a changed resolver plan after downloads.
        repeat = output('apt-get','-s',*args,timeout=120)
        validate_plan(repeat,target)
        require([l for l in repeat.splitlines() if l.startswith('Inst ')] ==
                [l for l in plan.splitlines() if l.startswith('Inst ')], '下载期间安装计划改变')
        run('apt-get','--no-download','-y',*args,nvidia=bypass)
    if target:
        require('CONFIG_PREEMPT_RT=y' in read('/boot/config-'+target).splitlines()
                and Path('/lib/modules',target,'build').is_dir(), '缺少 RT 配置或头文件')
        if i['dkms']:
            run('dkms','autoinstall','-k',target,nvidia=bypass)
        run('depmod','-a',target)
        run('update-initramfs','-u','-k',target)
        for kernel in (i['kernel'],target):
            verify_kernel(kernel,i)
            require('vmlinuz-'+kernel in read('/boot/grub/grub.cfg'), f'菜单缺少 {kernel}')
        run('grub-script-check','/boot/grub/grub.cfg')
        require(not output('dpkg','--audit'), '包配置不完整，先不要重启')
        PENDING.parent.mkdir(mode=0o755,exist_ok=True)
        snapshot = dict(kernel=target,dkms=i['dkms'],gpu=i['nvidia'],
                        net=sorted(set(i['network'].values())-{''}),
                        pci={slot:d['driver'] for slot,d in i['pci'].items() if d['driver']})
        temp = PENDING.with_suffix('.tmp')
        temp.write_text(json.dumps(snapshot))
        temp.replace(PENDING)
        print('两套内核模块核对通过。请保存工作后重启，选择',target,
              '。启用 Secure Boot 时核对并注册 MOK。随后再运行同一部署命令。')
    if not target:
        require(not output('dpkg','--audit'), '安装后有未配置的软件包')
    if 'limits' in sys.argv:
        configure_user(user)


if __name__=='__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, sp.SubprocessError) as e:
        sys.exit(f'安装未通过，请先不要重启，保留 generic 并检查错误。{e}')

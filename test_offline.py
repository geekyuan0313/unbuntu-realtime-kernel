"""Run using python3 -B test_offline.py. No sudo, stress or device calls."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
import io

import bench
import install
import main
import probe
import workspace as ws


class Offline(unittest.TestCase):
    def test_args(self):
        self.assertEqual(main.args([]), ('deploy',set()))
        for words in (['deploy','--quick'],['test','--long','--quick'],['detect','--gpu'],
                      ['restore','--yes'],['bad']):
            with self.assertRaises(RuntimeError):
                main.args(words)

    def test_topology(self):
        self.assertEqual(probe.parse_list('0,2-3,12'),{0,2,3,12})
        topo = {0:(0,8),8:(0,8),3:(3,19),22:(22,),48:(48,)}
        seen = []
        for batch in bench.batches(topo):
            seen.extend(batch)
            self.assertEqual(len({topo[c] for c in batch}),len(batch))
            self.assertTrue(bench.spare(topo,batch))
            self.assertTrue({topo[c] for c in batch}.isdisjoint(topo[x] for x in bench.spare(topo,batch)))
        self.assertCountEqual(seen,topo)
        self.assertEqual(bench.shortlist(topo,[dict(cpu=c) for c in [8,0,22,48,3]]),[8,22,48])

    def test_rank(self):
        def row(c,m):
            return dict(cpu=c,max=m,cycles=2000,histogram={'5':1999,str(m):1},avg=5)
        ts=[row(1,1100),row(3,180),row(2,111)]
        data=dict(thread=dict(enumerate(ts)),return_code=0,resolution_in_ns=0,sysinfo=dict(realtime=1))
        result=bench.rank(bench.parse(data,[1,2,3],2))
        self.assertEqual([s['cpu'] for s in result],[2,3,1])
        self.assertEqual(result[-1]['ge1000'],1)
        for change in ({'cycles':1250},{'max':1200},{'cpu':13},{'histogram':{'4':1}}):
            with self.assertRaises(RuntimeError):
                bench.parse(dict(data,thread={0:dict(ts[0],**change)}),[1],2)

    def test_plans(self):
        target='6.8.1-123-realtime'
        for line in ['Inst foo [123] (456)', 'Remv foo', 'Inst libnvidia-compute-1 (2)',
                     'Inst linux-image-5.15.0-100-realtime (0)']:
            with self.assertRaises(RuntimeError):
                install.validate_plan(line,target)
        install.validate_plan('Inst linux-image-'+target+' (1)',target)
        with patch.object(install,'output',side_effect=['Depends: linux-image-realtime','Depends: linux-image-'+target]):
            self.assertEqual(install.select_kernel(dict(release='26.04',dkms=[])),('linux-realtime',target))
        with self.assertRaises(RuntimeError):
            install.candidates('20.04')
        with self.assertRaises(RuntimeError):
            probe.check_drivers(dict(pci={'x':dict(kind='03',vendor='0x10de',driver='nouveau')},nvidia=''))

    def test_thermal(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(bench,'SYS',Path(tmp)):
            base=Path(tmp)
            d=base/'class/hwmon/hwmon91'
            d.mkdir(parents=True)
            (d/'name').write_text('coretemp')
            (d/'temp1_input').write_text('55000')
            (d/'temp1_crit').write_text('95000')
            m=bench.Monitor(base,False)
            for v,duty in [(55125,10),(72000,4),(80000,1)]:
                (d/'temp1_input').write_text(str(v))
                m.tick('load')
                self.assertEqual(m.cpu_duty,duty)
            (d/'temp1_input').write_text('85100')
            with self.assertRaises(RuntimeError):
                m.tick('load')
            (base/'STOP').touch()
            with self.assertRaises(RuntimeError):
                m.tick('load')

    def test_workspace(self):
        with tempfile.TemporaryDirectory() as tmp,redirect_stdout(io.StringIO()):
            root=Path(tmp)
            state=root/'state'
            folder=state/'run'
            home=root/'ws'
            cpu=min(os.sched_getaffinity(0))
            yaml="/**:\n  controller_manager:\n    ros__parameters:\n      update_rate: 1000\n      thread_priority: 98\n"
            for rel in ws.CONFIGS:
                ws.write(home/rel,yaml)
            ws.apply(home,state,folder,cpu)
            ws.apply(home,state,folder,cpu)
            self.assertIn(f'cpu_affinity: {cpu}',(home/ws.CONFIGS[1]).read_text())
            self.assertIn(f'kControlCpu = {cpu};',(home/ws.HEADER).read_text())
            ws.restore(home,state)
            self.assertFalse((home/ws.HEADER).exists())
            self.assertEqual((home/ws.CONFIGS[0]).read_text(),yaml)
            ws.apply(home,state,folder,cpu)
            (home/ws.HEADER).write_text('local edits')
            with self.assertRaises(RuntimeError):
                ws.restore(home,state)
            self.assertEqual((home/ws.HEADER).read_text(),'local edits')

    def test_install_simulation(self):
        from contextlib import ExitStack
        from types import SimpleNamespace
        info = dict(realtime=False,nvidia='Example GPU, 999.01',pci={},network={},
                    dkms=['nvidia/999.01'],kernel='6.8.0-1-generic')
        target = '6.8.1-123-realtime'
        def out(*args, **kwargs):
            if args[0]=='apt-get':
                return f'Inst linux-image-{target} (1)'
            return ''
        def read(path):
            return 'CONFIG_PREEMPT_RT=y' if 'config-' in str(path) else (
                f'vmlinuz-{target}\nvmlinuz-6.8.0-1-generic')
        calls = []
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            stack.enter_context(redirect_stdout(io.StringIO()))
            mock=stack.enter_context
            mock(patch.object(install,'PENDING',Path(tmp)/'state/pending.json'))
            mock(patch.object(install,'inventory',return_value=info))
            mock(patch.object(install,'check_drivers'))
            mock(patch.object(install,'kernel_precheck'))
            mock(patch.object(install,'select_kernel',return_value=('linux-realtime',target)))
            mock(patch.object(install,'read',side_effect=read))
            mock(patch.object(install,'output',side_effect=out))
            mock(patch.object(install,'run',side_effect=lambda *a,**k:calls.append((a,k))))
            verify=mock(patch.object(install,'verify_kernel'))
            mock(patch.object(install,'configure_user'))
            mock(patch.object(os,'geteuid',return_value=0))
            mock(patch.object(os,'chdir'))
            mock(patch.object(os,'umask'))
            mock(patch.object(install.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=1234)))
            mock(patch.dict(os.environ,SUDO_USER='sample',SUDO_UID='1234'))
            mock(patch.object(Path,'is_dir',return_value=True))
            mock(patch.object(install.sys,'argv',['install.py','limits']))
            install.main()
            self.assertEqual(verify.call_count,2)
            self.assertTrue(install.PENDING.exists())
            self.assertTrue(any(a[0]=='dkms' and k['nvidia'] for a,k in calls))
            self.assertFalse(any(a[0] in ('grub-reboot','update-grub','reboot') for a,k in calls))
            self.assertTrue(all('--no-remove' in a for a,k in calls if a[0]=='apt-get' and a[1]!='update'))

    def test_two_core_and_sparse(self):
        for topo in [{5:(5,),20:(20,)},{5:(5,16),16:(5,16),20:(20,)}]:
            with tempfile.TemporaryDirectory() as tmp,redirect_stdout(io.StringIO()):
                def measure(folder,layout,monitor,name,cpus,seconds,loaded):
                    if loaded:
                        self.assertTrue(bench.spare(layout,cpus))
                    return [dict(cpu=c,cycles=100,histogram={str(c):100},avg=c) for c in cpus]
                with patch.object(bench,'Monitor') as m,patch.object(bench,'measure',side_effect=measure),\
                        patch.object(bench,'topology',return_value=topo):
                    m.return_value.tick.return_value=(40,0)
                    m.return_value.limit=80
                    result=bench.benchmark(dict(topology=topo),Path(tmp),'long',False)
                    self.assertEqual(result['selected'],5)
                    self.assertEqual(result['backup'],20)
                    self.assertEqual(result['ranking'][0]['samples'],600)

    def test_rollback(self):
        with tempfile.TemporaryDirectory() as tmp,redirect_stdout(io.StringIO()):
            root=Path(tmp)
            state=root/'state'
            home=root/'ws'
            original=ws.write
            def fail(path,text):
                if path==home/ws.SCOPE:
                    raise OSError('simulated write failure')
                original(path,text)
            with patch.object(ws,'write',side_effect=fail), self.assertRaises(OSError):
                ws.apply(home,state,state/'test',min(os.sched_getaffinity(0)))
            self.assertFalse((home/ws.HEADER).exists())
            self.assertFalse((state/'pending.json').exists())

    def test_malformed(self):
        for text in ('bad','/**:\n  controller_manager:\n    ros__parameters:\n      update_rate: 50\n'):
            with self.assertRaises(RuntimeError):
                ws.change_yaml(text,3)


if __name__=='__main__':
    unittest.main(verbosity=2)

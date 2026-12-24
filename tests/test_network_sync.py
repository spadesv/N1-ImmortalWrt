#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
# SPDX-FileCopyrightText: 2026 SpadesV
"""Exercise LAN changes with isolated command stubs; never change host networking."""
import json
import os
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

project = Path(__file__).resolve().parents[1]
read_settings = runpy.run_path(str(project / 'scripts/build_metadata.py'))['read_settings']
default_ip = read_settings(project / 'config/common.env')['N1_DEFAULT_LAN_IP']
with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    def tool(name, content):
        path = base / name
        path.write_text(content)
        path.chmod(0o755)
        return path
    library = tool('network-lib', '''network_get_subnets() {
    [ -n "$__NETWORK_CACHE" ] || __NETWORK_CACHE=loaded
    if [ -z "$TEST_SUBNETS" ]; then unset "$1"; return 1; fi
    export "$1=$TEST_SUBNETS"
}
network_get_device() { device=br-lan; }
''')
    if len(sys.argv) == 2:
        library.write_text(Path(sys.argv[1]).read_text())
        tool('ubus', '#!/bin/sh\nprintf "{}\\n"\n')
        tool('jsonfilter', '''#!/usr/bin/env python3
import os,shlex,sys
expression=sys.argv[sys.argv.index('-e')+1]
name,path=expression.split('=',1)
if path.endswith('.l3_device'): value='br-lan'
elif "['ipv4-address']" in path: value=os.environ['TEST_SUBNETS']
else: sys.exit(2)
if value: print(name+'='+shlex.quote(value))
''')
    tool('uci', '''#!/usr/bin/env python3
import json, os, shlex, sys
from pathlib import Path
p=Path(os.environ['TEST_STATE']); state=json.loads(p.read_text())
a=[x for x in sys.argv[1:] if x!='-q']
private=None
if a[0]=='-t':
    private=Path(a[1])/'firewall'
    a=a[2:]
op=a[0]
mode=os.environ.get('TEST_FAILURE')
pending=p.parent/'pending'
if op=='changes':
    if mode=='read': sys.exit(1)
    if pending.exists(): print(pending.read_text())
    sys.exit(0)
if op in ('set', 'delete', 'commit') and a[1].startswith('firewall'):
    with (p.parent/'writes').open('a') as log: print(op, a[1], file=log)
if op=='show':
    for name, value in sorted(state.items()):
        if name == a[1] or name.startswith(a[1]+'.'):
            print(name+'='+str(value))
    sys.exit(0)
if private:
    delta=json.loads(private.read_text()) if private.exists() else {}
    if op=='set':
        key, value=a[1].split('=',1)
        if mode=='set' and delta: sys.exit(1)
        delta[key]=value
        private.write_text(json.dumps(delta))
        if mode=='concurrent': pending.write_text('firewall.lan.input=DROP')
    elif op=='commit':
        assert not pending.exists()
        if mode=='commit': sys.exit(1)
        private.unlink()
        if mode=='flush': sys.exit(1)
        state.update(delta)
        p.write_text(json.dumps(state))
    else: sys.exit(1)
    sys.exit(0)
if op=='commit': sys.exit(0)
if op=='batch':
    for line in sys.stdin:
        action, assignment = shlex.split(line)
        assert action == 'set'
        key, value = assignment.split('=', 1)
        state[key] = value
    p.write_text(json.dumps(state))
    sys.exit(0)
key,_,value=a[1].partition('=')
if op=='get':
    if key not in state: sys.exit(1)
    print(state[key]); sys.exit(0)
if op=='delete': state.pop(key,None)
elif op=='set': state[key]=value
elif op=='add_list':
    if key.endswith(('.src_ip','.dest_ip')): sys.exit('fw4 NAT fields must not be lists')
    state.setdefault(key,[]).append(value)
else: sys.exit(1)
p.write_text(json.dumps(state))
''')
    reload = tool('reload', '#!/bin/sh\necho reload >> "$TEST_RELOAD"\n')
    tool('sysctl', '#!/bin/sh\nexit 0\n')
    nft = tool('nft', '#!/bin/sh\necho "N1 IPv4 Masquerade"\n')
    script = (project/'files/common/usr/libexec/n1/network-sync.sh').read_text()
    script=script.replace('/var/lock',str(base/'locks'))
    script=script.replace('. /lib/functions/network.sh', '. "'+str(library)+'"')
    script=script.replace('/etc/init.d/firewall reload',str(reload))
    runner=tool('runner',script)
    state=base/'state'; state.write_text('{"firewall.lan":"zone","firewall.lan.name":"lan"}'); reloads=base/'reloads'
    env={**os.environ,'PATH':str(base)+':'+os.environ['PATH'],'TEST_STATE':str(state),'TEST_RELOAD':str(reloads)}
    build_env = base/'build.env'
    build_env.write_text((project/'config/common.env').read_text() + 'PROXY_SERVICE=homeproxy\nPROXY_LABEL=HomeProxy\n')
    noop = tool('noop', '#!/bin/sh\nexit 0\n')
    preset = (project/'files/common/etc/uci-defaults/zz-spadesv-n1').read_text()
    for original, replacement in {
        '/etc/n1-build/build.env': build_env, '/etc/sysctl.d/100-n1-lan.conf': base/'sysctl.conf',
        '/usr/libexec/n1/proxy-preset.sh': noop, '/etc/init.d/system': noop,
        '/etc/init.d/"$PROXY_SERVICE"': noop, '/etc/init.d/n1-hardware': noop,
        '/etc/init.d/sing-box': base/'no-sing-box',
    }.items():
        preset = preset.replace(original, str(replacement))
    tool('logger', '#!/bin/sh\nexit 0\n')
    subprocess.run(['sh', str(tool('first-boot', preset))], env=env, check=True)
    assert json.loads(state.read_text())['network.lan.ipaddr'] == default_ip
    assert json.loads(state.read_text())['network.lan.gateway'] == '192.168.2.1'
    initial = json.loads(state.read_text())
    assert initial['firewall.n1_bypass_snat.name'] == 'N1 IPv4 Masquerade'
    assert initial['firewall.n1_bypass_snat.target'] == 'MASQUERADE'
    assert initial['firewall.@defaults[0].flow_offloading'] == '0'
    assert initial['firewall.@defaults[0].flow_offloading_hw'] == '0'
    # A user can enable software offloading without LAN hotplug reverting it.
    subprocess.run(['uci', 'set', 'firewall.@defaults[0].flow_offloading=1'], env=env, check=True)
    subprocess.run(['uci', 'commit', 'firewall'], env=env, check=True)
    hotplug = (project/'files/common/etc/hotplug.d/iface/95-n1-network').read_text()
    hotplug = tool('lan-hotplug', hotplug.replace('/usr/libexec/n1/network-sync.sh', str(runner)))
    for addresses in [f'{default_ip}/24','192.168.10.2/24','10.20.3.2/23','172.16.1.2/24 10.0.0.2/24']:
        subprocess.run(['uci', 'set', 'network.lan.ipaddr='+addresses], env=env, check=True)
        subprocess.run(['uci', 'commit', 'network'], env=env, check=True)
        previous=reloads.read_text() if reloads.exists() else ''
        subprocess.run(['sh',str(hotplug)],env={**env,'INTERFACE':'lan','ACTION':'ifupdate',
                                               'TEST_SUBNETS':addresses},check=True)
        assert reloads.read_text()==previous+'reload\n', 'LAN address changes require a firewall reload'
        data=json.loads(state.read_text())
        assert data['network.lan.ipaddr']==addresses, 'LAN hotplug must preserve the manually saved address'
        assert data['firewall.n1_bypass_snat.src_ip']=='lan'
        assert data['firewall.n1_bypass_snat.dest_ip']=='!lan'
        assert data['firewall.@defaults[0].flow_offloading'] == '1'
        assert data['firewall.@defaults[0].flow_offloading_hw'] == '0'
        before=reloads.read_text()
        writes=(base/'writes').read_text()
        subprocess.run(['sh',str(runner)],env={**env,'TEST_SUBNETS':addresses},check=True)
        assert before==reloads.read_text(), 'Unchanged LAN must not reload firewall'
        assert (base/'writes').read_text()==writes, 'Unchanged LAN must not modify UCI'
    data=json.loads(state.read_text())
    data['firewall.n1_bypass_snat.name']='N1 single-port IPv4 return path'
    data['firewall.n1_bypass_snat.src_ip']=['10.0.0.0/24']
    state.write_text(json.dumps(data))
    original_reload=reload.read_text()
    reload.write_text('#!/bin/sh\nexit 1\n')
    result=subprocess.run(['sh',str(runner)],env={**env,'TEST_SUBNETS':addresses})
    assert result.returncode and not (base/'locks/n1-network.subnets').exists()
    reload.write_text(original_reload)
    subprocess.run(['sh',str(runner)],env={**env,'TEST_SUBNETS':addresses},check=True)
    assert reloads.read_text()==before+'reload\n'
    assert json.loads(state.read_text())['firewall.n1_bypass_snat.src_ip']=='lan'
    assert json.loads(state.read_text())['firewall.n1_bypass_snat.name']=='N1 IPv4 Masquerade'
    cache = base/'locks/n1-network.subnets'
    pending = base/'pending'
    for failure in ('set', 'commit', 'flush', 'read', 'pending', 'concurrent'):
        data=json.loads(state.read_text())
        data['firewall.n1_bypass_snat.enabled']='0'
        data['firewall.n1_bypass_snat.src_ip']='stale'
        data['firewall.user.note']='untouched'
        state.write_text(json.dumps(data))
        if failure=='pending': pending.write_text('firewall.lan.input=DROP')
        assert cache.is_file()
        before=reloads.read_text()
        run_env={**env,'TEST_SUBNETS':addresses}
        failed=subprocess.run(['sh',str(runner)], env={**run_env, 'TEST_FAILURE':failure})
        assert failed.returncode and not cache.exists(), failure
        assert not list((base/'locks').glob('n1-network.??????'))
        assert json.loads(state.read_text())==data and reloads.read_text()==before, failure
        if failure in ('pending','concurrent'):
            assert pending.read_text()=='firewall.lan.input=DROP'
            pending.unlink()  # The other UCI caller has finished.
        subprocess.run(['sh',str(runner)],env=run_env,check=True)
        data['firewall.n1_bypass_snat.enabled']='1'
        data['firewall.n1_bypass_snat.src_ip']='lan'
        assert json.loads(state.read_text())==data and cache.read_text().strip()==addresses
        assert reloads.read_text()==before+'reload\n'
    print('UCI failed writes, commits before/after delta flush, pending edits and unchanged-subnet retry passed.')
    tool('sysctl', '#!/bin/sh\nexit 1\n')
    tool('logger', '#!/bin/sh\nexit 0\n')
    subprocess.run(['sh',str(runner)],env={**env,'TEST_SUBNETS':''},check=True)
    assert json.loads(state.read_text())['firewall.n1_bypass_snat.enabled']=='0'
    workers=[subprocess.Popen(['sh',str(runner)],env={**env,'TEST_SUBNETS':'10.0.0.2/24'}) for _ in range(4)]
    assert all(worker.wait()==0 for worker in workers)
    assert json.loads(state.read_text())['firewall.n1_bypass_snat.src_ip']=='lan'
    data=json.loads(state.read_text())
    data['firewall.n1_bypass_snat.name']='Local NAT'
    state.write_text(json.dumps(data))
    nft.write_text('#!/bin/sh\necho "Local NAT"\n')
    subprocess.run(['sh',str(runner)],env={**env,'TEST_SUBNETS':'192.168.60.2/24'},check=True)
    assert json.loads(state.read_text())['firewall.n1_bypass_snat.name']=='Local NAT'
    # A successful reload which omitted the managed rule is still a failure.
    assert cache.exists()
    nft.write_text('#!/bin/sh\necho "unrelated rule"\n')
    failed=subprocess.run(['sh',str(runner)],env={**env,'TEST_SUBNETS':'192.168.50.2/24'},capture_output=True)
    assert failed.returncode!=0
    assert not cache.exists()

    if os.environ.get('N1_UCI_ROOT'):
        # Point the real target UCI at a private config and a second caller's
        # delta directory. All other commands still use the isolated stubs.
        conf=base/'config'
        conf.mkdir()
        other=base/'other'
        other.mkdir()
        firewall=conf/'firewall'
        original="config nat 'n1_bypass_snat'\n option enabled '0'\nconfig rule 'other'\n option name 'keep'\n"
        firewall.write_text(original)
        tool('nft', '#!/bin/sh\necho "N1 IPv4 Masquerade"\n')
        tool('uci', '''#!/bin/sh
if [ "$1" = -t ] && [ "$3" = commit ] && [ "$FAIL_COMMIT" = 1 ]; then exit 1; fi
exec qemu-aarch64 -L "$N1_UCI_ROOT" "$N1_UCI_ROOT/sbin/uci" -c "$CONF" -C "$CONF/empty" -t "$OTHER" "$@"
''')
        target={**env,'CONF':str(conf),'OTHER':str(other),'TEST_SUBNETS':addresses}
        def uci(*args):
            return subprocess.check_output(['uci',*args],env=target,text=True).strip()
        cache.write_text(addresses+'\n')
        result=subprocess.run(['sh',str(runner)],env={**target,'FAIL_COMMIT':'1'})
        assert result.returncode and not cache.exists() and firewall.read_text()==original
        assert not uci('changes','firewall')
        uci('set','firewall.other.name=unsaved')
        pending_change=uci('changes','firewall')
        assert pending_change and subprocess.run(['sh',str(runner)],env=target).returncode
        assert firewall.read_text()==original and uci('changes','firewall')==pending_change
        uci('revert','firewall.other.name')
        subprocess.run(['sh',str(runner)],env=target,check=True)
        assert uci('get','firewall.n1_bypass_snat.enabled')=='1'
        assert uci('get','firewall.other.name')=='keep' and not uci('changes','firewall')
        assert cache.read_text().strip()==addresses
        print('Real ImmortalWrt UCI: isolated commit retry and preservation of unrelated edits passed.')
print('First-boot LAN default, later address edits, routing changes and interface-down checks passed.')

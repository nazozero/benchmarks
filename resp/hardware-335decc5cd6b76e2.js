function machineView(){
const h=d.machine,na=t('不可见','Unavailable'),v=x=>x==null||x===''?na:esc(x),gb=x=>typeof x==='number'?fmt(x/1073741824,3)+' GiB':v(x);
if(!h.cpu)return box(t('机器配置','Hardware'),na,'');
const facts=items=>table([t('参数','Parameter'),t('观测值','Value')],items);
let body=box(t('处理器与分配','Processor and allocation'),v(h.cpu),facts([
[t('系统 / 内核','OS / kernel'),v(h.details.os)+' · '+v(h.kernel)+' · '+v(h.arch)],
[t('可见逻辑 CPU / 允许逻辑 CPU','Visible / allowed logical CPUs'),h.logical+' / '+h.allowed],
[t('允许的物理核 / 配额后核数','Allowed physical / quota-adjusted'),v(h.physical)+' / '+h.effective],
[t('可见插槽 / SMT','Visible sockets / SMT'),v(h.packages)+' / '+v(h.details.smt)],
[t('服务端 CPU 编号','Server CPU IDs'),h.server.join(', ')],[t('客户端 CPU 编号','Client CPU IDs'),h.client.join(', ')],
[t('CPU 配额与周期','CPU quota & period'),v(h.quota.join(' · '))]]));
body+=box(t('内存与存储','Memory and storage'),t('容器可见范围内的读数，文件系统容量不代表物理磁盘容量。','Visible resources only. Filesystem size is distinct from device capacity.'),facts([
[t('可见内存 / cgroup 限额','Visible RAM / cgroup limit'),gb(h.ram)+' / '+gb(h.limit)],
[t('内存条','DIMMs'),h.modules.length?h.modules.map(m=>esc(JSON.stringify(m))).join('<br>'):na],
[t('数据文件系统','Data filesystem'),v(h.storage.filesystem)+' · '+gb(h.storage.bytes)],
[t('底层磁盘','Backing devices'),h.storage.devices.length?h.storage.devices.map(m=>v(m.model)+' · '+gb(m.bytes)+' · '+(m.rotational==='1'?'HDD':m.rotational==='0'?t('非旋转','Non-rotating'):na)+' · '+v(m.scheduler)+' · '+v(m.logical_block)+' / '+v(m.physical_block)+' B').join('<br>'):na]]));
for(const [k,cn,eng] of [['memory','内存与虚拟内存','RAM and virtual memory'],['counters','换页与缺页累计计数','Paging and faults'],['cgroup','容器内存','Cgroup memory'],['load','系统负载','System load'],['pressure','资源压力','Pressure stalls']]){
const a=h.before[k],b=h.after[k],format=x=>k==='memory'||k==='cgroup'?gb(x):Array.isArray(x)?x.map(v).join('<br>'):v(x);
body+=box(t(cn,eng),t('系统或容器范围，不能归因于单个数据库。换页以页计。','System or cgroup scope, not attributed to one engine. Swap counters are pages.'),table([t('项目','Item'),t('采样前','Before'),t('采样后','After')],Object.keys(a).map(key=>[k==='load'?['1 min','5 min','15 min'][key]:esc(key),format(a[key]),format(b[key])])))
}
body+=box(t('内核与拓扑详情','Kernel and topology'),t('频率以 kHz 计，内存策略来自 Linux 内核。','Frequency in kHz, memory policy from Linux.'),Object.entries(h.details).map(([k,x])=>'<details><summary>'+esc(k)+'</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere">'+esc(JSON.stringify(x,null,2))+'</pre></details>').join(''));
return body
}

reportChunks.set("hardware",{"machine":{"after":{"cgroup":{"memory.max":68719476736},"counters":{"pswpin":0,"pswpout":0},"load":[0,0,0],"memory":{"CommitLimit":42949672960,"MemTotal":68719476736,"SwapTotal":8589934592,"SwapUsed":0},"pressure":{}},"allowed":24,"arch":"x86_64","before":{"cgroup":{"memory.max":68719476736},"counters":{"pswpin":0,"pswpout":0},"load":[0,0,0],"memory":{"CommitLimit":42949672960,"MemTotal":68719476736,"SwapTotal":8589934592,"SwapUsed":0},"pressure":{}},"client":[12,13,14,15,16,17,18,19,20,21,22,23],"cpu":"Synthetic CPU \u00b7 DEMO","details":{"os":"Linux (demo)","smt":"0","vm":{"swappiness":60}},"effective":24,"kernel":"demo","limit":null,"logical":24,"modules":[],"packages":1,"physical":24,"quota":["max"],"ram":68719476736,"server":[0,1,2,3,4,5,6,7,8,9,10,11],"storage":{"bytes":549755813888,"devices":[],"filesystem":"demo"}}});

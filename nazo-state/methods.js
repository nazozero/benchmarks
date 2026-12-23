function methodView(){
const cards=d.specs.map(c=>{
const arg=k=>c.args[c.args.indexOf(k)+1],clients=c.threads*Number(arg('-c')),ratio=c.args.includes('--ratio')?arg('--ratio'):'';
let title=c.name.split('-')[2],how='',check=t('核对所有预填键的返回值和键总数。','Check every preloaded value and the key count.');
if(ratio){
const [w,r]=ratio.split(':').map(Number);
how='GET '+100*r/(r+w)+'% · SET '+100*w/(r+w)+'% · '+(c.pattern==='Z:Z'?t('Zipf 热点分布，指数 1.1','Zipf distribution, exponent 1.1'):t('均匀随机选键','Uniform random keys'));
if(w&&!c.ttl)check=t('预热后恢复逐键初始值，正式窗口结束后逐键核对并确认写入生效。未访问的键可保留原值。','Reset per-key sentinels after warm-up. Verify every key and require measured overwrites. Untouched keys may retain their sentinel.');
if(c.ttl){how+=' TTL '+c.ttl.join('–')+' s';check=t('核验剩余生存时间范围、变化和键值。短窗口不测过期风暴。','Check remaining TTL range, variation and values. This is not an expiry storm.')}
}else{
const cmd=arg('--command');title=cmd.split(' ')[0];
how=cmd+' · '+({counter:t('随机自增 16 个热点键，初值 10¹²。','Increment one of 16 hot keys starting at 10¹².'),hash:t('每个哈希一个字段 f，随机读取。','One field f per hash, random reads.'),zset:t('每个集合一个成员 f，分数为 1。','One member f per sorted set, score 1.'),list:t('读取单元素列表头部，不弹出。','Read the head of a single-element list without removal.'),batch:t('一个随机键和三个固定热键，四键合计一次操作。','One random and three fixed hot keys count as one operation.')}[c.family]||'');
if(c.family==='counter')check=t('核对预热与正式窗口确认的全部增量。','Reconcile acknowledged increments from warm-up and measurement.');
}
return '<article class="box"><div class="row"><h2>'+esc(title)+'</h2><span class="pill">'+c.cores+t(' 核',' CPU')+'</span></div><p>'+esc(how)+'</p><h3>'+fmt(c.keys)+t(' 个键',' keys')+' · '+(c.family==='zset'?'':c.size+' B · ')+clients+t(' 连接',' connections')+' · '+c.threads+t(' 线程',' threads')+' · Pipeline '+c.pipeline+'</h3><p>'+check+'</p><details><summary>'+t('完整负载参数','Workload arguments')+'</summary><code>'+esc(JSON.stringify(c.args))+'</code></details><button class="jump" data-case="'+esc(c.name)+'">'+t('查看单项结果','View workload')+' ↗</button></article>'
});
return box(t('测试方法','Workload guide'),t('直接读取冻结计划，按场景逐项列出。','Derived from the frozen plan for each case.'),'<p>'+t('同档位使用相同的连接数和流水线。每窗口启动空实例，预填并验证数据，预热 1 秒，等待 0.1 秒，再开始计时。每个场景的服务顺序采用 Williams 平衡设计。','Identical client settings per case. Start empty, preload, verify, warm for 1 s and settle for 0.1 s. Williams scheduling balances service order.')+'</p><p>'+t('预热和正式测量使用相同线程数。校准阶段独立比较同连接数、等时长的不同线程数。mix 的 1:1 是 SET:GET，按请求数计。P99、P99.9 来自闭环客户端。','Warm-up uses the measured thread count. Calibration compares equal-duration runs at fixed connections. Mix uses a 1:1 SET:GET request ratio. P99 and P99.9 are closed-loop client measurements.')+'</p><h3>'+d.rounds+t(' 轮 · 每窗口 ',' rounds · ')+d.specs[0].seconds+' s</h3>')+'<div class="grid">'+cards.join('')+'</div>'
}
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

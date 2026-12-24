let axis='p99_us',mode='observed',combined=true,focusArm='',showCI=true;
function overview(metrics){
const n=Number(scene.split('-')[0].slice(3)), cases=d.cases.filter(c=>c.startsWith('cpu'+n+'-'));
const all=d.frontier.filter(p=>p.axis===axis&&p.cores===n);
const match=p=>p.axis===axis&&p.cores===n&&p.mode===mode,group=d.groups.find(match);
const pts=combined?d.composite.filter(match):all.filter(p=>p.case===scene);
const valid=pts.length>0&&pts[0][mode]!==null,front=pts.filter(p=>p[mode]).sort((a,b)=>a.x-b.x);
const costs=d.costs.filter(r=>r.case===scene),mem=p=>combined?p.memory:costs.find(r=>r.arm===p.arm).Pss;
const xLabel=combined?t('吞吐指数','Throughput index'):'OPS/s';
const numX=x=>fmt(x,combined?2:0);
const cov=d.coverage.filter(p=>p.cores===n&&p.axis===axis&&p.mode===mode);
const unit=combined?t('指数','index'):{p99_us:'µs',p999_us:'µs',Pss:'MiB',cpu_us:'µs/op'}[axis];
const labels={p99_us:'P99',p999_us:'P99.9',Pss:'PSS',cpu_us:'CPU'};
const caption=k=>k.replace(/^cpu\d+-/,'').replace(/-\d+keys/,'').replace('kv-','').replaceAll('-',' · ');
const control=$('controls');
control.style.display='flex';
control.innerHTML=select('tier',t('核数','Cores'),d.tiers.map(k=>[String(k),k]),String(n))+select('scenario',t('负载','Workload'),[['all',t('全部负载 · 综合','All workloads · Composite')],...cases.map(c=>[c,caption(c)])],combined?'all':scene)+select('axis',t('纵轴','Y axis'),Object.keys(labels).map(k=>[k,combined?labels[k]+' '+unit:metrics[k]]),axis)+'<div class="seg">'+['observed','robust'].map((m,i)=>'<button data-mode="'+m+'" aria-pressed="'+(m===mode)+'">'+(i?t('未证实被支配','Not proven dominated'):t('观测前沿','Observed'))+'</button>').join('')+'</div>';
$('tier').onchange=e=>{const prefix='cpu'+e.target.value+'-',next=scene.replace(/^cpu\d+-/,prefix);scene=d.cases.includes(next)?next:d.cases.find(s=>s.startsWith(prefix));focusArm='';render()};
$('scenario').onchange=e=>{combined=e.target.value==='all';if(!combined)scene=e.target.value;focusArm='';render()};
$('axis').onchange=e=>{axis=e.target.value;focusArm='';render()};
control.querySelectorAll('[data-mode]').forEach(el=>el.onclick=()=>{mode=el.dataset.mode;focusArm='';render()});
const membership=combined?'<details class="membership"><summary>'+t('共同纳入 ','Shared workloads ')+group.included.length+' / '+cases.length+' · '+t('等权几何平均','Equal geometric weights')+' · '+t('查看范围与排除原因','Inspect exclusions')+'</summary><p>'+t('每项最佳吞吐或最低成本记为 100。吞吐指数越高越好，成本指数越低越好。气泡面积为内存指数。各轮独立重算，线段显示轮次最小到最大值，不是置信区间。','Each workload sets best throughput and lowest costs to 100. Higher throughput and lower costs are better. Area encodes memory index. Whiskers show the range across rounds, not confidence intervals.')+'</p>'+cases.map(c=>'<button data-case="'+esc(c)+'">'+esc(caption(c))+' · '+(group.excluded[c]?esc(status(group.excluded[c])):t('纳入','Included'))+' ↗</button>').join('')+'</details>':'';
function drill(){document.querySelectorAll('[data-case]').forEach(el=>el.onclick=()=>{combined=false;scene=el.dataset.case;focusArm=el.dataset.name||'';render();control.scrollIntoView()})}
if(!pts.length){
$('view').innerHTML=box(t('综合帕累托前沿','Composite Pareto frontier'),t('共同有效场景不足，至少需要 ','Too few shared eligible workloads. Required ')+group.minimum+' / '+cases.length+t('。可下钻查看单项。','. Inspect individual workloads below.'),membership.replace('<details ','<details open '));drill();return
}
const W=720,H=335,L=74,R=664,T=36,B=287;
const xs=pts.flatMap(p=>[p.left,p.right,p.x]),ys=pts.flatMap(p=>[p.low,p.high,p.y]);
function domain(v){let lo=Math.min(...v),hi=Math.max(...v),pad=(hi-lo)*.11||hi*.12||1;return [Math.max(0,lo-pad),hi+pad]}
const [xmin,xmax]=domain(xs),[ymin,ymax]=domain(ys),X=x=>L+(x-xmin)/(xmax-xmin)*(R-L),Y=y=>B-(y-ymin)/(ymax-ymin)*(B-T);
const maxMem=Math.max(1,...pts.map(mem)),rad=p=>mem(p)>0?14*Math.sqrt(mem(p)/maxMem):3;
const short=v=>v>=1e6?fmt(v/1e6,2)+'M':v>=1e3?fmt(v/1e3,1)+'k':fmt(v,2);
let svg='<svg id="paretoPlot" viewBox="0 0 '+W+' '+H+'" xmlns="http://www.w3.org/2000/svg" role="group" aria-label="Pareto" style="width:100%;font-family:system-ui,sans-serif;background:white"><rect width="100%" height="100%" fill="#fff"/><g fill="#4c6570" font-size="12"><text x="10" y="15">'+labels[axis]+' · '+unit+' ↓</text><text x="665" y="330" text-anchor="end">'+xLabel+' →</text>';
for(let i=0;i<=4;i++){let f=i/4,x=L+(R-L)*f,y=B-(B-T)*f;svg+='<path d="M'+L+' '+y+'H'+R+' M'+x+' '+T+'V'+B+'" stroke="#deeaec" stroke-dasharray="3 3"/><text x="'+x+'" y="308" text-anchor="middle">'+short(xmin+f*(xmax-xmin))+'</text><text x="62" y="'+(y+4)+'" text-anchor="end">'+short(ymin+f*(ymax-ymin))+'</text>'}
svg+='</g><text x="'+R+'" y="15" text-anchor="end" fill="#087465" font-size="12">'+(d.demo?t('模拟数据 · 非实测','SYNTHETIC DEMO'):n+t(' 核',' CPU'))+' · '+(mode==='observed'?t('观测前沿','Observed'):t('未证实被支配','Not proven dominated'))+'</text>';
// Only the empirical envelope is monotone. Robust candidates need not form a curve.
const line=pts.filter(p=>p.observed).sort((a,b)=>a.x-b.x);
if(valid&&line.length>1)svg+='<polyline points="'+line.map(p=>X(p.x)+','+Y(p.y)).join(' ')+'" stroke="#008775" stroke-width="2.5" fill="none" '+(mode==='robust'?'stroke-dasharray="5 5"':'')+'/>';
const ordered=[...pts].sort((a,b)=>Number(a[mode])-Number(b[mode])||mem(b)-mem(a));
const taken=pts.map(p=>[X(p.x)-rad(p),Y(p.y)-rad(p),X(p.x)+rad(p),Y(p.y)+rad(p)]);
for(const p of ordered){
const x=X(p.x),y=Y(p.y),c=color(p.arm),r=rad(p),alive=p[mode],label=p.arm.length>12?p.arm.slice(0,11)+'…':p.arm;
let tag='';
for(const [dx,dy] of [[0,-r-10],[0,r+12],[r+8+label.length*3.5,0],[-r-8-label.length*3.5,0]]){
let a=x+dx,b=y+dy,w=label.length*3.8+4;
if(a-w<66||a+w>716||b<23||b>286||taken.some(([l,t,r,z])=>a+w>l&&a-w<r&&b+8>t&&b-8<z))continue;
taken.push([a-w,b-8,a+w,b+8]);tag='<text x="'+a+'" y="'+(b+4)+'" text-anchor="middle" fill="#254654" stroke="white" stroke-width="3" paint-order="stroke" font-size="12" font-weight="600">'+esc(label)+'</text>';break}
svg+='<g data-arm="'+p.arm+'" role="button" tabindex="0" aria-label="'+p.arm+'" style="cursor:pointer"><title>'+p.arm+' · '+numX(p.x)+' '+xLabel+' · '+fmt(p.y,3)+' '+unit+'</title>';
if(showCI)svg+='<path d="M'+X(p.left)+' '+y+'H'+X(p.right)+' M'+x+' '+Y(p.low)+'V'+Y(p.high)+'" stroke="'+c+'" stroke-width="2" opacity=".65"/>';
svg+='<circle class="halo" cx="'+x+'" cy="'+y+'" r="'+(r+5)+'" stroke="'+c+'" stroke-width="2" fill="none" opacity="0"/><circle cx="'+x+'" cy="'+y+'" r="'+r+'" fill="'+c+'" fill-opacity="'+(alive===false?.25:.9)+'" stroke="'+c+'" stroke-width="1.5"/>'+tag+'</g>'}
svg+='</svg>';
const reason=pts[0][mode==='observed'?'blocked':'robust_block'];
const notice=valid?'':'<div class="note warn">'+(reason==='single_service'?t('单服务无法形成比较。','At least two services required.'):esc(status(reason)))+t(' · 本场景不计入覆盖率。',' · Excluded from coverage.')+'</div>';
const plot='<div class="row"><h2>'+(combined?t('综合帕累托前沿','Composite Pareto frontier'):t('单负载帕累托前沿','Workload Pareto frontier'))+'</h2><div class="row"><label><input type="checkbox" id="ci" '+(showCI?'checked':'')+'>'+(combined?t('轮次范围','Round range'):t('区间','Intervals'))+'</label><button id="export">↓ SVG</button></div></div><p class="sub">'+(combined?t('右下方更优 · 各项最优值为 100 · 面积表示内存指数','Lower right is better · Best per workload = 100 · Area shows memory index'):t('右下方更优 · 气泡面积表示 PSS','Lower right is better · Area encodes PSS'))+'</p>'+membership+notice+'<div class="scroll canvas">'+svg+'</div><div class="legend">'+pts.map(p=>'<button data-arm="'+p.arm+'">'+dot(p.arm)+'</button>').join('')+'</div>';
let body='<div class="grid pareto"><section class="box">'+plot+'</section><section class="box inspect" id="focus"></section></div>';
const heat=table([t('服务','Service'),t('覆盖率','Coverage'),...cases.map((c,i)=>'<span title="'+esc(caption(c))+'">'+String(i+1).padStart(2,'0')+'</span>')],cov.map(v=>[dot(v.arm),'<b>'+(v.fraction==null?'—':fmt(v.fraction*100,1)+'%')+'</b> · '+(v.eligible?v.hits+'/'+v.eligible:t('无有效场景','No eligible cases'))+'<div class="track"><div class="fill" style="background:'+color(v.arm)+';width:'+100*(v.fraction||0)+'%"></div></div>',...cases.map(c=>{
const p=all.find(r=>r.arm===v.arm&&r.case===c),yes=p[mode],txt=yes==null?'—':yes?'●':'○';
return '<button class="tile '+(yes===true?'in':yes===false?'out':'off')+'" data-case="'+esc(c)+'" data-name="'+v.arm+'" title="'+esc(caption(c))+' · '+v.arm+'">'+txt+'</button>'})]));
body+=box(t('同核场景覆盖率','Coverage within this CPU tier'),n+t(' 核 · 有效场景 ',' cores · Eligible ')+cov[0].eligible+' / '+cases.length+t(' · ● 在前沿　○ 被支配　— 排除。覆盖率不是胜率。',' · ● Frontier　○ Dominated　— Excluded. Coverage is not a win rate.'),heat+'<div id="caseKey">'+cases.map((c,i)=>'<button data-case="'+esc(c)+'">'+(i+1)+' · '+esc(caption(c))+'</button>').join('')+'</div>');
body+='<details class="box"><summary>'+t('前沿、稳定性与统计限制','Frontier, stability and limits')+'</summary><p>'+t('单项前沿按轮次中位数计算。此模式只排除有配对证据的被支配项，虚线仍表示观测前沿。每个被比较服务单独对所有挑战者做 Bonferroni 校正，两个方向均需严格改善且至少一项中位倍率超过 1.05。未证明被支配不等于领先。','Observed points use round medians. Robust mode excludes only supported dominance. The dashed line remains the observed envelope. Both axes require positive paired effects with Bonferroni correction per target, and one median ratio above 1.05. Retention does not prove superiority.')+'</p><p>'+t('单项误差线为各轴至少 95% 的中位数区间，综合图显示逐轮范围。稳定性是逐轮进入观测前沿的频率，不代表长期可靠性。','Workload whiskers show median intervals of at least 95% coverage. Composite whiskers show round ranges. Stability counts observed frontier appearances, not long-term reliability.')+'</p></details>';
const fallback=d.requested==='auto'&&d.scope==='kv';
$('view').innerHTML=(fallback?'<div class="note warn">'+t('本次仅比较基础键值负载。','This run compares key-value workloads only. ')+(d.reason.includes('unsupported')?t('完整命令探测未通过。','The full command probe failed.'):t('完整矩阵超预算。','The full suite exceeded the budget.'))+'</div>':'')+body;
function inspect(arm){
focusArm=arm;const p=pts.find(r=>r.arm===arm),by=p[mode==='observed'?'dominated_by':'confirmed_by'];
$('focus').innerHTML='<div class="row"><small>'+t('当前服务','SELECTED SERVICE')+'</small><span class="pill">'+(valid?front.length+' / '+pts.length+t(' 入围',' retained'):'—')+'</span></div><h2>'+dot(arm)+'</h2><p>'+(valid?(p[mode]?(mode==='observed'?t('位于观测前沿','On observed frontier'):t('未证实被支配','No confirmed dominance')):t('被支配于 ','Dominated by ')+esc(by)):t('仅展示测量值','Measurements only'))+'</p><div class="big">'+numX(p.x)+' <small>'+xLabel+'</small></div><p>'+numX(p.left)+' – '+numX(p.right)+'</p><div class="big">'+fmt(p.y,3)+' <small>'+labels[axis]+' · '+unit+'</small></div><p>'+fmt(p.low,3)+' – '+fmt(p.high,3)+'</p><p>PSS · '+fmt(mem(p),2)+' '+(combined?unit:'MiB')+'</p><hr><div class="row"><b>'+t('前沿稳定性','Frontier stability')+'</b><b>'+(p.hits===null?'—':p.hits+' / '+p.rounds)+'</b></div><div class="track"><div class="fill" style="width:'+100*(p.hits||0)/p.rounds+'%;background:#53d6bd"></div></div><p class="sub">'+(combined?t('逐轮重算综合前沿','Recomputed for each round'):t('按逐轮观测前沿计数','Appearances across individual rounds'))+'</p>';
document.querySelectorAll('[data-arm]').forEach(el=>{el.classList.toggle('picked',el.dataset.arm===arm);const h=el.querySelector('.halo');if(h)h.setAttribute('opacity',el.dataset.arm===arm?'.55':'0')})
}
document.querySelectorAll('[data-arm]').forEach(el=>{el.onmouseenter=el.onfocus=el.onclick=()=>inspect(el.dataset.arm);el.onkeydown=e=>{if(e.key==='Enter')inspect(el.dataset.arm)}});
inspect(focusArm||front[0]?.arm||pts[0].arm);
drill();
$('ci').onchange=e=>{showCI=e.target.checked;render()};
$('export').onclick=()=>{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([$('paretoPlot').outerHTML],{type:'image/svg+xml'}));a.download=(combined?'cpu'+n+'-composite':scene)+'-'+axis+'-'+mode+'.svg';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)}
}

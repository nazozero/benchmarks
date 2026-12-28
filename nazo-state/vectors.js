import {names} from './measurements/chart.js?v=9';

const unique = values => [...new Set(values)].sort((a,b)=>a-b);
const fmt = (x,d=0) => x.toLocaleString('en-US',{maximumFractionDigits:d});
const pct = x => (100*x).toFixed(3)+'%';
const label = r => names[r.name] || r.name;
function add(parent,tag,text,cls){
  const el=document.createElement(tag);
  if(text!=null)el.textContent=text;
  if(cls)el.className=cls;
  parent.append(el);
  return el;
}

export function mount(section){
  const find=s=>section.querySelector(s);
  const {rows,resources,count,dim}=JSON.parse(find('script').textContent);
  const cpus=unique(rows.map(r=>r.cpu)), clients=unique(rows.map(r=>r.clients));
  let cpu=cpus.at(-1), connections=clients.at(-1), ef='auto', scene=0, metric=0;
  let sort='qps', direction=-1, say, points=[];
  const dialog=find('dialog'), browser=find('[data-browser]'), mobile=matchMedia('(max-width:900px)');
  function place(){
    dialog.close();
    (mobile.matches?dialog:find('aside')).append(browser);
  }
  place();
  mobile.addEventListener('change',place);
  find('.bench-picker').onclick=()=>dialog.showModal();
  find('[data-close]').onclick=()=>dialog.close();
  find('[data-dataset]').textContent=fmt(count)+' × '+dim+' · FP32 · Cosine · Recall@10';
  const svg=find('svg'),tip=find('.bench-tip');
  new ResizeObserver(()=>plot(svg,tip,points,say)).observe(svg);
  function button(parent,text,active,click){
    const b=add(parent,'button',text);
    b.setAttribute('aria-pressed',active);
    b.onclick=()=>{click();draw()};
  }
  function filter(title,options,current,change,format=String){
    const group=add(find('[data-variants]'),'div',null,'bench-tabs');
    add(group,'span',title);
    options.forEach(v=>button(group,format(v),v===current,()=>change(v)));
  }
  function draw(){
    const t=say;
    const titles=[t('综合帕累托','Pareto overview'),'Recall ≥ 90%','Recall ≥ 95%','Recall ≥ 99%',
      t('索引构建','Index build'),t('内存消耗','Memory'),t('持续查询','Sustained queries'),t('崩溃恢复','Crash recovery')];
    const list=find('[data-choices]');
    list.replaceChildren();
    titles.forEach((title,i)=>{
      if(i===4)add(list,'strong',t('资源与稳定性','Resources & stability'));
      button(list,title,i===scene,()=>{
        scene=i; metric=0; dialog.close();
        sort=['qps','qps','qps','qps','seconds','memory','sustained','restart'][i];
        direction=i<4||i===6?-1:1;
      });
    });
    find('[data-current]').textContent=titles[scene];
    const query=scene<4, fixed=scene>=6;
    find('[data-variants]').replaceChildren();
    if(!fixed)filter('CPU',cpus,cpu,v=>cpu=v);
    const metrics=find('[data-metrics]');
    metrics.replaceChildren();
    let data,columns,note,help;
    points=[];
    if(query){
      filter(t('并发','Clients'),clients,connections,v=>connections=v);
      filter('EF',['auto','all','default',...unique(rows.map(r=>r.ef).filter(Boolean))],ef,v=>ef=v,
        v=>({auto:t('自动','Auto'),all:t('全部','All'),default:t('默认','Default')})[v]||v);
      const target=[0,.9,.95,.99][scene];
      points=rows.filter(r=>r.cpu===cpu && r.clients===connections &&
        (!target||r.targets.includes(target)) && (['auto','all'].includes(ef)||ef===(r.ef??'default')))
        .map(r=>({...r,qps:r.qps[0],recall:r.recall[0],low:r.qps[1],high:r.qps[2],
          p50:r.p50_us[0],p95:r.p95_us[0],p99:r.p99_us[0]})).sort((a,b)=>b.qps-a.qps||b.recall-a.recall);
      for(const p of points)p.front=!points.some(q=>q.qps>=p.qps&&q.recall>=p.recall&&(q.qps>p.qps||q.recall>p.recall));
      data=ef==='auto'?points.filter((p,i)=>points.findIndex(q=>q.name===p.name)===i):points.slice();
      note=ef==='auto'?t('图中保留全部符合条件的点，表格每库取 QPS 最高的配置。','Chart shows all qualifying points. Table shows the highest QPS per service.'):
        t('召回率越靠右越高，吞吐量越靠上越高。','Higher recall to the right, higher throughput at the top.');
      help=t('召回率门槛须 12 轮全部达标。延迟单位为 µs。','Recall thresholds must hold in all 12 rounds. Latencies in µs.');
      [t('性能','Performance'),t('资源','Resources'),t('统计','Statistics')].forEach((v,i)=>
        button(metrics,v,i===metric,()=>{metric=i;sort='qps';direction=-1}));
      columns=[['ef','EF',x=>x??t('默认','Default')],['recall','Recall@10',pct],['qps','QPS',fmt],
        ...[[['p50','P50 µs'],['p95','P95 µs'],['p99','P99 µs']],
          [['server_cores',t('等效核','Cores')],['pss_mib','PSS MiB'],['client_busy',t('客户端 %','Client %')],['scale',t('较上档并发','vs prior clients'),x=>fmt(x,2)+'×']],
          [['low',t('95% CI 下限','95% CI low'),fmt],['high',t('95% CI 上限','95% CI high'),fmt],['aa_qps','A/A QPS %'],['aa_p99_us','A/A P99 %'],['targets',t('达标','Target'),x=>x.length?Math.max(...x)*100+'%':'—']]][metric]];
    }else{
      data=resources.filter(r=>r.cpu===(fixed?cpus.at(-1):cpu));
      columns=[['api','API',x=>x.toUpperCase()],...[
        [['seconds',t('构建秒数','Build (s)')],['memory','PSS MiB']],
        [['memory','PSS MiB'],['peak',t('峰值 MiB','Peak MiB')]],
        [['sustained','QPS',fmt]],
        [['recovery','SIGKILL',x=>x==='passed'?t('通过','Passed'):t('不支持','Unsupported')],['restart',t('重启与校验 (s)','Restart & verify (s)')]]
      ][scene-4]];
      note=[t('三次独立构建的中位数','Median of three independent builds'),t('构建后 PSS 中位数和采样峰值','Median post-build PSS and sampled peak'),
        cpus.at(-1)+' CPU · 300 s',cpus.at(-1)+' CPU · SIGKILL'][scene-4];
      help=scene===7?t('验证进程终止后的恢复，不模拟断电。','Tests process termination, not power loss.'):'';
    }
    find('[data-note]').textContent=note;
    find('[data-help]').textContent=help;
    find('figure').hidden=!points.length;
    plot(svg,tip,points,t);
    find('[data-selection]').textContent=data.length?
      t('显示 '+data.length+' 行','Showing '+data.length+' rows')+(query?' · '+points.length+t(' 个测量点',' points'):''):
      t('没有符合条件的结果，请切换召回率或 EF。','No matches. Change recall or EF.');
    find('table').hidden=!data.length;
    const head=find('thead'),body=find('tbody');
    head.replaceChildren();body.replaceChildren();
    const header=add(head,'tr');
    columns.unshift(['name',t('服务','Service'),x=>names[x]||x]);
    for(const [key,title] of columns){
      const th=add(header,'th');
      if(key===sort)th.setAttribute('aria-sort',direction===1?'ascending':'descending');
      add(th,'button',title+(key===sort?(direction===1?' ↑':' ↓'):'')).onclick=()=>{
        direction=key===sort?-direction:1;sort=key;draw();
      };
    }
    const value=r=>sort==='targets'?Math.max(0,...r.targets):r[sort];
    data.sort((a,b)=>{
      const x=value(a),y=value(b);
      if(x==null||y==null)return Number(x==null)-Number(y==null);
      return direction*(typeof x==='string'?x.localeCompare(y):x-y);
    });
    for(const r of data){
      const tr=add(body,'tr',null,r.front?'front':'');
      for(const [key,,format] of columns){
        const x=r[key];
        const cell=add(tr,key==='name'?'th':'td',x==null&&key!=='ef'?'—':format?format(x):fmt(x,2));
        if(key==='qps')cell.style.setProperty('--bar',100*x/points[0].qps+'%');
      }
    }
  }
  section.renderMetrics=t=>{
    say=t;
    find('[data-close]').ariaLabel=t('关闭','Close');
    const facts=find('.bench-facts');
    facts.replaceChildren();
    for(const [n,title] of [[new Set(rows.map(r=>r.name)).size,t('实测数据库','Measured services')],[rows.length,t('测量点','Points')],[3,t('独立建索引','Index builds')],[12,t('轮次','Rounds')]]){
      const card=add(facts,'div');add(card,'strong',n);add(card,'span',title);
    }
    draw();
  };
}
function plot(svg,tip,points,t){
  tip.hidden=true;
  svg.replaceChildren();
  const w=svg.clientWidth,h=svg.clientHeight;
  if(!w||!points.length)return;
  const left=60,right=w-24,top=24,bottom=h-34;
  const peak=points[0].qps*1.06;
  const min=Math.max(0,Math.min(...points.map(p=>p.recall))-.01);
  const x=r=>left+(right-left)*(r-min)/(1-min),y=q=>bottom-(bottom-top)*q/peak;
  function node(tag,attrs,text){
    const e=document.createElementNS(svg.namespaceURI,tag);
    for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);
    if(text)e.textContent=text;
    svg.append(e);
    return e;
  }
  for(let i=0;i<=4;i++){
    const q=peak*i/4,r=min+(1-min)*i/4;
    node('path',{d:'M'+left+' '+y(q)+'H'+right,class:'grid'});
    node('text',{x:left-7,y:y(q)+4,'text-anchor':'end'},fmt(q));
    if(w>430||i%2===0)node('text',{x:x(r),y:bottom+22,'text-anchor':'middle'},(100*r).toFixed(1)+'%');
  }
  const occupied=points.map(p=>[x(p.recall)-7,y(p.qps)-7,14,14]);
  const front=points.filter(r=>r.front).reverse();
  if(front.length>1)node('polyline',{points:front.map(r=>x(r.recall)+','+y(r.qps)).join(' '),stroke:'#087358','stroke-dasharray':'4 4',fill:'none'});
  const labeled=new Set();
  for(const p of [...points].sort((a,b)=>Number(b.front)-Number(a.front))){
    const cx=x(p.recall),cy=y(p.qps),name=label(p);
    if(labeled.has(name))continue;
    const el=node('text',{class:p.front?'front':'label','pointer-events':'none'},name);
    const width=el.getComputedTextLength()+6;
    let placed=false;
    for(const dy of [-10,-28,8,-46,26]){
      for(const dx of [10,-width-10]){
        const a=cx+dx,b=cy+dy;
        if(a<left||a+width>w||b<0||b+19>bottom||
          occupied.some(([u,v,m,n])=>a<u+m&&u<a+width&&b<v+n&&v<b+19))continue;
        occupied.push([a,b,width,19]);labeled.add(name);
        el.setAttribute('x',a+3);el.setAttribute('y',b+14);placed=true;break;
      }
      if(placed)break;
    }
    if(!placed)el.remove();
  }
  for(const p of points.slice().sort((a,b)=>Number(a.front)-Number(b.front))){
    const cx=x(p.recall),cy=y(p.qps),name=label(p);
    const ef='EF '+(p.ef??t('默认','Default'));
    const dot=node('circle',{cx,cy,r:p.front?6:5,fill:p.front?'#087358':'#81989f',stroke:'white',tabindex:0,
      'aria-label':[name,ef,pct(p.recall),fmt(p.qps)+' QPS'].join(' ')});
    function show(){
      tip.replaceChildren();tip.hidden=false;
      add(tip,'strong',name);add(tip,'small',ef);
      for(const [key,v] of [['Recall@10',pct(p.recall)],['QPS',fmt(p.qps)],['P99',fmt(p.p99,2)+' µs']]){
        add(tip,'span',key);add(tip,'b',v);
      }
      const a=svg.getBoundingClientRect(),b=tip.parentNode.getBoundingClientRect();
      tip.style.left=Math.max(6,Math.min(b.width-tip.offsetWidth-6,a.left-b.left+cx-tip.offsetWidth/2))+'px';
      tip.style.top=a.top-b.top+cy+(cy>tip.offsetHeight+12?-tip.offsetHeight-10:12)+'px';
    }
    dot.onpointerenter=dot.onfocus=dot.onclick=show;
    dot.onpointerleave=e=>{if(e.pointerType==='mouse')tip.hidden=true};
    dot.onblur=()=>tip.hidden=true;
  }
  svg.onclick=e=>{if(e.target.localName!=='circle')tip.hidden=true};
}

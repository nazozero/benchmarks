import {names} from './measurements/chart.js?v=12';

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
  const hidden=new Set();
  const find=s=>section.querySelector(s);
  const base=JSON.parse(find('script').textContent);
  let goal=0.95;
  if(base.high){
    const h=base.high;
    h.rows=Object.entries(h.summary).flatMap(([service,entry])=>entry.configurations.map(r=>({
      ...r,name:service==='nazo'?'nazo022':service,api:entry.api,cpu:h.cpu,clients:h.clients,
      ef:r.ef==='default'?null:Number(r.ef),
      selected:entry.targets.filter(v=>v.met&&v.ef===r.ef).map(v=>v.target)
    })));
  }
  let dataset=base, {rows,resources,count,dim}=base, kind='top10';
  let cpus=unique(rows.map(r=>r.cpu)), clients=unique(rows.map(r=>r.clients));
  let cpu=cpus.at(-1), connections=clients.at(-1), ef='all', scene=0, metric=0;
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

  const svg=find('figure > svg'),tip=find('.bench-tip');
  let renderChart=()=>{};
  new ResizeObserver(()=>renderChart()).observe(svg);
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
    const extra=dataset===base.arxiv, high=dataset===base.high;
    const longRun=extra&&rows[0].min_ns!=null;
    const recallLabel=kind==='top100'&&scene===0?'Recall@100':'Recall@10';
    find('[data-dataset]').textContent=fmt(count)+' × '+dim+' · FP32 · Cosine';
    find('.bench-export').href=high?'high-recall.csv':extra?'arxiv768.csv':'vectors.csv';

    const titles=high?[t('高召回检索','High recall')]:extra?[t('查询性能','Query performance'),t('索引构建','Index build'),t('混合更新','Mixed updates')]:[t('查询性能','Query performance'),t('索引构建','Index build'),t('稳定性','Stability'),t('恢复验证','Recovery check')];
    const views=find('[data-views]');
    views.replaceChildren();
    titles.forEach((title,i)=>button(views,title,i===scene,()=>{
      scene=i;metric=0;dialog.close();
      sort=['qps','seconds','name','name'][i];direction=i===0?-1:1;
    }));
    const query=scene===0, fixed=scene>=2, stability=!extra&&scene===2, rail=query||stability;
    const list=find('[data-choices]');
    list.replaceChildren();
    find('aside').hidden=find('.bench-picker').hidden=!rail;
    find('.bench-layout').style.gridTemplateColumns=rail?'':'minmax(0,1fr)';
    const threshold=find('[data-limit] input');
    find('[data-limit]').hidden=!query||high;
    threshold.oninput=draw;
    const target=high?goal:threshold.valueAsNumber/100||0;
    const efLabel=v=>v==='all'?t('性能前沿','Performance frontier'):v==='default'?t('默认配置','Server default'):'EF '+v;
    const trends=['QPS','Recall@10','P99 µs','PSS MiB'];
    const scenarios={top10:'Top-10',top100:'Top-100',filtered:t('过滤 10% · Top-10','10% filter · Top-10')};
    const active=rows.filter(r=>!extra||r.kind===kind);
    if(extra&&query){
      for(const [key,title] of Object.entries(scenarios)){
        button(list,title,kind===key,()=>{kind=key;ef='all';dialog.close()});
      }
      add(list,'strong',t('搜索范围','Search breadth'));
    }
    const options=query?['all','default',...unique(active.map(r=>r.ef).filter(Boolean))]:trends;
    const goalLabel=v=>v?'Recall@10 ≥ '+fmt(100*v,1)+'%':t('全部配置','All configurations');
    if(high){
      for(const v of [...dataset.targets,0])button(list,goalLabel(v),v===goal,()=>{goal=v;dialog.close()});
    }else if(rail)options.forEach((v,i)=>button(list,query?efLabel(v):v,query?ef===v:metric===i,()=>{
      if(query)ef=v;else metric=i;
      dialog.close();
    }));
    find('[data-current]').textContent=high?goalLabel(goal):query?(extra?scenarios[kind]+' · ':'')+efLabel(ef):stability?trends[metric]:titles[scene];
    find('[data-variants]').replaceChildren();
    if(!fixed)filter('CPU',cpus,cpu,v=>cpu=v);
    const metrics=find('[data-metrics]');
    metrics.replaceChildren();
    let data,columns,note,help;
    points=[];
    if(query){
      filter(t('并发','Clients'),clients,connections,v=>connections=v);
      if(!high)filter('Recall',[0,70,80,90,95,99],target*100,v=>threshold.value=v||'',v=>v?v+'%':t('不限','Any'));
      points=active.filter(r=>r.cpu===cpu && r.clients===connections &&
        (!high?threshold.validity.valid:!goal||r.selected.includes(goal)) && r.min_recall>=target && (ef==='all'||ef===(r.ef??'default')))
        .map(r=>({...r,qps:r.qps[0],recall:r.recall[0],low:r.qps[1],high:r.qps[2],
          p50:r.p50_us[0],p95:r.p95_us[0],p99:r.p99_us[0]})).sort((a,b)=>b.qps-a.qps||b.recall-a.recall);
      const legend=find('.bench-legend');
      legend.setAttribute('aria-label',t('引擎筛选','Engine filters'));
      const focused=legend.contains(document.activeElement)?document.activeElement.dataset.engine:null;
      legend.replaceChildren();
      for(const name of [...new Set(points.map(p=>p.name))].sort()){
        const key=add(legend,'button',names[name]||name);
        key.dataset.engine=name;
        key.setAttribute('aria-pressed',!hidden.has(name));
        key.onclick=()=>{
          if(hidden.has(name))hidden.delete(name);else hidden.add(name);
          draw();
        };
        if(name===focused)key.focus({preventScroll:true});
      }
      add(legend,'small',t('↗ 更优 · 高吞吐 / 高召回','↗ Better · high QPS / high recall'));
      points=points.filter(p=>!hidden.has(p.name));
      for(const p of points)p.front=!points.some(q=>q.qps>=p.qps&&q.recall>=p.recall&&(q.qps>p.qps||q.recall>p.recall));
      data=points.slice();
      note=t('每行对应图中一个配置。实心标记为当前观测前沿，空心标记为其余配置。','One row per plotted configuration. Solid markers show the visible frontier. Other configurations are outlined.');
      help=t('召回率门槛须 12 轮全部达标。延迟单位为 µs。','Recall thresholds must hold in all 12 rounds. Latencies in µs.');
      [t('性能','Performance'),t('资源','Resources'),t('统计','Statistics')].forEach((v,i)=>
        button(metrics,v,i===metric,()=>{metric=i;sort='qps';direction=-1}));
      if(extra&&kind==='filtered'){
        const missing=resources.filter(r=>!r.filtered).map(label).join(', ');
        help+=t(' 每十条取一条，按过滤后的精确近邻计算。',' Every tenth vector, scored against filtered exact neighbors.');
        if(missing)help+=t(' 未测该接口 · ',' Not measured with this adapter · ')+missing;
      }
      columns=[['ef','EF',x=>x??t('默认','Default')],['recall',recallLabel,pct],['qps','QPS',fmt],
        ...[[['p50','P50 µs'],['p95','P95 µs'],['p99','P99 µs']],
          [['server_cores',t('等效核','Cores')],['pss_mib','PSS MiB'],['client_busy',t('客户端 %','Client %')],['scale',t('较上档并发','vs prior clients'),x=>fmt(x,2)+'×']],
          [['min_recall',t('最低召回率','Min recall'),pct],['low',t('95% CI 下限','95% CI low'),fmt],['high',t('95% CI 上限','95% CI high'),fmt],['aa_qps','A/A QPS %'],['aa_p99_us','A/A P99 %'],['targets',t('达标','Target'),x=>x.length?Math.max(...x)*100+'%':'—']]][metric]];
      if(high){
        const missing=Object.entries(dataset.summary).flatMap(([name,entry])=>entry.targets
          .filter(r=>r.target===goal&&!r.met)
          .map(r=>label({name:name==='nazo'?'nazo022':name})+' '+pct(r.min_recall)));
        note=t('1,000 条校准查询与 9,000 条正式查询分离。每库选取 12 轮全部达标的最高中位 QPS 配置。','1,000 calibration queries and 9,000 separate evaluation queries. Each target selects the highest median QPS passing all 12 rounds per engine.');
        if(missing.length)help+=t(' 未达标（最佳配置的最低召回率）· ',' Below target (best minimum recall) · ')+missing.join(', ');
        if(metric===1)columns.splice(-1,1,['cpu_us_per_query','CPU µs/op']);
        if(metric===0)columns.push(['min_recall',t('最低召回率','Min recall'),pct],['api','API',String]);
      }
    }else if(extra&&scene===2){
      data=dataset.mixed.slice();
      columns=[['recall','Recall@10',pct],['ops_s','ops/s',fmt],['query_p99_us',t('查询 P99 µs','Query P99 µs')],['write_p99_us',t('更新 P99 µs','Update P99 µs')]];
      note=t('单连接 · 95% 查询 / 5% 更新 · 默认 EF','One connection · 95% queries / 5% updates · default EF');
      help=t('每组 380 次查询与 20 次更新。交换向量后还原，按查询时的映射计算召回率。P99 分读写分别计算，显示 12 轮中位数。','Each cycle includes 380 queries and 20 updates. Swaps are reversed and recall follows the current mapping. Read and write P99 are computed separately and reported as 12-round medians.');
    }else{
      data=resources.filter(r=>r.cpu===(fixed?cpus.at(-1):cpu));
      columns=[['api','API',x=>x.toUpperCase()],...[
        [['seconds',t('构建 (s)','Build (s)')],['inserts',t('写入向量/s','Vectors/s'),fmt],['memory','PSS MiB'],['peak',t('采样峰值 MiB','Peak MiB')]],
        [['ef','EF',x=>x??t('默认','Default')],['sustained','QPS',fmt],['avg_recall','Recall@10',pct],['worst_p99',t('最差分段 P99 µs','Worst block P99 µs')]],
        [['recovery','SIGKILL',x=>x==='passed'?t('通过','Passed'):t('不支持','Unsupported')],['restart',t('重启与校验 (s)','Restart & verify (s)'),x=>fmt(x,4)]]
      ][scene-1]];
      note=[t('三次独立构建的中位数。写入速率只计写入阶段。','Medians across three builds. Insert rate covers insertion only.'),
        cpus.at(-1)+' CPU · 300 s · '+t('单连接 · 每库独立选择 EF','One connection · EF chosen per service'),
        cpus.at(-1)+' CPU · SIGKILL · '+t('独立小样本，8 条四维向量','Separate fixture of eight 4D vectors')][scene-1];
      help=[t('PSS 为服务进程内存，峰值取三次构建中的最大采样值。','Process PSS with the highest sampled peak across builds.'),
        t('每段约 10 秒。表中召回率按请求数加权。仅测首次构建，不能代表长期稳定性。','Approx. 10 s blocks. Recall is weighted by query count. Short run on the first build only.'),
        t('验证写入、更新、删除在进程终止后能否恢复。耗时包含重启与校验，不代表完整数据集恢复时间或断电恢复能力。','Checks inserts, updates and deletion after process termination. Timing covers restart and verification of this fixture only. Power loss was not tested.')][scene-1];
    }
    if(longRun&&(query||scene===2)){
      note=t('每窗口 ≥ 3 秒且 ≥ 3,072 次查询 · ','Each window ≥ 3 s and ≥ 3,072 queries · ')+note;
      if(metric===2||scene===2){
        columns.push(['min_ns',t('最短窗口 (s)','Shortest (s)'),n=>(n/1e9).toFixed(3)],
          ['min_queries',t('最少查询数','Min queries'),fmt]);
      }
    }
    find('.bench-legend').hidden=!query;
    find('figure').hidden=!(query&&find('.bench-legend button'))&&!stability;
    svg.style.display=query&&!points.length?'none':'';
    renderChart=()=>stability?timeline(svg,tip,data,metric,trends[metric]):plot(svg,tip,points,t,recallLabel);
    renderChart();
    find('[data-note]').textContent=note;
    find('[data-help]').textContent=help;

    find('[data-selection]').textContent=data.length?
      t('显示 '+data.length+' 行','Showing '+data.length+' rows')+(query?' · '+points.length+t(' 个测量点',' points'):''):
      t('没有符合条件的结果，请调整筛选或图例。','No matches. Adjust filters or the legend.');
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
    const sources=find('[data-sources]');
    sources.replaceChildren();
    if(base.arxiv||base.high)for(const [title,source] of [['GloVe · 100D',base],['arXiv · 768D',base.arxiv],['GloVe · 95–99.9%',base.high]]){
      if(!source)continue;
      const b=add(sources,'button',title);
      b.setAttribute('aria-pressed',dataset===source);
      b.onclick=()=>{
        dataset=source;
        ({rows,resources,count,dim}=source);
        cpus=unique(rows.map(r=>r.cpu));clients=unique(rows.map(r=>r.clients));
        cpu=cpus.at(-1);connections=clients.at(-1);kind='top10';ef='all';
        scene=metric=0;sort='qps';direction=-1;
        find('[data-limit] input').value='';
        section.renderMetrics(t);
      };
    }
    const facts=find('.bench-facts');
    facts.replaceChildren();
    for(const [n,title] of [[new Set(rows.map(r=>r.name)).size,t('实测数据库','Measured services')],[rows.length,t('测量点','Points')],[3,t('独立建索引','Index builds')],[12,t('轮次','Rounds')]]){
      const card=add(facts,'div');add(card,'strong',n);add(card,'span',title);
    }
    draw();
  };
}
function plot(svg,tip,points,t,recallLabel){
  svg.onpointermove=svg.onpointerleave=svg.onclick=null;
  svg.setAttribute("aria-label",recallLabel+" × QPS");
  tip.hidden=true;
  svg.replaceChildren();
  const w=svg.clientWidth,h=svg.clientHeight;
  if(!w||!points.length)return;
  const left=w<400?43:58,right=w-24,top=44,bottom=h-60;
  const raw=points[0].qps/4,unit=10**Math.floor(Math.log10(raw));
  const step=[1,2,2.5,5,10].find(n=>n*unit>=raw)*unit;
  const ticks=Math.ceil(points[0].qps/step),peak=ticks*step;
  const span=100-Math.min(...points.map(p=>p.recall))*100;
  const min=Math.max(0,(10-Math.max(1,Math.ceil(span/10-1e-10)))/10);
  const stride=[1,2,5,10,20,25,50].find(n=>n*(w<400?5:9)>=Math.round((1-min)*100));
  const x=r=>left+(right-left)*(r-min)/(1-min),y=q=>bottom-(bottom-top)*q/peak;
  function node(tag,attrs,text){
    const e=document.createElementNS(svg.namespaceURI,tag);
    for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);
    if(text)e.textContent=text;
    svg.append(e);
    return e;
  }
  node('text',{x:left,y:17,class:'label','text-anchor':'middle'},'QPS ↑');
  node('text',{x:right,y:h-6,class:'label','text-anchor':'end'},recallLabel+' →');
  for(let i=0;i<=ticks;i++){
    const q=i*step;
    node('path',{d:'M'+left+' '+y(q)+'H'+right,stroke:i?'var(--rule)':'var(--axis)'});
    node('text',{x:left-8,y:y(q)+4,'text-anchor':'end'},q>=1000?fmt(q/1000,2)+'k':fmt(q,2));
  }
  const start=Math.round(min*100);
  const labels=[start];
  for(let r=100-stride;r>start;r-=stride){
    if(x(r/100)-left>=36)labels.push(r);
  }
  for(const r of [...labels.sort((a,b)=>a-b),100]){
    node('text',{x:x(r/100),y:bottom+21,'text-anchor':'middle'},r+'%');
  }
  const front=points.filter(r=>r.front);
  let path='M'+left+' '+y(front[0].qps);
  for(const p of front)path+='V'+y(p.qps)+'H'+x(p.recall);
  path+='V'+bottom;
  node('path',{d:path,stroke:'var(--boundary)','stroke-width':1,'stroke-dasharray':'3 3',fill:'none'});
  const curve=node('polyline',{fill:'none',stroke:'var(--engine)','stroke-width':1.25,'pointer-events':'none'});
  const dots=[];
  function highlight(name,selected){
    if(!name)tip.hidden=true;

    curve.dataset.engine=name||'';
    curve.setAttribute('points',points.filter(p=>p.name===name).sort((a,b)=>a.recall-b.recall)
      .map(p=>x(p.recall)+','+y(p.qps)).join(' '));
    for(const [p,dot] of dots){
      const active=p.name===name;
      dot.style.opacity=name?(active?1:.2):(p.front?1:.72);
      dot.setAttribute('r',dot===selected?7:p.front?5.5:4);
      dot.setAttribute('stroke-width',dot===selected?2.5:1.6);
    }
  }
  for(const p of points.slice().sort((a,b)=>Number(a.front)-Number(b.front))){
    const cx=x(p.recall),cy=y(p.qps),name=label(p);
    const ef='EF '+(p.ef??t('默认','Default'));
    const dot=node('circle',{cx,cy,tabindex:0,'data-point':p.name,'data-engine':p.name,
      fill:p.front?'var(--engine)':'var(--paper)',stroke:p.front?'var(--paper)':'var(--engine)',
      'aria-label':[name,ef,pct(p.recall),fmt(p.qps)+' QPS'].join(' ')});
    dots.push([p,dot]);
    function show(){
      highlight(p.name,dot);
      tip.replaceChildren();tip.hidden=false;
      add(tip,'strong',name);add(tip,'small',ef);
      for(const [key,v] of [[recallLabel,pct(p.recall)],['QPS',fmt(p.qps)],['P99',fmt(p.p99,2)+' µs']]){
        add(tip,'span',key);add(tip,'b',v);
      }
      const a=svg.getBoundingClientRect(),b=tip.parentNode.getBoundingClientRect();
      tip.style.left=Math.max(6,Math.min(b.width-tip.offsetWidth-6,a.left-b.left+cx-tip.offsetWidth/2))+'px';
      tip.style.top=a.top-b.top+cy+(cy>tip.offsetHeight+12?-tip.offsetHeight-10:12)+'px';
    }
    dot.onpointerenter=dot.onfocus=dot.onclick=show;
    dot.onpointerleave=e=>{if(e.pointerType==='mouse')highlight(null)};
    dot.onblur=()=>highlight(null);
  }
  highlight(null);
  svg.onclick=e=>{if(!e.target.closest('[data-point]'))highlight(null)};
}

function timeline(svg,tip,rows,metric,title){
  tip.hidden=true;
  svg.replaceChildren();
  const w=svg.clientWidth,h=svg.clientHeight;
  if(!w)return;
  const series=rows.map(r=>{
    let elapsed=0;
    return r.blocks.map(b=>{
      elapsed+=b.seconds;
      return [elapsed,[b.count/b.seconds,b.recall*100,b.p99_us,b.pss_kib/1024][metric]];
    });
  });
  const values=series.flat().map(p=>p[1]).filter(Number.isFinite);
  if(!values.length)return;
  const max=metric===1?100:Math.max(...values)*1.04||1;
  const duration=Math.max(...series.map(s=>s.at(-1)[0]));
  const x=v=>68+(w-91)*v/duration,y=v=>h-88-(h-116)*v/max;
  function node(tag,attrs,text){
    const el=document.createElementNS(svg.namespaceURI,tag);
    for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v);
    if(text)el.textContent=text;
    svg.append(el);
  }
  for(let i=0;i<=4;i++){
    const v=max*i/4;
    node('path',{d:'M68 '+y(v)+'H'+(w-23),class:'grid'});
    node('text',{x:61,y:y(v)+4,'text-anchor':'end'},fmt(v,1)+(metric===1?'%':''));
    if(w>460||i%2===0)node('text',{x:x(duration*i/4),y:h-68,'text-anchor':'middle'},fmt(duration*i/4)+'s');
  }
  const colors=['#087358','#5d54c4','#bd541a','#1074af','#ae396e','#69722c'];
  series.forEach((s,i)=>{
    const color=colors[i%colors.length];
    const coords=s.filter(p=>Number.isFinite(p[1]));
    node('polyline',{points:coords.map(([a,b])=>x(a)+','+y(b)).join(' '),fill:'none',stroke:color,'stroke-width':2});
    const left=4+i%3*(w/3),top=h-40+20*Math.floor(i/3);
    node('rect',{x:left,y:top-8,width:9,height:9,fill:color});
    node('text',{x:left+13,y:top},label(rows[i]));
  });
  svg.setAttribute('aria-label',title);
  svg.onpointermove=svg.onclick=e=>{
    const time=Math.max(0,(e.clientX-svg.getBoundingClientRect().left-68)/(w-91)*duration);
    tip.replaceChildren();tip.hidden=false;
    add(tip,'strong',title);add(tip,'small',fmt(series[0].find(p=>p[0]>=time)?.[0]??duration,1)+'s');
    series.forEach((s,i)=>{
      const value=(s.find(p=>p[0]>=time)||s.at(-1))[1];
      add(tip,'span',label(rows[i]));add(tip,'b',Number.isFinite(value)?fmt(value,2)+(metric===1?'%':''):'—');
    });
    tip.style.top='8px';tip.style.left=time>duration/2?'6px':(tip.parentNode.clientWidth-tip.offsetWidth-6)+'px';
  };
  svg.onpointerleave=()=>tip.hidden=true;
}

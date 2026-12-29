export const names = {__proto__:null,nazo:'NazoState', nazo020:'nazo-state 0.2.0', nazo022:'nazo-state 0.2.2', nazo023:'nazo-state 0.2.3', redis:'Redis', valkey:'Valkey', keydb:'KeyDB',
  kividb:'KiviDB', kevy:'Kevy', dragonfly:'Dragonfly', garnet:'Garnet'};
const format = n => n.toLocaleString('en-US',{maximumFractionDigits:2});
const mean = values => values.length === 1 ? values[0] :
  Math.exp(values.reduce((sum,n)=>sum+Math.log(n),0)/values.length);

function workload(id, say) {
  if(id.includes('-dataset-')){
    const [cpu,,tier,op,keys]=id.split('-');
    const size=keys>=1048576?keys/1048576+' GiB':keys/1024+' MiB';
    return cpu.slice(3)+' vCPU · '+op+' · '+(tier==='large'?say('大组','Large'):say('小组','Small'))+' · '+size+' · P1';
  }
  if(id.includes('-extended-')){
    const [cpu,op]=id.split('-extended-');
    const command=op.replace(/-c\d+-p1$/,'');
    const title=command==='queue'?say('消息队列','Queue'):command==='leaderboard'?say('排行榜','Leaderboard'):command.replaceAll('-',' ');
    return cpu.slice(3)+' vCPU · '+title+' · P1';
  }
  const [cpu, , op, size] = id.split('-');
  const [,clients,pipe] = id.match(/-(c\d+)-(p\d+)/);
  const label = ({
    mix: say('混合读写','Mix'), read95: say('95% 读','95% reads'),
    zipf: say('Zipf 热点','Zipf'), ttl:'TTL'
  }[op] || op.toUpperCase());
  const detail = op === 'ttl' ? '120–180 s' : size === '4096B' ? '4 KiB' : size;
  return cpu.slice(3)+' vCPU · '+label+' · '+detail+' · '+
    (clients === 'c1' ? say('单连接 · P1','1 client · P1') : pipe.toUpperCase());
}

export function workloads(rows) {
  const cases=[...new Set(rows.map(r=>r.case))];
  const services=new Set(rows.map(r=>r.db));
  rows=rows.filter(r=>!r.supplemental);
  const cohort=new Set(rows.map(r=>r.db));
  const common=cases.filter(c=>rows.filter(r=>r.case===c&&r.status!=='unsupported').length===cohort.size);
  return {cases,services,common};
}

export function summarize(rows, selected) {
  const cases = new Map();
  for (const row of rows) {
    if (selected && row.case !== selected) continue;
    if (!cases.has(row.case)) cases.set(row.case,[]);
    cases.get(row.case).push(row);
  }
  if(!cases.size)return [];
  const points = [...new Set(rows.map(r=>r.db))].map(db=>{
    const subset = [...cases.values()].map(group=>group.find(r=>r.db===db));
    const average = key => mean(subset.map(r=>r[key]));
    const relative = (key,best) => mean(subset.map(r=>
      r[key]/best(...cases.get(r.case).map(peer=>peer[key]))));
    return {db,version:subset[0].version,threads:selected?subset[0].server_threads_selected:null,
      x:selected ? average('ops_s') : 100*relative('ops_s',Math.max),
      y:selected ? average('p99_us') : relative('p99_us',Math.min),
      p50:selected ? average('p50_us') : relative('p50_us',Math.min),
      cpu:average('server_pct'), cores:average('cpu_cores'), pss:average('Pss'), spread:average('iqr_pct')};
  });
  for (const p of points) p.front = !points.some(q=>
    q.x>=p.x && q.y<=p.y && (q.x>p.x || q.y<p.y));
  return points.sort((a,b)=>b.x-a.x);
}

function plot(svg, points, selected, say) {
  const figure=svg.closest('figure'), tip=figure.querySelector('.bench-tip');
  tip.hidden=true;
  const width=svg.clientWidth, height=svg.clientHeight;
  if (!width || !points.length) return;
  svg.replaceChildren();
  const add = (tag,attrs,text) => {
    const el = document.createElementNS(svg.namespaceURI,tag);
    for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
    if (text!=null) el.textContent=text;
    svg.append(el);
    return el;
  };
  const mode=figure.querySelector('[aria-pressed=true]').dataset.scale;
  const lo=Math.min(...points.map(p=>p.y)), hi=Math.max(...points.map(p=>p.y));
  const log=mode==='log'||(mode==='auto' && hi/lo>10);
  const ticks=width<520?3:5;
  function scaleMax(max) {
    const step=10**Math.floor(Math.log10(max/ticks)-1);
    return Math.ceil(max/step/ticks)*step*ticks;
  }
  const xmax=selected?scaleMax(Math.max(...points.map(p=>p.x))):100;
  const unit=selected?(xmax>=1e6?1e6:1000):1;
  const ms=selected && scaleMax(hi)>=10000;
  const latencyUnit=ms?'ms':'µs';
  const latency=value=>(ms?value/1000:value).toLocaleString('en-US',{maximumFractionDigits:ms?4:2});
  const delay=value=>latency(value)+(selected?' '+latencyUnit:'×');
  const ymin=log?lo/1.15:0, ymax=log?hi*1.15:scaleMax(hi);
  const top=23,bottom=height-34,right=width-27;
  const yAt=v=>bottom-(bottom-top)*(log?Math.log(v/ymin)/Math.log(ymax/ymin):v/ymax);
  const values=[];
  if(log){
    for(let e=Math.floor(Math.log10(ymin));e<=Math.floor(Math.log10(ymax));e++)
      for(const m of [1,2,5]){
        const v=m*10**e;
        if(v>=ymin && v<=ymax && (!values.length || yAt(values.at(-1))-yAt(v)>30)) values.push(v);
      }
  }
  if(values.length<3){
    values.length=0;
    for(let i=0;i<=ticks;i++) values.push(log?ymin*(ymax/ymin)**(i/ticks):ymax*i/ticks);
  }
  const marks=values.map(v=>add('text',{x:0,y:yAt(v)+4,'text-anchor':'end'},latency(v)+(selected?'':'×')));
  const left=Math.max(40,...marks.map(t=>Math.ceil(t.getBBox().width)+18));
  marks.forEach((t,i)=>{
    t.setAttribute('x',left-12);
    const y=yAt(values[i]);
    add('line',{x1:left,x2:right,y1:y,y2:y,class:'grid'});
  });
  for(let i=0;i<=ticks;i++)
    add('text',{x:left+(right-left)*i/ticks,y:bottom+22,'text-anchor':'middle'},format(xmax*i/ticks/unit)+(selected?'':'%'));
  const dots=points.map(p=>({...p,cx:left+(right-left)*p.x/xmax,cy:yAt(p.y)}));
  add('polyline',{points:dots.filter(p=>p.front).map(p=>p.cx+','+p.cy).join(' '),
    fill:'none',stroke:'#138064','stroke-width':2});
  const labels=[];
  const overlap=(a,b)=>a.x<b.x+b.w+6 && a.x+a.w+6>b.x && a.y<b.y+b.h+5 && a.y+a.h+5>b.y;
  const obstacles=dots.map(d=>({x:d.cx-8,y:d.cy-8,w:16,h:16}));
  for(const p of dots){
    const label=add('text',{x:0,y:0,class:p.front?'front':'label'},names[p.db]);
    const box=label.getBBox(), w=box.width,h=box.height;
    const candidates=[];
    for(const x of [p.cx+15,p.cx-w-15,p.cx-w/2]){
      const safeX=Math.max(left,Math.min(width-w-5,x));
      for(let y=5;y+h<=bottom-4;y+=3){
        const rect={x:safeX,y,w,h};
        if(labels.some(b=>overlap(rect,b))||obstacles.some(b=>overlap(rect,b)))continue;
        const dx=Math.max(safeX-p.cx,p.cx-safeX-w,0);
        candidates.push({...rect,cost:Math.hypot(dx,y+h/2-p.cy)+(dx<8?8:0)});
      }
    }
    const pos=candidates.sort((a,b)=>a.cost-b.cost)[0];
    if(pos){
      labels.push(pos);
      label.setAttribute('x',pos.x-box.x);
      label.setAttribute('y',pos.y-box.y);
      if(pos.cost>19){
        const line=add('line',{x1:p.cx,y1:p.cy,x2:Math.max(pos.x,Math.min(pos.x+w,p.cx)),
          y2:pos.y+h/2,stroke:'#91a9a5','pointer-events':'none'});
        svg.insertBefore(line,svg.querySelector('polyline'));
      }
    }else label.remove();
    const fields=[
      [say('吞吐量','Throughput'),format(p.x)+(selected?' ops/s':'%')],
      ['P50',delay(p.p50)],['P99',delay(p.y)],
      [say('服务端 CPU','Server CPU'),format(p.cpu)+'%'],
      [say('等效核数','Core equivalents'),format(p.cores)],
      ['PSS',format(p.pss)+' MiB']
    ];
    const dot=add('circle',{cx:p.cx,cy:p.cy,r:p.front?7:5,fill:p.front?'#07735a':'#617c87',
      stroke:'white','stroke-width':1.5,tabindex:0,role:'button',
      'aria-label':[names[p.db],p.version,...fields.map(f=>f.join(' '))].join(', ')});
    const show=()=>{
      tip.replaceChildren();
      const put=(tag,text)=>{
        const el=document.createElement(tag);el.textContent=text;tip.append(el);
      };
      put('strong',names[p.db]);put('small',p.version);
      for(const [key,value] of fields){put('span',key);put('b',value)}
      tip.hidden=false;
      const frame=figure.getBoundingClientRect(),area=svg.getBoundingClientRect();
      const x=area.left-frame.left+p.cx,y=area.top-frame.top+p.cy;
      const w=tip.offsetWidth,h=tip.offsetHeight;
      const roomRight=x+w+20<figure.clientWidth;
      const preferLeft=pos && pos.x>p.cx && x>w+22;
      const side=roomRight&&!preferLeft?x+16:x-w-16;
      const fit=side>5;
      tip.style.left=Math.max(5,Math.min(figure.clientWidth-w-5,fit?side:x-w/2))+'px';
      const minTop=area.top-frame.top;
      const desired=fit?y-h/2:y>minTop+h+20?y-h-14:y+14;
      tip.style.top=Math.max(minTop,Math.min(figure.clientHeight-h-4,desired))+'px';
      svg.querySelector('.active')?.classList.remove('active');
      dot.classList.add('active');
    };
    const hide=()=>{dot.classList.remove('active');tip.hidden=true};
    for(const target of [dot,label]){
      target.onpointerenter=e=>{if(e.pointerType==='mouse')show()};
      target.onpointerleave=e=>{if(e.pointerType==='mouse')hide()};
      target.onclick=show;
    }
    dot.onfocus=show;
    dot.onblur=hide;
    dot.onkeydown=e=>{
      if(e.key==='Escape')hide();
      if(e.key==='Enter'||e.key===' '){e.preventDefault();show()}
    };
  }
  const suffix=selected?(unit===1e6?'M ops/s':'K ops/s'):'%';
  figure.querySelector('.bench-legend span').textContent='P99 ('+(selected?latencyUnit:'×')+') ↓ · '+
    (log?say('对数刻度','Log scale'):say('线性刻度','Linear scale'));
  figure.querySelector('figcaption').textContent=say('吞吐量','Throughput')+' ('+suffix+') · '+say('越高越好','Higher is better')+' →';
  svg.setAttribute('aria-label',say('观测前沿','Observed frontier')+' · '+points.filter(p=>p.front).map(p=>names[p.db]).join(', '));
}


export function mount(section,memory){
  const find=s=>section.querySelector(s);
  const svg=find('svg'), dialog=find('dialog'), search=find('input[type=search]');
  const views=[...section.querySelectorAll('[data-view]')];
  const modes={memory,...JSON.parse(find('[data-persistent]')?.dataset.persistent||'{}')};
  const versions=new Map(memory.map(r=>[r.db,r.version]));
  if(versions.has("nazo020"))names.nazo="nazo-state 0.1.2";
  for(const db of versions.keys()) if(!Object.hasOwn(names,db))names[db]=db.includes('@')?(names[db.split('@')[0]]||db.split('@')[0])+' · '+db.split('@')[1].replace('sha256-','').slice(0,8):db;
  let mode='memory',view='compare',metric='speed',selected='',sort=1,dir=-1;
  let rows,cases,common,points,say=zh=>zh;
  const selections=new Map();
  function button(label,action,active){
    const b=document.createElement('button');
    b.textContent=label;b.type='button';b.onclick=action;
    if(active!==undefined)b.setAttribute('aria-pressed',String(active));
    return b;
  }
  function tabs(target,labels,current,change){
    find(target).replaceChildren(...Object.entries(labels).map(([key,label])=>
      button(label,()=>{change(key);find(target+' [aria-pressed=true]')?.focus({preventScroll:true})},key===current)));
  }
  function title(id){
    if(!id)return say('综合前沿 · '+common.length+' 项共同负载','Composite · '+common.length+' shared workloads');
    if(mode==='memory')return workload(id,say);
    return ({MIX:'MIX · 50% GET / 50% SET · 256 B · P1',READ95:'READ95 · 95% GET · 256 B · P1',
      'LARGE-MIX':'LARGE-MIX · 95% GET · 1 KiB · P1',SET:'SET · 64 B · P16'})[id]||id+' · P1';
  }
  const mobile=matchMedia('(max-width: 900px)');
  const rail=find('.bench-rail'),browser=find('[data-browser]'),list=find('[data-choices]');
  function placeBrowser(){
    if(dialog.open)dialog.close();
    (mobile.matches?dialog:rail).append(browser);
  }
  mobile.addEventListener('change',placeBrowser);
  placeBrowser();
  const prefs=new Map();
  function details(id){
    if(mode!=='memory')return {group:mode,label:id};
    const [cpu,family,op,size,keys]=id.split('-');
    const cores=Number(cpu.slice(3));
    const extra=family==='extended';
    const command=extra?id.split('-extended-')[1].replace(/-c\d+-p\d+$/,''):op;
    const category=family==='dataset'?'data':/^(leaderboard|queue)$/.test(command)?'business':
      /^(H|Z|S(?!ET)|L)/.test(command)?command[0]:'base';
    const label=family==='dataset'?size:command==='leaderboard'?say('排行榜','Leaderboard'):
      command==='queue'?say('消息队列','Queue'):command.toUpperCase().replaceAll('-',' ');
    const variant=family==='dataset'?workload(id,say).split(' · ')[3]:
      !extra&&family==='kv'?size.replace('4096B','4 KiB'):null;
    return {group:category,label,cores,variant,clients:Number(id.match(/-c(\d+)-p/)[1]),pipe:Number(id.match(/-p(\d+)/)[1])};
  }
  const key=id=>{const d=details(id);return d.group+':'+d.label};
  function remember(){
    const url=new URL(location.href);
    for(const [k,v] of [['mode',mode==='memory'?'':mode],['workload',selected]]){
      if(v)url.searchParams.set(k,v);else url.searchParams.delete(k);
    }
    history.replaceState(history.state,'',url);
  }
  section.restoreWorkload=params=>{
    const k=params.get('mode')==='scaling'?'memory':params.get('mode')||'memory';
    if(!Object.hasOwn(modes,k)||!modes[k].length)return;
    mode=k;
    const id=params.get('workload');
    selected=modes[k].some(r=>r.case===id)?id:'';
    saveChoice(selected);
    if(selected)view='compare';
    search.value='';
  };
  function saveChoice(id){
    selected=id;selections.set(mode,id);
    if(id){
      const d=details(id);
      prefs.set(key(id),id);
      if(d.cores)prefs.set('cores',d.cores);
      if(d.group==='data')prefs.set('data',d.variant);
    }
  }
  function choose(id){
    saveChoice(id);
    if(dialog.open){dialog.close();search.value=''}
    remember();draw();
  }
  function prefer(ids){
    const first=details(ids[0]);
    const same=ids.filter(id=>first.group==='data'?details(id).variant===prefs.get('data'):details(id).cores===prefs.get('cores'));
    const options=same.length?same:ids;
    const saved=prefs.get(key(ids[0]));
    return options.includes(saved)?saved:options.at(0);
  }
  function variants(){
    const box=find('[data-variants]');
    box.replaceChildren();
    if(!selected||mode!=='memory')return;
    const all=cases.filter(id=>key(id)===key(selected)),d=details(selected);
    for(const [field,label] of [['cores','vCPU'],['variant',say('数据大小','Size')],['clients',say('连接','Clients')],['pipe',say('流水线','Pipeline')]]){
      let pool=all;
      if(field==='pipe')pool=all.filter(id=>details(id).cores===d.cores&&details(id).clients===d.clients&&details(id).variant===d.variant);
      if(field==='clients')pool=pool.filter(id=>details(id).variant===d.variant&&details(id).cores===d.cores);
      const values=[...new Set(pool.map(id=>details(id)[field]))];
      if(field!=='variant')values.sort((a,b)=>a-b);
      if(values.length<2)continue;
      const line=document.createElement('div');line.className='bench-tabs';
      const caption=document.createElement('span');caption.textContent=label;line.append(caption);
      for(const v of values){
        const options=pool.filter(id=>details(id)[field]===v);
        const next=options.find(id=>['cores','variant','clients','pipe'].every(f=>f===field||details(id)[f]===d[f]))||
          options.find(id=>details(id).cores===d.cores&&details(id).clients===d.clients)||options[0];
        const b=button(field==='pipe'?'P'+v:field==='clients'?v+' · P'+details(next).pipe:v,()=>choose(next),v===d[field]);
        b.title=title(next);line.append(b);
      }
      box.append(line);
    }
  }
  function choices(){
    const groups={base:say('基础操作','Core commands'),H:'Hash',L:'List',S:'Set',Z:'Sorted set',
      business:say('业务场景','Business'),data:say('数据集对照','Dataset pairs'),[mode]:mode};
    const terms=search.value.trim().toLowerCase().split(/\s+/);
    const buckets=new Map();
    for(const id of cases){
      const d=details(id);
      const text=[id,title(id),title(id).replace(/\s+/g,''),groups[d.group],d.label,d.cores+'核'].join(' ').toLowerCase();
      if(!terms.every(t=>/^p\d+$/.test(t)?text.split(/[^a-z0-9]+/).includes(t):text.includes(t)))continue;
      if(!buckets.has(key(id)))buckets.set(key(id),[]);
      buckets.get(key(id)).push(id);
    }
    const y=list.scrollTop;
    list.replaceChildren(button(say('综合前沿','Composite'),()=>choose(''),!selected));
    for(const [group,name] of Object.entries(groups)){
      const items=[...buckets.values()].filter(ids=>details(ids[0]).group===group);
      if(!items.length)continue;
      const h=document.createElement('strong');h.textContent=name;list.append(h);
      for(const ids of items){
        const id=ids.includes(selected)?selected:prefer(ids),d=details(id);
        const b=button(d.label,()=>choose(id),ids.includes(selected));
        b.title=title(id);
        if(ids.length>1){
          const count=document.createElement('small');count.textContent=ids.length;b.append(count);
        }
        list.append(b);
      }
    }
    if(!buckets.size)list.append(say('未找到负载','No matching workloads'));
    list.scrollTop=y;
  }
  function reveal(){
    const active=list.querySelector('[aria-pressed=true]');
    if(!active)return;
    const a=active.getBoundingClientRect(),b=list.getBoundingClientRect();
    if(a.top<b.top||a.bottom>b.bottom)list.scrollTop+=a.top-b.top-40;
  }
  function openNav(){
    dialog.showModal();search.focus();reveal();
  }
  find('.bench-picker').onclick=openNav;
  find('[data-close]').onclick=()=>dialog.close();
  search.oninput=()=>{list.scrollTop=0;choices()};
  browser.onkeydown=e=>{
    if(e.key==='Escape'&&dialog.open){e.preventDefault();dialog.close();return}
    if(e.target===search&&e.key==='Enter'){e.preventDefault();list.querySelector('button:nth-of-type(2)')?.click();return}
    if(!['ArrowUp','ArrowDown'].includes(e.key))return;
    e.preventDefault();
    const buttons=[...list.querySelectorAll('button')];
    const i=buttons.indexOf(e.target);
    const next=buttons[Math.max(0,Math.min(buttons.length-1,i+(e.key==='ArrowUp'?-1:1)))];
    if(mobile.matches||i<0)next.focus();
    else next.click();
  };
  function table(){
    const head=find('thead'),body=find('tbody'),unit=selected?' µs':' ×';
    const columns=[[say('数据库','Database'),p=>names[p.db]],
      [say('吞吐量','Throughput')+(selected?' ops/s':' %'),p=>p.x]];
    if(metric==='speed'){
      columns.push(['P50'+unit,p=>p.p50],['P99'+unit,p=>p.y]);
      if(selected&&points.some(p=>p.p999_us!=null))columns.push(['P99.9 µs',p=>p.p999_us]);
      columns.push([say('波动 %','IQR %'),p=>p.spread]);
      if(selected.includes('-dataset-')){
        for(const [key,label] of [['ops_s',say('吞吐 大/小','Ops large/small')],['p99_us','P99 '+say('大/小','large/small')]]){
          columns.push([label,p=>{
            const pair=t=>rows.find(r=>r.db===p.db&&r.case.includes('-dataset-'+t+'-'+selected.split('-')[3]+'-'));
            return pair('large')?.[key]/pair('small')?.[key];
          }]);
        }
      }
    }else if(metric==='cpu'){
      columns.push([say('服务端 CPU %','Server CPU %'),p=>p.cpu],[say('等效核数','Cores'),p=>p.cores],['PSS MiB',p=>p.pss]);
      if(selected&&points.some(p=>p.client_avg!=null))columns.push([say('客户端均值 %','Client avg %'),p=>p.client_avg],[say('客户端峰值 %','Client peak %'),p=>p.busy]);
    }else{
      columns.push([say('波动 %','IQR %'),p=>p.spread],['A/A ops %',p=>p.aa_ops_s_pct],['A/A P99 %',p=>p.aa_p99_us_pct]);
    }
    if(sort>=columns.length){sort=1;dir=-1}
    const value=columns[sort][1];
    const sorted=[...points].sort((a,b)=>dir*(sort===0?value(a).localeCompare(value(b)):value(a)-value(b)));
    head.replaceChildren();body.replaceChildren();
    const tr=head.insertRow();
    columns.forEach(([label],i)=>{
      const th=document.createElement('th');th.scope='col';
      if(i===sort)th.setAttribute('aria-sort',dir===1?'ascending':'descending');
      th.append(button(label+(i===sort?(dir===1?' ↑':' ↓'):' ↕'),()=>{
        dir=i===sort?-dir:i===1?-1:1;sort=i;table();find('thead [aria-sort] button').focus({preventScroll:true});
      }));
      tr.append(th);
    });
    const peak=Math.max(...points.map(p=>p.x));
    for(const p of sorted){
      const tr=body.insertRow(),th=document.createElement('th');th.scope='row';th.textContent=names[p.db];
      const version=document.createElement('small');version.textContent=(versions.has('nazo020')&&['nazo','nazo020','nazo022','nazo023'].includes(p.db)?'':p.version)+(p.threads?' · '+p.threads+say(' 线程',' threads'):'');
      th.append(version);tr.append(th);tr.classList.toggle('front',p.front);
      columns.slice(1).forEach(([,get],i)=>{
        const td=tr.insertCell(),v=get(p);
        td.textContent=Number.isFinite(v)?format(v):'—';
        if(!i)td.style.setProperty('--bar',100*p.x/peak+'%');
      });
    }
    for(const r of rows.filter(r=>r.case===selected&&r.status==='unsupported')){
      const tr=body.insertRow(),th=document.createElement('th');th.textContent=names[r.db];tr.append(th);
      const message=tr.insertCell();message.colSpan=columns.length-1;message.textContent=say('不支持','Unsupported')+' · '+r.missing;
    }
  }
  function draw(){
    const subset=rows.filter(r=>selected?r.case===selected&&r.status!=='unsupported':!r.supplemental&&common.includes(r.case));
    points=summarize(subset,selected);
    for(const p of points){
      const items=subset.filter(r=>r.db===p.db);
      if(selected)Object.assign(p,items[0]);
      else for(const k of ['aa_ops_s_pct','aa_p99_us_pct']){
        const values=items.map(r=>r[k]).filter(Number.isFinite).sort((a,b)=>a-b);
        const i=values.length>>1;
        p[k]=values.length%2?values[i]:(values[i-1]+values[i])/2;
      }
    }
    const change=find('[data-release-change]');
    if(change){
      const latest=versions.has('nazo022'), next=versions.has('nazo023');
      const previous=points.find(p=>p.db===(next?'nazo022':latest?'nazo020':'nazo'));
      const current=points.find(p=>p.db===(next?'nazo023':latest?'nazo022':'nazo020'));
      change.hidden=!(previous&&current);
      if(!change.hidden){
        const delta=(value,base)=>{
          const pct=(value/base-1)*100;
          return (pct>0?'+':'')+format(pct)+'%';
        };
        change.textContent=(next?'nazo-state 0.2.2 → 0.2.3 · ':latest?'nazo-state 0.2.0 → 0.2.2 · ':'nazo-state 0.1.2 → 0.2.0 · ')+say('吞吐量 ','Throughput ')+delta(current.x,previous.x)+
          ' · P50 '+delta(current.p50,previous.p50)+' · P99 '+delta(current.y,previous.y)+
          (mode==='everysec'?' · ack-after-write no':'');
      }
    }
    svg.closest('figure').hidden=!points.length;
    const focused=list.contains(document.activeElement);
    find('[data-current]').textContent=title(selected);
    choices();variants();reveal();
    if(focused)list.querySelector('[aria-pressed=true]')?.focus({preventScroll:true});
    const shortcuts=find('[data-shortcuts]');
    shortcuts.replaceChildren(button(say('综合','All'),()=>choose(''),!selected));
    for(const id of cases.filter(id=>(mode==='memory')?/^cpu\d+-kv-(get|mix|set|read95)-/.test(id):['GET','SET','MIX','READ95'].includes(id))){
      if(cases.find(c=>key(c)===key(id))!==id)continue;
      shortcuts.append(button(details(id).label,()=>choose(prefer(cases.filter(c=>key(c)===key(id)))),!!selected&&key(selected)===key(id)));
    }
    find('[data-selection]').textContent=title(selected)+' · '+points.length+say(' 个版本',' versions')+
      (metric==='quality'?say(' · A/A 为重复对照偏差，综合值取各场景中位数。',' · A/A shows repeat deviations, median across workloads.'):'');
    tabs('[data-metrics]',{speed:say('性能','Performance'),cpu:say('资源','Resources'),quality:say('重复性','Repeatability')},metric,k=>{metric=k;sort=1;dir=-1;draw()});
    table();plot(svg,points,selected,say);
  }
  function prepareTable(table){
    const head=table.tHead.rows[0],body=table.tBodies[0];
    const labels={Server:'服务',Mode:'模式',Evidence:'验证方式','First 60s':'首分钟 ops/s','Last 60s':'末分钟 ops/s',
      'Peak MiB':'峰值 MiB',ACK:'确认写入',Missing:'缺失',Corrupt:'损坏','Restart ms':'重启 ms',
      Stage:'阶段','Host ID':'实例 ID','Windows + probes':'窗口与探测','Chain SHA-256 (prefix)':'检查点摘要前缀',
      cpu_events_s:'CPU 事件/s',memory_mib_s:'内存 MiB/s',read_iops:'读 IOPS',write_iops:'写 IOPS'};
    if(head.cells[1]?.textContent==='Mode'){
      const group=document.createElement('div');group.className='bench-tabs';
      table.parentElement.before(group);
      const list=[...body.rows];
      const options=[...new Set(list.map(row=>row.cells[1].textContent))];
      function filterRows(choice){
        for(const row of list)row.hidden=choice!==''&&row.cells[1].textContent!==choice;
        for(const b of group.children)b.setAttribute('aria-pressed',String(b.value===choice));
      }
      for(const id of ['',...options]){
        const b=button(id||'全部',()=>filterRows(id));b.value=id;
        if(!id)b.dataset.en='All';
        group.append(b);
      }
      filterRows('');
    }
    for(const row of body.rows){
      const first=row.cells[0];
      if(Object.hasOwn(names,first.textContent))first.textContent=names[first.textContent];
    }
    for(const [i,th] of [...head.cells].entries()){
      const label=th.textContent;
      const b=button(labels[label]||label,()=>{
        const asc=th.getAttribute('aria-sort')!=='ascending';
        for(const cell of head.cells)cell.removeAttribute('aria-sort');
        th.setAttribute('aria-sort',asc?'ascending':'descending');
        const get=row=>row.cells[i].textContent.replaceAll(',','').replace('%','');
        body.append(...[...body.rows].sort((a,b)=>{
          const x=get(a),y=get(b);
          return (asc?1:-1)*(Number.isFinite(+x)&&Number.isFinite(+y)?x-y:x.localeCompare(y));
        }));
      });
      if(labels[label]||th.dataset.en)b.dataset.en=th.dataset.en||label;
      delete th.dataset.en;
      th.replaceChildren(b);
    }
  }
  for(const table of section.querySelectorAll('[data-view]:not([data-view=compare]) table'))prepareTable(table);
  section.renderMetrics=translate=>{
    say=translate;
    const labels={compare:say('性能对比','Compare'),stable:say('稳定性','Stability'),recovery:say('崩溃恢复','Recovery'),machine:say('机器与检查点','Host & checkpoints'),ack:say('确认策略补测','ACK follow-up')};
    find('[data-views]').hidden=views.length===1;
    tabs('[data-views]',Object.fromEntries(views.map(v=>[v.dataset.view,labels[v.dataset.view]])),view,k=>{view=k;section.renderMetrics(say)});
    for(const v of views)v.hidden=v.dataset.view!==view;
    if(view!=='compare')return;
    if(find('[data-modes]'))tabs('[data-modes]',Object.fromEntries(Object.keys(modes).filter(k=>modes[k].length).map(k=>[k,k==='memory'?say('内存','Memory'):k])),mode,k=>{
      mode=k;selected=selections.get(mode)||'';search.value='';remember();section.renderMetrics(say);
    });
    for(const n of section.querySelectorAll('[data-notice]'))n.hidden=n.dataset.notice!==mode;
    rows=modes[mode].map(r=>({...r,version:r.version||versions.get(r.db)}));
    const scope=workloads(rows);
    cases=scope.cases;
    common=scope.common;
    const facts=section.querySelectorAll('.bench-facts strong');
    facts[0].textContent=scope.services.size;facts[1].textContent=cases.length;
    if(find('[data-modes]'))facts[3].textContent=format(rows.filter(r=>r.status!=='unsupported').length*Number(facts[2].textContent));
    find('.bench-export').href='measurements/'+(mode==='memory'?'eight48':'persistence')+'.csv';
    search.placeholder=say('搜索 GET、16核、P16…','Search GET, 16 vCPU, P16…');
    search.setAttribute('aria-label',search.placeholder);
    draw();
  };
  const switches=section.querySelectorAll('[data-scale]');
  for(const button of switches) button.onclick=()=>{
    for(const option of switches) option.setAttribute('aria-pressed',String(option===button));
    plot(svg,points,selected,say);
  };
  const dismiss=()=>{
    section.querySelector('.bench-tip').hidden=true;
    svg.querySelector('.active')?.classList.remove('active');
  };
  document.addEventListener('pointerdown',e=>{
    if(!svg.contains(e.target)||!e.target.matches('circle,.label,.front'))dismiss();
  });
  document.addEventListener('keydown',e=>{if(e.key==='Escape')dismiss()});

  new ResizeObserver(()=>{if(points)plot(svg,points,selected,say)}).observe(svg);
}

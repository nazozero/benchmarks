const names = {__proto__:null,nazo:'nazo-state', redis:'Redis', valkey:'Valkey', keydb:'KeyDB',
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
    (clients === 'c1' ? say('单连接','1 client') : pipe.toUpperCase());
}

function summarize(rows, selected) {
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


export function mount(section,rows){
  const select=section.querySelector('select:not([data-mode])'), svg=section.querySelector('svg');
  const mode=section.querySelector('[data-mode]');
  const memory=rows;
  const persistent=JSON.parse(section.querySelector('[data-persistent]')?.dataset.persistent||'{}');
  let cases,common,composite;
  for(const row of rows) if(!Object.hasOwn(names,row.db)) names[row.db]=row.db;
  let points, say;
  function draw(){
    const selected=select.value;
    const unavailable=rows.filter(r=>r.case===selected && r.status==='unsupported');
    points=summarize(selected?rows.filter(r=>r.case===selected && r.status!=='unsupported'):composite,selected);
    svg.closest('figure').hidden=!points.length;
    const head=section.querySelector('thead');
    const body=section.querySelector('tbody');
    head.replaceChildren();body.replaceChildren();
    const header=head.insertRow();
    const unit=selected?'µs':'×';
    for(const label of [say('数据库','Database'),say('吞吐量','Throughput')+(selected?' (ops/s)':' (%)'),
      'P50 ('+unit+')','P99 ('+unit+')',say('波动','Dispersion'),say('服务端 CPU','Server CPU'),say('等效核数','Core equivalents'),'PSS (MiB)']){
      const th=document.createElement('th');th.scope='col';th.textContent=label;header.append(th);
    }
    const op=selected.includes('-dataset-') && selected.split('-')[3];
    if(op){
      for(const label of [say('吞吐量 · 大/小','Throughput · large/small'),say('P99 · 大/小','P99 · large/small')]){
        const th=document.createElement('th');th.scope='col';th.textContent=label;header.append(th);
      }
    }
    for(const p of points){
      const tr=body.insertRow();
      const th=document.createElement('th');th.scope='row';th.textContent=names[p.db];
      const version=document.createElement('small');version.textContent=p.version+(p.threads?' · '+p.threads+say(' 线程',' threads'):'');th.append(version);tr.append(th);
      tr.classList.toggle('front',p.front);
      for(const value of [format(p.x),format(p.p50),format(p.y),format(p.spread)+'%',format(p.cpu)+'%',format(p.cores),format(p.pss)])
        tr.insertCell().textContent=value;
      if(op){
        const pair=tier=>rows.find(r=>r.db===p.db && r.case.includes('-dataset-'+tier+'-'+op+'-'));
        const small=pair('small'),large=pair('large');
        for(const key of ['ops_s','p99_us'])
          tr.insertCell().textContent=format(large[key]/small[key])+'×';
      }
    }
    for(const row of unavailable){
      const tr=body.insertRow();
      tr.insertCell().textContent=names[row.db];
      const message=tr.insertCell();message.colSpan=7;
      message.textContent=say('不支持','Unsupported')+' · '+row.missing;
    }
    plot(svg,points,selected,say);
  }
  section.renderMetrics=translate=>{
    say=translate;
    const versions=new Map(memory.map(r=>[r.db,r.version]));
    rows=mode && mode.value!=='memory'?persistent[mode.value].map(r=>({...r,version:versions.get(r.db)})):memory;
    cases=[...new Set(rows.map(r=>r.case))];
    const services=new Set(rows.map(r=>r.db));
    common=cases.filter(c=>rows.filter(r=>r.case===c && r.status!=='unsupported').length===services.size);
    composite=rows.filter(r=>common.includes(r.case));
    const current=cases.includes(select.value)?select.value:'';
    select.replaceChildren(new Option(say('综合前沿 · 共同支持 '+common.length+' 项','Composite · '+common.length+' shared scenarios'),''),
      ...cases.map(id=>new Option(rows===memory?workload(id,say):id,id)));
    select.value=current;
    draw();
  };
  if(mode)mode.onchange=()=>section.renderMetrics(say);
  const switches=section.querySelectorAll('[data-scale]');
  for(const button of switches) button.onclick=()=>{
    for(const option of switches) option.setAttribute('aria-pressed',String(option===button));
    plot(svg,points,select.value,say);
  };
  const dismiss=()=>{
    section.querySelector('.bench-tip').hidden=true;
    svg.querySelector('.active')?.classList.remove('active');
  };
  document.addEventListener('pointerdown',e=>{
    if(!svg.contains(e.target)||!e.target.matches('circle,.label,.front'))dismiss();
  });
  document.addEventListener('keydown',e=>{if(e.key==='Escape')dismiss()});
  select.addEventListener('change',draw);
  new ResizeObserver(()=>{if(points)plot(svg,points,select.value,say)}).observe(svg);
}

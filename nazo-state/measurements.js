const names = {__proto__:null,nazo:'nazo-state', redis:'Redis', valkey:'Valkey', keydb:'KeyDB',
  kividb:'KiviDB', kevy:'Kevy', dragonfly:'Dragonfly', garnet:'Garnet'};
const format = n => n.toLocaleString('en-US',{maximumFractionDigits:2});
const mean = values => values.length === 1 ? values[0] :
  Math.exp(values.reduce((sum,n)=>sum+Math.log(n),0)/values.length);

function workload(id, say) {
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
  const width = svg.clientWidth;
  if (!width || !points.length) return;
  const height = svg.clientHeight;
  svg.replaceChildren();
  const add = (tag,attrs,text) => {
    const el = document.createElementNS(svg.namespaceURI,tag);
    for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
    if (text!=null) el.textContent=text;
    svg.append(el);
    return el;
  };
  const left=62, right=width-31, top=24, bottom=height-34;
  const ticks=width<520 ? 3 : 5;
  function scaleMax(max) {
    const step = 10**Math.floor(Math.log10(max/ticks)-1);
    return Math.ceil(max/step/ticks)*step*ticks;
  }
  const xmax=selected ? scaleMax(Math.max(...points.map(p=>p.x))) : 100;
  const ymax=scaleMax(Math.max(...points.map(p=>p.y)));
  const yAt=value=>bottom-(bottom-top)*value/ymax;
  const latencyUnit=selected && ymax>=10000 ? 1000 : 1;
  const unit = selected ? (xmax>=1e6 ? 1e6 : 1000) : 1;
  for(let i=0;i<=ticks;i++){
    const x=left+(right-left)*i/ticks, y=yAt(ymax*i/ticks);
    add('line',{x1:left,x2:right,y1:y,y2:y,class:'grid'});
    add('text',{x:left-10,y:y+4,'text-anchor':'end'},format(ymax*i/ticks/latencyUnit)+(selected?'':'×'));
    add('text',{x,y:bottom+22,'text-anchor':'middle'},format(xmax*i/ticks/unit)+(selected?'':'%'));
  }
  const dots=points.map(p=>({...p,cx:left+(right-left)*p.x/xmax,cy:yAt(p.y)}));
  add('polyline',{points:dots.filter(p=>p.front).map(p=>p.cx+','+p.cy).join(' '),
    fill:'none',stroke:'#138064','stroke-width':2});
  const labels=[];
  for(const p of dots){
    const label=names[p.db], w=label.length*7.6+6;
    const x=p.cx+w+12<width ? p.cx+11 : p.cx-w-11;
    let y=p.cy;
    for(let i=0;i<32;i++){
      const trial=p.cy+Math.ceil(i/2)*18*(i%2?1:-1);
      if(trial<10 || trial>bottom-5) continue;
      if(labels.some(l=>x<l.x+l.w && x+w>l.x && Math.abs(trial-l.y)<18))continue;
      if(dots.some(d=>d.cx>x-8 && d.cx<x+w+8 && Math.abs(d.cy-trial)<13))continue;
      y=trial;break;
    }
    labels.push({x,y,w});
    if(y!==p.cy)add('line',{x1:p.cx,y1:p.cy,x2:x>p.cx?x:x+w,y2:y,stroke:'#97aba7'});
    const dot=add('circle',{cx:p.cx,cy:p.cy,r:p.front?7:5,fill:p.front?'#07735a':'#617c87',stroke:'white','stroke-width':1.5});
    const title=document.createElementNS(svg.namespaceURI,'title');
    title.textContent=label+' · '+format(p.x)+(selected?' ops/s':'%')+' · P99 '+format(p.y)+(selected?' µs':'×');
    dot.append(title);
    add('text',{x,y:y+4,class:p.front?'front':'label'},label);
  }
  const suffix=selected ? (unit===1e6?'M ops/s':'K ops/s') : '%';
  const legend=svg.previousElementSibling.firstElementChild;
  legend.textContent='P99 ('+(selected?(latencyUnit===1000?'ms':'µs'):'×')+') ↓ '+say('越低越好','Lower is better');
  svg.nextElementSibling.textContent=say('吞吐量','Throughput')+' ('+suffix+') · '+say('越高越好','Higher is better')+' →';
  svg.setAttribute('aria-label',say('观测前沿','Observed frontier')+' · '+points.filter(p=>p.front).map(p=>names[p.db]).join(', '));
}

export function mount(section,rows){
  const select=section.querySelector('select'), svg=section.querySelector('svg');
  const cases=[...new Set(rows.map(r=>r.case))];
  const common=cases.filter(c=>!rows.some(r=>r.case===c && r.status==='unsupported'));
  const composite=rows.filter(r=>common.includes(r.case));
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
    for(const p of points){
      const tr=body.insertRow();
      const th=document.createElement('th');th.scope='row';th.textContent=names[p.db];
      const version=document.createElement('small');version.textContent=p.version+(p.threads?' · '+p.threads+say(' 线程',' threads'):'');th.append(version);tr.append(th);
      tr.classList.toggle('front',p.front);
      for(const value of [format(p.x),format(p.p50),format(p.y),format(p.spread)+'%',format(p.cpu)+'%',format(p.cores),format(p.pss)])
        tr.insertCell().textContent=value;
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
    const current=select.value;
    select.replaceChildren(new Option(say('综合前沿 · 共同支持 '+common.length+' 项','Composite · '+common.length+' shared scenarios'),''),
      ...cases.map(id=>new Option(workload(id,say),id)));
    select.value=current;
    draw();
  };
  select.addEventListener('change',draw);
  new ResizeObserver(()=>{if(points)plot(svg,points,select.value,say)}).observe(svg);
}

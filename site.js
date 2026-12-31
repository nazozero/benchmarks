'use strict';
const root=new URL('./',document.currentScript.src);
const pages=['','correctness/','resp/','guide/'].map(s=>new URL(s,root).pathname);
const oldSections=['#results','#cases','#additional','#notes','#methods'];
const cache=new Map([[pages[Number(document.body.dataset.section)],document.querySelector('main')]]);
// Keep the shell mounted. Resolve its relative URLs before changing the address.
for(const a of document.querySelectorAll('header a,footer a:not([href^="#"])'))a.href=a.href;
for(const img of document.querySelectorAll('header img,footer img'))img.src=img.src;
const bar=document.querySelector('nav');
const nav=[...bar.querySelectorAll('a')];
let indicated=bar.querySelector('[aria-current]');
function alignIndicator(target){
 const rect=target.getBoundingClientRect();
 bar.classList.toggle('sliding',target!==indicated);
 bar.style.setProperty('--line-x',(rect.left-bar.getBoundingClientRect().left+bar.scrollLeft)+'px');
 bar.style.setProperty('--line-width',rect.width+'px');
 bar.classList.add('tracked');
 indicated=target
}
function realign(){alignIndicator(indicated)}
if('ResizeObserver' in window){
 const sizes=new ResizeObserver(realign);
 for(const el of [bar,...nav])sizes.observe(el)
}else window.addEventListener('resize',realign);
history.scrollRestoration='manual';
const $=id=>document.getElementById(id);
let english=false,revision=0,observer;
try{english=localStorage.getItem('bench-lang')==='en'}catch{}
const say=(cn,en)=>english?en:cn;
function translate(){
 document.documentElement.lang=say('zh-CN','en');
 $('language').textContent=say('EN','中文');
 document.querySelectorAll('[data-en]').forEach(e=>{
   if(!e.dataset.zh)e.dataset.zh=e.textContent;
   e.textContent=say(e.dataset.zh,e.dataset.en)
 });
 const title=[document.querySelector('.report-nav [aria-current]'),bar.querySelector('[aria-current]')];
 document.title=title.filter(Boolean).map(a=>a.textContent).join(' · ')+' · nazozero / benchmarks';
 document.querySelector('[data-benchmark]')?.renderMetrics?.(say);
 if($('q')){
   $('q').placeholder=say('搜索用例','Search cases');
   $('q').setAttribute('aria-label',$('q').placeholder);
   $('engine').setAttribute('aria-label',say('服务','Server'));
   $('status').setAttribute('aria-label',say('状态','Status'));
   $('engine').options[0].text=say('任一服务','All servers');
   $('status').options[0].text=say('全部状态','All statuses');
   if($('q').oninput)updateCount()
 }
}
function loading(host,zh,en){
 const overlay=document.createElement('div');
 const delay=setTimeout(()=>{
   overlay.className='loading';
   overlay.setAttribute('role','status');
   overlay.innerHTML=`<div class="loading-badge">
    <svg viewBox="0 0 36 36" aria-hidden="true" stroke="#11443f" stroke-width="1.6" stroke-linejoin="round">
     <path fill="#64b9b3" d="M3 24 18 16 33 24 18 32Z"/>
     <path fill="#91debd" d="M3 18 18 10 33 18 18 26Z"/>
     <path fill="#bcf675" d="M3 12 18 4 33 12 18 20Z"/>
    </svg><span></span></div>`;
   const label=overlay.querySelector('span');
   label.dataset.zh=zh;
   label.dataset.en=en;
   label.textContent=say(zh,en);
   host.prepend(overlay)
 },160);
 return ()=>{clearTimeout(delay);overlay.remove()}
}
async function data(path,parse=text=>text){
 if(!cache.has(path)){
   const req=fetch(path).then(r=>{if(!r.ok)throw Error(r.status);return r.text()}).then(parse);
   cache.set(path,req);
   req.catch(()=>cache.delete(path))
 }
 return cache.get(path)
}
function updateCount(){
 $('count').textContent=$('body').rows.length+' / '+$('matrix').dataset.total+say(' 项',' cases')
}
async function cases(){
 const q=$('q'),engine=$('engine'),status=$('status'),matrix=$('matrix');
 if(matrix.hasAttribute('aria-busy'))return;
 matrix.setAttribute('aria-busy','true');
 const stop=loading(matrix,'正在加载逐项结果','Loading cases');
 try{
   const [header,...rows]=matrix.hasAttribute('data-verified')
     ? await data(new URL('correctness/matrix.json?v=3',root).href,JSON.parse)
     : await data(new URL('cases.csv',root).href,csv=>csv.trim().split(/\r?\n/).map(line=>line.split(',')));
   if(!q.isConnected)return;
   if(header.length<2||!rows.length||rows.some(r=>r.length!==header.length))throw Error('CSV');
   matrix.dataset.total=rows.length;
   header.slice(1).forEach((name,i)=>{
     engine.add(new Option(name,i+1));
     const th=document.createElement('th');th.textContent=name;$('head').append(th)
   });
   for(const s of ['PASS','FAIL','ERROR','REJECTED','UNSUPPORTED','UNVERIFIED','N/A'])status.add(new Option(s,s));
   const family=$('family');
   function draw(){
     const prefixes=family?.value.split(' ');
     const n=Number(engine.value),s=status.value,term=q.value.trim().toLowerCase();
     const list=rows.filter(r=>(!prefixes||prefixes.some(p=>r[0].startsWith(p)))&&r[0].toLowerCase().includes(term)&&(!s||(n?r[n]===s:r.slice(1).includes(s))));
     $('body').replaceChildren(...list.map(r=>{
       const tr=document.createElement('tr');
       r.forEach((v,i)=>{const td=document.createElement(i?'td':'th');td.textContent=v;if(i)td.className=v;tr.append(td)});
       return tr
     }));
     updateCount();
     $('matrix').scrollTop=0
   }
   q.oninput=engine.onchange=status.onchange=draw;
   if(family)family.onchange=draw;
   $('reset').onclick=()=>{q.value=status.value='';engine.value='0';if(family)family.selectedIndex=0;draw()};draw()
 }catch{
   if(q.isConnected)$('count').textContent=say('无法读取数据，请下载 CSV','Unable to load. Download CSV.')
 }finally{
   stop();
   matrix.removeAttribute('aria-busy')
 }
}
function view(){
 observer?.disconnect();
 translate();
 if($('matrix')&&!$('q').oninput){
   if('IntersectionObserver' in window){
     observer=new IntersectionObserver(entries=>{if(entries.some(e=>e.isIntersecting)){observer.disconnect();cases()}},{rootMargin:'400px'});
     observer.observe($('matrix').closest('section'))
   }else cases()
 }
}
function scrollPage(){
 const section=$(location.hash.slice(1));
 if(section)section.scrollIntoView();else scrollTo(0,0)
}
function content(html,selector='main'){
 const template=document.createElement('template');
 template.innerHTML=html;
 const main=template.content.querySelector(selector);
 if(!main)throw Error('Missing content');
 return main
}
// Hashes select independent report documents. Only declared links can request a file.
async function report(main,path,hash){
 const links=[...main.querySelectorAll('.report-nav a[href^="#"]')];
 if(!links.length)return;
 const link=links.find(a=>a.getAttribute('href')===hash)||links[0];
 const key=link.getAttribute('href').slice(1);
 let section;
 try{
   section=await data(path+key+'.html?v=27',html=>content(html,'section[data-page="'+key+'"]'));
   if(key==='trust'&&!section.querySelector('.receipt')){
     const groups=new Map();
     for(const card of section.querySelectorAll('article.seal')){
       const title=card.querySelector('h3');
       if(!title)continue;
       const detail=document.createElement('details'),summary=document.createElement('summary');
       detail.className='receipt';
       const file=card.querySelector('a[href]')?.getAttribute('href')||'';
       if(path===pages[2]){
         const [zh,en]=file.startsWith('scaling')?['多核与流水线','CPU scaling and pipelines']:
           file.includes('ack')?['写入确认','Write acknowledgement']:
           file.endsWith('verification.json')?['早期批次','Earlier batches']:['各库测量记录','Database runs'];
         if(!groups.has(en)){
           const group=document.createElement('div'),label=document.createElement('h3');
           group.className='receipt-group';
           label.dataset.en=en;label.textContent=zh;
           group.append(label);groups.set(en,group);
         }
         groups.get(en).append(detail);
         if(!title.hasAttribute('data-en')&&!title.children.length){
           title.textContent=title.textContent.replace(/ · RFC 3161$/,'').replace(/ · CPU scaling$/,'')
             .replace(/\b(redis|keydb|kividb|valkey|garnet|dragonfly|kevy)\b/g,k=>({redis:'Redis',keydb:'KeyDB',kividb:'KiviDB',valkey:'Valkey',garnet:'Garnet',dragonfly:'Dragonfly',kevy:'Kevy'})[k]);
         }
       }else card.before(detail);
       summary.append(title);
       detail.append(summary,card);
     }
     const first=groups.get('Database runs');
     if(first){
       groups.delete('Database runs');
       const cards=[...first.querySelectorAll('.receipt')];
       first.append(...cards.sort((a,b)=>a.querySelector('summary').textContent.localeCompare(b.querySelector('summary').textContent,'en',{numeric:true})));
     }
     section.querySelector('h2')?.after(...(first?[first]:[]),...groups.values());
   }
   if(section.matches('[data-page=vectors][data-benchmark]')&&!section.renderMetrics){
     const chart=await import(new URL('resp/vectors.js?v=8',root).href);
     if(!section.renderMetrics)chart.mount(section)
   }else if(section.hasAttribute('data-benchmark')&&!section.renderMetrics){
     const base=new URL('resp/measurements/',root);
     const [chart,rows]=await Promise.all([
       import(new URL('chart.js?v=14',base).href),
       data(new URL('summary.json?v=7',base).href,JSON.parse)
     ]);
     if(!section.renderMetrics)chart.mount(section,rows)
   }
 }catch{
   section=document.createElement('section');
   section.innerHTML='<p role="alert" data-en="Could not load this section.">未能加载此页。</p><button data-retry data-en="Retry">重新加载</button>'
 }
 return {links,link,section}
}
function showReport(main,{links,link,section},animate){
 const panel=main.querySelector('.report-panel');
 if(!animate)delete section.dataset.enter;
 if(panel.firstElementChild===section)return;
 const previous=links.findIndex(a=>a.hasAttribute('aria-current'));
 if(previous!==-1)links[previous].removeAttribute('aria-current');
 link.setAttribute('aria-current','page');
 if(animate&&previous!==-1)section.dataset.enter=links.indexOf(link)>previous?'right':'left';
 panel.replaceChildren(section)
}
let stopLoading;
async function go(url,push){
 const id=++revision;
 if(url.pathname===root.pathname&&oldSections.includes(url.hash))url=new URL('correctness/'+url.hash,root);
 const path=url.pathname.replace(/index\.html$/,''),index=pages.indexOf(path);
 const previous=Number(document.body.dataset.section);
 const changed=previous!==index;
 const current=document.querySelector('main');
 stopLoading?.();
 const panel=current.querySelector('.report-panel');
 if(changed||panel){
   current.setAttribute('aria-busy','true');
   stopLoading=loading(changed?current.querySelector(':scope>.container'):panel,'正在加载页面','Loading page')
 }
 try{
   const main=await data(path,content);
   if(id!==revision)return;
   const part=await report(main,path,url.hash);
   if(id!==revision)return;
   if(push&&url.href!==location.href){
     history.replaceState({y:scrollY},'',location.href);
     history.pushState(null,'',url)
   }
   stopLoading?.();
   stopLoading=null;
   current.removeAttribute('aria-busy');
   part?.section.restoreWorkload?.(url.searchParams);
   if(part)showReport(main,part,!changed);
   const oldHero=current.querySelector('.hero');
   const oldHeight=oldHero.getBoundingClientRect().height;
   if(changed||(!part&&url.hash))oldHero.classList.remove('resizing');
   if(changed){
     // Start the indicator, hero and content together after the fetch.
     alignIndicator(nav[index]);
     main.dataset.enter=index>previous?'right':'left';
     current.replaceWith(main);
     document.body.dataset.section=index;
     for(const a of nav)a.removeAttribute('aria-current');
     nav[index].setAttribute('aria-current','page');
     view();
     // Leave deep links and restored scroll positions at their final offsets.
     if((part||!url.hash||url.hash==='#top')&&(push||!history.state?.y)){
       const hero=main.querySelector('.hero');
       const height=hero.firstElementChild.getBoundingClientRect().height;
       if(Math.abs(height-oldHeight)>1){
         hero.style.setProperty('--old-height',oldHeight+'px');
         hero.style.setProperty('--new-height',height+'px');
         hero.classList.add('resizing')
       }
     }
     main.tabIndex=-1;
     main.focus({preventScroll:true})
   }else if(part){
     view()
   }
   if(!push&&history.state?.y!=null)scrollTo(0,history.state.y);
   else if(part&&!changed&&url.hash){
     const tabs=main.querySelector('.report-nav');
     if(tabs.getBoundingClientRect().top<0)tabs.scrollIntoView()
   }else scrollPage()
 }catch{
   if(id===revision){
     stopLoading?.();
     current.removeAttribute('aria-busy');
     location.assign(url)
   }
 }
}
document.addEventListener('click',async e=>{
 const copy=e.target.closest('.copy');
 if(copy){
   const code=copy.previousElementSibling;
   try{
     await navigator.clipboard.writeText(code.textContent);
     copy.textContent=say('已复制','Copied')
   }catch{
     const range=document.createRange();range.selectNodeContents(code);
     const sel=getSelection();sel.removeAllRanges();sel.addRange(range);copy.textContent=say('已选中','Selected')
   }
   setTimeout(()=>copy.textContent=say('复制','Copy'),1600);return
 }
 if(e.target.closest('#language')){
   english=!english;try{localStorage.setItem('bench-lang',say('zh','en'))}catch{}
   translate();realign();return
 }
 if(e.target.closest('[data-retry]')){go(new URL(location.href),true);return}
 const a=e.target.closest('a[href]');
 if(!a||a.hasAttribute('download')||e.button||e.ctrlKey||e.shiftKey||e.metaKey||e.altKey)return;
 if(a.getAttribute('href')==='#top'){e.preventDefault();scrollTo(0,0);return}
 const url=new URL(a.href);
 if(url.origin!==location.origin||!pages.includes(url.pathname))return;
 e.preventDefault();go(url,true)
});
window.addEventListener('popstate',()=>go(new URL(location.href),false));
if(location.pathname===root.pathname&&oldSections.includes(location.hash)){
 location.replace(new URL('correctness/'+location.hash,root))
}else{
 view();
 realign();
 if(document.querySelector('.report-panel'))go(new URL(location.href),false)
}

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
 document.title=document.querySelector('nav [aria-current]').textContent+' · nazozero / benchmarks';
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
 $('count').textContent=$('body').rows.length+' / 283'+say(' 项',' cases')
}
async function cases(){
 const q=$('q'),engine=$('engine'),status=$('status'),matrix=$('matrix');
 if(matrix.hasAttribute('aria-busy'))return;
 matrix.setAttribute('aria-busy','true');
 const stop=loading(matrix,'正在加载逐项结果','Loading cases');
 try{
   const csv=await data(new URL('cases.csv',root).href);
   if(!q.isConnected)return;
   const [header,...rows]=csv.trim().split(/\r?\n/).map(line=>line.split(','));
   if(header.length!==9||rows.length!==283||rows.some(r=>r.length!==header.length))throw Error('CSV');
   header.slice(1).forEach((name,i)=>{
     engine.add(new Option(name,i+1));
     const th=document.createElement('th');th.textContent=name;$('head').append(th)
   });
   for(const s of ['PASS','FAIL','ERROR','REJECTED','UNSUPPORTED','UNVERIFIED','N/A'])status.add(new Option(s,s));
   function draw(){
     const n=Number(engine.value),s=status.value,term=q.value.trim().toLowerCase();
     const list=rows.filter(r=>r[0].toLowerCase().includes(term)&&(!s||(n?r[n]===s:r.slice(1).includes(s))));
     $('body').replaceChildren(...list.map(r=>{
       const tr=document.createElement('tr');
       r.forEach((v,i)=>{const td=document.createElement(i?'td':'th');td.textContent=v;if(i)td.className=v;tr.append(td)});
       return tr
     }));
     updateCount();
     $('matrix').scrollTop=0
   }
   q.oninput=engine.onchange=status.onchange=draw;
   $('reset').onclick=()=>{q.value=status.value='';engine.value='0';draw()};draw()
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
     observer.observe($('cases'))
   }else cases()
 }
}
function scrollPage(){
 const section=$(location.hash.slice(1));
 if(section)section.scrollIntoView();else scrollTo(0,0)
}
function content(html){
 const template=document.createElement('template');
 template.innerHTML=html;
 const main=template.content.querySelector('main');
 if(!main)throw Error('Missing content');
 return main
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
 if(changed){
   current.setAttribute('aria-busy','true');
   stopLoading=loading(current.querySelector(':scope>.container'),'正在加载页面','Loading page')
 }
 try{
   const main=await data(path,content);
   if(id!==revision)return;
   if(push&&url.href!==location.href){
     history.replaceState({y:scrollY},'',location.href);
     history.pushState(null,'',url)
   }
   stopLoading?.();
   stopLoading=null;
   current.removeAttribute('aria-busy');
   const oldHero=current.querySelector('.hero');
   const oldHeight=oldHero.getBoundingClientRect().height;
   if(changed||url.hash)oldHero.classList.remove('resizing');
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
     if((!url.hash||url.hash==='#top')&&(push||!history.state?.y)){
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
   }
   if(!push&&history.state?.y!=null)scrollTo(0,history.state.y);
   else scrollPage()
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
 const a=e.target.closest('a[href]');
 if(!a||a.hasAttribute('download')||e.button||e.ctrlKey||e.shiftKey||e.metaKey||e.altKey)return;
 const url=new URL(a.href);
 if(url.origin!==location.origin||!pages.includes(url.pathname))return;
 e.preventDefault();go(url,true)
});
window.addEventListener('popstate',()=>go(new URL(location.href),false));
if(location.pathname===root.pathname&&oldSections.includes(location.hash)){
 location.replace(new URL('correctness/'+location.hash,root))
}else{
 view();
 realign()
}

import {useEffect,useLayoutEffect,type RefObject} from 'react';
export const MOTION={press:130,normal:260,panel:380,ease:'cubic-bezier(.22,1,.36,1)',spring:'cubic-bezier(.2,.9,.25,1.08)'};
const reduced=()=>matchMedia('(prefers-reduced-motion: reduce)').matches||document.hidden;
const rows='.gimbal-preset-row,.gimbal-point,.capture-group-row,.local-item,.device-table:not(.wireless-device-table) tbody>tr,.device-option,.group-member-list>div,.connection-progress,.connection-progress-row,.connection-stage,.camera-network-status,.capture-feedback,.capture-feedback-row,.capture-state';
const selectionBars='nav,.parameter-tabs,.group-tabs,.log-tabs,.wireless-filter-tabs';
const popups='.sidebar-log-popup,.monitor-float,.group-overlay,.confirm-overlay,.media-overlay';
const entrances='.panel,.gimbal-section,.attitude-edit-bar,.operation-results,.discovery-progress,.inline-note';
const showing=(el:Element)=>{const b=el.getBoundingClientRect();return b.width>0&&b.height>0&&b.bottom>0&&b.top<innerHeight};
type Saved={rect:DOMRect;scroll:number;parent:HTMLElement|null};
// Pure presentation: no delayed actions, camera requests, clones with live React
// effects, or transforms on the fixed-position window's positioning layer.
export function useProductionMotion(root:RefObject<HTMLElement|null>,page:string){
 useEffect(()=>{
  const host=root.current;if(!host)return;
  let frame=0;const saved=new Map<HTMLElement,Saved>(),running=new Map<Element,Animation>(),ghosts=new Set<HTMLElement>();
  const move=(el:Element,frames:Keyframe[],duration=MOTION.panel)=>{
   if(reduced()||!showing(el))return;
   const prior=running.get(el);prior?.cancel();
   const animation=el.animate(frames,{duration,easing:MOTION.ease});running.set(el,animation);
   animation.finished.then(()=>{if(running.get(el)===animation){running.delete(el);if(el instanceof HTMLElement&&saved.has(el)&&el.isConnected)saved.set(el,{rect:el.getBoundingClientRect(),scroll:el.parentElement?.scrollTop||0,parent:el.parentElement})}},()=>{});
  };
  const highlight=()=>{
   for(const bar of host.querySelectorAll<HTMLElement>(selectionBars)){
    const active=bar.querySelector<HTMLElement>(':scope>button.active,:scope>button.primary,:scope>button.selected,:scope>button[aria-selected=true]');
    if(!active)continue;
    bar.classList.add('motion-selection-bar');
    bar.style.setProperty('--selection-x',active.offsetLeft+'px');bar.style.setProperty('--selection-y',active.offsetTop+'px');
    bar.style.setProperty('--selection-width',active.offsetWidth+'px');bar.style.setProperty('--selection-height',active.offsetHeight+'px');
   }
  };
  const capture=()=>{
   for(const el of host.querySelectorAll<HTMLElement>(rows+','+popups))if(!el.closest('.motion-exit-snapshot')&&showing(el))saved.set(el,{rect:el.getBoundingClientRect(),scroll:el.parentElement?.scrollTop||0,parent:el.parentElement});
  };
  const ghost=(el:HTMLElement,old:Saved)=>{
   if(reduced()||ghosts.size>=8)return;
   const clone=el.cloneNode(true) as HTMLElement;
   clone.inert=true;clone.setAttribute('aria-hidden','true');clone.removeAttribute('id');clone.querySelectorAll('[id]').forEach(x=>x.removeAttribute('id'));
   clone.querySelectorAll('video,audio,iframe,source').forEach(x=>x.remove());
   const canvases=el.querySelectorAll('canvas');clone.querySelectorAll('canvas').forEach((canvas,i)=>{try{canvas.getContext('2d')?.drawImage(canvases[i],0,0)}catch{}});
   clone.classList.add('motion-exit-snapshot');
   Object.assign(clone.style,{position:'fixed',left:old.rect.left+'px',top:old.rect.top+'px',width:old.rect.width+'px',height:old.rect.height+'px',margin:'0',bottom:'auto',right:'auto',pointerEvents:'none',zIndex:'1100',boxSizing:'border-box'});
   host.appendChild(clone);ghosts.add(clone);
   const a=clone.animate([{opacity:.85,transform:'translateY(0) scale(1)'},{opacity:0,transform:'translateY(16px) scale(.96)'}],{duration:260,easing:MOTION.ease});
   a.finished.finally(()=>{ghosts.delete(clone);clone.remove()});
  };
  const sync=()=>{
   frame=0;highlight();
   for(const [el,old] of saved){
    if(!el.isConnected){
     // A whole page leaving is not a list deletion. Keep snapshots inside the
     // still-visible workspace only; popup closure has its own frozen visual.
     if(el.matches(popups)||(old.parent?.isConnected&&showing(old.parent)))ghost(el,old);
     saved.delete(el);continue;
    }
    if(!showing(el)){saved.delete(el);continue}
    const rect=el.getBoundingClientRect(),dy=old.rect.top-rect.top,dx=old.rect.left-rect.left;
    if(el.matches(rows)&&Math.abs(dx)+Math.abs(dy)>1&&!running.has(el))move(el,[{transform:`translate(${dx}px,${dy}px)`},{transform:'translate(0,0)'}]);
   }
   for(const el of host.querySelectorAll<HTMLElement>(rows+','+popups)){
    if(!el.closest('.motion-exit-snapshot')&&!saved.has(el)&&showing(el)){
     if(el.matches(popups)){
      move(el,[{opacity:0},{opacity:1}],220);
      const inner=el.querySelector('.sidebar-log-content,.monitor-modal-inner,.group-dialog,.confirm-dialog,.preview-stage');
      if(inner)move(inner,[{opacity:0,transform:'translateY(24px) scale(.94)'},{opacity:1,transform:'translateY(-2px) scale(1.008)',offset:.8},{opacity:1,transform:'none'}]);
     }else move(el,[{opacity:0,transform:'translateY(16px) scale(.98)'},{opacity:1,transform:'none'}]);
    }
   }
   capture();
  };
  const schedule=()=>{if(!frame)frame=requestAnimationFrame(sync)};
  const observer=new MutationObserver(records=>{
   let changed=false;
   for(const r of records){
    if((r.target as Element).closest?.('.motion-exit-snapshot'))continue;
    if(r.type==='attributes'){
     if((r.target as Element).matches(':is('+selectionBars+')>button'))changed=true;
     continue;
    }
    for(const node of [...r.addedNodes,...r.removedNodes])if(node instanceof HTMLElement&&!node.classList.contains('motion-exit-snapshot')){
     if(node.matches(selectionBars)||node.querySelector(selectionBars))changed=true;
     if(node.matches(rows+','+popups)||node.querySelector(rows+','+popups))changed=true;
     if(node.isConnected&&node.matches(entrances)&&!node.querySelector('canvas,[role=dialog]')&&showing(node))move(node,[{opacity:0,transform:'translateY(20px) scale(.985)'},{opacity:1,transform:'none'}]);
    }
   }
   if(changed)schedule();
  });
  highlight();capture();observer.observe(host,{subtree:true,childList:true,attributes:true,attributeFilter:['class','aria-selected']});
  const scrolling=()=>{capture()};
  const resize=()=>{capture();highlight()};
  const halt=()=>{if(reduced()){running.forEach(a=>a.cancel());running.clear();ghosts.forEach(g=>g.remove());ghosts.clear()}};
  const media=matchMedia('(prefers-reduced-motion: reduce)');media.addEventListener('change',halt);document.addEventListener('visibilitychange',halt);
  host.addEventListener('scroll',scrolling,true);window.addEventListener('resize',resize);
  // Native details keep their semantics and controlled state. Interruptible
  // height animation is limited to a deliberate summary interaction.
  const folds=new Map<HTMLDetailsElement,{animation:Animation;open:boolean}>();
  const fold=(e:MouseEvent)=>{
   const target=e.target as Element,summary=target.closest('summary'),details=summary?.parentElement;
   if(!(details instanceof HTMLDetailsElement)||target.closest('button,a,input,select')||reduced())return;
   e.preventDefault();const prior=folds.get(details),open=prior?!prior.open:!details.open,start=details.getBoundingClientRect().height;
   prior?.animation.cancel();details.open=true;
   const end=open?details.scrollHeight:summary!.getBoundingClientRect().height+parseFloat(getComputedStyle(details).paddingTop)+parseFloat(getComputedStyle(details).paddingBottom)+2;
   details.style.overflow='hidden';
   const animation=details.animate([{height:start+'px'},{height:end+'px'}],{duration:360,easing:MOTION.ease});folds.set(details,{animation,open});
   animation.finished.then(()=>{if(folds.get(details)?.animation!==animation)return;details.open=open;details.style.overflow='';folds.delete(details)},()=>{});
  };
  host.addEventListener('click',fold);
  return()=>{observer.disconnect();cancelAnimationFrame(frame);running.forEach(a=>a.cancel());ghosts.forEach(g=>g.remove());folds.forEach((v,el)=>{v.animation.cancel();el.style.overflow='';el.open=v.open});host.removeEventListener('click',fold);host.removeEventListener('scroll',scrolling,true);window.removeEventListener('resize',resize);media.removeEventListener('change',halt);document.removeEventListener('visibilitychange',halt)};
 },[root]);
 useLayoutEffect(()=>{
  if(reduced())return;
  // Opacity on the page never changes fixed descendant coordinates or mounts.
  const title=root.current?.querySelector('.title-row'),pane=root.current?.querySelector('.parameter-list');
  const animations=[title,pane].filter((el):el is Element=>!!el&&showing(el)).map(el=>el.animate([{opacity:.3},{opacity:1}],{duration:260,easing:MOTION.ease}));
  return()=>animations.forEach(a=>a.cancel());
 },[page,root]);
}

'use strict';

// Ratios contain only successes. Failures stay in the common denominator.
function renderProfile(container, profile) {
  const {total, series, caption=''}=profile;
  container.replaceChildren();
  if (!total || !series.some(s=>s.ratios.length)) {
    const note=document.createElement('p');
    note.textContent=total?'两组均无达到目标的算例，性能曲线均为零。':'当前范围没有可用于性能曲线的算例。';
    container.append(note);
    return;
  }
  const colors={A:'#345eb2',B:'#7853aa',C:'#007e73'};
  const curves=series.map(({key,label,ratios},index)=>{
    const counts=new Map();
    const points=[];
    for (const r of ratios) counts.set(r,(counts.get(r)||0)+1);
    let n=0;
    for (const r of [...counts.keys()].sort((a,b)=>a-b)) {
      n+=counts.get(r);
      points.push({r,n});
    }
    const pen={stroke:colors[key], 'stroke-width':2.8, 'stroke-dasharray':index?'8 4':'none'};
    return {points,key,label,pen};
  });
  const ratios=[...new Set([1,...series.flatMap(s=>s.ratios)])].sort((a,b)=>a-b);
  const maxLog=Math.max(1,Math.ceil(Math.log2(ratios.at(-1))));
  const fmt=n=>n>=10000?n.toExponential(2).replace('+',''):String(+n.toPrecision(5));
  const panel=document.createElement('div');
  panel.className='dm-profile';
  panel.innerHTML='<div class="dm-plot"></div><div class="dm-footer"><output></output>' +
    '<button type="button" class="outlined">下载 SVG</button></div>' +
    '<p>τ = 1 表示并列或单独最快。移动指针、点按或用方向键查看不同阈值下的累计占比。</p>';
  container.append(panel);
  const plot=panel.querySelector('.dm-plot'), readout=panel.querySelector('output');

  // Draw the same paths for the responsive dashboard and the standalone vector figure.
  function draw(width, exporting=false) {
    function svgEl(name, attrs={}, text) {
      const el=document.createElementNS('http://www.w3.org/2000/svg',name);
      for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
      if (text!=null) el.textContent=text;
      return el;
    }
    const narrow=width<560;
    const left=49, right=width-28, top=(narrow?75:51)+(exporting?35:0);
    const bottom=top+Math.min(305,Math.max(180,width*0.34)), height=bottom+62;
    const svg=svgEl('svg',{viewBox:'0 0 '+width+' '+height,width,height,
      'font-family':'Arial, Noto Sans CJK SC, PingFang SC, Microsoft YaHei, sans-serif',
      'font-size':narrow?12:13,fill:'#475b74'});
    const text=(x,y,label,attrs={})=>svg.appendChild(svgEl('text',{x,y,...attrs},label));
    const line=(x1,y1,x2,y2,attrs={})=>svg.appendChild(svgEl('line',{x1,y1,x2,y2,stroke:'#dfe6ef',...attrs}));
    svg.append(svgEl('title',{},'Dolan–Moré performance profile'),svgEl('rect',{width,height,fill:'white'}));
    if (exporting) {
      text(9,23,'Dolan–Moré performance profile',{'font-size':17,'font-weight':600,fill:'#17283e'});
      text(width-12,23,caption,{'text-anchor':'end'});
    }
    text(9,top-(narrow?50:28),'累计占比  ρ(τ)   ·   n = '+total,{'font-weight':600,fill:'#17283e'});
    curves.forEach(({label,pen},i)=>{
      const x=narrow?9+width*i/2:width-326+162*i;
      line(x,top-27,x+26,top-27,pen);
      text(x+33,top-23,label,{fill:'#17283e'});
    });
    const step=Math.max(1,Math.ceil(maxLog*58/(right-left)));
    const end=Math.min(1024,Math.ceil(maxLog/step)*step);
    const x=r=>left+Math.log2(r)/end*(right-left-9);
    const y=f=>bottom-(bottom-top)*f;
    const ticks=[];
    for (let k=0;k<=end;k+=step) {
      const r=Math.min(Number.MAX_VALUE,2**k);
      ticks.push(r);
      line(x(r),top,x(r),bottom,{stroke:'#ecf0f5'});
      text(x(r),bottom+20,fmt(r),{'text-anchor':'middle'});
    }
    for (let k=0;k<=5;k++) {
      line(left,y(k/5),right,y(k/5),{stroke:k?'#dfe6ef':'#8696aa'});
      text(left-9,y(k/5)+4,(k*20)+'%',{'text-anchor':'end'});
    }
    text((left+right)/2,bottom+47,'相对最快用时  τ（倍，对数轴）',{'text-anchor':'middle',fill:'#17283e'});
    for (const {points,pen} of curves) {
      let d='M '+left+' '+y(points[0]?.r===1?points[0].n/total:0);
      for (const {r,n} of points) if (r>1) d+=' H '+x(r)+' V '+y(n/total);
      svg.append(svgEl('path',{d:d+' H '+right,fill:'none',...pen}));
    }
    if (exporting) return svg;

    // Snap to actual steps or axis ticks. Tied observations enter together at τ.
    const stops=[...new Set([...ratios,...ticks])].sort((a,b)=>a-b);
    const marker=line(left,top,left,bottom,{stroke:'#70859d','stroke-dasharray':'3 3'});
    const dots=curves.map(({pen},i)=>svg.appendChild(svgEl('circle',
      {r:i?3.2:5,fill:pen.stroke,stroke:'white','stroke-width':1.3})));
    let selected=0;
    function inspect(index) {
      selected=Math.max(0,Math.min(index,stops.length-1));
      const tau=stops[selected];
      marker.setAttribute('x1',x(tau));
      marker.setAttribute('x2',x(tau));
      readout.replaceChildren();
      const title=document.createElement('b');
      const short=fmt(tau);
      title.textContent=Number(short)===tau?'τ = '+short:
        short==='1'?'τ ≈ 1 + '+(tau-1).toExponential(2):'τ ≈ '+short;
      title.title=String(tau);
      readout.append(title);
      curves.forEach(({key,points},i)=>{
        let n=0;
        for (const p of points) {
          if (p.r>tau) break;
          n=p.n;
        }
        dots[i].setAttribute('cx',x(tau));
        dots[i].setAttribute('cy',y(n/total));
        const value=document.createElement('span');
        value.dataset.group=key;
        value.textContent=key+'  '+(100*n/total).toFixed(1)+'%  ('+n+'/'+total+')';
        readout.append(value);
      });
      svg.setAttribute('aria-valuenow',selected);
      svg.setAttribute('aria-valuetext',[...readout.children].map(el=>el.textContent).join('，'));
    }
    svg.setAttribute('tabindex','0');
    svg.setAttribute('role','slider');
    svg.setAttribute('aria-label','性能曲线的相对用时阈值');
    svg.setAttribute('aria-valuemin',0);
    svg.setAttribute('aria-valuemax',stops.length-1);
    svg.onkeydown=e=>{
      const keys={ArrowLeft:selected-1,ArrowDown:selected-1,ArrowRight:selected+1,
                  ArrowUp:selected+1,Home:0,End:stops.length-1};
      if (Object.hasOwn(keys,e.key)) {e.preventDefault();inspect(keys[e.key]);}
    };
    svg.onpointermove=svg.onpointerdown=e=>{
      const box=svg.getBoundingClientRect();
      const pos=(e.clientX-box.left)*width/box.width;
      let i=0;
      while (i+1<stops.length && pos>(x(stops[i])+x(stops[i+1]))/2) i++;
      if (selected!==i) inspect(i);
    };
    inspect(0);
    return svg;
  }
  panel.querySelector('button').onclick=()=>{
    const source=new XMLSerializer().serializeToString(draw(900,true));
    const url=URL.createObjectURL(new Blob([source],{type:'image/svg+xml;charset=utf-8'}));
    const a=document.createElement('a');
    a.href=url;
    a.download='performance-profile-'+series.map(s=>s.key).join('-')+'.svg';
    a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  let lastWidth=0;
  const observer=new ResizeObserver(()=>{
    if (!plot.isConnected) {observer.disconnect();return;}
    const width=Math.max(300,Math.min(plot.clientWidth,980));
    if (plot.clientWidth && lastWidth!==width) {
      lastWidth=width;
      plot.replaceChildren(draw(width));
    }
  });
  observer.observe(plot);
}
